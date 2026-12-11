var mqtt = require('mqtt');

/* Global Params. */
var connectedToBroker = false;
var brokerTotalClients = -1;
var brokerBytesSent = -1;
var brokerBytesRecv = -1;

var options = {
    username : process.env.MQTT_MONITOR_USER || "metrics",
    password : process.env.MQTT_MONITOR_PASS || "metrics"
};

// The broker runs in its own container, so it is reached by service name, not localhost.
var mqtt_client = mqtt.connect(process.env.MQTT_MONITOR_URL || 'mqtt://localhost:1883', options);

mqtt_client.on('connect', function() {
    console.log("Connected to MQTT broker.");
    connectedToBroker = true;
    mqtt_client.subscribe('$SYS/broker/bytes/sent');
    mqtt_client.subscribe('$SYS/broker/bytes/received');
    mqtt_client.subscribe('$SYS/broker/clients/connected');
});

mqtt_client.on('error', function(err) {
    connectedToBroker = false;
    console.log("MQTT Connection error!! " + err);
});

mqtt_client.on('offline', function() {
    connectedToBroker = false;
    console.log("MQTT Client is offline!");
});

mqtt_client.on('message', function(topic, message, packet) {
    //console.log("Incoming-> " + message + " on " + topic);
    if(topic == '$SYS/broker/bytes/sent'){
        brokerBytesSent = message;
    }
    else if(topic == '$SYS/broker/bytes/received'){
        brokerBytesRecv = message;
    }
    else if(topic == '$SYS/broker/clients/connected'){
        brokerTotalClients = message;
    }
});

// For the header badges: is the website's own connection to the broker up?
exports.brokerUp = () => connectedToBroker;

/**
 * GET /monitor
 * Status page.
 */
exports.getMonitor = (req, res) => {
res.render('monitor', {
        title: 'Monitoring Page',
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
    res.sendFile(__dirname + '/public/webclient/index.html');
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

monitorResult = function()
{
    var retval = null;
    if(connectedToBroker == true){
         retval = {
             stat : "UP", sent : brokerBytesSent, recv : brokerBytesRecv, clis : brokerTotalClients
         };
    }
    else{
        retval = {stat : "DOWN!"};
    }

    return retval;
}
