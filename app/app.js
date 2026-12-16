/**
 * Module dependencies.
 */
const express = require('express');
const compression = require('compression');
const session = require('express-session');
const bodyParser = require('body-parser');
const logger = require('morgan');
const chalk = require('chalk');
const errorHandler = require('errorhandler');
const lusca = require('lusca');
const dotenv = require('dotenv');
const MongoStore = require('connect-mongo')(session);
const flash = require('express-flash');
const path = require('path');
const mongoose = require('mongoose');
const passport = require('passport');
const expressValidator = require('express-validator');
const sass = require('node-sass-middleware');
const multer = require('multer');

const http = require('http');
const fs = require('fs');
const crypto = require('crypto');

const upload = multer({ dest: path.join(__dirname, 'uploads') });

/**
 * Load environment variables from .env file, where API keys and passwords are configured.
 */
// In containers, configuration comes from the environment; a local .env is optional.
// dotenv never overrides variables that are already set.
dotenv.load({ path: path.join(__dirname, '.env') });

/**
 * Broker connection details shown to users (host and public ports differ per tenant).
 */
const brokerInfo = {
  host: process.env.MQTT_PUBLIC_HOST || 'maqiatto.com',
  tcpPort: process.env.MQTT_PUBLIC_PORT || '1883',
  tlsPort: process.env.MQTTS_PUBLIC_PORT || '3883',
  wsPort: process.env.WS_PUBLIC_PORT || '8883',
  wssPort: process.env.WSS_PUBLIC_PORT || '4883',
};
const showSignup = process.env.SHOW_SIGNUP !== 'no';
// Static files are cached for a year, so pages link the stylesheet and script with a content hash.
const assetVersion = crypto.createHash('sha1')
  .update(fs.readFileSync(path.join(__dirname, 'public/css/site.css')))
  .update(fs.readFileSync(path.join(__dirname, 'public/js/main.js')))
  .update(fs.readFileSync(path.join(__dirname, 'public/js/theme.js')))
  .update(fs.readFileSync(path.join(__dirname, 'public/js/consent.js')))
  .update(fs.readFileSync(path.join(__dirname, 'public/js/webclient.js')))
  .update(fs.readFileSync(path.join(__dirname, 'public/css/webclient.css')))
  .digest('hex').slice(0, 10);
const showBrokerStats = process.env.SHOW_BROKER_STATS !== 'no';
// Google Analytics 4 Measurement ID ("G-..."); analytics stays off when it is unset or malformed.
const gaId = /^G-[A-Z0-9]{4,20}$/.test(process.env.GA_MEASUREMENT_ID || '') ? process.env.GA_MEASUREMENT_ID : '';

/**
 * Controllers (route handlers).
 */
const homeController = require('./controllers/home');
const userController = require('./controllers/user');
const apiController = require('./controllers/api');
const contactController = require('./controllers/contact');
const mqttController = require('./controllers/mqtt');
const monitorController = require('./controllers/monitor');

/**
 * API keys and Passport configuration.
 */
const passportConfig = require('./config/passport');

/**
 * Create Express server.
 */
const app = express();

// TLS is terminated by the reverse proxy (Caddy); trust its X-Forwarded-* headers so
// req.secure / req.protocol reflect the client's original scheme.
app.set('trust proxy', true);

/**
 * Connect to MongoDB.
 */
mongoose.Promise = global.Promise;
mongoose.connect(process.env.MONGODB_URI);
mongoose.connection.on('error', (err) => {
  console.error(err);
  console.log('%s MongoDB connection error. Please make sure MongoDB is running.', chalk.red('?'));
  process.exit(1);
});

/**
 * Express configuration.
 */
