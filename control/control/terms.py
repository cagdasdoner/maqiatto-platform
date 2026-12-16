"""MaQiaTTo Terms of Use, with the Acceptable Use rules and the privacy notice, served at /patreon/terms
(also reached as maqiatto.com/terms, br5.maqiatto.com/terms and api.maqiatto.com/terms).

A generic text written without a lawyer, at the operator's request (2026-12-10). When it changes, change
UPDATED, and tell patrons ahead of changes that matter to paid features (section 16)."""
import html

UPDATED = "16 December 2026"


def body(public_base, api_base):
    e = html.escape
    terms = f"{e(public_base)}/patreon/terms"
    return f"""<h1>MaQiaTTo Terms of Use</h1>
<p class=muted>Last updated: {UPDATED}. These terms include our Acceptable Use rules (section 4) and how we
handle your data (section 9).</p>

<section class=card><h2>1. About these terms</h2>
<p>These terms apply to everything MaQiaTTo offers ("the service"): the free public MQTT broker at
maqiatto.com, the broker at br5.maqiatto.com, private brokers and their names (&lt;name&gt;.maqiatto.com),
bridges, the API at {e(api_base[8:])}, the websites and the patron pages. "We" and "us" means MaQiaTTo and
the people who run it; "you" means you, and the organisation you act for if you use the service for one.</p>
<p>You accept these terms when you create an account, connect a client or device, create a broker, a bridge
or an API token, or otherwise use the service. If you don't accept them, please don't use the service.</p>
</section>

<section class=card><h2>2. The service</h2>
<ul>
<li>MaQiaTTo provides MQTT brokers for learning, hobby, development and production projects. Some of it is
free; paid features come with a Patreon membership. What each tier includes is shown on our Patreon page and
on your MaQiaTTo page.</li>
<li>We run the service with care, but on a best-effort basis: there is no guaranteed uptime, and maintenance
or faults can interrupt it. We may change, limit or end features. For changes that take away something a paid
tier includes, we will tell the members of that tier in advance.</li>
</ul></section>

<section class=card><h2>3. Your account, logins and tokens</h2>
<ul>
<li>You must be at least 16 years old, or have the permission of a parent or guardian.</li>
<li>Give us correct information, and keep your email address up to date.</li>
<li>Keep your passwords, broker logins and API tokens secret. You are responsible for everything done with
them. If one leaks, change it or revoke it at once.</li>
<li>Free accounts are for one person or one project each. Don't open several accounts to get around a
limit.</li>
</ul></section>

<section class=card><h2>4. Acceptable use</h2>
<p>You must not use the service, or let anyone use your account, broker or tokens, to:</p>
<ul>
<li>break any law, or help someone else break one;</li>
<li>control or update malware, botnets or compromised devices, or spread malware;</li>
<li>attack, scan, probe, flood or overload any system or network, including ours, other users', and the
brokers you bridge to;</li>
<li>get into systems, accounts, brokers, topics or data you are not allowed to use, or try to read or
change other users' messages;</li>
<li>send spam or messages people didn't ask for;</li>
<li>store or send content that is illegal, that infringes someone else's rights (such as copyright or
trademarks), or that exploits or harms children;</li>
<li>collect or process personal data unlawfully, or track people without their consent;</li>
<li>run anything where a failure or delay could cause death, injury or serious damage, such as medical
devices, vehicles, aircraft, emergency services or safety systems. The service is not designed or tested
for that;</li>
<li>get around limits, quotas or security measures, or overload the service on purpose;</li>
<li>resell or rent out access to the free broker (you may use a paid private broker for your own
products and your own customers);</li>
<li>pretend to be MaQiaTTo or someone else.</li>
</ul>
<p>If you find a security problem in the service, tell us privately (section 13) and give us time to fix it
before you tell anyone else. Don't use it beyond what you need to show the problem.</p>
</section>

<section class=card><h2>5. Bridges</h2>
<ul>
<li>Connect a bridge only to a broker that you own, or that you have permission to connect to. You confirm
this every time you save a bridge: with the tick on your page, or with <code>"permission": true</code> in
the API.</li>
<li>You are responsible for what your bridges send and receive, and for following the other broker's own
terms.</li>
<li>We keep a permanent record of every bridge change and every refused attempt: when it happened, whether
it came from your page or the API (with the IP address), and the other broker's host and port. We keep it to
investigate abuse, and we may share it with the owner of the other broker or with the authorities.</li>
<li>Bridges can't reach private or local networks. We may block any destination, and stop or remove any
bridge that causes harm or complaints.</li>
</ul></section>

<section class=card><h2>6. The API</h2>
<ul>
<li>An API token works like a password for your broker. Keep it on your own servers, never in a web page or
an app that others can download.</li>
<li>Your tier's limits apply to all your tokens together. We may revoke tokens, or turn the API off for a
broker, if they are misused, leaked, or overload the service.</li>
</ul></section>

<section class=card><h2>7. Fair use and limits</h2>
<ul>
<li>Every plan has limits (for example connections, message size, memory and requests), shown on your page.
"No limit" means no fixed limit in normal use: the brokers share servers, so we may still slow down,
disconnect or stop clients that harm the service for others.</li>
<li>The free broker is shared by many users. Use TLS, and don't send anything through it that would cause
harm if it were exposed or lost.</li>
<li>Keep your own copies of anything important. Brokers are not a storage service.</li>
</ul></section>

<section class=card><h2>8. Payments and memberships</h2>
<ul>
<li>Payments go through Patreon. Patreon's own terms, including its rules on refunds, apply to them.</li>
<li>When a membership ends, or a payment fails, the paid features can stop. A private broker may be stopped,
and later deleted with its stored messages. We will try to warn you before we delete anything.</li>
</ul></section>

<section class=card><h2>9. Your data and privacy</h2>
<p><b>What we keep:</b></p>
<ul>
<li>From Patreon: your name, email address, Patreon user id, tier, membership status and pledge history.</li>
<li>Your accounts and brokers: email address, logins (passwords only as one-way hashes), broker settings and
names, bridge settings, and API token fingerprints (never the tokens themselves). A bridge's password for
the other broker is stored as you typed it, because the bridge has to send it; it is never shown back.</li>
<li>Messages: brokers keep retained messages, and messages queued for clients that are offline. Private
brokers are backed up every night, and backups are kept for 7 days.</li>
<li>Logs: IP addresses and times of requests, logins and changes. The change log is kept for 90 days, except
the bridge record (section 5), which is kept permanently.</li>
<li>Website: maqiatto.com uses Google Analytics, and some of its pages show Google ads; both use cookies and
load only if you accept them. You can change your answer with "Cookie settings" at the bottom of every page.
A cookie also keeps you signed in; it needs no consent.</li>
</ul>
<p><b>What we use it for:</b> running and securing the service, investigating abuse, and sending mails about
your account and membership. We also send a few invitations to our paid tiers; every invitation has a link
that stops them.</p>
<ul>
<li>We don't sell or rent your personal data to anyone.</li>
<li>We don't look at the content of your messages, except when we need to run or repair the service,
investigate abuse, or when the law requires it.</li>
<li>Companies that process data for us: Amazon Web Services (servers and email), Patreon (memberships,
payments and sign-in), Google (website analytics and ads).</li>
<li>To see, correct or delete your data, contact us (section 13). Deleting a broker deletes its messages,
and its backups expire within 7 days. We may keep what the law requires us to keep, and what we need to
handle abuse, such as the bridge record.</li>
</ul></section>

<section class=card><h2>10. Mail</h2>
<p>We send mails about your account and your membership. Mails that invite you to a paid tier have an
unsubscribe link.</p></section>

<section class=card><h2>11. Suspension and ending</h2>
<ul>
<li>We may suspend or remove accounts, brokers, bridges or tokens that break these terms, or that put the
service or other people at risk. When the risk is serious we may do it without warning. Where we can, we
will tell you why.</li>
<li>You can stop using the service at any time. You can delete your broker on your page, or ask us to delete
your account.</li>
</ul></section>

<section class=card><h2>12. Abuse reports and the law</h2>
<p>To report abuse coming from a MaQiaTTo broker, contact us (section 13) with the time, the addresses
involved and what happened. We cooperate with valid requests from the authorities, and we may report illegal
activity to them.</p></section>

<section class=card><h2>13. Contact</h2>
<p>Send us a message on <a href='https://www.patreon.com/maqiatto'>Patreon</a>, or use the contact form at
<a href='https://maqiatto.com/contact'>maqiatto.com/contact</a>.</p></section>

<section class=card><h2>14. No warranty</h2>
<p>The service is provided "as is" and "as available", without warranties of any kind, whether express or
implied, including warranties of merchantability, fitness for a particular purpose and non-infringement. We
don't promise that the service will be uninterrupted, secure or free of errors, or that no data will be
lost.</p></section>

<section class=card><h2>15. Limitation of liability</h2>
<p>As far as the law allows, we are not liable for any indirect, incidental, special, consequential or
punitive damages, or for lost profits, revenue, data or business, that come from using the service or not
being able to use it. Our total liability for all claims together is limited to the amount you paid us in the
12 months before the claim, or 10 US dollars if you paid nothing. Some countries don't allow these limits; there
they apply only as far as allowed.</p>
<p>You agree to compensate us for claims and costs, including reasonable legal fees, that come from your
breaking these terms or from what you, your devices or your bridges send through the service.</p></section>

<section class=card><h2>16. Changes to these terms</h2>
<p>We may update these terms. The date at the top shows the latest version. We will tell patrons in advance,
on their page or by mail, about changes that matter to their paid features. If you keep using the service
after a change, you accept the new terms.</p></section>

<section class=card><h2>17. Other</h2>
<ul>
<li>These terms are governed by the laws of the country where MaQiaTTo's operator is based, without its
conflict-of-law rules. Mandatory consumer protections of the country where you live still apply.</li>
<li>If a part of these terms can't be enforced, the rest still applies. If we don't enforce a right at once,
we haven't given it up.</li>
<li>These terms are the whole agreement between you and us about the service. Patreon's terms cover your
payments.</li>
</ul>
<p class=muted>This page: <a href='{terms}'>{terms}</a></p></section>"""
