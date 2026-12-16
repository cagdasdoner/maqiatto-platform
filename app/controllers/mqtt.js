var pbkdf2 = require('pbkdf2');
var crypto = require('crypto');

const WebUser = require('../models/User');

var knex = require('knex')({
    client: 'mysql',
    connection: {
      host     : process.env.MQTT_DB_HOST || 'localhost',
      port     : process.env.MQTT_DB_PORT || 3306,
      user     : process.env.MQTT_DB_USER,
      password : process.env.MQTT_DB_PASS,
      database : process.env.MQTT_DB,
      charset  : 'utf8'
    }
});
  
var bookshelf = require('bookshelf')(knex);

var User = bookshelf.Model.extend({
    tableName: 'users'
});

var ACL = bookshelf.Model.extend({
    tableName: 'acls'
});

/**
 * Patreon perk on the free broker: topics without the "<email>/" prefix. The control service
 * keeps the perks table in step with Patreon, and the broker (ACL_MODE=prefix) only honours
 * unprefixed topics of users listed there.
 */
function hasNoPrefixPerk(username) {
  if (process.env.RUN_DEDICATED == "yes" || !username) { return Promise.resolve(false); }
  return knex('perks').where('username', username).first('username')
    .then(function (row) { return !!row; })
    .catch(function (err) {
      console.log("Perk lookup failed: " + err.message);
      return false;
    });
}

function userError(msg) {
  var err = new Error(msg);
  err.userMessage = msg;
  return err;
}

// MQTT filter syntax: '#' only alone as the last level, '+' only alone as a whole level.
function topicProblem(topic) {
  if (!topic) { return 'Please enter a topic.'; }
  if (topic.length > 200) { return 'A topic can be at most 200 characters long.'; }
  var levels = topic.split('/');
  for (var i = 0; i < levels.length; i++) {
    if (levels[i].indexOf('#') >= 0 && (levels[i] !== '#' || i !== levels.length - 1)) {
      return "'#' can only be used alone as the last level, for example home/#.";
    }
    if (levels[i].indexOf('+') >= 0 && levels[i] !== '+') {
      return "'+' can only be used alone as a whole level, for example home/+/temperature.";
    }
  }
  return null;
}

// A topic without the email prefix (br5, or a patron on the free broker) must not reach into
// other users' topics: its first level is a literal, isn't a broker topic, and belongs to the
// caller (no other user uses it, or the caller already does: names shared before this rule
// keep working). On the free broker it also can't look like an email prefix.
function ownedTopic(raw, user, dedicated) {
  var first = raw.split('/')[0];
  if (!dedicated && first.toLowerCase() === String(user.email).toLowerCase()) { return Promise.resolve(raw); }
  if (!first) { return Promise.reject(userError('A topic cannot start with /.')); }
  if (first === '#' || first === '+') {
    return Promise.reject(userError("The first level cannot be a wildcard, because it would match other users' topics. Use it further down, for example home/#."));
  }
  if (first.charAt(0) === '$') { return Promise.reject(userError("Topics starting with '$' are reserved for the broker.")); }
  if (!dedicated && first.indexOf('@') >= 0) { return Promise.reject(userError("The first level cannot contain '@'.")); }
  var sameFirst = function (q) { return q.andWhereRaw("SUBSTRING_INDEX(topic, '/', 1) = ?", [first]).first('id'); };
  return sameFirst(knex('acls').where('username', user.brokerUser))
    .then(function (mine) {
      if (mine) { return null; }
      return sameFirst(knex('acls').whereNot('username', user.brokerUser));
    })
    .then(function (taken) {
      if (taken) {
        throw userError("'" + first + "' is already used by another user. Please choose a different first level.");
      }
      return raw;
    });
}

/**
 * GET /configure
 * Broker page.
 */
