const { promisify } = require('util');
const crypto = require('crypto');
const passport = require('passport');
const User = require('../models/User');
const mqttDB = require('./mqtt');
const guard = require('../config/guard');
const mailer = require('../config/mailer');

const randomBytesAsync = promisify(crypto.randomBytes);
// Links in emails always point at this site, never at the request's Host header.
const SITE_URL = (process.env.SITE_URL || `https://${process.env.MQTT_PUBLIC_HOST || 'maqiatto.com'}`).replace(/\/+$/, '');
const VERIFY_HOURS = 24;
const sha256 = s => crypto.createHash('sha256').update(String(s)).digest('hex');
const newToken = () => randomBytesAsync(32).then(buf => buf.toString('hex'));

function verifyMail(email, token) {
  return mailer.send({
    to: email,
    subject: 'Confirm your email for MaQiaTTo',
    text: `Hello,\n\nPlease confirm your email address to activate your free MQTT broker account:\n\n`
      + `${SITE_URL}/verify/${token}\n\n`
      + `The link works for ${VERIFY_HOURS} hours. Your broker login (${email}, with the password you chose) `
      + `starts working once you confirm.\n\nIf you didn't create this account, ignore this email; nothing will be set up.\n\n`
      + `-- \nMaQiaTTo, ${SITE_URL}\n`
  });
}

/**
 * Send (or re-send) the confirmation link, within the per-account backoff.
 * Resolves { sent: true } or { wait: ms }; rejects if the mail could not be sent.
 */
function sendVerification(user) {
  const wait = guard.mailWait(user.verifySentAt, user.verifySends);
  if (wait > 0) return Promise.resolve({ wait });
  return newToken().then((token) => {
    user.verifySends = guard.nextSends(user.verifySentAt, user.verifySends);
    user.verifySentAt = new Date();
    user.verifyToken = sha256(token);
    user.verifyExpires = new Date(Date.now() + VERIFY_HOURS * 3600e3);
    return user.save().then(() => verifyMail(user.email, token)).then(() => ({ sent: true }));
  });
}

/**
 * GET /login
 * Login page.
 */
exports.getLogin = (req, res) => {
  if (req.user) {
    return res.redirect('/');
  }
  res.render('account/login', {
    title: 'Login'
  });
};

/**
 * POST /login
 * Sign in using email and password.
 */
exports.postLogin = (req, res, next) => {
  const typed = String(req.body.email || '').trim();
  if (typed && typed.indexOf('@') === -1) {
    // Most likely a login name of a patron's private broker: those work only for devices.
    req.flash('errors', { msg: `"${typed.slice(0, 64)}" is not an email address. If it is a login of your private broker or dedicated server: those logins are for your devices only. To manage that broker, use Sign in with Patreon below.` });
    return res.redirect('/login');
  }
  req.assert('email', 'Email is not valid').isEmail();
  req.assert('password', 'Password cannot be blank').notEmpty();
  req.sanitize('email').normalizeEmail({ gmail_remove_dots: false });

  const errors = req.validationErrors();

  if (errors) {
    req.flash('errors', errors);
    return res.redirect('/login');
  }

  if (!guard.allow(`login:${guard.clientIp(req)}`, 30, 15 * 60e3)) {
    req.flash('errors', { msg: 'Too many attempts. Please wait a few minutes and try again.' });
    return res.redirect('/login');
  }

  passport.authenticate('local', (err, user, info) => {
    if (err) { return next(err); }
    if (!user) {
      req.flash('errors', info);
      return res.redirect('/login');
    }
    if (user.emailVerified === false) {
      // The right password proves the account is theirs: send a fresh link (within the backoff).
      return sendVerification(user).then((r) => {
        req.session.verifyEmail = user.email;   // the /verify page offers "send it again" for this account
        req.flash('info', { msg: r.sent
          ? `Please confirm your email first. We have sent a new link to ${user.email}; check your spam folder too.`
          : `Please confirm your email first: use the link we sent to ${user.email} (check your spam folder).` });
        res.redirect('/verify');
      }).catch((e) => {
        console.error('verification mail failed:', e.message);
        req.flash('errors', { msg: 'Please confirm your email first. We could not send a new link right now; please try again later.' });
        res.redirect('/login');
      });
    }
    req.logIn(user, (err) => {
      if (err) { return next(err); }
      req.flash('success', { msg: 'Success! You are logged in.' });
      res.redirect('/configure');
    });
  })(req, res, next);
};

