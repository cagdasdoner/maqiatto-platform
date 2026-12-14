/**
 * Abuse guards for the forms that send email or check passwords: reCAPTCHA, per-IP limits,
 * per-account backoff between emails, and the client's address behind Caddy.
 *
 * Counters live in this process's memory: the site runs as one Node process per tenant, and a
 * restart only resets the limits (per-account backoff is stored on the user).
 */
const https = require('https');
const querystring = require('querystring');

// The site key is public (in the pages); the secret can be overridden from the environment.
const RECAPTCHA_SECRET = process.env.RECAPTCHA_SECRET || '6Lf7qMAUAAAAAOB_nQlHA9iat0S9ZrzPBsNuuVa6';

/**
 * The client's IP address. Caddy is the only proxy and sets X-Forwarded-For to what it saw (or
 * appends it), so the last entry is the one we can trust; anything before it came from the client.
 */
exports.clientIp = (req) => {
  const xff = (req.headers['x-forwarded-for'] || '').split(',').map(s => s.trim()).filter(Boolean);
  return xff.length ? xff[xff.length - 1] : (req.connection && req.connection.remoteAddress) || 'unknown';
};

const buckets = new Map();   // key -> array of timestamps (ms)

/**
 * Sliding-window limit: true when the action is allowed (and counted), false when over max.
 */
exports.allow = (key, max, windowMs) => {
  const now = Date.now();
  const hits = (buckets.get(key) || []).filter(t => now - t < windowMs);
  if (hits.length >= max) {
    buckets.set(key, hits);
    return false;
  }
  hits.push(now);
  buckets.set(key, hits);
  return true;
};

// Forget old keys now and then, so the map can't grow without end.
setInterval(() => {
  const now = Date.now();
  for (const [key, hits] of buckets) {
    if (!hits.length || now - hits[hits.length - 1] > 24 * 3600 * 1000) buckets.delete(key);
  }
}, 10 * 60 * 1000).unref();

/**
 * Email backoff per account: the wait before the next email after n emails in the last 24 hours.
 * 1st right away, then 1 min, 5 min, 15 min, 1 hour; at most 5 a day.
 */
const WAITS_MS = [0, 60e3, 5 * 60e3, 15 * 60e3, 60 * 60e3];
const DAY_MS = 24 * 3600 * 1000;

exports.mailWait = (sentAt, sends) => {
  const now = Date.now();
  const last = sentAt ? new Date(sentAt).getTime() : 0;
  const n = last && now - last < DAY_MS ? (sends || 0) : 0;
  if (n >= WAITS_MS.length) return Math.max(1000, last + DAY_MS - now);
  return Math.max(0, last + WAITS_MS[n] - now);
};

/** The counter to store after sending one more email. */
exports.nextSends = (sentAt, sends) => {
  const last = sentAt ? new Date(sentAt).getTime() : 0;
  return last && Date.now() - last < DAY_MS ? (sends || 0) + 1 : 1;
};

exports.waitText = (ms) => {
  const min = Math.ceil(ms / 60e3);
  if (min < 2) return 'a minute';
  if (min < 90) return `${min} minutes`;
  return `${Math.ceil(min / 60)} hours`;
};

/**
 * Check a reCAPTCHA token with Google. Resolves true or false (false on any error or timeout).
 */
exports.captchaOk = (token, ip) => new Promise((resolve) => {
  if (!token || typeof token !== 'string' || token.length > 4000) return resolve(false);
  const body = querystring.stringify({ secret: RECAPTCHA_SECRET, response: token, remoteip: ip });
  const req = https.request({
    host: 'www.google.com',
    path: '/recaptcha/api/siteverify',
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded', 'Content-Length': Buffer.byteLength(body) },
    timeout: 8000
  }, (res) => {
    let raw = '';
    res.on('data', (c) => { raw += c; if (raw.length > 100000) req.destroy(); });
    res.on('end', () => {
      try { resolve(JSON.parse(raw).success === true); } catch (e) { resolve(false); }
    });
  });
  req.on('timeout', () => req.destroy());
  req.on('error', () => resolve(false));
  req.end(body);
});
