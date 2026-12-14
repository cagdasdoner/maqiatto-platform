/**
 * Email from the website (account confirmation, password reset, contact form) through Amazon SES:
 * SMTP with STARTTLS, the same settings as the control service (SES_SMTP_HOST/PORT/USER/PASS,
 * MAIL_FROM). With SES_SMTP_HOST unset nothing is sent; on a local run (RUN_LOCAL=yes) the
 * message is printed instead.
 */
const nodemailer = require('nodemailer');
const guard = require('./guard');

const FROM = process.env.MAIL_FROM || 'MaQiaTTo <no-reply@maqiatto.com>';
// Every email of this site together, per hour: a stop if a bot gets past the other checks.
const HOURLY_CAP = parseInt(process.env.MAIL_HOURLY_CAP || '200', 10);

let transporter = null;
function transport() {
  if (!transporter) {
    transporter = nodemailer.createTransport({
      host: process.env.SES_SMTP_HOST,
      port: parseInt(process.env.SES_SMTP_PORT || '587', 10),
      secure: false,
      requireTLS: true,
      auth: { user: process.env.SES_SMTP_USER, pass: process.env.SES_SMTP_PASS },
      connectionTimeout: 15000,
      greetingTimeout: 15000,
      socketTimeout: 30000
    });
  }
  return transporter;
}

exports.configured = () => Boolean(process.env.SES_SMTP_HOST) || process.env.RUN_LOCAL === 'yes';

/** Resolves when SES accepted the message; rejects with an Error otherwise. */
exports.send = ({ to, subject, text, replyTo }) => {
  if (!guard.allow('mail:all', HOURLY_CAP, 3600e3)) {
    console.error('mail: hourly cap reached, not sending');
    return Promise.reject(new Error('hourly mail cap'));
  }
  if (!process.env.SES_SMTP_HOST) {
    if (process.env.RUN_LOCAL === 'yes') {
      console.log(`mail (not sent, local run) to ${to}: ${subject}\n${text}`);
      return Promise.resolve();
    }
    return Promise.reject(new Error('SES_SMTP_HOST is not set'));
  }
  const msg = { from: FROM, to, subject, text };
  if (replyTo) msg.replyTo = replyTo;
  return transport().sendMail(msg).then(() => {
    console.log(`mail sent: ${subject}`);
  });
};