exports.getConfigure = (req, res, next) => {
    WebUser.findById(req.user.id, (err, user) => {
      if (err) { return next(err); }
      var prefix = user.email + "/";
      var dedicated = false;
      if (process.env.RUN_DEDICATED == "yes") {
        prefix = "";
        dedicated = true;
      }
      if (!user.brokerUser) {
        user.brokerUser = user.email;
        user.save((err) => {
          if (err) {
            req.flash('errors', { msg: 'Something went wrong! E#00.' });
            console.log("Error during applying backward compatibility on username");
            return next(err);
          }
        });
        console.log("Invalid broker username detected.");
      }
      hasNoPrefixPerk(user.brokerUser).then(function (perk) {
        var pageObj = {
          title: 'Broker Configuration',
          username : user.brokerUser,
          usertopicprefix : perk ? "" : prefix,
          topics : "",
          dedicated : dedicated,
          perk : perk
        };
        ACL.where('username', user.brokerUser).fetchAll()
        .then(function(result) {
          pageObj.topics = result.toJSON();
          res.render('configure', pageObj);
        })
        .catch(function (err) {
          console.log("Error on ACL gathering.");
          if (process.env.RUN_LOCAL == "yes") {
            pageObj.usertopicprefix = "";
            res.render('configure', pageObj);
          } else {
            res.redirect('/configure');
          }
        });
      });
    });
  };


/**
 * POST /configure/update
 * Update MQTT configuration.
 */
exports.postConfigureBroker = (req, res, next) => {
    const errors = req.validationErrors();
  
    if (errors) {
      console.log("Errors in ACL validation.");
      req.flash('errors', errors);
      return res.redirect('/configure#topics');
    }
  
    WebUser.findById(req.user.id, (err, user) => {
      if (err) { return next(err); }
      var raw = String(req.body.topic || '').trim();
      var problem = topicProblem(raw);
      if (problem) {
        req.flash('errors', { msg: problem });
        return res.redirect('/configure#topics');
      }
      hasNoPrefixPerk(user.brokerUser)
      .then(function (perk) {
        if (process.env.RUN_DEDICATED == "yes") { return ownedTopic(raw, user, true); }
        return perk ? ownedTopic(raw, user, false) : user.email + "/" + raw;
      })
      .then(function (topic) {
        return ACL.forge(
          {username : user.brokerUser,
            topic : topic,
            rw : 2}
        ).save();
      })
      .then(function (acl) {
        req.flash('success', { msg: 'Topic was added for this user.' });
      })
      .catch(function (err) {
        if (err && err.userMessage) {
          req.flash('errors', { msg: err.userMessage });
        } else {
          console.log(err && err.message);
          req.flash('errors', { msg: 'Topic was not added!' });
        }
      })
      .finally(function() {
        res.redirect('/configure#topics');
      });

    });
  };

/**
 * POST /configure/updatePassword
 * Update MQTT Broker password of user.
 */
exports.postConfigurePassword = (req, res, next) => {
  req.assert('password', 'The MQTT password must be at least 4 characters long.').len(4);
  const errors = req.validationErrors();
  const back = () => res.redirect('/configure#credentials');

  if (errors) {
    req.flash('errors', errors);
    return back();
  }

  WebUser.findById(req.user.id, (err, user) => {
    if (err) { return next(err); }
    User.forge().query({where: {username: user.brokerUser}}).fetch()
      .then(function (resData) {
        if (!resData) { throw new Error('no broker user ' + user.brokerUser); }
        return resData.save({ pw: ConvertToPBKDF2(req.body.password) }, {method: 'update', patch: true});
      })
      .then(function () {
        req.flash('success', { msg: 'MQTT password changed. Use the new one on your devices from now on.' });
      })
      .catch(function (e) {
        console.log('mqtt password change failed: ' + e.message);
        req.flash('errors', { msg: 'The MQTT password could not be changed. Please try again, or write to us from the Contact page.' });
      })
      .then(back);
  });
};

/**
 * POST /configure/updateUser
 * Update MQTT Broker username.
 */
