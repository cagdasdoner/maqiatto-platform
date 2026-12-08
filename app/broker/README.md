# MaQiaTTo IoT Platform - MQTT Implementation
This document highlights how to accomplish broker installation, configuration, running and testing phases.
## Installation
Detailed installation guide for Mosquitto broker and Mosquitto authentication plug-in was provided.
### Broker Installation
* First of all, on your instance or droplet; mosquitto broker will need a user named as mosquitto :
```
$ sudo adduser mosquitto
```
* Below libraries will be required during broker installation:
```
$ sudo apt-get update
$ sudoapt-get install build-essential libwrap0-dev libssl-dev libc-ares-dev uuid-dev xsltproc cmake unzip zlib1g-dev
```
* For MQTT over Websocket support, we need to install websockets library. Due to [necessary fixes](https://github.com/eclipse/mosquitto/issues/303), we prefer 2.4.2:
```
$ wget https://github.com/warmcat/libwebsockets/archive/v2.4.2.zip
$ mv v2.4.2.zip libwebsockets-2.4.2.zip
$ unzip libwebsockets-2.4.2.zip
$ cd libwebsockets-2.4.2
$ mkdir build
$ cd build
$ cmake ..
$ make
$ sudo make install
```
* Get mosquitto library and unpack:
```
$ cd /home/mosquitto
$ wget http://mosquitto.org/files/source/mosquitto-1.6.2.tar.gz
$ tar xvzf mosquitto-1.6.2.tar.gz
$ cd mosquitto-1.6.2
```
* To enable MQTT over Websocket support, modify the **config.mk** (you can use *nano* editor for quick update) and enable WITH_WEBSOCKETS flag like :
```
WITH_WEBSOCKETS:=yes
```
* Build and install the library:
```
$ make
$ sudo make install
```
* Sync the libraries after all:
```
$ sudo /sbin/ldconfig
```
### Authentication Plug-in Installation
* Get the code for auth plug-in installation:
```
$ git clone https://github.com/jpmens/mosquitto-auth-plug.git
```
* This plug-in codebase has some conflicts with latest 1.6.x Mosquitto library. In 1.6.x some function interfaces were updated. So you will need to apply this patch in plug-in's auth-plug.c file:
```
https://bitbucket.org/Cadominna/maqiatto/src/master/broker/mosquitto_v162_auth.patch
```
* You can apply this patch manually due to its small size, or after download you can type :
```
$ patch < mosquitto_v162_auth.patch
```
* Like Mosquitto, the plug-in also have a config file, it is **config.mk** resides in the downloaded source code. It requires the location of the downloaded Mosquitto library source code. Also SSL binary need to be provided. Modify the config.mk :
```
MOSQUITTO_SRC =/home/$USER/mosquitto-1.6.2
OPENSSLDIR = /usr/bin
```
* If you do not have open-ssl installed, use below command:
```
$ sudo apt-get install openssl
```
* Another requirement of the library is MySQL. Need to install these libraries:
```
$ sudo apt-get install mysql-server
$ sudo apt-get install libmysqlclient-dev
```
* During MySQL server installation, you might be requested to give user and password for root user. You can basicly assign like below:
```
user: root
pass: root
```
* All configs looks OK now, so you can compile it :
```
$ cd mosquitto-auth-plug
$ make
```
* After compilation is done, your shared library will be generated in this directory. Copy it to correct destination as we declared in Mosquitto Config file:
```
$ sudo cp auth-plug.so /etc/mosquitto
```
* According to the TLS/SSL configurations, related certificates should be copied under "/etc/mosquitto/certs" : ca.crt  server.crt  server.key
## Configuration
Mosquitto MQTT Broker has several config parameters like port numbers, protocols, log severity etc. which makes you to configure and set every provided feature of the broker.
### Broker Configuration File
Mosquitto MQTT Broker keeps its config in a file and takes them as parameter at service startup. Our configuration file could be found in here :
```
https://bitbucket.org/Cadominna/maqiatto/src/master/broker/mosquitto.conf
```
* Copy this file under **/etc/mosquitto/mosquitto.conf** :
```
cp mosquitto.conf /etc/mosquitto/mosquitto.conf
```
* Give permission for persistence database of Mosquitto:
```
$ sudo mkdir /var/lib/mosquitto/
$ sudo chown mosquitto:mosquitto /var/lib/mosquitto/ -R
```
* Do not forget to open given ports (1883, 8883) for remote access. In a Digital Ocean droplet do them:
```
$ sudo ufw allow 1883
$ sudo ufw allow 8883
```
* You will see explanations of the config params in comment line. For more info you can check [Mosquitto Conf Man Page](https://mosquitto.org/man/mosquitto-conf-5.html).
* NOTICE: Your mosquitto broker service need to be restarted once the configuration file changes to be taken in action.
### Authentication Plug-in Configuration
As you see in the config file, there are several fields for user and topic management. In default, Mosquitto supports files for storing users and topics. **BUT**, they require to reboot mosquitto to refresh user or topic info provided n the file. **SO**, we need to use authentication (Auth) plugin and database to **INSTANTLY** add or remove users and their topic privileges, without reboot or file I/O.
#### Authentication Database
Provided authentication plug-in supports several database technologies to store user and topic data. We prefer MySQL for full feature support and variety of man page. Before heading on, be sure that you have completed Installation steps and installed MySQL correctly.
* MySQL will require a database first of anything. In that database, we can create required tables and insert tinto that tables. To accomplish this creation task, there is a script collection for creating required plug-in database and tables. Additionally, it inserts a dummy test user. Here the file is :
```
https://bitbucket.org/Cadominna/maqiatto/src/master/broker/mysql_generator.sql
```
* This file will automatically create required MySQL objects. Run it with the command below :
```
$ cat mysql_generator.sql | sudo mysql -u root -p
```
* Above command dumps the script into mysql. The param -u defines the user which is **root**. Now it will require the MySQL root password. Type it as we provide in Installation steps :
```
mqtt123to456
```
* You may need to change root password if it is not asked follow below commands to set your user : 
```
UPDATE mysql.user SET authentication_string=password('mqtt123to456') WHERE user='root';
ALTER USER 'root'@'localhost' IDENTIFIED WITH mysql_native_password BY 'mqtt123to456';
```
* Now your database and tables are ready. Database name is : **maqiattomqtt**
* Additionally a **test user was added via auth plug-in script** for MQTT connectivity will be added with below credentials for the test purposes :
```
user: cadomirdonertor@gmail.com
pass: 12345678
```
* NOTICE: We will distinguish users by their unique e-mails that are used to register into the system. User addition will be detailed in below chapters.
* A brief MySQL info; type below command and then password to launch mysql shell :
```
mysql -u root -p
```
#### Users
Each incoming user will have an MQTT user with the registered e-mail address + password. We will get these data on registration phase as denoted before. Gathered data will be stored in the database table called **users**.
* To insert a user into this table on runtime, briefly you will need 2 fields : **username** and **hashed password (pw)**. Insert command could be written like below in mysql shell :
```
mysql> INSERT INTO users (username, pw) VALUES ('cadomirdonertor@gmail.com', 'PBKDF2$sha256$901$56lxsLjuqHzGdxUQ$nIGnY75XB4qbYskZVsCPLdnXxml6VcVu');
```
* Hash algorithm is **PBKDF2** to avoid raw passwords existance in the database. So we need to convert all raw passwords in PBKDF2 hashed format.
* You can use a plug-in provided tool to generate hashed passwords (after compiling it). Just run below commands and type the raw password you want to make it hashed :
```
$ cd mosquitto-auth-plug
$ ./np
```
* The method is hard to integrate into your system due to binary execution. Instead of it, we will use a proper NodeJS based hash generator in our backend:
```
https://bitbucket.org/Cadominna/maqiatto/src/master/broker/pbkdf2.js
```
* In the given code, function named **ConvertToPBKDF2** takes raw password as parameter and return value can be diretly inserted into the database.
* NOTICE: In the table structure given above, there is a field called **super**. If this is set for the user, he will not need any ACL rule to access any topic. This is disabled in default.
#### Access Control List and Topics
Access Control List (ACL) is a mechanism to prevent un-authorized access to user specific topics. Think that, there are several topics created in the broker for several users; without ACLs there will be no control mechanism to check whether the requested topic is eligible for the user.
Likewise the **users** table, ACL has also another table called **acls** in our database.
* To insert an ACL rule into the table, briefly you will need 2 fields : **username** and **topic**. Insert command could be written like below in mysql shell :
```
mysql> INSERT INTO acls (username, topic) VALUES ('cadomirdonertor@gmail.com', 'cadomirdonertor@gmail.com/Test');
```
* Note that, as we will need to disambugate the connected users, we will use their e-mails as unique identifier prefix for their topics. So each user's topic will start with his e-mail.
* For ease of user experience, we will make user to be authorized for all of his topics after e-mail prefix. To do this, we use the wildcard **#** symbol to make the all path of the topic accessable. For more info, please follow up Topics/Subscriptions section of [Mosquitto Man Page](https://mosquitto.org/man/mqtt-7.html).
* NOTICE: In the table structure given above, there is a field called **rw**. This field represents if the topic is read-only (1) or read/write (2). Default is assigned as read/write.
## Running
* To run mosquitto broker **manually**, type the command below with your config file :
```
$ sudo mosquitto -c /etc/mosquitto/mosquitto.conf > mosquitto.log &
```
* You will get logs to mosquitto.log file where the process will be running in the backgroud by **&** parameter.
* To run it **automatically** as a daemon add a file called **mosquitto.conf** under **/etc/init/** and add below lines into it:
```
description "Mosquitto MQTT broker"
start on runlevel [2345]
stop on runlevel [06]
respawn
exec /usr/sbin/mosquitto -c /etc/mosquitto/mosquitto.conf >> /etc/mosquitto/mosquitto.log
```
* To make broker running on system restart, modify **rc.local** file and insert below lines at the end of it :
```
exec /usr/sbin/mosquitto -c /etc/mosquitto/mosquitto.conf >> /etc/mosquitto/mosquitto.log &
```