app.set('host', process.env.OPENSHIFT_NODEJS_IP || '0.0.0.0');
app.set('port', process.env.PORT || process.env.OPENSHIFT_NODEJS_PORT || 8080);
app.set('views', path.join(__dirname, 'views'));
app.set('view engine', 'pug');
app.use(compression());
app.use(sass({
  src: path.join(__dirname, 'public'),
  dest: path.join(__dirname, 'public')
}));
app.use(logger('dev'));
app.use(bodyParser.json());
app.use(bodyParser.urlencoded({ extended: true }));
app.use(expressValidator());
app.use(session({
  resave: true,
  saveUninitialized: true,
  secret: process.env.SESSION_SECRET,
  cookie: { maxAge: 1209600000 }, // two weeks in milliseconds
  store: new MongoStore({
    url: process.env.MONGODB_URI,
    autoReconnect: true,
  })
}));
app.use(passport.initialize());
app.use(passport.session());
app.use(flash());
app.use((req, res, next) => {
  if (req.path === '/api/upload') {
    next();
  } else {
    lusca.csrf()(req, res, next);
  }
});
app.use(lusca.xframe('SAMEORIGIN'));
app.use(lusca.xssProtection(true));
app.use((req, res, next) => {
  res.locals.user = req.user;
  res.locals.broker = brokerInfo;
  res.locals.showSignup = showSignup;
  res.locals.showBrokerStats = showBrokerStats;
  res.locals.assetVersion = assetVersion;
  res.locals.dedicated = process.env.RUN_DEDICATED === 'yes';
  res.locals.brokerUp = monitorController.brokerUp();
  res.locals.path = req.path;
  // Password reset and email confirmation links carry a secret token in the path; keep them away from analytics.
  res.locals.gaId = (req.path.startsWith('/reset/') || req.path.startsWith('/verify/')) ? '' : gaId;
  next();
});
app.use((req, res, next) => {
  // After successful login, redirect back to the intended page
  if (!req.user &&
    req.path !== '/login' &&
    req.path !== '/signup' &&
    !req.path.match(/^\/auth/) &&
    !req.path.match(/\./)) {
    req.session.returnTo = req.originalUrl;
  } else if (req.user &&
    (req.path === '/account' || req.path.match(/^\/api/))) {
    req.session.returnTo = req.originalUrl;
  }

  var nonSSLPaths = (req.path === '/webclient') ||
                    (req.path === '/webclient/') ||
                    ((req.path === '/status'));

  if(req.secure || nonSSLPaths || process.env.RUN_LOCAL == "yes") {
    next();
  } else {
    res.redirect('https://' + req.headers.host + req.url);
  }
});
app.use(express.static(path.join(__dirname, 'public'), { maxAge: 31557600000 }));

/**
 * Primary app routes.
 */
app.get('/', homeController.index);
app.get('/login', userController.getLogin);
app.post('/login', userController.postLogin);
app.get('/logout', userController.logout);
app.get('/forgot', userController.getForgot);
app.post('/forgot', userController.postForgot);
app.get('/reset/:token', userController.getReset);
app.post('/reset/:token', userController.postReset);
app.get('/signup', userController.getSignup);
app.post('/signup', userController.postSignup);
app.get('/verify', userController.getVerifySent);
app.post('/verify', userController.postVerifyResend);
app.get('/verify/:token', userController.getVerify);
app.post('/verify/:token', userController.postVerify);
app.get('/contact', contactController.getContact);
app.post('/contact', contactController.postContact);
app.get('/account', passportConfig.isAuthenticated, userController.getAccount);
app.post('/account/profile', passportConfig.isAuthenticated, userController.postUpdateProfile);
app.get('/configure', passportConfig.isAuthenticated, mqttController.getConfigure);
app.post('/configure/update', passportConfig.isAuthenticated, mqttController.postConfigureBroker);
app.post('/configure/updatePassword', passportConfig.isAuthenticated, mqttController.postConfigurePassword);
app.post('/configure/updateUser', passportConfig.isAuthenticated, mqttController.postConfigureUser);
app.post('/configure/deleteTopic', passportConfig.isAuthenticated, mqttController.postDeleteTopic);
app.get('/monitor', monitorController.getMonitor);
app.get('/examples', monitorController.getExamples);
app.get('/connect', monitorController.getHowToConnect);
app.get('/sitemap.xml', monitorController.getSitemap);
app.get('/webclient', monitorController.getWebClient);
app.get('/robots.txt', monitorController.getRobots);
app.get('/features', monitorController.getFeatures);
app.get('/customize', monitorController.getCustomize);
app.get('/about', monitorController.getAbout);
app.post('/account/password', passportConfig.isAuthenticated, userController.postUpdatePassword);
app.post('/account/delete', passportConfig.isAuthenticated, userController.postDeleteAccount);
app.get('/account/unlink/:provider', passportConfig.isAuthenticated, userController.getOauthUnlink);

/**
 * API examples routes.
 */