exports.postConfigureUser = (req, res, next) => {
  if (process.env.RUN_DEDICATED == "no") {
    console.log("Undesirable request on non-dedicated setup!");
    req.flash('errors', { msg: 'The MQTT username can\'t be changed on the free broker.' });
    return res.redirect('/configure#credentials');
  }
  req.assert('username', 'Username must be at least 4 characters long').len(4);
  const errors = req.validationErrors();

  if (errors) {
    console.log("Errors in user validation.");
    req.flash('errors', errors);
    return res.redirect('/configure#credentials');
  }

  WebUser.findById(req.user.id, (err, user) => {
    if (err) { return next(err); }
    User.forge().query({where: {username: user.brokerUser}}).fetch()
    .then(function (userData) {
      if (!userData) { return next(err); }
      userData.save({ username: req.body.username }, {method: 'update'}, {patch: true})
      .then(function(row) {
        ACL.forge().query({where: {username: user.brokerUser}}).fetchAll()
        .then(function (listACL) {
          if (listACL) {
            console.log(listACL.toJSON());
            listACL.forEach(function(oneACL){
              oneACL.save({ username: req.body.username }, {method: 'update'}, {patch: true})
              .then(function(row) {})
              .catch(function (err) {
                console.log(err.message);
                req.flash('errors', { msg: 'Error: username update ACL was failed! E#14' });
                return res.redirect('/configure#credentials');
              });
            });
            console.log("Broker username will be changed from " + user.brokerUser + " to: " + req.body.username);
            user.brokerUser = req.body.username;
            user.save((err) => {
              console.log("User DB saved.");
              if (err) {
                req.flash('errors', { msg: 'Something went wrong! E#13.' });
                return res.redirect('/configure#credentials');
              }
            });
          } else {
            console.log("Topic list is NULL!");
          }
        })
        .catch(function (err) {
          console.log(err.message);
          req.flash('errors', { msg: 'Error: username update was failed. E#12' });
          return res.redirect('/configure#credentials');
        })
        .finally(function() {
          req.flash('success', { msg: 'Broker username was updated.' });
          return res.redirect('/configure#credentials');
        });
      })
      .catch(function (err) {
        console.log(err.message);
        req.flash('errors', { msg: 'Error: Please select a different and detailed username and try again.' });
        return res.redirect('/configure#credentials');
      });
    })
    .catch(function (err) {
      console.log(err.message);
      req.flash('errors', { msg: 'Error: username was not set. E#10' });
      return res.redirect('/configure#credentials');
    });
  });
};

/**
 * POST /configure/postDeleteTopic
 * Delete MQTT Broker topic from ACL.
 */
exports.postDeleteTopic = (req, res, next) => {
  const errors = req.validationErrors();
  if (errors) {
    console.log("Errors in topic deletion.");
    req.flash('errors', errors);
    return res.redirect('/configure#topics');
  }
  console.log("Topic deletion : " + req.body.topic);
  // Only the caller's own row: the same topic text can belong to several users.
  ACL.forge().query({where: {topic: req.body.topic, username: req.user.brokerUser}}).fetch()
  .then(function (aclData) {
    aclData.destroy()
    .then(function(row) {
      req.flash('success', { msg: 'Topic was deleted.' });
    })
    .catch(function (err) {
      console.log(err.message);
      req.flash('errors', { msg: 'Topic was not deleted!' });
    })
    .finally(function() {
      res.redirect('/configure#topics');
    });
  })
  .catch(function (err) {
    req.flash('errors', { msg: 'Topic was not deleted!' });
    res.redirect('/configure#topics');
  });
};

exports.addMosquittoUser = function(username_, pw_) {
    User.forge(
      {username : username_, pw : ConvertToPBKDF2(pw_)}
    ).save()
    .then(function (user) {
      console.log("Broker user was successfully added with id : " + user.get('id'));
    })
    .catch(function (err) {
      console.log(err.message);
    });
}

/**
 * Add a broker login from a hash made earlier (exports.brokerHash), e.g. when an account's email is
 * confirmed. Resolves true when added.
 */
exports.addMosquittoUserHash = function(username_, hash_) {
    return User.forge({username : username_, pw : hash_}).save()
    .then(function (user) {
      console.log("Broker user was successfully added with id : " + user.get('id'));
      return true;
    })
    .catch(function (err) {
      console.log(err.message);
      return false;
    });
}

exports.brokerHash = function(password) {
    return ConvertToPBKDF2(password);
}

function ConvertToPBKDF2(password) {
    var config = {
        hashBytes: 24,
        saltBytes: 12,
        iterations: 901,
        algorithm: 'sha256'
    };
    var bytes = crypto.randomBytes(config.saltBytes);
    var salt = new Buffer(bytes);
    var derivedKey = pbkdf2.pbkdf2Sync(password, salt.toString('base64'), config.iterations, config.hashBytes, config.algorithm);

    return "PBKDF2$" + config.algorithm + "$" + config.iterations + "$" + salt.toString('base64') + "$" + derivedKey.toString('base64');
}