/**
 * GET /logout
 * Log out.
 */
exports.logout = (req, res) => {
  req.logout();
  req.session.destroy((err) => {
    if (err) console.log('Error : Failed to destroy the session during logout.', err);
    req.user = null;
    res.redirect('/');
  });
};

/**
 * GET /signup
 * Signup page.
 */
exports.getSignup = (req, res) => {
  if (req.user) {
    return res.redirect('/');
  }
  res.render('account/signup', {
    title: 'Create Account'
  });
};

/**
 * POST /signup
 * Create a new local account, unconfirmed: its broker login is created when the emailed link is used.
 * Answers JSON for public/js/main.js (signupSubmit).
 */
exports.postSignup = (req, res) => {
  req.assert('email', 'Email is not valid').isEmail();
  req.assert('password', 'Password must be at least 4 characters long').len(4);
  req.assert('confirmPassword', 'Passwords do not match').equals(req.body.password);
  req.sanitize('email').normalizeEmail({ gmail_remove_dots: false });

  const fail = (msg) => {
    req.flash('errors', { msg });
    return res.send({ success: false, msg });
  };

  if (!req.body.recaptcha) {
    return fail('Signup cannot be done without the captcha.');
  }
  const errors = req.validationErrors();
  if (errors) {
    req.flash('errors', errors);
    return res.send({ success: false, msg: 'Input errors' });
  }
  const ip = guard.clientIp(req);
  if (!guard.allow(`signup:${ip}`, 5, 3600e3)) {
    return fail('Too many sign-ups from your network. Please try again in an hour.');
  }
  // SIGNUP_CONFIRM=no: accounts work at once, without the confirmation email (as before it existed).
  // Only for while mail can't reach everyone, e.g. SES still in its sandbox.
  const confirm = process.env.SIGNUP_CONFIRM !== 'no';
  if (confirm && !mailer.configured()) {
    return fail('Sign-up is closed for a moment. Please try again later.');
  }

  const email = req.body.email;
  guard.captchaOk(req.body.recaptcha, ip)
    .then((ok) => {
      if (!ok) { return fail('The captcha check failed. Please try again.'); }
      return User.findOne({ email }).then((existing) => {
        if (existing && existing.emailVerified === false && existing.verifyExpires < new Date()) {
          // An old sign-up that was never confirmed doesn't hold the address.
          return User.deleteOne({ _id: existing._id, emailVerified: false }).then(() => null);
        }
        return existing;
      }).then((existing) => {
        if (existing && existing.emailVerified === false) {
          return fail('This email is waiting for confirmation: use the link we sent (check your spam folder), '
            + 'or log in to get a new one.');
        }
        if (existing) {
          return fail('Account with that email address already exists.');
        }
        if (!confirm) {
          // No emailVerified field: such an account counts as confirmed, like the ones made before.
          const direct = new User({ email, password: req.body.password, brokerUser: email });
          return direct.save()
            .then(() => mqttDB.addMosquittoUserHash(email, mqttDB.brokerHash(req.body.password)))
            .then((ok) => {
              if (ok) { return null; }
              // No broker login (taken already?): take the account back so the address can try again.
              return User.deleteOne({ _id: direct._id }).catch(() => {}).then(() => {
                throw new Error('broker login not created');
              });
            })
            .then(() => new Promise((resolve, reject) => {
              req.logIn(direct, (err) => (err ? reject(err) : resolve()));
            }))
            .then(() => {
              req.flash('success', { msg: 'Your account and broker login are ready. Welcome!' });
              res.send({ success: true, next: '/examples' });
            })
            .catch((e) => {
              console.error('sign-up failed:', e.message);
              fail(e.code === 11000 ? 'Account with that email address already exists.'
                : 'Something went wrong. Please try again.');
            });
        }
        const user = new User({
          email,
          password: req.body.password,
          brokerUser: email,
          emailVerified: false,
          pendingBrokerHash: mqttDB.brokerHash(req.body.password)
        });
        return user.save()
          .then(() => sendVerification(user))
          .then(() => {
            req.session.verifyEmail = email;
            res.send({ success: true, next: '/verify' });
          })
          .catch((e) => {
            console.error('sign-up failed:', e.message);
            // Without the email the account can't be confirmed: take it back.
            return User.deleteOne({ _id: user._id, emailVerified: false }).catch(() => {}).then(() =>
              fail(e.code === 11000 ? 'Account with that email address already exists.'
                : 'We could not send the confirmation email right now. Please try again later.'));
          });
      });
    })
    .catch((e) => {
      console.error('sign-up error:', e.message);
      if (!res.headersSent) fail('Something went wrong. Please try again.');
    });
};

