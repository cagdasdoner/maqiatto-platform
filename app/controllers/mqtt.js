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
 * GET /configure
 * Broker page.
 */
exports.getConfigure = (req, res) => {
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
      var pageObj = {
        title: 'Broker Configuration',
        username : user.brokerUser,
        usertopicprefix : prefix,
        topics : "",
        dedicated : dedicated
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
      return res.redirect('/configure');
    }
  
    WebUser.findById(req.user.id, (err, user) => {
      if (err) { return next(err); }
      var topic = user.email + "/" + req.body.topic;
      if (process.env.RUN_DEDICATED == "yes") {
        topic = req.body.topic;
      }
      ACL.forge(
        {username : user.brokerUser,
          topic : topic,
          rw : 2}
      ).save()
      .then(function (acl) {
        req.flash('success', { msg: 'Topic was added for this user.' });
      })
      .catch(function (err) {
        console.log(err.message);
        req.flash('errors', { msg: 'Topic was not added!' });
      })
      .finally(function() { 
        res.redirect('/configure');
      });

    });
  };

/**
 * POST /configure/updatePassword
 * Update MQTT Broker password of user.
 */
exports.postConfigurePassword = (req, res, next) => {
  const errors = req.validationErrors();
  req.assert('password', 'Password must be at least 4 characters long').len(4);

  if (errors) {
    console.log("Errors in user validation.");
    req.flash('errors', errors);
    return res.redirect('/configure');
  }

  WebUser.findById(req.user.id, (err, user) => {
    if (err) { return next(err); }
    User.forge().query({where: {username: user.brokerUser}}).fetch().then(function (resData) {
      resData.save({ pw: ConvertToPBKDF2(req.body.password) }, {method: 'update'}, {patch: true})
      .then(function(row) {
        console.log("Broker user password was updated.");
        req.flash('success', { msg: 'Broker user password was updated.' });
      })
      .catch(function (err) {
        console.log(err.message);
        req.flash('errors', { msg: 'Error: Password update was failed.' });
      })
      .finally(function() { 
        res.redirect('/configure');
      });
    });
  });
};

/**
 * POST /configure/updateUser
 * Update MQTT Broker username.
 */
exports.postConfigureUser = (req, res, next) => {
  if (process.env.RUN_DEDICATED == "no") {
    console.log("Undesirable request on non-dedicated setup!");
    req.flash('errors', { msg: 'No can dosville baby doll' });
    return res.redirect('/configure');
  }
  const errors = req.validationErrors();
  req.assert('username', 'Username must be at least 3 characters long').len(4);

  if (errors) {
    console.log("Errors in user validation.");
    req.flash('errors', errors);
    return res.redirect('/configure');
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
                return res.redirect('/configure');
              });
            });
            console.log("Broker username will be changed from " + user.brokerUser + " to: " + req.body.username);
            user.brokerUser = req.body.username;
            user.save((err) => {
              console.log("User DB saved.");
              if (err) {
                req.flash('errors', { msg: 'Something went wrong! E#13.' });
                return res.redirect('/configure');
              }
            });
          } else {
            console.log("Topic list is NULL!");
          }
        })
        .catch(function (err) {
          console.log(err.message);
          req.flash('errors', { msg: 'Error: username update was failed. E#12' });
          return res.redirect('/configure');
        })
        .finally(function() {
          req.flash('success', { msg: 'Broker username was updated.' });
          return res.redirect('/configure');
        });
      })
      .catch(function (err) {
        console.log(err.message);
        req.flash('errors', { msg: 'Error: Please select a different and detailed username and try again.' });
        return res.redirect('/configure');
      });
    })
    .catch(function (err) {
      console.log(err.message);
      req.flash('errors', { msg: 'Error: username was not set. E#10' });
      return res.redirect('/configure');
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
    return res.redirect('/configure');
  }
  console.log("Topic deletion : " + req.body.topic);
  ACL.forge().query({where: {topic: req.body.topic}}).fetch()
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
      res.redirect('/configure');
    });
  })
  .catch(function (err) {
    req.flash('errors', { msg: 'Topic was not deleted!' });
    res.redirect('/configure');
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
