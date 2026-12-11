// MaQiaTTo web client: connect to an MQTT broker over WebSocket (Paho), subscribe, publish and watch messages.
// Message data is only ever put on the page with textContent. The password is not stored.
(function () {
  'use strict';
  if (!window.Paho || !document.getElementById('wc-connect')) { return; }

  var $ = function (id) { return document.getElementById(id); };
  var MAX = 500;
  var COLORS = ['#7DD3FC', '#86EFAC', '#FDE68A', '#F9A8D4', '#C4B5FD', '#FDBA74'];
  var SAVE_KEY = 'mq-wc', RECENT_KEY = 'mq-wc-recent';

  var form = $('wc-connect'), host = $('wc-host'), port = $('wc-port'), secure = $('wc-secure');
  var user = $('wc-user'), pass = $('wc-pass'), cid = $('wc-cid'), keep = $('wc-keep'), path = $('wc-path');
  var clean = $('wc-clean'), wtopic = $('wc-wtopic'), wmsg = $('wc-wmsg'), wqos = $('wc-wqos'), wret = $('wc-wret');
  var go = $('wc-go'), stop = $('wc-stop'), state = $('wc-state'), urlHint = $('wc-url'), mixed = $('wc-mixed');
  var subBox = $('wc-subbox'), pubBox = $('wc-pubbox'), subForm = $('wc-sub'), subTopic = $('wc-subtopic');
  var subQos = $('wc-subqos'), subList = $('wc-subs'), noSubs = $('wc-nosubs'), subCount = $('wc-subcount');
  var pubForm = $('wc-pub'), pTopic = $('wc-ptopic'), payload = $('wc-payload'), pQos = $('wc-pqos');
  var pRet = $('wc-pret'), recentList = $('wc-recent'), pubHint = $('wc-pubhint');
  var feed = $('wc-feed'), empty = $('wc-empty'), count = $('wc-count'), filter = $('wc-filter');
  var pretty = $('wc-pretty'), pauseBtn = $('wc-pause'), clearBtn = $('wc-clear'), saveBtn = $('wc-save');

  var wsPort = form.getAttribute('data-ws'), wssPort = form.getAttribute('data-wss');
  var httpsPage = location.protocol === 'https:';
  var client = null, connected = false, paused = false, received = 0;
  var subs = [];      // {topic, qos, color, active}
  var messages = [];  // newest first: {time, topic, qos, retained, payload, binary}
  var colorNext = 0;

  // ---------- small helpers
  var two = function (n) { return (n < 10 ? '0' : '') + n; };
  var clock = function (d) {
    return two(d.getHours()) + ':' + two(d.getMinutes()) + ':' + two(d.getSeconds()) + '.' + ('00' + d.getMilliseconds()).slice(-3);
  };
  var newId = function () { return 'maqiatto-web-' + Math.random().toString(36).slice(2, 10); };
  var load = function (k, d) { try { return JSON.parse(localStorage.getItem(k)) || d; } catch (e) { return d; } };
  var store = function (k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) {} };
  var el = function (tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) { n.className = cls; }
    if (text != null) { n.textContent = text; }
    return n;
  };
  // MQTT topic filter matching: + is one level, # is the rest.
  var matches = function (filterTopic, topic) {
    var f = filterTopic.split('/'), t = topic.split('/');
    for (var i = 0; i < f.length; i++) {
      if (f[i] === '#') { return true; }
      if (i >= t.length) { return false; }
      if (f[i] !== '+' && f[i] !== t[i]) { return false; }
    }
    return f.length === t.length;
  };
  var colorFor = function (topic) {
    for (var i = 0; i < subs.length; i++) { if (matches(subs[i].topic, topic)) { return subs[i].color; } }
    return null;
  };

  // ---------- connection settings
  var setState = function (text, cls) { state.textContent = text; state.className = 'status ' + (cls || ''); };
  var showUrl = function () {
    var p = (path.value || '/').charAt(0) === '/' ? path.value : '/' + path.value;
    urlHint.textContent = (secure.checked ? 'wss://' : 'ws://') + (host.value || 'host') + ':' + (port.value || '?') + p;
    mixed.hidden = !(httpsPage && !secure.checked);
  };
  var saved = load(SAVE_KEY, {});
  secure.checked = saved.secure != null ? saved.secure : httpsPage;
  if (saved.host) { host.value = saved.host; }
  port.value = saved.port || (secure.checked ? wssPort : wsPort);
  if (!user.value && saved.user) { user.value = saved.user; }
  if (saved.keep) { keep.value = saved.keep; }
  if (saved.path) { path.value = saved.path; }
  cid.value = newId();
  showUrl();
  secure.addEventListener('change', function () {
    if (port.value === wsPort && secure.checked) { port.value = wssPort; }
    else if (port.value === wssPort && !secure.checked) { port.value = wsPort; }
    showUrl();
  });
  [host, port, path].forEach(function (i) { i.addEventListener('input', showUrl); });
  $('wc-newcid').addEventListener('click', function () { cid.value = newId(); });

  var setConnected = function (on) {
    connected = on;
    subBox.disabled = !on; pubBox.disabled = !on;
    subBox.classList.toggle('wc-off', !on); pubBox.classList.toggle('wc-off', !on);
    if (pubHint) { pubHint.hidden = on; }
    go.hidden = on; stop.hidden = !on;
    form.querySelectorAll('input, select, #wc-newcid').forEach(function (i) {
      i.disabled = on;
    });
    if (!on) { subs.forEach(function (s) { s.active = false; }); renderSubs(); }
  };

  form.addEventListener('submit', function (ev) {
    ev.preventDefault();
    if (client) { try { client.disconnect(); } catch (e) {} client = null; }
    var p = Number(port.value);
    if (!host.value || !p) { setState('Host and port needed', 'bad'); return; }
    var wsPath = (path.value || '/mqtt').charAt(0) === '/' ? (path.value || '/mqtt') : '/' + path.value;
    store(SAVE_KEY, { host: host.value, port: port.value, user: user.value, secure: secure.checked, keep: keep.value, path: wsPath });
    setState('Connecting…', 'warn');
    go.disabled = true;
    try {
      client = new Paho.MQTT.Client(host.value.trim(), p, wsPath, cid.value.trim() || newId());
    } catch (e) {
      setState('Not connected', 'off'); go.disabled = false;
      say('Could not start: ' + e.message);
      return;
    }
    client.onConnectionLost = function (r) {
      setConnected(false);
      setState(r.errorCode === 0 ? 'Not connected' : 'Connection lost', r.errorCode === 0 ? 'off' : 'bad');
      if (r.errorCode !== 0) { say('Connection lost: ' + (r.errorMessage || 'unknown reason')); }
    };
    client.onMessageArrived = arrived;
    var opts = {
      useSSL: secure.checked, timeout: 10, cleanSession: clean.checked,
      keepAliveInterval: Math.max(0, Number(keep.value) || 60),
      onSuccess: function () {
        go.disabled = false;
        setConnected(true);
        setState('Connected', '');
        say('Connected to ' + urlHint.textContent + ' as ' + (user.value || 'anonymous') + '.');
        // Subscriptions from an earlier connection are made again.
        subs.forEach(function (s) { subscribe(s); });
      },
      onFailure: function (r) {
        go.disabled = false;
        setState('Not connected', 'bad');
        say('Could not connect: ' + (r.errorMessage || 'check the host, port and login') + '.');
      }
    };
    if (user.value) { opts.userName = user.value; }
    if (pass.value) { opts.password = pass.value; }
    if (wtopic.value) {
      var will = new Paho.MQTT.Message(wmsg.value);
      will.destinationName = wtopic.value;
      will.qos = Number(wqos.value);
      will.retained = wret.checked;
      opts.willMessage = will;
    }
    try { client.connect(opts); } catch (e) { go.disabled = false; setState('Not connected', 'bad'); say('Could not connect: ' + e.message); }
  });

  var disconnect = function () {
    if (client && connected) { try { client.disconnect(); } catch (e) {} }
    client = null;
    setConnected(false);
    setState('Not connected', 'off');
  };
  stop.addEventListener('click', function () { disconnect(); say('Disconnected.'); });
  window.addEventListener('pagehide', disconnect);

  // ---------- subscriptions
  var renderSubs = function () {
    subList.textContent = '';
    subs.forEach(function (s) {
      var li = el('li'), dot = el('span', 'wc-dot'), t = el('code', null, s.topic);
      dot.style.background = s.color;
      var meta = el('span', 'wc-meta', 'QoS ' + s.qos + (s.active ? '' : ' · not active'));
      var b = el('button', 'btn secondary sm', connected ? 'Unsubscribe' : 'Remove');
      b.type = 'button';
      b.addEventListener('click', function () {
        if (connected && client) { try { client.unsubscribe(s.topic); } catch (e) {} }
        subs = subs.filter(function (x) { return x !== s; });
        renderSubs();
      });
      var left = el('span', 'wc-subname');
      left.appendChild(dot); left.appendChild(t); left.appendChild(meta);
      li.appendChild(left); li.appendChild(b);
      subList.appendChild(li);
    });
    noSubs.hidden = subs.length > 0;
    subCount.textContent = subs.length ? subs.length + (subs.length === 1 ? ' topic' : ' topics') : '';
  };
  var subscribe = function (s) {
    client.subscribe(s.topic, {
      qos: s.qos, timeout: 10,
      onSuccess: function (r) {
        // A broker that refuses the topic answers with a failure code (128) instead of a QoS.
        if (r && r.grantedQos != null && (r.grantedQos >= 128 || (r.grantedQos[0] != null && r.grantedQos[0] >= 128))) {
          s.active = false; say('Not allowed to subscribe to ' + s.topic + '.');
        } else {
          s.active = true;
        }
        renderSubs();
      },
      onFailure: function () { s.active = false; renderSubs(); say('Not allowed to subscribe to ' + s.topic + '.'); }
    });
  };
  subForm.addEventListener('submit', function (ev) {
    ev.preventDefault();
    var topic = subTopic.value.trim();
    if (!topic || !client || !connected) { return; }
    var qos = Number(subQos.value);
    var s = subs.filter(function (x) { return x.topic === topic; })[0];
    if (s) { s.qos = qos; } else {
      s = { topic: topic, qos: qos, color: COLORS[colorNext++ % COLORS.length], active: false };
      subs.push(s);
    }
    renderSubs();
    subscribe(s);
  });

  // ---------- publish
  var recent = load(RECENT_KEY, []);
  var renderRecent = function () {
    recentList.textContent = '';
    recent.forEach(function (t) { var o = el('option'); o.value = t; recentList.appendChild(o); });
  };
  renderRecent();
  pubForm.addEventListener('submit', function (ev) {
    ev.preventDefault();
    var topic = pTopic.value.trim();
    if (!topic || !client || !connected) { return; }
    if (/[+#]/.test(topic)) { say('A topic to publish to cannot contain + or #.'); return; }
    var m = new Paho.MQTT.Message(payload.value);
    m.destinationName = topic;
    m.qos = Number(pQos.value);
    m.retained = pRet.checked;
    try { client.send(m); } catch (e) { say('Could not publish: ' + e.message); return; }
    recent = [topic].concat(recent.filter(function (t) { return t !== topic; })).slice(0, 10);
    store(RECENT_KEY, recent);
    renderRecent();
  });

  // ---------- messages
  var textOf = function (m) {
    if (!pretty.checked || m.binary) { return m.payload; }
    try {
      var v = JSON.parse(m.payload);
      if (v !== null && typeof v === 'object') { return JSON.stringify(v, null, 2); }
    } catch (e) {}
    return m.payload;
  };
  var shown = function (m) {
    var q = filter.value.trim().toLowerCase();
    return !q || m.topic.toLowerCase().indexOf(q) >= 0 || (m.payload || '').toLowerCase().indexOf(q) >= 0;
  };
  var item = function (m) {
    var li = el('li', m.note ? 'wc-note' : null);
    li.appendChild(el('span', 'tm', m.time));
    if (m.note) { li.appendChild(el('span', 'pl', m.payload)); return li; }
    var tp = el('span', 'tp', m.topic), c = colorFor(m.topic);
    if (c) { tp.style.color = c; }
    li.appendChild(tp);
    li.appendChild(el('span', 'wc-tag', 'QoS ' + m.qos));
    if (m.retained) { li.appendChild(el('span', 'wc-tag', 'retained')); }
    if (m.binary) { li.appendChild(el('span', 'wc-tag', 'binary')); }
    var body = textOf(m);
    li.appendChild(el('span', 'pl' + (body.indexOf('\n') >= 0 ? ' wc-block' : ''), body === '' ? '(empty)' : body));
    return li;
  };
  var counter = function () {
    var n = messages.filter(function (m) { return !m.note; }).length;
    var vis = feed.children.length;
    count.textContent = received + (received === 1 ? ' message' : ' messages') +
      (filter.value.trim() ? ' · ' + vis + ' shown' : '') + (paused ? ' · paused' : '');
    empty.hidden = n > 0 || vis > 0;
  };
  var render = function () {
    feed.textContent = '';
    messages.forEach(function (m) { if (shown(m)) { feed.appendChild(item(m)); } });
    counter();
  };
  var add = function (m) {
    messages.unshift(m);
    if (messages.length > MAX) { messages.length = MAX; }
    if (shown(m)) {
      feed.insertBefore(item(m), feed.firstChild);
      while (feed.children.length > MAX) { feed.removeChild(feed.lastChild); }
    }
    counter();
  };
  function say(text) { add({ time: clock(new Date()), note: true, topic: '', payload: text }); }
  function arrived(msg) {
    if (paused) { return; }
    received++;
    var text, binary = false;
    try { text = msg.payloadString; } catch (e) {
      binary = true;
      var bytes = msg.payloadBytes || [], hex = [];
      for (var i = 0; i < Math.min(bytes.length, 64); i++) { hex.push(('0' + bytes[i].toString(16)).slice(-2)); }
      text = hex.join(' ') + (bytes.length > 64 ? ' … (' + bytes.length + ' bytes)' : '');
    }
    add({ time: clock(new Date()), topic: msg.destinationName, qos: msg.qos, retained: msg.retained,
          payload: text.length > 20000 ? text.slice(0, 20000) + ' …' : text, binary: binary });
  }
  filter.addEventListener('input', render);
  pretty.addEventListener('change', render);
  pauseBtn.addEventListener('click', function () {
    paused = !paused;
    pauseBtn.textContent = paused ? 'Resume' : 'Pause';
    counter();
  });
  clearBtn.addEventListener('click', function () { messages = []; received = 0; render(); });
  saveBtn.addEventListener('click', function () {
    var data = messages.filter(function (m) { return !m.note; }).reverse().map(function (m) {
      return { time: m.time, topic: m.topic, qos: m.qos, retained: !!m.retained, payload: m.payload, binary: !!m.binary };
    });
    var blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
    var a = el('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'mqtt-messages.json';
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(function () { URL.revokeObjectURL(a.href); }, 1000);
  });

  setConnected(false);
  renderSubs();
  counter();
})();
