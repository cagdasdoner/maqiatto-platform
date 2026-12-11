// Light or dark: the visitor's saved choice, else their system's. Runs in <head>, before the page paints.
(function () {
  var root = document.documentElement, key = 'mq-theme', theme;
  try { theme = localStorage.getItem(key); } catch (e) {}
  if (theme !== 'dark' && theme !== 'light') {
    theme = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
  }
  root.setAttribute('data-theme', theme);
  function label() {
    var text = root.getAttribute('data-theme') === 'dark' ? 'Switch to light theme' : 'Switch to dark theme';
    var buttons = document.querySelectorAll('[data-theme-toggle]');
    for (var i = 0; i < buttons.length; i++) { buttons[i].setAttribute('aria-label', text); buttons[i].title = text; }
  }
  document.addEventListener('DOMContentLoaded', label);
  document.addEventListener('click', function (ev) {
    var b = ev.target.closest && ev.target.closest('[data-theme-toggle]');
    if (!b) { return; }
    var next = root.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
    root.setAttribute('data-theme', next);
    try { localStorage.setItem(key, next); } catch (e) {}
    label();
  });
})();