/**
 * GET /verify
 * "Check your inbox" after sign-up.
 */
exports.getVerifySent = (req, res, next) => {
  const email = req.session.verifyEmail;
  const show = (wait) => res.render('account/verify', {
    title: 'Confirm your email', state: 'sent', email, canResend: wait !== null, waitSec: Math.ceil((wait || 0) / 1000)
  });
  if (!email) { return show(null); }
  User.findOne({ email, emailVerified: false })
    .then((user) => show(user ? guard.mailWait(user.verifySentAt, user.verifySends) : null))
    .catch(next);
};

/**
 * POST /verify
 * "Send the email again", for the account this browser signed up (or tried to log in) with. The
 * per-account waits (1, 5, 15 minutes, 1 hour; 5 a day) apply here as everywhere else.
 */
exports.postVerifyResend = (req, res, next) => {
  const email = req.session.verifyEmail;
  const back = () => res.redirect('/verify');
  if (!email) {
    req.flash('info', { msg: 'Log in with your email and password to get a new confirmation link.' });
    return res.redirect('/login');
  }
  if (!guard.allow(`resend:${guard.clientIp(req)}`, 10, 3600e3)) {
    req.flash('errors', { msg: 'Too many requests. Please try again in an hour.' });
    return back();
  }
  User.findOne({ email, emailVerified: false })
    .then((user) => {
      if (!user) {
        delete req.session.verifyEmail;
        req.flash('info', { msg: 'This email is confirmed already. Log in to continue.' });
        return res.redirect('/login');
      }
      return sendVerification(user).then((r) => {
        req.flash(r.sent ? 'success' : 'errors', { msg: r.sent
          ? `We have sent a new link to ${email}. Links in earlier emails no longer work.`
          : `Please wait ${guard.waitText(r.wait)} before asking for another email.` });
        back();
      });
    })
    .catch((e) => {
      console.error('verification mail failed:', e.message);
      req.flash('errors', { msg: 'We could not send the email right now. Please try again later.' });
      back();
    });
};

/**
 * GET /verify/:token
 * Shows a button rather than confirming at once: mail scanners open links too.
 */
exports.getVerify = (req, res, next) => {
  if (!/^[0-9a-f]{64}$/.test(req.params.token)) {
    return res.render('account/verify', { title: 'Confirm your email', state: 'invalid' });
  }
  User.findOne({ verifyToken: sha256(req.params.token), emailVerified: false })
    .where('verifyExpires').gt(Date.now())
    .then((user) => {
      res.render('account/verify', { title: 'Confirm your email', state: user ? 'confirm' : 'invalid',
        email: user && user.email });
    })
    .catch(next);
};

/**
 * POST /verify/:token
 * Confirm the email, create the broker login and log in.
 */
exports.postVerify = (req, res, next) => {
  if (!guard.allow(`verify:${guard.clientIp(req)}`, 30, 3600e3) || !/^[0-9a-f]{64}$/.test(req.params.token)) {
    return res.render('account/verify', { title: 'Confirm your email', state: 'invalid' });
  }
  User.findOneAndUpdate(
    { verifyToken: sha256(req.params.token), emailVerified: false, verifyExpires: { $gt: new Date() } },
    { $set: { emailVerified: true }, $unset: { verifyToken: 1, verifyExpires: 1 } },
    { new: false })
    .then((user) => {
      if (!user) {
        return res.render('account/verify', { title: 'Confirm your email', state: 'invalid' });
      }
      const hash = user.pendingBrokerHash;
      return (hash ? mqttDB.addMosquittoUserHash(user.brokerUser || user.email, hash) : Promise.resolve(true))
        .then(() => User.updateOne({ _id: user._id }, { $unset: { pendingBrokerHash: 1 } }))
        .then(() => User.findById(user._id))
        .then((fresh) => {
          req.logIn(fresh, (err) => {
            if (err) { return next(err); }
            req.flash('success', { msg: 'Your email is confirmed and your broker login works now. Welcome!' });
            res.redirect('/examples');
          });
        });
    })
    .catch(next);
};

