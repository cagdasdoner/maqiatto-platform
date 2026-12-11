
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
          document.location = "examples"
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

// Live messages on the dashboard: the browser connects over Secure WebSocket with the user's
// MQTT password, which is only used for this connection and never stored or sent to the website.
document.addEventListener('DOMContentLoaded', function () {
  var box = document.getElementById('live');
  if (!box || !window.Paho) { return; }
  var form = box.querySelector('form'), feed = box.querySelector('.feed'), state = box.querySelector('[data-state]');
  var pause = box.querySelector('[data-pause]'), stop = box.querySelector('[data-stop]');
  var topics = JSON.parse(box.getAttribute('data-topics') || '[]');
  var client = null, paused = false;
  var say = function (text) { state.textContent = text; };
  var two = function (n) { return (n < 10 ? '0' : '') + n; };
  form.addEventListener('submit', function (ev) {
    ev.preventDefault();
    var pw = form.querySelector('input[type=password]');
    if (!topics.length) { say('Add a topic first.'); return; }
    say('Connecting…');
    client = new Paho.MQTT.Client(box.getAttribute('data-host'), Number(box.getAttribute('data-port')), '/mqtt',
      'web-' + Math.random().toString(36).slice(2, 10));
    client.onConnectionLost = function (r) {
      if (r.errorCode !== 0) { say('Disconnected: ' + r.errorMessage); }
      form.hidden = false; pause.hidden = true; stop.hidden = true;
    };
    client.onMessageArrived = function (m) {
      if (paused) { return; }
      var d = new Date(), li = document.createElement('li');
      var parts = [[two(d.getHours()) + ':' + two(d.getMinutes()) + ':' + two(d.getSeconds()), 'tm'],
        [m.destinationName, 'tp'], [m.payloadString.slice(0, 300), 'pl']];
      parts.forEach(function (p) { var s = document.createElement('span'); s.className = p[1]; s.textContent = p[0]; li.appendChild(s); });
      feed.insertBefore(li, feed.firstChild);
      while (feed.children.length > 50) { feed.removeChild(feed.lastChild); }
    };
    client.connect({
      useSSL: true, userName: box.getAttribute('data-user'), password: pw.value, timeout: 10,
      onSuccess: function () {
        topics.forEach(function (t) { client.subscribe(t); });
        pw.value = ''; form.hidden = true; pause.hidden = false; stop.hidden = false;
        say('Subscribed to ' + topics.join(', '));
      },
      onFailure: function (r) { say('Could not connect: ' + (r.errorMessage || 'check your MQTT password')); }
    });
  });
  pause.addEventListener('click', function () { paused = !paused; pause.textContent = paused ? 'Resume' : 'Pause'; });
  stop.addEventListener('click', function () { if (client) { client.disconnect(); } say('Disconnected.'); form.hidden = false; pause.hidden = true; stop.hidden = true; });
});
