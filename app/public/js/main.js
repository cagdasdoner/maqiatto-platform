
function signupSubmit(token) {
  var email = $('#signup-form #email'),
    password = $('#signup-form #password'),
    confirmPassword = $('#signup-form #confirmPassword');

  if (email.val() !== '' && password.val() !== '' && confirmPassword.val() !== '') {
    $.ajax({
      type: 'POST',
      url: '/signup',
      data: {
        email: email.val(),
        password: password.val(),
        confirmPassword: confirmPassword.val(),
        recaptcha: token,
        _csrf : $('meta[name="csrf-token"]').attr('content')
      },
      dataType: 'json',
      error: function (data) {
        document.location = "signup"
        return false;
      },
      success : function (data, res) {
        if (data.success === true) {
          document.location = data.next || "verify"
          return true;
        } else {
          document.location = "signup"
          return false;
        }
      }
    });
  } 
  else {
    document.location = "signup"
    return false;
  }
}

// Forms with data-captcha: the invisible reCAPTCHA button calls this with the token.
function captchaSubmit(token) {
  var f = document.querySelector('form[data-captcha]');
  if (!f) { return; }
  f.querySelector('input[name="recaptcha"]').value = token;
  f.submit();
}

// Copy buttons: data-copy holds the text.
document.addEventListener('click', function (ev) {
  var b = ev.target.closest && ev.target.closest('[data-copy]');
  if (!b) { return; }
  var done = function () { b.textContent = 'Copied'; setTimeout(function () { b.textContent = 'Copy'; }, 2000); };
  if (navigator.clipboard) { navigator.clipboard.writeText(b.getAttribute('data-copy')).then(done, function () {}); }
});

// "Change" buttons open the form named in data-reveal (forms stay open without JavaScript).
document.addEventListener('DOMContentLoaded', function () {
  document.querySelectorAll('[data-reveal]').forEach(function (b) {
    var box = document.getElementById(b.getAttribute('data-reveal'));
    if (!box) { return; }
    if (!box.querySelector('.keep-open')) { box.hidden = true; }
    b.setAttribute('aria-expanded', String(!box.hidden));
    b.addEventListener('click', function () {
      box.hidden = !box.hidden;
      b.setAttribute('aria-expanded', String(!box.hidden));
      if (!box.hidden) { var i = box.querySelector('input:not([type=hidden])'); if (i) { i.focus(); } }
    });
  });
});

// Dashboard panes: Connection, Credentials, Topics, Live messages. One shows at a time, chosen by the
// address's #name (links and the browser's back button work); without JavaScript all of them show.
document.addEventListener('DOMContentLoaded', function () {
  var host = document.querySelector('.panes-host');
  if (!host) { return; }
  var panes = host.querySelectorAll('.pane'), links = document.querySelectorAll('.side [data-pane]');
  var show = function () {
    var want = (location.hash || '').slice(1), found = false;
    panes.forEach(function (p) { if (p.id === want) { found = true; } });
    if (!found) { want = panes[0].id; }
    panes.forEach(function (p) { p.classList.toggle('on', p.id === want); });
    links.forEach(function (a) {
      if (a.getAttribute('data-pane') === want) { a.setAttribute('aria-current', 'page'); } else { a.removeAttribute('aria-current'); }
    });
    document.dispatchEvent(new CustomEvent('pane', { detail: want }));
  };
  host.classList.add('panes');
  window.addEventListener('hashchange', function () { show(); window.scrollTo(0, 0); });
  show();
});