/**
 * GET /account
 * Profile page.
 */
exports.getAccount = (req, res) => {
    res.render('account/profile', {
      title: 'Account Management'
    });
};

/**
 * POST /account/profile
 * Update profile information.
 */
exports.postUpdateProfile = (req, res, next) => {
  const errors = req.validationErrors();

  if (errors) {
    req.flash('errors', errors);
    return res.redirect('/account');
  }

  User.findById(req.user.id, (err, user) => {
    if (err) { return next(err); }
    user.profile.name = req.body.name || '';
    user.profile.location = req.body.location || '';
    user.profile.website = req.body.website || '';
    user.save((err) => {
      if (err) {
        if (err.code === 11000) {
          req.flash('errors', { msg: 'The email address you have entered is already associated with an account.' });
          return res.redirect('/account');
        }
        return next(err);
      }
      req.flash('success', { msg: 'Profile information has been updated.' });
      res.redirect('/account');
    });
  });
};

/**
 * POST /account/password
 * Update current password.
 */
exports.postUpdatePassword = (req, res, next) => {
  req.assert('password', 'Password must be at least 4 characters long').len(4);
  req.assert('confirmPassword', 'Passwords do not match').equals(req.body.password);

  const errors = req.validationErrors();

  if (errors) {
    req.flash('errors', errors);
    return res.redirect('/account');
  }

  User.findById(req.user.id, (err, user) => {
    if (err) { return next(err); }
    user.password = req.body.password;
    user.save((err) => {
      if (err) { return next(err); }
      req.flash('success', { msg: 'Password has been changed.' });
      res.redirect('/account');
    });
  });
};

/**
 * POST /account/delete
 * Delete user account.
 */
exports.postDeleteAccount = (req, res, next) => {
  User.remove({ _id: req.user.id }, (err) => {
    if (err) { return next(err); }
    req.logout();
    req.flash('info', { msg: 'Your account has been deleted.' });
    res.redirect('/');
  });
};

/**
 * GET /account/unlink/:provider
 * Unlink OAuth provider.
 */
exports.getOauthUnlink = (req, res, next) => {
  const { provider } = req.params;
  User.findById(req.user.id, (err, user) => {
    if (err) { return next(err); }
    user[provider] = undefined;
    user.tokens = user.tokens.filter(token => token.kind !== provider);
    user.save((err) => {
      if (err) { return next(err); }
      req.flash('info', { msg: `${provider} account has been unlinked.` });
      res.redirect('/account');
    });
  });
};

/**
 * GET /reset/:token
 * Reset Password page.
 */
exports.getReset = (req, res, next) => {
  if (req.isAuthenticated()) {
    return res.redirect('/');
  }
  if (!/^[0-9a-f]{32,64}$/.test(req.params.token)) {
    req.flash('errors', { msg: 'Password reset link is invalid or has expired.' });
    return res.redirect('/forgot');
  }
  User
    .findOne({ passwordResetToken: sha256(req.params.token) })
    .where('passwordResetExpires').gt(Date.now())
    .exec((err, user) => {
      if (err) { return next(err); }
      if (!user) {
        req.flash('errors', { msg: 'Password reset link is invalid or has expired.' });
        return res.redirect('/forgot');
      }
      res.render('account/reset', {
        title: 'Password Reset'
      });
    });
};

/**
 * POST /reset/:token
 * Process the reset password request. The link came by email, so it also confirms an unconfirmed
 * account (and creates its broker login with the new password).
 */
