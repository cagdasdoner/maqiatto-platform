const mailer = require('../config/mailer');
const guard = require('../config/guard');

// Where contact messages go (CONTACT_TO, else the address used so far).
const CONTACT_TO = process.env.CONTACT_TO || 'donercagdas@gmail.com';

/**
 * GET /contact
 * Contact form page.
 */
exports.getContact = (req, res) => {
  const unknownUser = !(req.user);

  res.render('contact', {
    title: 'Contact',
    unknownUser,
  });
};

/**
 * POST /contact
 * Send a contact form via Nodemailer.
 */
exports.postContact = (req, res) => {
  let fromName;
  let fromEmail;
  if (!req.user) {
    req.assert('name', 'Name cannot be blank').notEmpty();
    req.assert('email', 'Email is not valid').isEmail();
  }
  req.assert('message', 'Message cannot be blank').notEmpty();

  const errors = req.validationErrors();

  if (errors) {
    req.flash('errors', errors);
    return res.redirect('/contact');
  }

  if (!req.user) {
    fromName = req.body.name;
    fromEmail = req.body.email;
  } else {
    fromName = req.user.profile.name || '';
    fromEmail = req.user.email;
  }

  if (!guard.allow(`contact:${guard.clientIp(req)}`, 3, 3600e3)) {
    req.flash('errors', { msg: 'Too many messages from your network. Please try again in an hour.' });
    return res.redirect('/contact');
  }

  // SES only sends from our own address; the sender goes in Reply-To.
  mailer.send({
    to: CONTACT_TO,
    replyTo: `${String(fromName).replace(/[\r\n<>"]/g, ' ').slice(0, 80)} <${fromEmail}>`,
    subject: 'Contact Form | Maqiatto MQTT Broker',
    text: `From: ${fromName} <${fromEmail}>\n\n${String(req.body.message).slice(0, 20000)}`
  }).then(() => {
    req.flash('success', { msg: 'Email has been sent successfully!' });
    res.redirect('/contact');
  }).catch((err) => {
    console.error('contact mail failed:', err.message);
    req.flash('errors', { msg: 'Your message could not be sent right now. Please try again later.' });
    res.redirect('/contact');
  });
};
