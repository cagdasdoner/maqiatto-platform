var mqtt = require('mqtt');
var os = require('os');

/* The website's own connection to its broker, used for the status page and the header badges.
   It reads the broker's $SYS topics (mosquitto publishes them every few seconds). */
var connectedToBroker = false;
var sys = {};          // last value of each $SYS/broker/... topic, by the part after $SYS/broker/
var history = [];      // one sample a minute for the last 24 hours: [time, clients, messages in/min, out/min]
var startedAt = Date.now();

var options = {
    username : process.env.MQTT_MONITOR_USER || "metrics",
    password : process.env.MQTT_MONITOR_PASS || "metrics"
};
var SYS_TOPICS = ['version', 'uptime', 'clients/connected', 'clients/maximum', 'clients/total',
    'subscriptions/count', 'retained messages/count', 'messages/received', 'messages/sent',
    'bytes/received', 'bytes/sent', 'load/messages/received/1min', 'load/messages/sent/1min',
    'load/bytes/received/1min', 'load/bytes/sent/1min', 'load/connections/1min'];

// The broker runs in its own container, so it is reached by service name, not localhost.
var mqtt_client = mqtt.connect(process.env.MQTT_MONITOR_URL || 'mqtt://localhost:1883', options);

mqtt_client.on('connect', function() {
    console.log("Connected to MQTT broker.");
    connectedToBroker = true;
    SYS_TOPICS.forEach(function (t) { mqtt_client.subscribe('$SYS/broker/' + t); });
});

mqtt_client.on('error', function(err) {
    connectedToBroker = false;
    console.log("MQTT Connection error!! " + err);
});

mqtt_client.on('offline', function() {
    connectedToBroker = false;
    console.log("MQTT Client is offline!");
});

mqtt_client.on('message', function(topic, message) {
    if (topic.indexOf('$SYS/broker/') === 0) {
        sys[topic.slice(12)] = String(message).slice(0, 100);
    }
});

var num = function (v) { var n = parseFloat(v); return isFinite(n) ? n : null; };

setInterval(function () {
    if (!connectedToBroker) { return; }
    history.push([Date.now(), num(sys['clients/connected']), num(sys['load/messages/received/1min']),
        num(sys['load/messages/sent/1min'])]);
    if (history.length > 1440) { history.shift(); }
}, 60000).unref();

// For the header badges: is the website's own connection to the broker up?
exports.brokerUp = () => connectedToBroker;

// A small line chart as SVG path data: values scaled into a w x h box.
var spark = function (values, w, h) {
    var pts = values.filter(function (v) { return v !== null; });
    if (pts.length < 2) { return null; }
    var max = Math.max.apply(null, pts) || 1, step = w / (values.length - 1), d = '';
    values.forEach(function (v, i) {
        if (v === null) { return; }
        d += (d ? 'L' : 'M') + (i * step).toFixed(1) + ' ' + (h - 2 - (v / max) * (h - 4)).toFixed(1);
    });
    return { d: d, max: max };
};

var monitorResult = function () {
    if (!connectedToBroker) { return { stat: 'DOWN!' }; }
    var mem = os.totalmem(), free = os.freemem();
    return {
        stat: 'UP',
        clis: sys['clients/connected'], sent: sys['bytes/sent'], recv: sys['bytes/received'],
        version: sys['version'], uptime: num(sys['uptime']), maxClients: sys['clients/maximum'],
        subscriptions: sys['subscriptions/count'], retained: sys['retained messages/count'],
        msgIn: num(sys['load/messages/received/1min']), msgOut: num(sys['load/messages/sent/1min']),
        bytesIn: num(sys['load/bytes/received/1min']), bytesOut: num(sys['load/bytes/sent/1min']),
        connRate: num(sys['load/connections/1min']),
        host: {
            load: os.loadavg().map(function (x) { return x.toFixed(2); }), cpus: os.cpus().length,
            memUsed: Math.round((mem - free) / mem * 100), memTotal: mem, uptime: os.uptime()
        },
        site: { uptime: (Date.now() - startedAt) / 1000 },
        charts: {
            clients: spark(history.map(function (r) { return r[1]; }), 600, 80),
            messages: spark(history.map(function (r) { return (r[2] || 0) + (r[3] || 0); }), 600, 80),
            hours: history.length ? Math.max(1, Math.round((Date.now() - history[0][0]) / 3600000)) : 0,
            samples: history.length
        }
    };
};

/**
 * GET /monitor
 * Status page.
 */
exports.getMonitor = (req, res) => {
    res.render('monitor', {
        title: 'Status',
        result: monitorResult()
    });
};

/**
 * GET /examples
 * How to configure page.
 */
exports.getExamples = (req, res) => {
    res.render('examples', {
        title: 'How To Configure'
    });
};

/**
 * GET /features
 * API features page.
 */
exports.getFeatures = (req, res) => {
    res.render('features', {
        title: 'Feature List'
    });
};

/**
 * GET /about
 * API about page.
 */
exports.getAbout = (req, res) => {
    res.render('about', {
        title: 'About'
    });
};

/**
 * GET /customize
 * API customize page.
 */
exports.getCustomize = (req, res) => {
    res.render('customize', {
        title: 'Customize your own broker'
    });
};

/**
 * GET /connect
 * How to connect page.
 */
exports.getHowToConnect = (req, res) => {
    res.render('connect', {
        title: 'How To Connect'
    });
};

/**
 * GET /sitemap.xml
 * sitemap page.
 */
exports.getSitemap = (req, res) => {
    res.sendFile(__dirname + '/public/sitemap.xml');
};

/**
 * GET /webclient
 * websocket client page.
 */
exports.getWebClient = (req, res) => {
    res.render('webclient', {
        title: 'Web client',
        mqttUser: req.user ? (req.user.brokerUser || req.user.email) : undefined
    });
};

/**
 * GET /robots.txt
 * robots.txt page.
 */
exports.getRobots = (req, res) => {
    res.sendFile(__dirname + '/public/robots.txt');
};

/**
 * GET acme ssl
 */
exports.getAcme = (req, res) => {
    res.sendFile(__dirname + '/public/.well-known/acme-challenge/9JLrwkR9HrAXZsbsKO5jlFu1TYMQY7d49UdgNuJHNbM');
};