exports.postReset = (req, res, next) => {
  req.assert('password', 'Password must be at least 4 characters long.').len(4);
  req.assert('confirm', 'Passwords must match.').equals(req.body.password);

  const errors = req.validationErrors();

  if (errors) {
    req.flash('errors', errors);
    return res.redirect('back');
  }
  if (!/^[0-9a-f]{32,64}$/.test(req.params.token)) {
    req.flash('errors', { msg: 'Password reset link is invalid or has expired.' });
    return res.redirect('/forgot');
  }

  User
    .findOne({ passwordResetToken: sha256(req.params.token) })
    .where('passwordResetExpires').gt(Date.now())
    .then((user) => {
      if (!user) {
        req.flash('errors', { msg: 'Password reset link is invalid or has expired.' });
        return res.redirect('/forgot');
      }
      const confirming = user.emailVerified === false;
      user.password = req.body.password;
      user.passwordResetToken = undefined;
      user.passwordResetExpires = undefined;
      if (confirming) {
        user.emailVerified = true;
        user.verifyToken = undefined;
        user.verifyExpires = undefined;
        user.pendingBrokerHash = undefined;
      }
      return user.save()
        .then(() => (confirming ? mqttDB.addMosquittoUserHash(user.brokerUser || user.email,
          mqttDB.brokerHash(req.body.password)) : null))
        .then(() => {
          // A notice only; the reset doesn't depend on it.
          mailer.send({
            to: user.email,
            subject: 'Your MaQiaTTo password has been changed',
            text: `Hello,\n\nThis is a confirmation that the password for your account ${user.email} on `
              + `${SITE_URL} has just been changed.\n\nIf you didn't do this, reset it again at ${SITE_URL}/forgot `
              + `and contact us at ${SITE_URL}/contact.\n\n-- \nMaQiaTTo, ${SITE_URL}\n`
          }).catch(e => console.error('password-changed mail failed:', e.message));
          req.logIn(user, (err) => {
            if (err) { return next(err); }
            req.flash('success', { msg: 'Success! Your password has been changed.' });
            res.redirect('/');
          });
        });
    })
    .catch(next);
};

/**
 * GET /forgot
 * Forgot Password page.
 */
exports.getForgot = (req, res) => {
  if (req.isAuthenticated()) {
    return res.redirect('/');
  }
  res.render('account/forgot', {
    title: 'Forgot Password'
  });
};

/**
 * POST /forgot
 * Email a reset link. The answer is the same whether or not the account exists.
 */
exports.postForgot = (req, res, next) => {
  req.assert('email', 'Please enter a valid email address.').isEmail();
  req.sanitize('email').normalizeEmail({ gmail_remove_dots: false });

  const errors = req.validationErrors();
  if (errors) {
    req.flash('errors', errors);
    return res.redirect('/forgot');
  }
  const ip = guard.clientIp(req);
  if (!guard.allow(`forgot:${ip}`, 5, 3600e3)) {
    req.flash('errors', { msg: 'Too many requests from your network. Please try again in an hour.' });
    return res.redirect('/forgot');
  }
  const done = () => {
    req.flash('info', { msg: `If an account exists for ${req.body.email}, we have sent it a link to reset the password. `
      + 'It works for one hour. Check your spam folder too.' });
    res.redirect('/forgot');
  };

  guard.captchaOk(req.body.recaptcha, ip)
    .then((ok) => {
      if (!ok) {
        req.flash('errors', { msg: 'The captcha check failed. Please try again.' });
        return res.redirect('/forgot');
      }
      return User.findOne({ email: req.body.email }).then((user) => {
        if (!user || guard.mailWait(user.resetSentAt, user.resetSends) > 0) {
          return done();
        }
        return newToken().then((token) => {
          user.resetSends = guard.nextSends(user.resetSentAt, user.resetSends);
          user.resetSentAt = new Date();
          user.passwordResetToken = sha256(token);
          user.passwordResetExpires = Date.now() + 3600000; // 1 hour
          return user.save().then(() => mailer.send({
            to: user.email,
            subject: 'Reset your password on MaQiaTTo',
            text: `Hello,\n\nSomeone (hopefully you) asked to reset the password of ${user.email} on ${SITE_URL}.\n\n`
              + `To choose a new password, open this link within one hour:\n\n${SITE_URL}/reset/${token}\n\n`
              + `If you didn't ask for this, ignore this email: your password stays as it is.\n\n`
              + `-- \nMaQiaTTo, ${SITE_URL}\n`
          })).then(done);
        });
      });
    })
    .catch((e) => {
      console.error('reset mail failed:', e.message);
      req.flash('errors', { msg: 'We could not send the email right now. Please try again later.' });
      res.redirect('/forgot');
    });
};