/*
app.get('/api', apiController.getApi);
app.get('/api/lastfm', apiController.getLastfm);
app.get('/api/nyt', apiController.getNewYorkTimes);
app.get('/api/aviary', apiController.getAviary);
app.get('/api/steam', passportConfig.isAuthenticated, passportConfig.isAuthorized, apiController.getSteam);
app.get('/api/stripe', apiController.getStripe);
app.post('/api/stripe', apiController.postStripe);
app.get('/api/scraping', apiController.getScraping);
app.get('/api/twilio', apiController.getTwilio);
app.post('/api/twilio', apiController.postTwilio);
app.get('/api/clockwork', apiController.getClockwork);
app.post('/api/clockwork', apiController.postClockwork);
app.get('/api/foursquare', passportConfig.isAuthenticated, passportConfig.isAuthorized, apiController.getFoursquare);
app.get('/api/tumblr', passportConfig.isAuthenticated, passportConfig.isAuthorized, apiController.getTumblr);
app.get('/api/facebook', passportConfig.isAuthenticated, passportConfig.isAuthorized, apiController.getFacebook);
app.get('/api/github', passportConfig.isAuthenticated, passportConfig.isAuthorized, apiController.getGithub);
app.get('/api/twitter', passportConfig.isAuthenticated, passportConfig.isAuthorized, apiController.getTwitter);
app.post('/api/twitter', passportConfig.isAuthenticated, passportConfig.isAuthorized, apiController.postTwitter);
app.get('/api/linkedin', passportConfig.isAuthenticated, passportConfig.isAuthorized, apiController.getLinkedin);
app.get('/api/instagram', passportConfig.isAuthenticated, passportConfig.isAuthorized, apiController.getInstagram);
app.get('/api/paypal', apiController.getPayPal);
app.get('/api/paypal/success', apiController.getPayPalSuccess);
app.get('/api/paypal/cancel', apiController.getPayPalCancel);
app.get('/api/lob', apiController.getLob);
app.get('/api/upload', apiController.getFileUpload);
app.post('/api/upload', upload.single('myFile'), apiController.postFileUpload);
app.get('/api/pinterest', passportConfig.isAuthenticated, passportConfig.isAuthorized, apiController.getPinterest);
app.post('/api/pinterest', passportConfig.isAuthenticated, passportConfig.isAuthorized, apiController.postPinterest);
app.get('/api/google-maps', apiController.getGoogleMaps);
 */

/**
 * OAuth authentication routes. (Sign in)
 */
/*
app.get('/auth/instagram', passport.authenticate('instagram'));
app.get('/auth/instagram/callback', passport.authenticate('instagram', { failureRedirect: '/login' }), (req, res) => {
  res.redirect(req.session.returnTo || '/');
});
app.get('/auth/facebook', passport.authenticate('facebook', { scope: ['email', 'public_profile'] }));
app.get('/auth/facebook/callback', passport.authenticate('facebook', { failureRedirect: '/login' }), (req, res) => {
  res.redirect(req.session.returnTo || '/');
});
app.get('/auth/github', passport.authenticate('github'));
app.get('/auth/github/callback', passport.authenticate('github', { failureRedirect: '/login' }), (req, res) => {
  res.redirect(req.session.returnTo || '/');
});
app.get('/auth/google', passport.authenticate('google', { scope: 'profile email' }));
app.get('/auth/google/callback', passport.authenticate('google', { failureRedirect: '/login' }), (req, res) => {
  res.redirect(req.session.returnTo || '/');
});
app.get('/auth/twitter', passport.authenticate('twitter'));
app.get('/auth/twitter/callback', passport.authenticate('twitter', { failureRedirect: '/login' }), (req, res) => {
  res.redirect(req.session.returnTo || '/');
});
app.get('/auth/linkedin', passport.authenticate('linkedin', { state: 'SOME STATE' }));
app.get('/auth/linkedin/callback', passport.authenticate('linkedin', { failureRedirect: '/login' }), (req, res) => {
  res.redirect(req.session.returnTo || '/');
});
*/

/**
 * OAuth authorization routes. (API examples)
 */
/*
app.get('/auth/foursquare', passport.authorize('foursquare'));
app.get('/auth/foursquare/callback', passport.authorize('foursquare', { failureRedirect: '/api' }), (req, res) => {
  res.redirect('/api/foursquare');
});
app.get('/auth/tumblr', passport.authorize('tumblr'));
app.get('/auth/tumblr/callback', passport.authorize('tumblr', { failureRedirect: '/api' }), (req, res) => {
  res.redirect('/api/tumblr');
});
app.get('/auth/steam', passport.authorize('openid', { state: 'SOME STATE' }));
app.get('/auth/steam/callback', passport.authorize('openid', { failureRedirect: '/api' }), (req, res) => {
  res.redirect(req.session.returnTo);
});
app.get('/auth/pinterest', passport.authorize('pinterest', { scope: 'read_public write_public' }));
app.get('/auth/pinterest/callback', passport.authorize('pinterest', { failureRedirect: '/login' }), (req, res) => {
  res.redirect('/api/pinterest');
});
*/

/**
 * Error Handler.
 */
app.use(errorHandler());

// Plain HTTP only: the reverse proxy in front terminates TLS and renews certificates.
const httpServer = http.createServer(app);

httpServer.listen(app.get('port'), app.get('host'), () => {
  console.log('HTTP Server running on port %d', app.get('port'));
});

module.exports = app;
