/* Cookie consent: Google Analytics (meta ga-id) and Google ads (meta ads-client) load only after the
   visitor accepts. The choice is kept in localStorage for a year; "Cookie settings" in the footer asks again. */
(function () {
  var KEY = 'maq-consent', YEAR = 365 * 24 * 3600e3;
  function meta(name) {
    var m = document.querySelector('meta[name="' + name + '"]');
    return m ? m.content : '';
  }
  var ga = meta('ga-id'), ads = meta('ads-client');

  function read() {
    try {
      var v = JSON.parse(localStorage.getItem(KEY) || 'null');
      return v && (v.c === 'yes' || v.c === 'no') && Date.now() - v.at < YEAR ? v.c : null;
    } catch (e) { return null; }
  }
  function save(c) {
    try { localStorage.setItem(KEY, JSON.stringify({ c: c, at: Date.now() })); } catch (e) { /* private mode */ }
  }
  function add(src) {
    var s = document.createElement('script');
    s.async = true;
    s.src = src;
    document.head.appendChild(s);
  }

  var loaded = false;
  function load() {
    if (loaded) return;
    loaded = true;
    if (ga) {
      window.dataLayer = window.dataLayer || [];
      window.gtag = function () { window.dataLayer.push(arguments); };
      window.gtag('js', new Date());
      window.gtag('config', ga, { page_location: location.origin + location.pathname });
      add('https://www.googletagmanager.com/gtag/js?id=' + encodeURIComponent(ga));
    }
    if (ads) {
      (window.adsbygoogle = window.adsbygoogle || []).push({ google_ad_client: ads, enable_page_level_ads: true });
      add('https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client=' + encodeURIComponent(ads));
    }
  }

  var box = null;
  function hide() { if (box) { box.remove(); box = null; } }
  function ask() {
    if (box) return;
    box = document.createElement('div');
    box.className = 'consent';
    box.setAttribute('role', 'region');
    box.setAttribute('aria-label', 'Cookies');
    box.innerHTML =
      '<p>May we use cookies for Google Analytics' + (ads ? ' and ads' : '') + '? They show us which pages ' +
      'are used and help keep MaQiaTTo free. <a href="https://maqiatto.com/terms">Terms</a></p>' +
      '<div class="consent-do"><button type="button" class="btn sm" data-c="yes">Accept</button>' +
      '<button type="button" class="btn sm secondary" data-c="no">No thanks</button></div>';
    box.addEventListener('click', function (ev) {
      var c = ev.target.getAttribute && ev.target.getAttribute('data-c');
      if (!c) return;
      var was = read();
      save(c);
      hide();
      if (c === 'yes') load();
      else if (was === 'yes' || loaded) location.reload();   // drop what is already running on this page
    });
    document.body.appendChild(box);
  }

  function start() {
    var opener = document.querySelectorAll('[data-consent-open]');
    for (var i = 0; i < opener.length; i++) {
      if (!ga && !ads) { opener[i].hidden = true; continue; }
      opener[i].addEventListener('click', function (ev) { ev.preventDefault(); ask(); });
    }
    if (!ga && !ads) return;
    var c = read();
    if (c === 'yes') load();
    else if (c === null) ask();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
}());