// Live messages on the dashboard: the browser connects over Secure WebSocket with the user's
// MQTT password, which is only used for this connection and never stored or sent to the website.
// Leaving the pane, hiding the tab's page or leaving the page closes the connection.
document.addEventListener('DOMContentLoaded', function () {
  var box = document.querySelector('[data-live]');
  if (!box || !window.Paho) { return; }
  var form = box.querySelector('[data-connect]'), test = box.querySelector('[data-test]');
  var feed = box.querySelector('.feed'), state = box.querySelector('[data-state]');
  var pause = box.querySelector('[data-pause]'), stop = box.querySelector('[data-stop]'), clear = box.querySelector('[data-clear]');
  var topics = JSON.parse(box.getAttribute('data-topics') || '[]');
  var client = null, paused = false, waiting = null;
  var say = function (text) { state.textContent = text; };
  var two = function (n) { return (n < 10 ? '0' : '') + n; };
  var connected = function (on) {
    form.hidden = on; test.hidden = !on; pause.hidden = !on; stop.hidden = !on; clear.hidden = !on;
  };
  // A topic to send the test to: the first one, with its wildcards filled in.
  var testTopic = function () {
    var t = topics[0] || '';
    return t.replace(/(^|\/)#$/, '$1test').replace(/(^|\/)\+(?=\/|$)/g, '$1test');
  };
  var close = function (text) {
    if (waiting) { clearTimeout(waiting); waiting = null; }
    if (client) {
      var c = client; client = null;
      try { if (c.isConnected()) { c.disconnect(); } } catch (e) {}
      if (text) { say(text); }
    }
    connected(false);
  };
  form.addEventListener('submit', function (ev) {
    ev.preventDefault();
    var pw = form.querySelector('input[type=password]');
    if (!topics.length) { say('Add a topic first (Topics).'); return; }
    close();
    say('Connecting…');
    var c = new Paho.MQTT.Client(box.getAttribute('data-host'), Number(box.getAttribute('data-port')), '/mqtt',
      'web-' + Math.random().toString(36).slice(2, 10));
    client = c;
    c.onConnectionLost = function (r) {
      if (client !== c) { return; }
      client = null; connected(false);
      say(r.errorCode !== 0 ? 'Disconnected: ' + r.errorMessage : 'Disconnected.');
    };
    c.onMessageArrived = function (m) {
      if (waiting && m.destinationName === test.querySelector('#testtopic').value) {
        clearTimeout(waiting); waiting = null; say('Test message received: publishing and subscribing work.');
      }
      if (paused) { return; }
      var d = new Date(), li = document.createElement('li');
      var parts = [[two(d.getHours()) + ':' + two(d.getMinutes()) + ':' + two(d.getSeconds()), 'tm'],
        [m.destinationName, 'tp'], [m.payloadString.slice(0, 300), 'pl']];
      parts.forEach(function (p) { var s = document.createElement('span'); s.className = p[1]; s.textContent = p[0]; li.appendChild(s); });
      feed.insertBefore(li, feed.firstChild);
      while (feed.children.length > 50) { feed.removeChild(feed.lastChild); }
    };
    c.connect({
      useSSL: true, userName: box.getAttribute('data-user'), password: pw.value, timeout: 10,
      onSuccess: function () {
        if (client !== c) { try { c.disconnect(); } catch (e) {} return; }
        topics.forEach(function (t) { c.subscribe(t); });
        pw.value = ''; connected(true);
        var tt = test.querySelector('#testtopic');
        if (!tt.value) { tt.value = testTopic(); }
        say('Subscribed to ' + topics.join(', ') + '. Send a test message to check.');
      },
      onFailure: function (r) {
        if (client === c) { client = null; }
        say('Could not connect: ' + (r.errorMessage || 'check your MQTT password'));
      }
    });
  });
  test.addEventListener('submit', function (ev) {
    ev.preventDefault();
    if (!client) { return; }
    var topic = test.querySelector('#testtopic').value.trim(), text = test.querySelector('#testmsg').value;
    if (!topic || /[+#]/.test(topic)) { say('Give a topic without + or # to send to.'); return; }
    var m = new Paho.MQTT.Message(text || 'test');
    m.destinationName = topic;
    try { client.send(m); } catch (e) { say('Not sent: ' + e.message); return; }
    say('Test message sent to ' + topic + '. Waiting for it to arrive…');
    if (waiting) { clearTimeout(waiting); }
    waiting = setTimeout(function () {
      waiting = null;
      say('The test message did not come back within 5 seconds. Is ' + topic + ' one of your topics, and does a subscription match it?');
    }, 5000);
  });
  pause.addEventListener('click', function () { paused = !paused; pause.textContent = paused ? 'Resume' : 'Pause'; });
  clear.addEventListener('click', function () { while (feed.firstChild) { feed.removeChild(feed.firstChild); } });
  stop.addEventListener('click', function () { close('Disconnected.'); });
  document.addEventListener('pane', function (ev) { if (ev.detail !== 'live' && client) { close('Disconnected when you left Live messages.'); } });
  window.addEventListener('pagehide', function () { close(); });
});

// Keep anchor jumps (/#plans) below the sticky header, whatever its height on this screen.
(function () {
  var top = document.querySelector('header.top.sticky');
  if (!top) { return; }
  var set = function () {
    document.documentElement.style.setProperty('--top-h', (top.offsetHeight + 12) + 'px');
  };
  set();
  window.addEventListener('resize', set);
  window.addEventListener('load', function () {
    set();
    if (location.hash) {
      var el = document.getElementById(location.hash.slice(1));
      if (el) { el.scrollIntoView(); }
    }
  });
})();


// Messages after a form float at the top of the window (partials/flash.pug): the close button hides
// them, and a message without an error hides itself after 8 seconds.
(function () {
  var box = document.querySelector('.flash');
  if (!box) { return; }
  var hide = function () { box.classList.add('gone'); };
  var x = box.querySelector('.flash-x');
  if (x) { x.addEventListener('click', hide); }
  if (!box.querySelector('.msg.bad')) { setTimeout(hide, 8000); }
})();

// The dashboard's note about the paid tiers (partials/side.pug): shown unless hidden in the last 30 days.
(function () {
  var note = document.querySelector('[data-sidehint]');
  if (!note) { return; }
  var key = 'maq-sidehint-hidden', month = 30 * 24 * 3600e3, at = 0;
  try { at = parseInt(localStorage.getItem(key) || '0', 10); } catch (e) { at = 0; }
  if (Date.now() - at < month) { return; }
  note.hidden = false;
  note.querySelector('.sidehint-x').addEventListener('click', function () {
    note.hidden = true;
    try { localStorage.setItem(key, String(Date.now())); } catch (e) { /* private mode: hidden for this page only */ }
  });
})();

// "Send the email again" on /verify: disabled, with a countdown, until the next email is allowed
// (the server checks the same waits).
(function () {
  var btn = document.querySelector('[data-resend]');
  if (!btn) { return; }
  var label = btn.textContent, left = parseInt(btn.getAttribute('data-wait') || '0', 10);
  var tick = function () {
    if (left <= 0) { btn.disabled = false; btn.textContent = label; return; }
    var m = Math.floor(left / 60), s = left % 60;
    btn.disabled = true;
    btn.textContent = label + ' in ' + (m ? m + ':' + (s < 10 ? '0' : '') + s : s + ' s');
    left -= 1;
    setTimeout(tick, 1000);
  };
  tick();
})();
