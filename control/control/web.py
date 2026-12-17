"""HTTP endpoints, served behind Caddy on maqiatto.com (PUBLIC_BASE; br5.maqiatto.com redirects its old
links there and still takes the webhook and sign-in while the Patreon client's redirect URI is on br5):
  /patreon/webhook   Patreon webhook (HMAC-MD5 signed)
  /patreon/admin     admin overview (HTTP Basic auth)
  /patreon/login     Sign in with Patreon (-> /patreon/oauth/callback -> the patron's page)
  /patreon/unsubscribe   one-click unsubscribe from the invitation mails
  /p/<token>         a patron's private page: membership status + account creation
and on api.maqiatto.com: / (API reference) and /v1/* (the patron API, control/api.py).
"""
import base64
import hashlib
import hmac
import html
import http.cookies
import json
import logging
import re
import secrets
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import accounts, api, brokers, config, mailer, oauth, patreon, servers, service, store, terms

log = logging.getLogger("web")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# Linking a maqiatto.com account checks its password: at most 5 wrong tries per page per 15 min.
_link_fails = {}
_link_lock = threading.Lock()


def link_blocked(token):
    now = time.time()
    with _link_lock:
        fails = [t for t in _link_fails.get(token, []) if now - t < 900]
        _link_fails[token] = fails
        return len(fails) >= 5


def link_failed(token):
    with _link_lock:
        _link_fails.setdefault(token, []).append(time.time())
STATUS_TEXT = {"active_patron": "Active", "declined_patron": "Payment declined",
               "former_patron": "Ended", None: "Free follower"}

# Look: the approved design ("MaQiaTTo UI redesign" canvas, screens 4 and 5) and the maqiatto.com website's
# parts. Fonts come from the website (/fonts/ on maqiatto.com; api.maqiatto.com passes /fonts/* to it).
_LIGHT = ("--bg:#F6F7F9;--surface:#FFFFFF;--surface-2:#EEF1F5;--ink:#0F172A;--muted:#475569;--line:#E2E8F0;"
          "--accent:#1A64C8;--on-accent:#FFFFFF;--accent-soft:#E3EEFB;--ok:#13703A;--ok-soft:#E3F4E9;--warn:#8A5300;"
          "--warn-soft:#FBF1D6;--bad:#B91C1C;--bad-soft:#FBE7E7;--brew:#8F4E12;--brew-soft:#F7ECE0;--term:#0F172A;"
          "--term-ink:#E2E8F0;--term-muted:#94A3B8")
_DARK = ("--bg:#0B0F14;--surface:#121821;--surface-2:#1A2230;--ink:#E6EAF0;--muted:#9AA6B5;--line:#263142;"
         "--accent:#5AA9FF;--on-accent:#06101F;--accent-soft:#122640;--ok:#4ADE80;--ok-soft:#0F2A1A;--warn:#FACC15;"
         "--warn-soft:#2A230C;--bad:#F87171;--bad-soft:#2D1416;--brew:#F0B27A;--brew-soft:#2A1C10;--term:#070A0E;"
         "--term-ink:#E2E8F0;--term-muted:#8B98A9")
CSS = ("""
@font-face{font-family:Inter;font-style:normal;font-weight:400 700;font-display:swap;src:url(/fonts/inter-latin.woff2) format('woff2')}
@font-face{font-family:'Space Grotesk';font-style:normal;font-weight:500 700;font-display:swap;src:url(/fonts/space-grotesk-latin.woff2) format('woff2')}
@font-face{font-family:'JetBrains Mono';font-style:normal;font-weight:400 500;font-display:swap;src:url(/fonts/jetbrains-mono-latin.woff2) format('woff2')}
:root{color-scheme:light;""" + _LIGHT + """}
:root[data-theme=dark]{color-scheme:dark;""" + _DARK + """}
@media (prefers-color-scheme:dark){:root:not([data-theme]){color-scheme:dark;""" + _DARK + """}}
*,::before,::after{box-sizing:border-box}html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 Inter,system-ui,sans-serif;min-height:100vh;
display:flex;flex-direction:column}
body.wel{font-size:16px}
a{color:var(--accent)}a:hover{text-decoration:underline}
h1,h2,h3{font-family:'Space Grotesk',Inter,sans-serif;letter-spacing:-0.01em}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
code,pre,textarea{font-family:'JetBrains Mono',ui-monospace,monospace}code{font-size:13.5px}
.muted{color:var(--muted)}.ok{color:var(--ok)}.warn{color:var(--warn)}.bad{color:var(--bad)}
small{font-size:13px;color:var(--muted)}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
input[type=email],input[type=password],input[type=text],select,textarea{width:100%;padding:10px 12px;
border:1px solid var(--line);border-radius:10px;background:var(--bg);color:var(--ink);font:inherit}
select{width:auto;max-width:100%}
textarea{font-size:12.5px;line-height:1.45;resize:vertical}
input[type=checkbox]{width:18px;height:18px;margin:0;flex:none;accent-color:var(--accent)}
form{margin:0}
summary{cursor:pointer;font-weight:600;color:var(--accent);min-height:44px;display:flex;align-items:center}
details>form,details>.in{padding-top:6px}
.top{background:var(--surface);border-bottom:1px solid var(--line)}
.top .in{max-width:1160px;margin:0 auto;padding:12px 24px;display:flex;flex-wrap:wrap;align-items:center;gap:12px 20px}
body.wide .top .in{max-width:1400px}
.brand{display:flex;align-items:center;gap:10px;color:var(--ink);text-decoration:none;font-family:'Space Grotesk',
sans-serif;font-weight:700;font-size:20px}.brand:hover{text-decoration:none}
.spacer{flex:1}
.who{color:var(--muted);font-size:14px}
.themebtn{width:44px;height:44px;display:grid;place-items:center;padding:0;border:1px solid var(--line);
border-radius:10px;background:var(--surface);color:var(--ink);cursor:pointer}
.themebtn .sun{display:none}
:root[data-theme=dark] .themebtn .sun{display:block}:root[data-theme=dark] .themebtn .moon{display:none}
.pill{padding:3px 10px;border-radius:999px;background:var(--surface-2);color:var(--muted);font-size:13px;font-weight:600}
.pill.brew{background:var(--brew-soft);color:var(--brew);font-weight:700}
.pill.accent{background:var(--accent-soft);color:var(--accent);font-weight:700}
.status{display:inline-flex;align-items:center;gap:8px;padding:6px 12px;border-radius:999px;background:var(--ok-soft);
color:var(--ok);font-size:14px;font-weight:600;white-space:nowrap}
.status::before{content:"";width:8px;height:8px;border-radius:50%;background:currentColor}
.status.bad{background:var(--bad-soft);color:var(--bad)}.status.warn{background:var(--warn-soft);color:var(--warn)}
.badge{padding:3px 10px;border-radius:999px;background:var(--surface-2);color:var(--muted);font-size:13px;
font-weight:600;white-space:nowrap}
.badge.ok{background:var(--ok-soft);color:var(--ok)}.badge.warn{background:var(--warn-soft);color:var(--warn)}
.badge.bad{background:var(--bad-soft);color:var(--bad)}
.tag{white-space:nowrap;padding:3px 9px;border-radius:999px;background:var(--accent-soft);color:var(--accent);font-size:12px;font-weight:700}
.msg{padding:12px 14px;border-radius:10px;font-weight:600;background:var(--ok-soft);color:var(--ok);
display:flex;flex-direction:column;gap:8px}
.msg.bad{background:var(--bad-soft);color:var(--bad)}.msg.warn{background:var(--warn-soft);color:var(--warn)}
.msg.info{padding:10px 14px;background:var(--accent-soft);color:var(--accent);font-size:14px;font-weight:500}
.msg input,.msg pre{font-weight:400}
.upsell{padding:12px 14px;border-radius:10px;background:var(--brew-soft);color:var(--brew);font-size:14px}
.btn{display:inline-flex;align-items:center;justify-content:center;gap:8px;min-height:44px;padding:0 18px;border:0;
border-radius:10px;background:var(--accent);color:var(--on-accent);font:inherit;font-weight:600;text-decoration:none;
cursor:pointer}.btn:hover{text-decoration:none}
.btn.secondary{border:1px solid var(--line);background:var(--surface);color:var(--ink)}
.btn.danger{background:var(--bad-soft);color:var(--bad)}
.btn.sm{min-height:36px;padding:6px 12px;border-radius:8px;font-size:14px}
.patreon-btn{display:inline-flex;align-self:flex-start;align-items:center;justify-content:center;gap:10px;
padding:13px 18px;border-radius:10px;border:1px solid var(--line);background:var(--bg);color:var(--ink);
text-decoration:none;font-weight:600}.patreon-btn:hover{text-decoration:none}
main{width:100%;max-width:1160px;margin:0 auto;padding:28px 24px 56px;display:flex;flex-direction:column;gap:20px;
flex:1 0 auto}
main.narrow{max-width:860px;padding:48px 24px 64px}
main.wide{max-width:1400px}
main.wel{max-width:1100px;padding:48px 24px 64px;gap:28px}
main p{margin:0}
main.narrow>h1{margin:0;font-size:40px;line-height:1.1}
.lead{color:var(--muted);font-size:17px}
.pagehead{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:12px}
.pagehead h1{margin:0;font-size:30px}.pagehead p{margin:4px 0 0;color:var(--muted)}
.card{background:var(--surface);border:1px solid var(--line);border-radius:14px;padding:22px;display:flex;
flex-direction:column;gap:14px;min-width:0}
.card h2{margin:0;font-size:19px}.card h3{margin:0;font-size:16px}
.card ul,.card ol{margin:0;padding-left:20px;display:flex;flex-direction:column;gap:6px}
.between{display:flex;justify-content:space-between;align-items:baseline;gap:12px;flex-wrap:wrap}
.count{color:var(--muted);font-size:14px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:14px}
.tile{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:14px 16px;min-width:0}
.card .tile{background:var(--surface-2);border-color:transparent}
.k{font-size:13px;color:var(--muted)}
.tile code{font-size:15px;word-break:break-all}
.big{font-size:20px;font-weight:700;font-family:'Space Grotesk',sans-serif}
.tablebox{overflow-x:auto;border:1px solid var(--line);border-radius:10px}
table{width:100%;border-collapse:separate;border-spacing:0}
th,td{padding:10px 12px;border-bottom:1px solid var(--line);text-align:left;vertical-align:middle}
th{font-size:13px;color:var(--muted);font-weight:600}
th[scope=row]{font-size:inherit;color:var(--ink);font-weight:500}
tbody tr:last-child>td,tbody tr:last-child>th{border-bottom:0}
td.end{text-align:right}
td input[type=text],td input[type=password],td select{padding:7px 10px;min-width:90px}
form.inline{display:flex;gap:6px;align-items:center}form.inline input{flex:1;min-width:120px}
.stack{display:flex;flex-direction:column;gap:12px}.stack>.btn{align-self:flex-start}
.fields{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px;align-items:end}
.fields.three{grid-template-columns:repeat(auto-fit,minmax(260px,1fr))}
.field{display:flex;flex-direction:column;gap:6px;min-width:0}
.field label,.l{font-weight:600;font-size:14px}
fieldset{border:0;margin:0;padding:0;display:flex;flex-direction:column;gap:4px;min-width:0}
legend{font-weight:600;font-size:14px;padding:0 0 6px}
.suffix{display:flex;gap:8px;align-items:center}.suffix span{color:var(--muted);white-space:nowrap}
.check{display:flex;gap:10px;align-items:center;min-height:44px}
.check.sm{min-height:0;gap:8px}
.agree{display:flex;gap:10px;align-items:flex-start;padding:12px 14px;border-radius:10px;border:1px solid var(--line);
background:var(--warn-soft);color:var(--ink)}.agree input{margin-top:3px}
.saverow{display:flex;gap:10px;align-items:center;flex-wrap:wrap}.saverow span{color:var(--muted);font-size:14px}
.saverow .off{display:none}
form:has(input[name=b_agree]:not(:checked)) .saverow .btn{opacity:.45;cursor:not-allowed}
form:has(input[name=b_agree]:not(:checked)) .saverow .on{display:none}
form:has(input[name=b_agree]:not(:checked)) .saverow .off{display:inline}
.charts{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:14px}
.chart{margin:0;padding:12px 14px;border:1px solid var(--line);border-radius:10px;color:var(--accent)}
.chart figcaption{display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;font-size:13px;font-weight:600;color:var(--ink);margin-bottom:8px}.chart svg{display:block;width:100%;height:80px}
.bridge{border:1px solid var(--line);border-radius:12px;padding:16px;display:flex;flex-direction:column;gap:10px;min-width:0}
.meta{display:flex;flex-wrap:wrap;gap:6px 20px;font-size:14px}
.chips{display:flex;flex-wrap:wrap;gap:8px;font-size:14px}.chips>span{padding:4px 10px;border-radius:8px;background:var(--surface-2)}
pre{margin:0;padding:14px 16px;border-radius:10px;background:var(--term);color:var(--term-ink);font-size:13.5px;
line-height:1.6;white-space:pre-wrap;word-break:break-word}
input.link{font-size:12px;padding:6px 8px;min-width:260px}
.foot{max-width:1160px;width:100%;margin:0 auto;padding:20px 24px 32px;display:flex;flex-wrap:wrap;
justify-content:space-between;gap:12px;font-size:14px;color:var(--muted);border-top:1px solid var(--line)}
body.wide .foot{max-width:1400px}
.foot nav{display:flex;flex-wrap:wrap;gap:18px}
.hello{display:flex;align-items:center;gap:18px;flex-wrap:wrap}.hello>div{flex:1 1 420px;min-width:0}
.avatar{width:56px;height:56px;border-radius:50%;display:grid;place-items:center;background:var(--brew-soft);
color:var(--brew);font-family:'Space Grotesk',sans-serif;font-size:24px;font-weight:700;flex:none}
.hello h1{margin:0;font-size:34px}.hello p{margin:2px 0 0;color:var(--muted);font-size:17px}
.freebox{display:flex;flex-wrap:wrap;gap:18px;align-items:center;justify-content:space-between;background:var(--surface);
border:1px solid var(--line);border-radius:16px;padding:22px 24px}
.freebox>div{flex:1 1 420px;min-width:0}.freebox h2{margin:0 0 4px;font-size:21px}.freebox p{color:var(--muted)}
.ghost{padding:13px 18px;border-radius:10px;border:1px solid var(--line);background:var(--bg);color:var(--ink);
text-decoration:none;font-weight:600}.ghost:hover{text-decoration:none}
.tiers{display:flex;flex-direction:column;gap:16px}.tiers h2{margin:0;font-size:21px}
.plans{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:16px}
.plan{background:var(--surface);border:1px solid var(--line);border-radius:16px;padding:22px;display:flex;
flex-direction:column;gap:12px}
.plan.featured{border:2px solid var(--accent);padding:21px}
.plan .head{display:flex;justify-content:space-between;align-items:center;gap:8px}.plan h3{margin:0;font-size:18px}
.price{font-size:30px;font-weight:700;font-family:'Space Grotesk',sans-serif}
.price small{font-size:15px;font-weight:500}
.plan ul{margin:0;padding-left:18px;color:var(--muted);display:flex;flex-direction:column;gap:6px;flex:1}
.plan .go{text-align:center;padding:12px;border-radius:10px;border:1px solid var(--line);background:var(--bg);
color:var(--ink);text-decoration:none;font-weight:600}
.tag.brew{background:var(--brew-soft);color:var(--brew)}.plan .hl{margin:0;padding:12px 14px;border-radius:10px;
background:var(--brew-soft);color:var(--brew);display:flex;flex-direction:column;gap:4px;font-size:14px}.plan .hl b{font-size:15px}
.plan .go.primary{background:var(--accent);border-color:var(--accent);color:var(--on-accent)}
.plan .go:hover{text-decoration:none}
.again{display:flex;flex-wrap:wrap;align-items:center;gap:12px;padding:14px 16px;border-radius:12px;
background:var(--surface-2);color:var(--muted);font-size:15px}.again>span{flex:1 1 320px}
.again a{padding:10px 14px;border-radius:10px;background:var(--surface);border:1px solid var(--line);color:var(--ink);
text-decoration:none;font-weight:600}
@media (max-width:720px){main.narrow>h1{font-size:32px}.hello h1{font-size:28px}.who{order:3;flex-basis:100%}}
""")

# Light or dark: the visitor's saved choice (shared with the website), else their system's; the button
# switches it. Allowed by its hash in the Content-Security-Policy, so it must stay byte for byte the same.
THEME_JS = ("(function(){var r=document.documentElement,k='mq-theme',t;try{t=localStorage.getItem(k)}catch(x){}"
            "if(t!=='dark'&&t!=='light'){t=window.matchMedia&&matchMedia('(prefers-color-scheme: dark)').matches?"
            "'dark':'light'}r.setAttribute('data-theme',t);function lab(){var s=r.getAttribute('data-theme')==='dark'"
            "?'Switch to light theme':'Switch to dark theme',b=document.querySelectorAll('[data-theme-toggle]');"
            "for(var i=0;i<b.length;i++){b[i].setAttribute('aria-label',s);b[i].title=s}}"
            "document.addEventListener('DOMContentLoaded',lab);document.addEventListener('click',function(ev){"
            "var c=ev.target.closest&&ev.target.closest('[data-theme-toggle]');if(c){var n=r.getAttribute("
            "'data-theme')==='dark'?'light':'dark';r.setAttribute('data-theme',n);try{localStorage.setItem(k,n)}"
            "catch(x){}lab();return}var s=ev.target.closest&&ev.target.closest('[data-select]');if(s){s.select()}})})();")
THEME_HASH = "'sha256-" + base64.b64encode(hashlib.sha256(THEME_JS.encode()).digest()).decode() + "'"

PATREON_ICON = ("<svg width=18 height=18 viewBox='0 0 24 24' aria-hidden=true><circle cx=15 cy=9.5 r=6.5 "
                "style='fill:#F96854'/><rect x=3 y=3 width=3.6 height=18 style='fill:var(--ink)'/></svg>")
SIGN_IN = (f"<a class=patreon-btn href='{html.escape(config.PUBLIC_BASE)}/patreon/login'>{PATREON_ICON}"
           f"Sign in with Patreon</a>")


def e(value):
    return html.escape("" if value is None else str(value))


def money(cents):
    return "" if cents is None else f"${cents / 100:.2f}"


def date(d):
    return d.strftime("%d %b %Y") if d else ""


LOGO = "<svg width='32' height='32' viewBox='1.5 0 28 28' aria-hidden='true'><path d='M7 16.5h15v4.5a6.5 6.5 0 0 1-6.5 6.5h-2A6.5 6.5 0 0 1 7 21z' style='fill:var(--brew)'/><path d='M22 18h1.6a2.9 2.9 0 0 1 0 5.8H22' style='fill:none;stroke:var(--brew)' stroke-width='2.2'/><path d='M14.5 14C14.5 10.5 8.5 10.5 8.5 7M14.5 14c-1.8-2.4 1.8-4.6 0-8.4M14.5 14C14.5 10.5 20.5 10.5 20.5 7' style='fill:none;stroke:var(--accent)' stroke-width='2' stroke-linecap='round'/><circle cx='8.5' cy='5' r='2.1' style='fill:var(--accent)'/><circle cx='14.5' cy='3.6' r='2.1' style='fill:var(--accent)'/><circle cx='20.5' cy='5' r='2.1' style='fill:var(--accent)'/></svg>"  # Rising steam: same mark as app/views/partials/logo.pug
THEME_BTN = ("<button type=button class=themebtn data-theme-toggle aria-label='Switch theme'>"
             "<svg class=sun width=18 height=18 viewBox='0 0 24 24' fill=none stroke=currentColor stroke-width=2 "
             "stroke-linecap=round aria-hidden=true><circle cx=12 cy=12 r=4 /><path d='M12 2v2M12 20v2M4.9 4.9l1.4 "
             "1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4'/></svg>"
             "<svg class=moon width=18 height=18 viewBox='0 0 24 24' fill=none stroke=currentColor stroke-width=2 "
             "stroke-linecap=round stroke-linejoin=round aria-hidden=true><path d='M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 "
             "9.8 9.8z'/></svg></button>")


def page_html(title, body, wide=False, index=False, main="narrow", head="", right="", foot="site"):
    """main: narrow (text pages), "" (the patron page), wel (welcome), or wide=True (admin).
    head: pills after the logo; right: text before the theme button; foot: site or patron."""
    main = "wide" if wide else main
    base = e(config.PUBLIC_BASE)
    top = (f"<header class=top><div class=in><a class=brand href='https://maqiatto.com'>{LOGO}MaQiaTTo</a>{head}"
           f"<span class=spacer></span>{right}{THEME_BTN}</div></header>")
    terms_link = f"<a href='{base}/patreon/terms'>Terms of Use</a>"
    if foot == "patron":
        bottom = (f"<footer class=foot><span>Questions? Message us on <a href='{e(config.PATREON_PAGE)}'>Patreon</a>."
                  f"</span><nav aria-label=Footer>{terms_link}<a href='{e(config.API_BASE)}/'>API reference</a>"
                  f"<a href='https://maqiatto.com'>maqiatto.com</a></nav></footer>")
    else:
        bottom = (f"<footer class=foot><span>MaQiaTTo, a free online MQTT broker</span><nav aria-label=Footer>"
                  f"{terms_link}<a href='https://maqiatto.com'>maqiatto.com</a></nav></footer>")
    return (f"<!doctype html><html lang=en><head><meta charset=utf-8>"
            f"<meta name=viewport content='width=device-width,initial-scale=1'>"
            + ("" if index else "<meta name=robots content=noindex>")
            + f"<title>{e(title)}</title><link rel=icon type='image/svg+xml' href='/favicon.svg'><script>{THEME_JS}</script><style>{CSS}</style></head>"
            f"<body{' class=' + main if main in ('wide', 'wel') else ''}>{top}"
            f"<main{' class=' + main if main else ''}>{body}</main>{bottom}</body></html>")


def badge(text, cls=""):
    return f"<span class='badge {e(cls)}'>{e(text)}</span>"


def msg(text_html, cls=""):
    return f"<div class='msg {cls}'>{text_html}</div>"


def split_status(text):
    """'Running (your latest changes apply within a minute)' -> ('Running', 'your latest ... minute')"""
    m = re.match(r"^(.{1,40}?)(?:: |\. )(.+)$", text) or re.match(r"^(.{1,40}?) \((.+)\)$", text)
    return (m.group(1), m.group(2)) if m else (text, "")


def cap(text):
    return text[:1].upper() + text[1:]


def tiles(items):
    """Summary tiles: [(label, value html), ...]."""
    return "<div class=tiles>" + "".join(f"<div class=tile><div class=k>{e(k)}</div>{v}</div>" for k, v in items) + "</div>"


def field(fid, label, control):
    return f"<div class=field><label for={fid}>{label}</label>{control}</div>"


def table(head, rows, min_width=520):
    """head: [(label, width %)], rows: html of the <tr>s."""
    th = "".join(f"<th scope=col" + (f" style='width:{w}%'" if w else "") + f">{t}</th>" for t, w in head)
    return (f"<div class=tablebox><table style='min-width:{min_width}px'><thead><tr>{th}</tr></thead>"
            f"<tbody>{rows}</tbody></table></div>")


def ports_table(rows):
    return table([("Protocol", 32), ("Address", 68)],
                 "".join(f"<tr><th scope=row>{e(k)}</th><td>{v}</td></tr>" for k, v in rows))


def pledge_notice(p):
    """Tell the patron about a change booked for the next billing date (a downgrade or the end)."""
    if p["patron_status"] != "active_patron":
        return ""
    when = date(p["next_charge_date"]) or "the next billing date"
    if p["ending"]:
        return msg(f"Your membership is set to end on {e(when)}.", "warn")
    t = service.tiers().get(p["next_tier_id"]) if p["next_tier_id"] else None
    if t and t["id"] != p["tier_id"]:
        return msg(f"From {e(when)} your membership changes to {e(t['title'])} "
                   f"({e(money(t['amount_cents']))}/month).", "info")
    return ""


PERK_TEXT = ("Add topics without the email prefix, for example <code>home/#</code>. Wildcards work too: "
             "<code>+</code> for one level, <code>#</code> for the rest. The first level of a topic is yours "
             "once you add it, and it can't be a wildcard, contain @ or start with $.")


def account_block(tenant, broker_user, email, perk=False):
    t = config.TENANTS[tenant]
    items = [("Website", f"<a href='{e(t['site'])}/login'>{e(t['site'][8:])}</a><br><small>log in with "
                         f"{e(email)}</small>"),
             ("Broker username", f"<code>{e(broker_user)}</code>"),
             ("Broker password", "The password you chose")]
    if perk:
        items.append(("Topic prefix", "<span class=ok>Not needed (your membership)</span>"))
    return (tiles(items) + "<h3>Ports</h3>"
            + ports_table([(k, f"<code>{e(t['broker_host'])}:{v}</code>") for k, v in config.PORTS.items()])
            + (f"<p>{PERK_TEXT}</p>" if perk else "")
            + f"<p class=muted>Add topics on your <a href='{e(t['site'])}/configure'>dashboard</a> there.</p>")


def link_form(message, value):
    site = config.TENANTS[service.PERK_TENANT]["site"]
    return ((msg(e(message), "bad") if message else "") +
            "<form method=post><input type=hidden name=action value=link><div class=fields>"
            + field("link_email", f"{e(site[8:])} email", f"<input id=link_email name=email type=email required "
                    f"maxlength=200 value='{e(value or '')}'>")
            + field("link_password", f"{e(site[8:])} password", "<input id=link_password name=password "
                    "type=password required maxlength=128 autocomplete=current-password>")
            + "<button type=submit class=btn>Link this account</button></div></form>"
            f"<p class=muted>Forgot that password? Reset it with <a href='{e(site)}/forgot'>Forgot password</a> "
            f"there, then link the account.</p>")


def perk_heading():
    """The same heading for linking a maqiatto.com account on every tier's page."""
    return f"Topics without the email prefix on {e(config.TENANTS[service.PERK_TENANT]['site'][8:])}"


def name_input(value, label, required=False, domain=None):
    return field("b_name", label, f"<div class=suffix><input id=b_name name=name type=text maxlength=30 "
                 f"{'required ' if required else ''}pattern='[a-z0-9]+(-[a-z0-9]+)*' placeholder='for example: myhome' "
                 f"value='{e(value or '')}'><span>.{e(domain or config.NAME_DOMAIN)}</span></div>")


def create_broker_form(message, form, identity=False, server=False):
    """Before a patron has a broker. The text follows what the tier includes: a dedicated server
    (server tiers start with the broker here, then request the server), an own address, or neither."""
    host = config.PRIVATE_HOST
    login = "Choose the first login your devices will use; you can add more later."
    if server:
        return setup_server_form(message, form)
    if identity:
        intro = (f"<p>Your membership includes a private MQTT broker of your own: only your logins can connect, "
                 f"and every topic is yours, wildcards included. Give it its own address, such as "
                 f"<code>yourname.{e(config.NAME_DOMAIN)}</code>, and it gets its own certificate and secure "
                 f"WebSocket on port 443. Until it has one, it runs at <code>{e(host)}</code> on its own ports.</p>"
                 f"<p>{login}</p>")
    else:
        intro = (f"<p>Your membership includes a private MQTT broker of your own at <code>{e(host)}</code>, with "
                 f"its own ports. Only your logins can connect to it. {login}</p>")
    return (intro + (msg(e(message), "bad") if message else "") +
            "<form method=post class=stack><input type=hidden name=action value=broker-create><div class=fields>"
            + field("b_user", "Login name", "<input id=b_user name=username type=text required maxlength=64 "
                    "pattern='[A-Za-z0-9._@+-]{1,64}' placeholder='for example: home' "
                    f"value='{e((form or {}).get('username') or '')}'>")
            + field("b_pw", "Password", "<input id=b_pw name=password type=password required minlength=8 "
                    "maxlength=128 autocomplete=new-password>")
            + field("b_pw2", "Repeat password", "<input id=b_pw2 name=password2 type=password required "
                    "minlength=8 maxlength=128 autocomplete=new-password>") + "</div>"
            + (name_input((form or {}).get("name"), "Your broker's own address (optional, you can set it later)")
               if identity else "") +
            f"<p class=muted>By creating a broker you accept the <a href='{e(config.PUBLIC_BASE)}/patreon/terms' "
            f"target=_blank>Terms of Use</a>.</p><button type=submit class=btn>Create my broker</button></form>")


SERVER_FEATURES = ("<ul><li>its own IP address, nothing shared with anyone</li><li>the ports you choose, such as "
                   "the standard 1883 and 8883, and Secure WebSocket on 443</li><li>topic permissions for each login"
                   "</li><li>which IP addresses may connect</li><li>a daily snapshot of the whole server, the last 7 "
                   "kept</li></ul>")


def setup_server_form(message, form):
    """Server tiers before they have a broker: the broker runs only on the server (brokers.shared = 0),
    so the login, the address and the server's settings are chosen together."""
    how = "usually ready within 15 minutes" if servers.automated() else "ready within 1 business day"
    return (f"<p>Your membership includes a dedicated MQTT server of your own, in the location you choose:</p>"
            f"{SERVER_FEATURES}<p>Choose its address, location and first login below. It is {e(how)}; you can add "
            f"more logins and change the settings later.</p>" + (msg(e(message), "bad") if message else "") +
            "<form method=post class=stack><input type=hidden name=action value=broker-setup-server>"
            "<h3>First login</h3><div class=fields>"
            + field("b_user", "Login name", "<input id=b_user name=username type=text required maxlength=64 "
                    "pattern='[A-Za-z0-9._@+-]{1,64}' placeholder='for example: home' "
                    f"value='{e((form or {}).get('username') or '')}'>")
            + field("b_pw", "Password", "<input id=b_pw name=password type=password required minlength=8 "
                    "maxlength=128 autocomplete=new-password>")
            + field("b_pw2", "Repeat password", "<input id=b_pw2 name=password2 type=password required "
                    "minlength=8 maxlength=128 autocomplete=new-password>") + "</div><h3>Server</h3>"
            + _server_fields(None, form, name_needed=True, domain=config.SERVER_DOMAIN)
            + f"<p class=muted>By setting up a server you accept the <a href='{e(config.PUBLIC_BASE)}/patreon/terms' "
            f"target=_blank>Terms of Use</a>.</p><button type=submit class=btn>Set up my server</button></form>")


def server_head(b, s, notices, error, ok):
    """The top of the page of a broker that runs only on its dedicated server (no shared-host ports)."""
    out = ["<div class=pagehead><div><h1>Your dedicated server</h1><p>Only the logins below can connect. Every topic "
           "is yours, wildcards included.</p></div></div>", notices]
    if error:
        out.append(msg(e(error), "bad"))
    if ok:
        out.append(msg(e(ok), "ok"))
    return "".join(out)


def broker_block(b, names, error, ok, manage, identity=False, bridge_form_data=None, notices=""):
    """The top of a patron's page with a private broker (design screen 4): heading, tiles, ports, logins, bridges."""
    text, cls = brokers.status(b)
    named = bool(b["name"]) and b["name_applied"] == b["name"]
    host = brokers.fqdn(b["name"]) if named else config.PRIVATE_HOST
    rows = [(k, f"<code>{e(host)}:{v}</code>") for k, v in config.broker_ports(b["id"]).items()]
    if named:
        rows.append(("Secure WebSocket on 443", f"<code>wss://{e(host)}/mqtt</code> "
                                                f"<small>gets through strict firewalls</small>"))
    if b.get("clients") is not None and b.get("clients_at"):
        n = b["clients"]
        connected = (f"<span class=big>{e(n)} client{'' if n == 1 else 's'}</span> "
                     f"<small>{e(b['clients_at'].strftime('%H:%M'))} UTC</small>")
    else:
        connected = "<span class=muted>Not measured yet</span>"
    limits = (f"{e(b['max_conn'])} connections per port" if b["max_conn"] else "No connection limit")
    backup = ("Nightly, kept 7 days. " + (f"Last: {e(b['backup_at'].strftime('%d %b %H:%M'))} UTC"
                                          if b.get("backup_at") else "The first one is tonight."))
    short, more = split_status(text)
    out = ["<div class=pagehead><div><h1>Your private broker</h1><p>Only the logins below can connect. Every topic "
           f"is yours, wildcards included.</p></div><span class='status {cls}'>{e(short)}</span></div>", notices]
    if more:
        out.append(msg(e(cap(more)), cls))
    if error:
        out.append(msg(e(error), "bad"))
    if ok:
        out.append(msg(e(ok), "ok"))
    out.append(tiles([("Address", f"<code>{e(host)}</code>"), ("Connected now", connected),
                      ("Limits", f"<span>{limits}, messages up to {brokers.MAX_PACKET_MB} MB</span>"),
                      ("Backups", f"<span>{backup}</span><br><small>To restore one, message us on Patreon.</small>")]))
    if b["name"] and not named:
        out.append(msg(f"{e(brokers.fqdn(b['name']))} is being set up, usually within a few minutes. Until then, "
                       f"use {e(config.PRIVATE_HOST)}.", "warn"))
    port_card = ["<section class=card><h2>Ports</h2>", ports_table(rows),
                 f"<p class=muted>The TLS ports use a Let's Encrypt certificate for {e(host)}, so clients that trust "
                 f"the system's certificates work as they are. WebSocket clients can use any path, such as /mqtt.</p>"]
    if manage and identity:
        port_card.append(
            f"<details{'' if b['name'] else ' open'}><summary>"
            + ("Change your broker's own address" if b["name"] else "Choose your broker's own address")
            + "</summary><form method=post class=stack><input type=hidden name=action value=broker-name>"
            + name_input(b["name"], "Address", required=True)
            + ("<p class=muted>After a change, the TLS ports use the new name's certificate, so update the host "
               "name in your devices. The old name stops working on port 443.</p>" if b["name"] else "")
            + "<button type=submit class=btn>" + ("Change address" if b["name"] else "Set address")
            + "</button></form></details>")
    elif manage and not b["name"]:
        port_card.append("<div class=upsell>Want your own address like <code>yourname." + e(config.NAME_DOMAIN)
                         + "</code>, with Secure WebSocket on port 443? It comes with the higher tier on Patreon.</div>")
    out.append("".join(port_card) + "</section>")
    out.append(activity_block(b))
    out.append(logins_block(b, names, manage))
    out.append(bridges_block(b, manage, bridge_form_data))
    return "".join(out)


def _spark(values, w=600, h=80):
    pts = [v for v in values if v is not None]
    if len(pts) < 2:
        return None, 0
    top = max(pts) or 1
    step = w / (len(values) - 1)
    d = "".join(f"{'L' if i else 'M'}{i * step:.1f} {h - 2 - (v or 0) / top * (h - 4):.1f}"
                for i, v in enumerate(values))
    return d, top


def activity_block(b):
    """The broker's own figures ($SYS, read by the host every minute) and a day of charts."""
    try:
        f = json.loads(b.get("stats") or "{}")
    except ValueError:
        f = {}
    rows = store.query("SELECT clients, msg_in, msg_out FROM broker_stats WHERE broker_id=%s ORDER BY at", (b["id"],))
    if not f and not rows:
        return ""

    def num(k, unit=""):
        v = f.get(k)
        if v is None:
            return "<span class=muted>-</span>"
        return f"{v:.1f}{unit}" if v < 10 and v != int(v) else f"{int(round(v))}{unit}"

    def size(k):
        v = f.get(k)
        if v is None:
            return "-"
        for u in ("B", "KB", "MB", "GB"):
            if v < 1000:
                return f"{v:.0f} {u}" if u == "B" else f"{v:.1f} {u}"
            v /= 1000
        return f"{v:.1f} TB"
    up = f.get("uptime")
    up_text = ("-" if up is None else f"{int(up // 86400)} days {int(up % 86400 // 3600)} h" if up >= 86400
               else f"{int(up // 3600)} h {int(up % 3600 // 60)} min")
    out = ["<section class=card><div class=between><h2>Activity</h2><span class=count>updated every minute</span>"
           "</div>",
           tiles([("Messages a minute", f"<span class=big>{num('msg_in')} in</span> <small>{num('msg_out')} out</small>"),
                  ("Data a minute", f"<span class=big>{size('bytes_in')}</span> <small>in, {size('bytes_out')} out"
                                    f"</small>"),
                  ("Subscriptions", f"<span class=big>{num('subscriptions')}</span> <small>{num('retained')} "
                                    f"retained messages</small>"),
                  ("Running for", f"<span class=big>{e(up_text)}</span>")])]
    charts = []
    hours = max(1, round(len(rows) / 60))
    for label, values in (("Connected clients", [r["clients"] for r in rows]),
                          ("Messages a minute (in + out)", [(r["msg_in"] or 0) + (r["msg_out"] or 0) for r in rows])):
        d, top = _spark(values)
        if d:
            charts.append(f"<figure class=chart><figcaption><span>{e(label)}</span><span class=muted>last {hours} h, "
                          f"highest {round(top)}</span></figcaption><svg viewBox='0 0 600 80' preserveAspectRatio=none "
                          f"role=img aria-label='{e(label)} over the last {hours} hours'><path d='{d}' fill=none "
                          f"stroke=currentColor stroke-width=2 vector-effect=non-scaling-stroke /></svg></figure>")
    out.append(f"<div class=charts>{''.join(charts)}</div>" if charts else
               "<p class=muted>Charts appear here after a few minutes.</p>")
    return "".join(out) + "</section>"


def logins_block(b, names, manage):
    most = brokers.max_logins(b["id"])
    count = f"{len(names)} of {most}" if most else f"{len(names)} login{'' if len(names) == 1 else 's'}"
    rows = []
    for n in names:
        change = remove = ""
        if manage:
            hidden = f"<input type=hidden name=username value='{e(n)}'>"
            change = (f"<form method=post class=inline><input type=hidden name=action value=broker-password>{hidden}"
                      f"<input name=password type=password required minlength=8 maxlength=128 "
                      f"autocomplete=new-password aria-label='New password for {e(n)}'>"
                      f"<button class='btn sm secondary'>Change</button></form>")
            remove = (f"<form method=post><input type=hidden name=action value=broker-remove>{hidden}"
                      f"<button class='btn sm danger'>Remove</button></form>" if len(names) > 1 else "")
            rows.append(f"<tr><th scope=row><code>{e(n)}</code></th><td>{change}</td><td class=end>{remove}</td></tr>")
        else:
            rows.append(f"<tr><th scope=row><code>{e(n)}</code></th></tr>")
    head = [("Login", 28), ("New password", 56), ("<span class=sr>Remove</span>", 16)] if manage else [("Login", 0)]
    out = [f"<section class=card><div class=between><h2>Logins</h2><span class=count>{count}</span></div>",
           table(head, "".join(rows), 560 if manage else 0)]
    if manage and (not most or len(names) < most):
        out.append("<details><summary>Add a login</summary><form method=post><input type=hidden name=action "
                   "value=broker-add><div class=fields>"
                   + field("add_user", "Login name", "<input id=add_user name=username type=text required "
                           "maxlength=64 pattern='[A-Za-z0-9._@+-]{1,64}' placeholder='for example: kitchen'>")
                   + field("add_pw", "Password", "<input id=add_pw name=password type=password required "
                           "minlength=8 maxlength=128 autocomplete=new-password>")
                   + "<button type=submit class=btn>Add login</button></div></form></details>")
    return "".join(out) + "</section>"


def bridge_topics_html(br):
    chips = []
    for r in br["topics"]:
        here, there = e(r["local"] + r["topic"]), e(r["remote"] + r["topic"])
        way = (f"<b>out</b> <code>{here}</code> &rarr; <code>{there}</code>" if r["dir"] == "out"
               else f"<b>in</b> <code>{here}</code> &larr; <code>{there}</code>")
        chips.append(f"<span>{way} <small>QoS {r['qos']}</small></span>")
    return "<div class=chips>" + "".join(chips) + "</div>"


def bridge_form(b, br=None, data=None):
    """Add (br None) or change form. data = what the patron just submitted (shown again after an error)."""
    v = dict(data or {})
    if br and not data:
        v = {"b_label": br["label"], "b_host": br["host"], "b_port": str(br["port"]), "b_tls": "1" if br["tls"] else "",
             "b_user": br["remote_user"] or "", "b_clientid": br["client_id"] or ""}
        for i, r in enumerate(br["topics"]):
            v.update({f"dir_{i}": r["dir"], f"topic_{i}": r["topic"], f"qos_{i}": str(r["qos"]),
                      f"local_{i}": r["local"], f"remote_{i}": r["remote"]})
    elif not data:
        v = {"b_port": "8883", "b_tls": "1"}
    used = sum(1 for i in range(brokers.MAX_BRIDGE_TOPICS) if v.get(f"topic_{i}"))
    n_rows = min(brokers.MAX_BRIDGE_TOPICS, max(used + 2, 3))
    f = lambda k: e(v.get(k) or "")  # noqa: E731
    sid = br["id"] if br else "new"
    rows = []
    for i in range(n_rows):
        d = v.get(f"dir_{i}") or "out"
        q = v.get(f"qos_{i}") or "0"
        rows.append(
            f"<tr><td><select name=dir_{i} aria-label='Direction'>"
            + "".join(f"<option value={o}{' selected' if d == o else ''}>{o}</option>" for o in ("out", "in"))
            + f"</select></td><td><input type=text name=topic_{i} value='{f(f'topic_{i}')}' maxlength=200 "
            f"placeholder='sensors/#' aria-label='Topic'></td><td><select name=qos_{i} aria-label='QoS'>"
            + "".join(f"<option{' selected' if q == o else ''}>{o}</option>" for o in ("0", "1", "2"))
            + f"</select></td><td><input type=text name=local_{i} value='{f(f'local_{i}')}' maxlength=100 "
            f"aria-label='Prefix here'></td><td><input type=text name=remote_{i} value='{f(f'remote_{i}')}' "
            f"maxlength=100 aria-label='Prefix there'></td></tr>")
    saved_pw = bool(br and br["remote_password"])
    saved_cert = bool(br and (br["cert_pem"] or br["ca_pem"]))
    return (
        f"<form method=post class=stack><input type=hidden name=action value=broker-bridge-save>"
        + (f"<input type=hidden name=bridge_id value={br['id']}>" if br else "")
        + "<div class='fields three'>"
        + field(f"bl_{sid}", "Name (for you)", f"<input id=bl_{sid} name=b_label type=text maxlength=40 "
                f"value='{f('b_label')}' placeholder='for example: AWS IoT'>")
        + field(f"bh_{sid}", "Other broker's host", f"<input id=bh_{sid} name=b_host type=text required "
                f"maxlength=253 value='{f('b_host')}' placeholder='broker.example.com'>")
        + field(f"bp_{sid}", "Port", f"<input id=bp_{sid} name=b_port type=text required inputmode=numeric "
                f"pattern='[0-9]{{1,5}}' value='{f('b_port')}'>")
        + field(f"bu_{sid}", "Login there (optional)", f"<input id=bu_{sid} name=b_user type=text "
                f"maxlength=512 value='{f('b_user')}' autocomplete=off>")
        + field(f"bw_{sid}", "Password there", f"<input id=bw_{sid} name=b_pass type=password maxlength=512 "
                f"autocomplete=new-password placeholder='{'saved: leave empty to keep it' if saved_pw else ''}'>")
        + field(f"bc_{sid}", "Client id there (optional)", f"<input id=bc_{sid} name=b_clientid type=text "
                f"maxlength=64 value='{f('b_clientid')}' placeholder='maqiatto-{b['id']}-{br['id'] if br else 'N'}'>")
        + "</div>"
        f"<label class=check><input type=checkbox name=b_tls value=1{' checked' if v.get('b_tls') else ''}>"
        f"Use TLS (the other broker's certificate is checked)</label>"
        f"<p class=muted>Topics: <b>out</b> sends messages published here to the other broker, <b>in</b> brings the "
        f"other broker's messages here. A prefix is put in front of the topic on that side: with prefix there "
        f"<code>site1/</code>, <code>sensors/t</code> here is <code>site1/sensors/t</code> there. The same topics "
        f"can't go both ways (that would loop).</p>"
        + table([("Direction", 0), ("Topic", 0), ("QoS", 0), ("Prefix here", 0), ("Prefix there", 0)],
                "".join(rows), 640)
        + "<details><summary>Certificates (optional, for example for AWS IoT)</summary><div class='in stack'>"
        + ("<p class=muted>Certificates are saved. Paste new ones to replace them.</p>"
           "<label class=check><input type=checkbox name=b_clear_cert value=1>Remove the saved certificates</label>"
           if saved_cert else "")
        + field(f"ba_{sid}", "CA certificate of the other broker (only if it isn't from a public CA)",
                f"<textarea id=ba_{sid} name=b_ca rows=3 placeholder='-----BEGIN CERTIFICATE-----'></textarea>")
        + field(f"bt_{sid}", "Client certificate", f"<textarea id=bt_{sid} name=b_cert rows=3 "
                f"placeholder='-----BEGIN CERTIFICATE-----'></textarea>")
        + field(f"bk_{sid}", "Its private key (unencrypted)", f"<textarea id=bk_{sid} name=b_key rows=3 "
                f"placeholder='-----BEGIN PRIVATE KEY-----'></textarea>")
        + "</div></details>"
        f"<label class=agree><input type=checkbox name=b_agree value=1 required><span>I own the other broker or have "
        f"permission to connect to it, and I accept the <a href='/patreon/terms' target=_blank>Terms of Use</a>. "
        f"Bridge changes are recorded.</span></label>"
        f"<div class=saverow><button type=submit class=btn>{'Save bridge' if br else 'Add bridge'}</button>"
        f"<span class=on>Saving restarts your broker for a few seconds.</span>"
        f"<span class=off>Tick the permission box to save.</span></div></form>")


def bridges_block(b, manage, data=None):
    items = brokers.bridges(b["id"])
    if not items and not manage:
        return ""
    out = [f"<section class=card><div class=between><h2>Bridges</h2><span class=count>{len(items)} of "
           f"{brokers.MAX_BRIDGES}</span></div><p class=muted>Copy chosen topics between your broker and another "
           f"one: your own server, AWS IoT, HiveMQ Cloud.</p>"]
    editing = (data or {}).get("bridge_id")
    for br in items:
        text, cls = brokers.bridge_status(br, b)
        cid = br["client_id"] or f"maqiatto-{b['id']}-{br['id']}"
        short, more = split_status(text)
        out.append(f"<div class=bridge><div class=between><h3>{e(br['label'] or br['host'])}</h3>"
                   f"{badge(short, cls)}</div>"
                   + (f"<p class={cls}>{e(cap(more))}</p>" if more else "")
                   + f"<div class=meta><span><span class=muted>Other broker</span> <code>{e(br['host'])}:"
                   f"{br['port']}</code>, {'TLS' if br['tls'] else 'without TLS'}</span><span><span class=muted>"
                   f"Login there</span> {e(br['remote_user']) if br['remote_user'] else 'none'}</span><span>"
                   f"<span class=muted>Client id there</span> <code>{e(cid)}</code></span></div>"
                   + bridge_topics_html(br))
        if manage:
            mine = editing == str(br["id"])
            out.append(f"<details{' open' if mine else ''}><summary>Change this bridge</summary>"
                       + bridge_form(b, br, data if mine else None) + "</details>"
                       f"<form method=post><input type=hidden name=action value=broker-bridge-remove>"
                       f"<input type=hidden name=bridge_id value={br['id']}>"
                       f"<button class='btn sm danger'>Remove bridge</button></form>")
        out.append("</div>")
    if manage and len(items) < brokers.MAX_BRIDGES:
        new = data is not None and not editing
        out.append(f"<details{' open' if new else ''}><summary>Add a bridge</summary>"
                   + bridge_form(b, None, data if new else None) + "</details>")
    return "".join(out) + "</section>"


def _api_limits_text(lim):
    rq, wr, rs = (int(lim.get(k) or 0) for k in ("api_per_min", "api_writes_per_min", "restarts_per_day"))
    if not (rq or wr or rs):
        return f"Your tier has no API limits (one safety stop: {config.API_SAFETY_PER_MIN} requests a minute)."
    return ("Your tier: " + ", ".join([f"{rq} requests a minute" if rq else "no request limit",
                                       f"{wr} of them changes" if wr else "no limit on changes",
                                       f"{rs} bridge changes a day" if rs else "no daily limit on bridge changes"])
            + ", for all your tokens together.")


def api_block(b, p, manage, new_token=None, error=""):
    """The patron page's API card: tokens (made and revoked only here) and how to use them."""
    lim = config.plan_limits(p["tier_id"])
    out = ["<section class=card><h2>API</h2><p>Manage logins and bridges from your scripts. Reference: "
           f"<a href='{e(config.API_BASE)}/'>{e(config.API_BASE[8:])}</a></p>",
           msg(e(_api_limits_text(lim)), "info")]
    if b["api_off"]:
        out.append(msg("The API is turned off for this broker: its tokens are refused. Please contact us.", "bad"))
        manage = False
    if error:
        out.append(msg(e(error), "bad"))
    if new_token:
        out.append(msg("<span>Your new token. Copy it now: it is shown only this once, and we keep only a fingerprint "
                       f"of it.</span><input class=link type=text readonly data-select value='{e(new_token)}'>"
                       f"<pre>curl -H \"Authorization: Bearer {e(new_token)}\" {e(config.API_BASE)}/v1/broker</pre>"))
    toks = api.tokens(b["id"])
    if toks:
        rows = []
        for t in toks:
            revoke = (f"<form method=post><input type=hidden name=action value=broker-token-revoke>"
                      f"<input type=hidden name=token_id value={t['id']}><button class='btn sm danger'>Revoke</button>"
                      f"</form>" if manage else "")
            used = (f"{e(t['last_used_at'].strftime('%Y-%m-%d %H:%M'))} UTC<br><small>{e(t['last_used_ip'])}</small>"
                    if t["last_used_at"] else "never")
            exp = ("<span class=bad>expired</span>" if t["expired"] else
                   e(date(t["expires_at"])) if t["expires_at"] else "never")
            rows.append(f"<tr><th scope=row>{e(t['name'])}<br><small>made {e(date(t['created_at']))}</small></th>"
                        f"<td>{e(t['scopes'].replace(',', ', '))}</td><td>{used}</td><td>{exp}</td>"
                        f"<td class=end>{revoke}</td></tr>")
        out.append(table([("Token", 22), ("Can", 22), ("Last used", 18), ("Expires", 22),
                          ("<span class=sr>Revoke</span>", 16)], "".join(rows), 640))
    if manage:
        out.append("<details" + (" open" if error else "") + "><summary>Make a token</summary>"
                   "<form method=post class=stack><input type=hidden name=action value=broker-token-create>"
                   "<div class=fields style='align-items:start'>"
                   + field("tk_name", "Name (for you)", "<input id=tk_name name=token_name type=text maxlength=40 "
                           "required placeholder='for example: deploy script'>")
                   + field("tk_days", "Expires", "<select id=tk_days name=token_days><option value=30>in 30 days"
                           "</option><option value=90 selected>in 90 days</option><option value=365>in a year</option>"
                           "<option value=0>never</option></select>")
                   + "<fieldset><legend>It can</legend><label class='check sm'><input type=checkbox checked disabled>"
                   "read status, logins, bridges and changes</label><label class='check sm'><input type=checkbox "
                   "name=scope_logins value=1>change logins (add, new passwords, remove)</label><label class='check sm'>"
                   "<input type=checkbox name=scope_bridges value=1>change bridges (each change restarts your broker)"
                   "</label></fieldset></div>"
                   "<p class=muted>A token works like a password for your broker. Keep it on your servers, never in "
                   "a web page or an app others can download. Using the API means accepting the "
                   f"<a href='{e(config.PUBLIC_BASE)}/patreon/terms' target=_blank>Terms of Use</a>.</p>"
                   "<button type=submit class=btn>Make token</button></form></details>")
    out.append("</section>")
    return "".join(out)


def _server_fields(values, form, name_needed=False, domain=None):
    """The dedicated server's settings, for the setup form and the 'Change settings' form. values: the
    saved server (or None), form: what the patron sent last (shown again after an error)."""
    v = dict(values or {})
    if form:   # show what was sent, not the saved values
        v.update({k: form.get(f"s_{k}") for k in ("region", "size", "snapshot", "message_mb", "queued")
                  if form.get(f"s_{k}") is not None})
        for key, _, _ in servers.LISTENERS:
            v[f"{key}_port"] = (form.get(f"s_{key}_port") or "").strip() if form.get(f"s_{key}_on") == "1" else None
        v["allow"] = [form.get("s_allow") or ""]
        v["retain"] = form.get("s_retain") == "1"
    elif not values:
        v = {f"{k}_port": port for k, _, port in servers.LISTENERS}
        v.update(snapshot_hour=3, message_mb=1, queued_messages=1000, retain=True, allow=[])
    region = v.get("region") or ""
    groups = []
    allowed = servers.region_names()
    for title, items in servers.REGIONS:
        opts = "".join(f"<option value={code}{' selected' if code == region else ''}>{e(city)} ({code})</option>"
                       for code, city in items if code in allowed)
        if opts:
            groups.append(f"<optgroup label='{e(title)}'>{opts}</optgroup>")
    out = ["<div class=fields style='align-items:start'>",
           field("s_region", "Location", "<select id=s_region name=s_region required>"
                 + ("" if region else "<option value='' selected disabled>Choose where your server runs</option>")
                 + "".join(groups) + "</select><small>Pick the one nearest to your devices.</small>")]
    sizes = servers.size_codes()
    size = v.get("size") or sizes[0]
    if len(sizes) == 1:
        label, spec = servers.SIZES[sizes[0]]
        out.append(f"<div class=field><span class=l>Server</span><span>{e(label)}: {e(spec)}</span>"
                   f"<input type=hidden name=s_size value={sizes[0]}></div>")
    else:
        out.append(field("s_size", "Server", "<select id=s_size name=s_size>" + "".join(
            f"<option value={c}{' selected' if c == size else ''}>{e(servers.SIZES[c][0])}: {e(servers.SIZES[c][1])}"
            f"{' (included)' if i == 0 else ''}</option>" for i, c in enumerate(sizes)) + "</select>"))
    if name_needed:
        out.append(name_input((form or {}).get("name"), "Your server's address", required=True,
                              domain=domain or config.SERVER_DOMAIN))
    out.append("</div><h3>Listeners</h3>")
    rows = []
    for key, label, default in servers.LISTENERS:
        port = v.get(f"{key}_port")
        rows.append(f"<tr><th scope=row>{e(label)}</th><td><label class='check sm'><input type=checkbox "
                    f"name=s_{key}_on value=1{' checked' if port not in (None, '') else ''}> on</label></td>"
                    f"<td><input name=s_{key}_port type=text inputmode=numeric maxlength=5 aria-label='{e(label)} port' "
                    f"value='{e(port if port not in (None, '') else default)}'></td></tr>")
    rows.append("<tr><th scope=row>Secure WebSocket on 443</th><td><span class=ok>always on</span></td>"
                "<td><code>wss://&lt;address&gt;/mqtt</code></td></tr>")
    out.append(table([("Listener", 40), ("", 20), ("Port", 40)], "".join(rows), 460))
    out.append("<p class=muted>Ports 1024 to 65535, for example the standard 1883 and 8883. Ports 22, 80 and 443 are "
               "used by the server itself. The TLS listeners use a Let's Encrypt certificate for your address.</p>")
    allow = "\n".join(x for x in v.get("allow") or [] if x)
    hour = str(v.get("snapshot", v.get("snapshot_hour", 3)))
    hour = int(hour) if hour.isdigit() else 3
    mb = str(v.get("message_mb") or 1)
    queued = str(v.get("queued") or v.get("queued_messages") or 1000)
    out.append("<div class=fields style='align-items:start'>"
               + field("s_allow", "Who can connect", f"<textarea id=s_allow name=s_allow rows=3 "
                       f"placeholder='Anyone (leave empty), or addresses and ranges, one a line: 81.2.69.142, "
                       f"81.2.69.0/24'>{e(allow)}</textarea><small>Applies to every listener, 443 included. "
                       f"At most {servers.MAX_ALLOW}.</small>")
               + field("s_snapshot", "Daily snapshot", "<select id=s_snapshot name=s_snapshot>" + "".join(
                   f"<option value={h}{' selected' if h == hour else ''}>{h:02d}:00 UTC</option>" for h in range(24))
                   + "</select><small>A copy of the whole server, the last 7 kept.</small>")
               + "</div><h3>Broker</h3><div class=fields style='align-items:start'>"
               + field("s_message_mb", "Largest message", "<select id=s_message_mb name=s_message_mb>" + "".join(
                   f"<option value={m}{' selected' if str(m) == mb else ''}>{m} MB</option>" for m in servers.MESSAGE_MB)
                   + "</select>")
               + field("s_queued", "Messages kept for an offline client", "<select id=s_queued name=s_queued>"
                       + "".join(f"<option value={q}{' selected' if str(q) == queued else ''}>{q:,}</option>"
                                 for q in servers.QUEUED) + "</select><small>For persistent sessions (QoS 1 and 2)."
                       "</small>")
               + "<fieldset><legend>Retained messages</legend><label class='check sm'><input type=checkbox "
               f"name=s_retain value=1{' checked' if v.get('retain') else ''}>allow retained messages</label>"
               "</fieldset></div>")
    return "".join(out)


def server_block(b, s, p, manage, error="", ok="", form=None, action=""):
    """The patron page's dedicated server card (tiers in SERVER_TIERS)."""
    out = ["<section class=card id=server>"]
    if not s and not b.get("shared", 1):   # the broker has no other home: ask for the server's settings
        out.append("<h2>Set up your server</h2>" + (msg(e(error), "bad") if error else ""))
        if not manage:
            out.append("<p class=muted>Your membership isn't active, so a server can't be requested now.</p>")
            return "".join(out) + "</section>"
        out.append("<form method=post class=stack><input type=hidden name=action value=server-request>"
                   "<input type=hidden name=s_agree value=1>"
                   + _server_fields(None, form, name_needed=not b["name"])
                   + "<button type=submit class=btn>Set up my server</button></form>")
        return "".join(out) + "</section>"
    if not s:
        out.append("<div class=between><h2>Your dedicated server</h2><span class='tag brew'>Included</span></div>"
                   "<p>Your tier includes a server of your own, in the location you choose: its own IP address, "
                   "nothing shared with anyone. It runs your broker with the same logins and bridges at its own "
                   f"address, <code>{e(servers.fqdn(b['name'] or 'yourname'))}</code>, and adds settings a shared "
                   "host can't offer:</p><ul><li>the ports you choose, such as the standard "
                   "1883 and 8883</li><li>topic permissions for each login</li><li>which IP addresses may connect"
                   "</li><li>a daily snapshot of the whole server, the last 7 kept</li></ul>")
        if error:
            out.append(msg(e(error), "bad"))
        if not manage:
            out.append("<p class=muted>Your membership isn't active, so a server can't be requested now.</p>")
            return "".join(out) + "</section>"
        how = ("usually within 15 minutes" if servers.automated() else
               "within 1 business day, and I get a message on Patreon when it's ready")
        out.append("<details" + (" open" if form else "") + "><summary>Set up my server</summary>"
                   "<form method=post class=stack><input type=hidden name=action value=server-request>"
                   + _server_fields(None, form, name_needed=not b["name"])
                   + "<label class=agree><input type=checkbox name=s_agree value=1 required><span>I understand how the "
                   f"move works: my server is set up {e(how)}. My broker here keeps running as well, so I move my "
                   f"devices to the server's address and ports when I'm ready.</span></label>"
                   "<button type=submit class=btn>Request my server</button></form></details>")
        return "".join(out) + "</section>"
    text, cls = servers.status(s)
    short, more = split_status(text)
    title = "Your dedicated server" if b.get("shared", 1) else "Server"
    out.append(f"<div class=between><h2>{title}</h2><span class='status {cls}'>{e(short)}</span></div>")
    if more:
        out.append(msg(e(cap(more)), cls))
    if error:
        out.append(msg(e(error), "bad"))
    if ok:
        out.append(msg(e(ok), "ok"))
    dates = servers.lapse_dates(s)
    if dates:
        delete, kept = (f"{d.day} {d:%B %Y}" for d in dates)
        out.append(msg(f"Your membership no longer includes a dedicated server, so the server is deleted on {delete}. "
                       f"Rejoin the Barista tier before then and nothing changes. After that, we keep a snapshot of it "
                       f"until {kept}: rejoin by then and your server comes back from it, with a new IP address.",
                       "warn"))
    host = servers.fqdn(b["name"]) if b["name"] else "-"
    label, spec = servers.SIZES.get(s["size"], (s["size"], ""))
    region = servers.region_names().get(s["region"], s["region"])
    moving = s["applied_region"] and s["applied_region"] != s["region"]
    out.append(tiles([("Location", e(region) + (f"<br><small>moving from {e(s['applied_region'])}</small>"
                                                 if moving else "")),
                      ("Address", f"<code>{e(host)}</code>" + (f"<br><small>IP {e(s['public_ip'])}</small>"
                                                               if s["public_ip"] and not servers.restoring(s) else "")),
                      ("Server", f"{e(label)}<br><small>{e(spec)}</small>"),
                      ("Snapshots", f"Daily at {s['snapshot_hour']:02d}:00 UTC, last 7 kept"
                                    + (f"<br><small>Last: {e(s['snapshot_at'].strftime('%d %b %H:%M'))} UTC</small>"
                                       if s.get("snapshot_at") else ""))]))
    rows = [(label_, f"<code>{e(host)}:{port}</code>" if port else "<span class=muted>off</span>")
            for (key, label_, _), port in zip(servers.LISTENERS, servers.ports(s).values())]
    rows.append(("Secure WebSocket on 443", f"<code>wss://{e(host)}/mqtt</code>"))
    out.append(ports_table(rows))
    out.append(f"<p class=muted>Who can connect: {e(', '.join(s['allow'])) if s['allow'] else 'anyone'}. Largest "
               f"message {s['message_mb']} MB, up to {s['queued_messages']:,} messages kept for an offline client, "
               f"retained messages {'allowed' if s['retain'] else 'off'}.</p>")
    if manage:
        out.append("<details" + (" open" if form and action == "server-change" else "") + "><summary>Change settings"
                   "</summary><form method=post class=stack><input type=hidden name=action value=server-change>"
                   + _server_fields(s, form if action == "server-change" else None)
                   + ("<label class=agree><input type=checkbox name=s_move_ok value=1><span>If I change the location: "
                      "the server moves there with its data, its IP address changes, and clients reconnect after a "
                      f"few minutes. The location can change once every {servers.REGION_CHANGE_DAYS} days.</span>"
                      "</label>" if s["applied_region"] else "")
                   + "<p class=muted>A change of ports, addresses or broker settings restarts the broker; clients "
                     "reconnect by themselves.</p><button type=submit class=btn>Save settings</button></form></details>")
        out.append(topics_block(b, form if action == "server-topics" else None))
    return "".join(out) + "</section>"


def topics_block(b, form=None):
    """Per-login topic permissions (used on the dedicated server)."""
    rules = servers.login_topics(b["id"])
    out = ["<h3>Topic permissions</h3><p class=muted>For each login, the topics it may use. Empty means every topic. "
           "One rule a line: <code>read sensors/#</code>, <code>write commands/+</code> or "
           "<code>readwrite home/#</code>.</p>"]
    rows = []
    for user, r in rules.items():
        mine = form is not None and form.get("username") == user
        text = form.get("s_topics") or "" if mine else servers.topics_text(r)
        summary = (f"{len(r)} rule{'' if len(r) == 1 else 's'}" if r else "every topic")
        rows.append(f"<tr><th scope=row>{e(user)}</th><td>{e(summary)}</td><td><details{' open' if mine else ''}>"
                    f"<summary>Edit</summary><form method=post class=stack><input type=hidden name=action "
                    f"value=server-topics><input type=hidden name=username value='{e(user)}'><textarea name=s_topics "
                    f"rows=4 aria-label='Topics of {e(user)}' placeholder='readwrite #'>{e(text)}</textarea>"
                    f"<button type=submit class='btn sm'>Save</button></form></details></td></tr>")
    out.append(table([("Login", 30), ("Can use", 25), ("", 45)], "".join(rows), 520))
    return "".join(out)


ACTION_TEXT = {"broker.create": "Broker created", "broker.name": "Address set", "login.add": "Login added",
               "login.password": "Password changed", "login.remove": "Login removed", "bridge.add": "Bridge added",
               "bridge.change": "Bridge changed", "bridge.remove": "Bridge removed", "token.create": "API token made",
               "token.revoke": "API token revoked", "bridge.refused": "Bridge not saved", "broker.stop": "Broker stopped",
               "broker.start": "Broker started", "broker.delete": "Broker deleted", "api.off": "API turned off",
               "api.on": "API turned on", "server.request": "Dedicated server requested",
               "server.change": "Server settings changed", "server.topics": "Topic permissions changed",
               "server.refused": "Server settings not saved", "server.stop": "Server stopped",
               "server.start": "Server started", "server.delete": "Server deleted"}
SOURCE_TEXT = {"page": "This page", "admin": "MaQiaTTo"}


def changes_block(b):
    rows = brokers.recent_changes(b["id"], 15)
    if not rows:
        return ""
    names = {str(r["id"]): r["name"] for r in store.query("SELECT id, name FROM api_tokens WHERE broker_id=%s",
                                                           (b["id"],))}
    out = []
    for r in rows:
        src = r["source"]
        src = f"API ({names.get(src[4:], 'token')})" if src.startswith("api:") else SOURCE_TEXT.get(src, src)
        what = ACTION_TEXT.get(r["action"], r["action"]) + (f": {r['target']}" if r["target"] else "")
        ok = r["result"] == "ok"
        out.append(f"<tr><td>{e(r['at'].strftime('%Y-%m-%d %H:%M'))}</td><td>{e(src)}"
                   + (f"<br><small>{e(r['ip'])}</small>" if r["ip"] else "")
                   + f"</td><td>{e(what)}</td><td><b class={'ok' if ok else 'bad'}>"
                   f"{e('done' if ok else r['result'])}</b></td></tr>")
    return ("<section class=card><h2>Recent changes</h2>"
            + table([("When (UTC)", 22), ("From", 24), ("What", 38), ("Result", 16)], "".join(out), 560)
            + "</section>")


def info_page(title, body):
    return page_html(title, f"<h1>{e(title)}</h1><section class=card>{body}</section>")


# The tier cards of the welcome page (design screen 5); the same tiers and wording as maqiatto.com's plans.
TIER_POINTS = {
    "benefits": ["Topics without the email prefix on maqiatto.com", "Wildcards + and #",
                 "TLS: MQTT over TLS and Secure WebSocket"],
    "privileges": ["Your own private MQTT broker, only your logins", "Your address &lt;name&gt;.maqiatto.com, Secure "
                   "WebSocket on 443", "Bridges to AWS IoT, HiveMQ Cloud, your servers",
                   "HTTP API for your scripts, nightly backups"],
    "independence": ["Everything in the tier below", "No limits on logins, connections or API use"]}
# Under the independence tier's points, highlighted.
SERVER_HL = "<p class=hl><b>A dedicated server of your own, in the location you choose</b></p>"


def tier_cards():
    paid = sorted((t for t in service.tiers().values() if t["amount_cents"] > 0), key=lambda t: t["amount_cents"])
    join = e(config.PATREON_PAGE + "/membership")
    cards = []
    for t in paid:
        if t["amount_cents"] <= mailer.BENEFITS_MAX_CENTS:
            kind = "benefits"
        elif config.plan_limits(t["id"]).get("api_per_min") == 0:
            kind = "independence"
        else:
            kind = "privileges"
        top, ind = kind == "privileges", kind == "independence"
        cards.append(f"<div class='plan{' featured' if top else ''}'><div class=head><h3>{e(t['title'])}</h3>"
                     + ("<span class=tag>Own broker</span>" if top else "")
                     + ("<span class='tag brew'>Own server</span>" if ind else "") + "</div>"
                     f"<p class=price>{e(money(t['amount_cents']))}<small> / month</small></p><ul>"
                     + "".join(f"<li>{x}</li>" for x in TIER_POINTS[kind]) + "</ul>" + (SERVER_HL if ind else "") +
                     f"<a class='go{' primary' if top else ''}' href='{join}'>Join on Patreon</a></div>")
    return "<div class=plans>" + "".join(cards) + "</div>"


def welcome_page(name, lead):
    """Signed in with Patreon without a paid membership (design screen 5)."""
    hi = f"Hi {name}" if name else "Hi"
    return page_html("Welcome to MaQiaTTo", (
        f"<div class=hello><span class=avatar aria-hidden=true>{e((name or 'M')[:1].upper())}</span><div>"
        f"<h1>{e(hi)}</h1><p>{lead}</p></div></div>"
        "<section class=freebox><div><h2>Just need a broker? It's free.</h2><p>The public broker on maqiatto.com needs "
        "no membership. Create an account with your email and connect in a minute.</p></div>"
        "<a class=ghost href='https://maqiatto.com/signup'>Create a free account</a></section>"
        "<section class=tiers><h2>Or support MaQiaTTo and get more</h2>" + tier_cards() + "</section>"
        "<div class=again><span>Just joined? Your membership can take a minute to reach us.</span>"
        f"<a href='{e(config.PUBLIC_BASE)}/patreon/login'>Check again</a></div>"), main="wel")


def signed_in_page(result):
    """After Sign in with Patreon, for someone without a private page."""
    m = result["member"]
    name = result["first_name"] or ((m or {}).get("full_name") or "").split(" ")[0]
    if not m:
        return welcome_page(name, "You're signed in with Patreon, but you're not a member of MaQiaTTo yet. "
                                  "Two ways to go from here:")
    if m["patron_status"] == "active_patron":
        return info_page(f"Hi {name or 'there'}", "<p>Your membership is active, but your page isn't ready yet. "
                         "Please try again in a few minutes, or message us on Patreon.</p>")
    if m["patron_status"] in ("former_patron", "declined_patron"):
        return welcome_page(name, "Your paid membership has ended. Join a paid tier again to get your page back, "
                                  "or use the free broker:")
    return welcome_page(name, "Thanks for following MaQiaTTo on Patreon! Two ways to go from here:")


# Where br5's /signup and /register lead: accounts there come only with a Patreon membership.
def join_page():
    # Tier names come from Patreon (synced), so renaming a tier there updates this page.
    titles = [t["title"] for i, t in sorted(service.tiers().items(), key=lambda x: x[1]["amount_cents"])
              if i in config.private_plans()] or ["Caramel Macchiato"]
    return page_html("MaQiaTTo paid broker", (
        "<h1>Accounts on br5.maqiatto.com come with a Patreon membership</h1>"
        "<section class=card><p>Members of the " + " and ".join(f"<b>{e(t)}</b>" for t in titles) +
        " tiers get their own MQTT broker.</p><ol>"
        "<li>Join one of these tiers on <a href='https://www.patreon.com/maqiatto'>patreon.com/maqiatto</a>.</li>"
        "<li>Then sign in here with Patreon to set up your own broker.</li></ol>"
        "<p>Already a member? Sign in with your Patreon account:</p>" + SIGN_IN +
        "<p>Already have an account on br5.maqiatto.com? <a href='https://br5.maqiatto.com/login'>Log in</a>.</p>"
        "</section>"
        "<p class=muted>Looking for the free public broker? Sign up at "
        "<a href='https://maqiatto.com/signup'>maqiatto.com</a>.</p>"))


class Handler(BaseHTTPRequestHandler):
    server_version = "maqiatto-control"
    sys_version = ""

    # ---------- plumbing
    def log_message(self, fmt, *args):
        # No query strings (OAuth codes, unsubscribe signatures) and no page tokens in the log.
        path = re.sub(r"^/p/[^/?]+", "/p/<token>", self.path.split("?")[0])
        log.info("%s %s -> %s", self.command, path, args[1] if len(args) > 1 else "")

    def client_ip(self):
        # Caddy sets X-Forwarded-For to the real client (it drops what clients send).
        return ((self.headers.get("X-Forwarded-For") or "").split(",")[0].strip() or self.client_address[0])[:45]

    def cookie(self, name):
        jar = http.cookies.SimpleCookie()
        try:
            jar.load(self.headers.get("Cookie") or "")
        except http.cookies.CookieError:
            return ""
        return jar[name].value if name in jar else ""

    def is_api_host(self):
        return (self.headers.get("Host") or "").split(":")[0].lower() == config.API_BASE[8:]

    def send(self, status, body, ctype="text/html; charset=utf-8", extra=None, scripts=False):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        # Patron pages carry their token in the URL, so they send no referrer anywhere. With
        # "no-referrer" a browser sends "Origin: null" on form posts, though, so the admin pages
        # (whose posts are origin-checked) use "same-origin", which keeps the real Origin.
        admin = self.path.split("?")[0].startswith("/patreon/admin")
        self.send_header("Referrer-Policy", "same-origin" if admin else "no-referrer")
        self.send_header("X-Robots-Tag", "noindex")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        # Fonts come from the website (same site); the theme script is allowed by its hash. The admin page's
        # inline handlers need 'unsafe-inline' (a hash next to it would switch it off).
        script = "'unsafe-inline'" if scripts else THEME_HASH
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; font-src 'self'; img-src 'self'; "
                         f"script-src {script}; form-action 'self'; frame-ancestors 'none'")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def body(self, limit=1_000_000):
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit:
            raise ValueError("body too large")
        return self.rfile.read(n)

    def form(self):
        # 64 KB: a bridge form can carry a CA, a client certificate and its key.
        return {k: v[0] for k, v in urllib.parse.parse_qs(self.body(65_536).decode("utf-8", "replace")).items()}

    def admin_ok(self):
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Basic "):
            try:
                user, _, pw = base64.b64decode(auth[6:]).decode().partition(":")
            except Exception:
                user, pw = "", ""
            if hmac.compare_digest(user, config.ADMIN_USER) and hmac.compare_digest(pw, config.admin_password()):
                return True
        self.send(401, "authentication required", "text/plain",
                  {"WWW-Authenticate": 'Basic realm="MaQiaTTo admin", charset="UTF-8"'})
        return False

    def same_origin(self):
        # Scheme and host must match exactly ("https://maqiatto.com.example" must not pass).
        src = urllib.parse.urlsplit(self.headers.get("Origin") or self.headers.get("Referer") or "")
        return f"{src.scheme}://{src.netloc}".lower() == config.PUBLIC_BASE.lower()

    # ---------- routing
    def do_HEAD(self):
        self.do_GET()

    def do_PUT(self):
        self.do_POST()

    def do_DELETE(self):
        self.do_POST()

    def do_PATCH(self):   # not used by the API: answered with a JSON 405 like any other wrong method
        self.do_POST()

    def do_OPTIONS(self):   # no CORS: browsers on other sites get no preflight approval
        self.do_POST()

    def api(self):
        parts = urllib.parse.urlsplit(self.path)
        n = int(self.headers.get("Content-Length") or 0)
        if n > api.MAX_BODY:
            status, out, extra = 413, {"error": {"code": "too_large", "message": "The body is over 64 KB."}}, {}
        else:
            status, out, extra = api.handle(self.command, parts.path, urllib.parse.parse_qs(parts.query),
                                            self.headers, self.rfile.read(n) if n else b"", self.client_ip())
        self.send(status, json.dumps(out, default=str) + "\n" if out is not None else "",
                  "application/json; charset=utf-8", extra)

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        try:
            if path.startswith("/v1/"):
                return self.api()
            if path == "/" and self.is_api_host():
                return self.send(200, api_docs_page())
            if path == "/patreon/health":
                return self.send(200, "ok", "text/plain")
            if path == "/patreon/admin":
                return self.admin_ok() and self.send(200, self.admin_page(), scripts=True)
            if path == "/patreon/join":
                return self.send(200, join_page())
            if path == "/patreon/terms":
                return self.send(200, page_html("MaQiaTTo Terms of Use", terms.body(config.PUBLIC_BASE, config.API_BASE),
                                                index=True))
            if path == "/patreon/login":
                if (self.headers.get("Host") or "").split(":")[0].lower() != config.OAUTH_HOST:
                    # The state cookie must be set on the host Patreon sends the patron back to.
                    return self.send(302, "", extra={"Location": f"https://{config.OAUTH_HOST}/patreon/login"})
                state = secrets.token_urlsafe(24)
                return self.send(302, "", extra={
                    "Location": oauth.authorize_url(state),
                    "Set-Cookie": f"mq_oauth={state}; Path=/patreon/oauth; Max-Age=600; HttpOnly; Secure; SameSite=Lax"})
            if path == "/patreon/oauth/callback":
                return self.oauth_callback()
            if path == "/patreon/unsubscribe":
                return self.unsubscribe(False)
            m = re.fullmatch(r"/p/([A-Za-z0-9_-]{43})", path)
            if m:
                return self.customer(m.group(1))
            self.send(404, page_html("Not found", "<h1>Not found</h1>"))
        except Exception:
            log.exception("GET %s failed", path)
            self.send(500, page_html("Error", "<h1>Something went wrong</h1><p>Please try again later.</p>"))

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        try:
            if path.startswith("/v1/"):
                return self.api()
            if self.command != "POST":
                return self.send(405, "method not allowed", "text/plain")
            if path == "/patreon/webhook":
                return self.webhook()
            if path == "/patreon/unsubscribe":
                return self.unsubscribe(True)
            if path in ("/patreon/admin/sync", "/patreon/admin/newlink", "/patreon/admin/broker", "/patreon/admin/mail",
                        "/patreon/admin/server"):
                if not self.admin_ok():
                    return
                if not self.same_origin():
                    return self.send(403, "bad origin", "text/plain")
                if path.endswith("/mail"):
                    err = self.admin_mail(self.form())
                    if err:
                        return self.send(409, err, "text/plain")
                elif path.endswith("/sync"):
                    service.jobs.put("sync")
                elif path.endswith("/server"):
                    err = self.admin_server(self.form())
                    if err:
                        return self.send(409, err, "text/plain")
                elif path.endswith("/broker"):
                    f = self.form()
                    op, bid = f.get("op", ""), f.get("broker_id", "")
                    state = {"start": "active", "stop": "stopped", "delete": "deleted"}.get(op)
                    if bid.isdigit() and state:
                        try:
                            brokers.set_state(int(bid), state)
                            brokers.audit(int(bid), "admin", "broker." + op, ip=self.client_ip())
                        except brokers.BrokerError as err:
                            return self.send(409, str(err), "text/plain")
                    elif bid.isdigit() and op in ("api-off", "api-on"):
                        store.execute("UPDATE brokers SET api_off=%s WHERE id=%s", (int(op == "api-off"), int(bid)))
                        brokers.audit(int(bid), "admin", op.replace("-", "."), ip=self.client_ip())
                else:
                    service.new_page_token(self.form().get("member_id", ""))
                return self.send(303, "", extra={"Location": "/patreon/admin"})
            m = re.fullmatch(r"/p/([A-Za-z0-9_-]{43})", path)
            if m:
                return self.customer(m.group(1), self.form())
            self.send(404, "not found", "text/plain")
        except Exception:
            log.exception("POST %s failed", path)
            self.send(500, page_html("Error", "<h1>Something went wrong</h1><p>Please try again later.</p>"))

    # ---------- webhook
    def webhook(self):
        raw = self.body()
        secret = store.get_setting("webhook_secret")
        if not secret:
            return self.send(503, "webhook not configured", "text/plain")
        given = (self.headers.get("X-Patreon-Signature") or "").lower()
        ok = hmac.compare_digest(hmac.new(secret.encode(), raw, hashlib.md5).hexdigest(), given)
        event = self.headers.get("X-Patreon-Event", "")[:64]
        try:
            payload, member_id = service.parse_webhook(raw)
        except ValueError:
            return self.send(400, "bad json", "text/plain")
        event_id = service.record_event(event, member_id, ok, raw.decode("utf-8", "replace"))
        if not ok:
            log.warning("webhook %s with a bad signature (event %s)", event_id, event)
            return self.send(403, "bad signature", "text/plain")
        if member_id:
            service.jobs.put((event_id, event, member_id, payload))
        self.send(200, "ok", "text/plain")

    # ---------- Sign in with Patreon
    def oauth_callback(self):
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        clear = {"Set-Cookie": "mq_oauth=; Path=/patreon/oauth; Max-Age=0; HttpOnly; Secure; SameSite=Lax"}
        again = f"<p>{SIGN_IN}</p>"
        if q.get("error"):
            return self.send(200, info_page("Sign-in cancelled", "<p>You didn't allow the sign-in on Patreon. "
                                            "Nothing was shared with us.</p>" + again), extra=clear)
        state, cookie = (q.get("state") or [""])[0], self.cookie("mq_oauth")
        if not state or not cookie or not hmac.compare_digest(state, cookie):
            return self.send(400, info_page("Please sign in again", "<p>This sign-in link expired or was opened in "
                                            "another browser.</p>" + again), extra=clear)
        try:
            result = oauth.sign_in((q.get("code") or [""])[0][:200])
        except oauth.OAuthError as err:
            log.warning("sign-in with Patreon failed: %s", err)
            return self.send(502, info_page("Sign-in failed", "<p>Patreon didn't confirm the sign-in. Please try "
                                            "again.</p>" + again), extra=clear)
        if result["token"]:
            return self.send(303, "", extra=dict(clear, Location=f"{config.PUBLIC_BASE}/p/{result['token']}"))
        self.send(200, signed_in_page(result), extra=clear)

    # ---------- mail
    def unsubscribe(self, post):
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        m, s = (q.get("m") or [""])[0][:64], (q.get("s") or [""])[0][:64]
        if not mailer.unsubscribe_ok(m, s):
            return self.send(400, info_page("Link not valid", "<p>This unsubscribe link is not valid.</p>"))
        if post:   # our button, or a mail client's one-click unsubscribe (List-Unsubscribe-Post)
            self.body(4096)
            mailer.unsubscribe(m)
            return self.send(200, info_page("Unsubscribed", "<p>You won't get these mails from MaQiaTTo any more. "
                                            "Mails about a paid membership you start later still reach you.</p>"))
        self.send(200, info_page("Unsubscribe", "<p>Stop getting invitation mails from MaQiaTTo?</p>"
                                 f"<form method=post action='/patreon/unsubscribe?{e(urllib.parse.urlencode({'m': m, 's': s}))}'>"
                                 "<button type=submit class=btn>Unsubscribe</button></form>"))

    def admin_server(self, f):
        """Stop, start or delete a dedicated server, or record what exists (while set up by hand). -> error or None"""
        sid = f.get("server_id") or ""
        rows = store.query("SELECT broker_id FROM servers WHERE id=%s", (int(sid),)) if sid.isdigit() else []
        if not rows:
            return "no such server"
        op = f.get("op") or ""
        try:
            if op == "applied":
                servers.admin_applied(int(sid), (f.get("applied_state") or "").strip(), (f.get("ip") or "").strip(),
                                      (f.get("error") or "").strip())
                return None
            state = {"start": "active", "stop": "stopped", "delete": "deleted"}.get(op)
            if not state:
                return "unknown operation"
            servers.set_state(int(sid), state)
            brokers.audit(rows[0]["broker_id"], "admin", "server." + op, ip=self.client_ip())
        except brokers.BrokerError as err:
            return str(err)
        return None

    def admin_mail(self, f):
        """-> error text or None"""
        op = f.get("op")
        try:
            if op == "mode" and f.get("mode") in ("off", "test", "on"):
                if f["mode"] != "off" and not config.SES_SMTP_HOST:
                    return "SES_SMTP_HOST is not set in control/secrets.env."
                store.set_setting("mail_mode", f["mode"])
                log.info("mail mode set to %s", f["mode"])
            elif op == "testto":
                to = (f.get("to") or "").strip()
                if to and not EMAIL_RE.match(to):
                    return "Not an email address."
                store.set_setting("mail_test_to", to)
            elif op == "test" and f.get("kind") in mailer.KINDS:
                to = (f.get("to") or "").strip() or store.get_setting("mail_test_to", "")
                if not EMAIL_RE.match(to):
                    return "Give an address to send the test to."
                mailer.send_test(f["kind"], to)
            elif op == "campaign" and f.get("kind") in mailer.KINDS:
                mailer.campaign(f["kind"])
            else:
                return "Unknown request."
        except mailer.MailError as err:
            return f"Mail failed: {err}"
        return None

    # ---------- customer page
    def customer(self, token, form=None):
        rows = store.query("SELECT pg.*, p.* FROM pages pg JOIN patrons p USING (member_id) WHERE pg.token=%s",
                           (token,))
        if not rows:
            return self.send(404, page_html("Not found", "<h1>This link is not valid</h1>"
                                            "<p class=muted>It may have been replaced by a newer link. Sign in "
                                            "with Patreon to get to your page:</p>" + SIGN_IN))
        p = rows[0]
        store.execute("UPDATE pages SET last_viewed_at=UTC_TIMESTAMP() WHERE token=%s", (token,))
        tier = service.tiers().get(p["tier_id"]) if p["tier_id"] else None
        active = p["patron_status"] == "active_patron" and service.tenant_for(p["tier_id"])
        tenant = service.tenant_for(p["tier_id"]) or p["tenant"]
        perk_ok = service.perk_eligible(p)
        on_perk_tenant = tenant == service.PERK_TENANT

        def account_email():
            return ((p["perk_email"] if on_perk_tenant else None) or p["account_email"] or p["email"])

        email = account_email()
        found = accounts.lookup(tenant, email) if email else {"site": False, "broker_user": None}
        message = link_message = broker_error = broker_ok = ""
        action = (form or {}).get("action") or "create"
        plan = brokers.plan_for(p["tier_id"])
        broker = brokers.for_member(p["member_id"])

        manage = p["patron_status"] in service.PERK_STATUSES and not p["deleted"]
        new_token = api_error = None
        server_error = server_ok = ""
        if form is not None and action.startswith("server-"):
            server_error, server_ok = self.server_action(p, broker, manage, action, form)
            broker = brokers.for_member(p["member_id"])
        elif form is not None and action.startswith("broker-token-"):
            new_token, api_error = self.token_action(p, broker, manage, action, form)
        elif form is not None and action.startswith("broker-"):
            broker_error, broker_ok = self.broker_action(p, broker, plan, active, found, action, form)
            broker = brokers.for_member(p["member_id"])
        elif form is not None and action == "link" and perk_ok:
            link_message, linked = self.link_account(token, p["member_id"], form)
            if linked:
                p["perk_email"] = linked
                email = account_email()
                found = accounts.lookup(tenant, email)
        elif form is not None and action == "create" and active and not found["site"] and not plan:
            new_email = (form.get("email") or "").strip().lower()
            pw, pw2 = form.get("password") or "", form.get("password2") or ""
            if not EMAIL_RE.match(new_email) or len(new_email) > 200:
                message = "Please enter a valid email address."
            elif len(pw) < 8 or len(pw) > 128:
                message = "The password must be 8 to 128 characters long."
            elif pw != pw2:
                message = "The passwords do not match."
            else:
                try:
                    user = accounts.create(tenant, new_email, pw)
                    store.execute("UPDATE pages SET account_email=%s, account_created_at=UTC_TIMESTAMP(), "
                                  "tenant=%s WHERE token=%s", (new_email, tenant, token))
                    log.info("account created for member %s on %s", p["member_id"], tenant)
                    p["account_email"] = new_email
                    email, found = new_email, {"site": True, "broker_user": user}
                except accounts.AccountError as err:
                    site = config.TENANTS[tenant]["site"]
                    message = (f"An account with this email already exists on {site}. Log in there, or use "
                               f"'Forgot password' on its login page." if str(err) == "exists" else
                               "This broker username is already taken. Please contact us on Patreon.")

        # The "no prefix" perk on the public broker, for every paying patron with an account there.
        perk_user, has_perk = None, False
        if perk_ok:
            _, perk_user = service.perk_account(p)
            if perk_user:
                has_perk = perk_user.lower() in accounts.perks(service.PERK_TENANT)
                if not has_perk:  # e.g. the account was made after the last sync
                    service.sync_perks()
                    has_perk = perk_user.lower() in accounts.perks(service.PERK_TENANT)

        status = STATUS_TEXT.get(p["patron_status"], p["patron_status"])
        cls = {"Active": "ok", "Payment declined": "bad"}.get(status, "warn")
        name = (p["full_name"] or "").split(" ")[0]
        pill = f"<span class='pill brew'>{e(tier['title'])}</span>" if tier else ""
        who = f"<span class=who>Signed in with Patreon{' as ' + e(name) if name else ''}</span>"
        notices = ""
        if p["patron_status"] == "declined_patron":
            notices += msg("Your last Patreon payment was declined. Please update your payment method on Patreon "
                           "to keep your access.", "bad")
        elif p["patron_status"] == "former_patron":
            notices += msg("Your paid membership has ended.", "warn")
        notices += pledge_notice(p)
        body = []
        if broker and not broker["shared"]:
            body.append(server_head(broker, servers.for_broker(broker["id"]), notices, broker_error, broker_ok))
            body.append(server_block(broker, servers.for_broker(broker["id"]), p,
                                     manage and servers.has_server(p["tier_id"]), server_error, server_ok,
                                     form if server_error else None, action))
            body.append(logins_block(broker, brokers.logins(broker["id"]), manage))
            body.append(bridges_block(broker, manage, form if action == "broker-bridge-save" and broker_error else None))
            if api.has_api(p["tier_id"]):
                body.append(api_block(broker, p, manage, new_token, api_error))
            body.append(changes_block(broker))
        elif broker:
            body.append(broker_block(broker, brokers.logins(broker["id"]), broker_error, broker_ok, manage,
                                     brokers.has_names(p["tier_id"]),
                                     form if action == "broker-bridge-save" and broker_error else None, notices))
            if servers.has_server(p["tier_id"]) or servers.for_broker(broker["id"]):
                body.append(server_block(broker, servers.for_broker(broker["id"]), p,
                                         manage and servers.has_server(p["tier_id"]), server_error, server_ok,
                                         form if server_error else None, action))
            if api.has_api(p["tier_id"]):
                body.append(api_block(broker, p, manage, new_token, api_error))
            body.append(changes_block(broker))
        else:
            body.append(f"<div class=pagehead><div><h1>Hi {e(name or 'there')}</h1><p>Your MaQiaTTo membership"
                        f"</p></div><span class='status {cls}'>{e(status)}</span></div>" + notices)
            member = [("Tier", f"{e(tier['title'])}<br><small>{e(money(tier['amount_cents']))}/month</small>"
                       if tier else "-"), ("Membership", e(status))]
            if p["next_charge_date"] and p["patron_status"] == "active_patron":
                member.append(("Next billing", e(date(p["next_charge_date"]))))
            body.append(tiles(member))
            own = active and plan and not found["site"]
            card = ["<section class=card><h2>" + (("Your dedicated server" if servers.has_server(p["tier_id"])
                                                   else "Your private broker") if own else "Your broker account")
                    + "</h2>"]
            if found["site"] and found["broker_user"]:
                card.append(account_block(tenant, found["broker_user"], email, perk=on_perk_tenant and has_perk
                                          and perk_user.lower() == found["broker_user"].lower()))
            elif found["site"]:
                card.append(f"<p>You already have a website account. Log in at "
                            f"<a href='{e(config.TENANTS[tenant]['site'])}/login'>{e(config.TENANTS[tenant]['site'])}"
                            f"</a> to set up your broker login.</p>")
            elif active and plan:
                card.append(create_broker_form(broker_error, form if action == "broker-create" else None,
                                               brokers.has_names(p["tier_id"]), servers.has_server(p["tier_id"])))
            elif active:
                t = config.TENANTS[tenant]
                value = ((form or {}).get("email") if action == "create" else None) or p["email"] or ""
                card.append(
                    f"<p>Create your account on the <b>{e(t['label'])}</b> (<code>{e(t['broker_host'])}</code>). "
                    f"The email and password log you in to the website and to the broker.</p>"
                    + (msg(e(message), "bad") if message else "")
                    + "<form method=post><div class=fields>"
                    + field("email", "Email", f"<input id=email name=email type=email required maxlength=200 "
                            f"value='{e(value)}'>")
                    + field("password", "Password", "<input id=password name=password type=password required "
                            "minlength=8 maxlength=128 autocomplete=new-password>")
                    + field("password2", "Repeat password", "<input id=password2 name=password2 type=password "
                            "required minlength=8 maxlength=128 autocomplete=new-password>")
                    + "<button type=submit class=btn>Create my account</button></div></form>")
                if on_perk_tenant and perk_ok:
                    card.append("</section><section class=card>"
                                f"<h2>{perk_heading()}</h2>"
                                f"<p>Already have an account on {e(t['broker_host'])} under another email? Link it "
                                f"instead of creating a new one. Your membership lets it use topics without the "
                                f"email prefix.</p>"
                                + link_form(link_message, (form or {}).get("email") if action == "link" else ""))
            else:
                card.append("<p>Your membership is not active, so no new account can be created here.</p>")
            body.append("".join(card) + "</section>")
        if perk_ok and not on_perk_tenant:
            site = config.TENANTS[service.PERK_TENANT]["site"]
            body.append(f"<section class=card><h2>{perk_heading()}</h2>")
            if has_perk:
                body.append(f"<p class=ok>Your account <code>{e(perk_user)}</code> on {e(site[8:])} doesn't need "
                            f"the email prefix.</p><p>{PERK_TEXT}</p><p class=muted>Manage topics on your "
                            f"<a href='{e(site)}/configure'>dashboard</a> there.</p>")
            else:
                body.append(f"<p>Also use the free broker on {e(site[8:])}? Link your account there, and your "
                            f"membership lets it use topics without the email prefix.</p>"
                            + link_form(link_message, (form or {}).get("email") if action == "link" else ""))
            body.append("</section>")
        body.append("<p class=muted><small>This page's address is private: please don't share it. To come back "
                    "later, <a href='/patreon/login'>sign in with Patreon</a>.</small></p>")
        self.send(200, page_html("Your MaQiaTTo membership", "".join(body), main="", head=pill, right=who,
                                 foot="patron"))

    def server_action(self, p, broker, manage, action, form):
        """-> (error message, success message) for the dedicated server card. Written to the audit log."""
        if not broker or not manage or not servers.has_server(p["tier_id"]):
            return "Your server can't be changed right now.", ""
        ip = self.client_ip()
        try:
            if action == "server-request":
                servers.request(broker, p["tier_id"], form)
                s = servers.for_broker(broker["id"])
                brokers.audit(broker["id"], "page", "server.request", s["region"], ip=ip)
                return "", ("Your server is requested. " + ("It is usually ready within 15 minutes." if
                            servers.automated() else "We set it up within 1 business day and message you on Patreon."))
            s = servers.for_broker(broker["id"])
            if not s:
                return "You have no server yet.", ""
            if action == "server-change":
                changed = servers.change(s, form)
                if not changed:
                    return "", "Nothing changed."
                brokers.audit(broker["id"], "page", "server.change", ", ".join(changed)[:255], ip=ip)
                return "", ("Saved. " + ("Your server moves to its new location; this takes a few minutes, and its IP "
                                         "address changes." if "region" in changed else
                                         "Your server applies the change within a few minutes."))
            if action == "server-topics":
                user = (form.get("username") or "").strip()
                rules = servers.set_topics(broker["id"], user, form.get("s_topics") or "")
                brokers.audit(broker["id"], "page", "server.topics", f"{user}: {len(rules or [])} rules", ip=ip)
                return "", (f"Topic permissions of {user} saved. They apply on your server within a few minutes."
                            if s["applied_state"] == "running" else
                            f"Topic permissions of {user} saved. They apply once your server runs.")
        except brokers.BrokerError as err:
            brokers.audit(broker["id"], "page", "server.refused", action[7:], str(err), ip=ip)
            return str(err), ""
        return "Unknown action.", ""

    def token_action(self, p, broker, manage, action, form):
        """-> (new token or None, error or None)"""
        if not broker or not manage or not api.has_api(p["tier_id"]):
            return None, "API tokens can't be changed right now."
        ip = self.client_ip()
        try:
            if action == "broker-token-create":
                scopes = ["read"] + [s for s in ("logins", "bridges") if form.get(f"scope_{s}") == "1"]
                raw = api.create_token(broker["id"], form.get("token_name"), scopes, form.get("token_days") or "90")
                brokers.audit(broker["id"], "page", "token.create", (form.get("token_name") or "token")[:40], ip=ip)
                return raw, None
            if action == "broker-token-revoke":
                tid = form.get("token_id") or ""
                api.revoke_token(broker["id"], int(tid) if tid.isdigit() else 0)
                brokers.audit(broker["id"], "page", "token.revoke", f"#{tid}", ip=ip)
                return None, None
        except brokers.BrokerError as err:
            return None, str(err)
        return None, "Unknown action."

    def broker_action(self, p, broker, plan, active, found, action, form):
        """-> (error message, success message). Every change is written to the audit log; bridge
        attempts are recorded even when refused."""
        user = (form.get("username") or "").strip()
        pw, pw2 = form.get("password") or "", form.get("password2") or ""
        ip = self.client_ip()
        bridge_target = ""
        try:
            if action in ("broker-create", "broker-setup-server") and broker:
                # The browser sent the form again (a refresh after creating): nothing to do.
                return "", ("Your server is set up." if not broker["shared"] else "Your broker is set up.")
            if action == "broker-create":
                if broker or not (active and plan) or found["site"]:
                    return "A broker can't be created from this page.", ""
                if pw != pw2:
                    return "The passwords do not match.", ""
                bid = brokers.create(p["member_id"], p["tier_id"], user, pw, form.get("name"))
                brokers.audit(bid, "page", "broker.create", user, ip=ip)
                return "", "Your broker is being set up. It will be ready in a few seconds."
            if action == "broker-setup-server":
                if broker or not (active and plan) or not servers.has_server(p["tier_id"]):
                    return "A server can't be set up from this page.", ""
                if pw != pw2:
                    return "The passwords do not match.", ""
                name = (form.get("name") or "").strip().lower()
                if not name:
                    return "Your server needs its own address. Please choose a name.", ""
                servers.parse_settings(form)   # check everything before anything is recorded
                bid = brokers.create(p["member_id"], p["tier_id"], user, pw, name, shared=False)
                try:
                    servers.request(brokers.for_member(p["member_id"]), p["tier_id"], dict(form, s_agree="1"))
                except Exception:
                    store.execute("DELETE FROM broker_users WHERE broker_id=%s", (bid,))
                    store.execute("DELETE FROM brokers WHERE id=%s", (bid,))
                    raise
                brokers.audit(bid, "page", "broker.create", user, ip=ip)
                brokers.audit(bid, "page", "server.request", form.get("s_region"), ip=ip)
                return "", ("Your server is being set up. " + ("It is usually ready within 15 minutes." if
                            servers.automated() else "We set it up within 1 business day and message you on Patreon."))
            if not broker or p["patron_status"] not in service.PERK_STATUSES or p["deleted"]:
                return "Your broker can't be changed right now.", ""
            if action == "broker-name":
                new_name = (form.get("name") or "").strip().lower()
                if new_name == broker["name"]:
                    return "", f"{brokers.fqdn(new_name)} is already your address."
                brokers.set_name(broker, p["tier_id"], new_name)
                brokers.audit(broker["id"], "page", "broker.name", new_name, ip=ip)
                return "", f"Your address {brokers.fqdn(new_name)} is being set up. It usually takes a few minutes."
            if action == "broker-add":
                brokers.add_login(broker["id"], user, pw)
                brokers.audit(broker["id"], "page", "login.add", user, ip=ip)
                return "", f"Login {user} added. It works in a few seconds."
            if action == "broker-password":
                brokers.set_password(broker["id"], user, pw)
                brokers.audit(broker["id"], "page", "login.password", user, ip=ip)
                return "", f"Password of {user} changed. The new one works in a few seconds."
            if action == "broker-remove":
                brokers.remove_login(broker["id"], user)
                brokers.audit(broker["id"], "page", "login.remove", user, ip=ip)
                return "", f"Login {user} removed. It stops working in a few seconds."
            if action == "broker-bridge-save":
                editing = (form.get("bridge_id") or "").isdigit()
                bridge_target = (f"{(form.get('b_host') or '').strip().lower()[:200]}:"
                                 f"{(form.get('b_port') or '').strip()[:5]}")
                bid = brokers.save_bridge(broker, form)
                brokers.audit(broker["id"], "page", "bridge.change" if editing else "bridge.add",
                              f"#{bid} {bridge_target}", ip=ip)
                return "", ("Bridge saved. Your broker restarts with it in a few seconds; the bridge's status "
                            "shows here within a minute.")
            if action == "broker-bridge-remove":
                bid = form.get("bridge_id") or ""
                old = next((x for x in brokers.bridges(broker["id"]) if str(x["id"]) == bid), None)
                bridge_target = f"#{bid} {old['host']}:{old['port']}" if old else f"#{bid}"
                brokers.remove_bridge(broker["id"], int(bid) if bid.isdigit() else 0)
                brokers.audit(broker["id"], "page", "bridge.remove", bridge_target, ip=ip)
                return "", "Bridge removed. Your broker restarts without it in a few seconds."
        except brokers.BrokerError as err:
            if action.startswith("broker-bridge-"):
                brokers.audit(broker["id"], "page", "bridge.refused", bridge_target or None, str(err), ip=ip)
            return str(err), ""
        return "Unknown action.", ""

    def link_account(self, token, member_id, form):
        """-> (message, linked email or None)"""
        if link_blocked(token):
            return "Too many attempts. Please try again in 15 minutes.", None
        link_email = (form.get("email") or "").strip().lower()
        pw = form.get("password") or ""
        if not EMAIL_RE.match(link_email) or len(link_email) > 200 or not pw or len(pw) > 128:
            return "Please enter the email and password of your account there.", None
        try:
            accounts.verify(service.PERK_TENANT, link_email, pw)
        except accounts.AccountError as err:
            if str(err) == "no-broker-user":
                return ("This account has no broker login yet. Log in there and open the Broker "
                        "Configuration page once, then try again."), None
            link_failed(token)
            return "The email or password is not correct.", None
        store.execute("UPDATE pages SET perk_email=%s, perk_linked_at=UTC_TIMESTAMP() WHERE token=%s",
                      (link_email, token))
        service.sync_perks()
        log.info("member %s linked an account on %s", member_id, service.PERK_TENANT)
        return "", link_email

    # ---------- admin
    def admin_page(self):
        known = service.tiers()
        perks = accounts.perks(service.PERK_TENANT)
        rows = store.query(
            "SELECT p.*, pg.token, pg.tenant AS page_tenant, pg.last_viewed_at, pg.account_email, "
            "pg.account_created_at, pg.perk_email, pg.perk_linked_at FROM patrons p LEFT JOIN pages pg USING (member_id) "
            "WHERE p.deleted=0 AND (p.patron_status IN ('active_patron','declined_patron') OR pg.token IS NOT NULL) "
            "ORDER BY FIELD(p.patron_status,'active_patron','declined_patron','former_patron'), "
            "p.entitled_cents DESC, p.pledge_start")
        try:
            hooks = patreon.webhooks()
            hook = next((w["attributes"] for w in hooks if w["id"] == store.get_setting("webhook_id")), None)
            hook_text = ("not registered" if not hook else
                         f"{'PAUSED' if hook.get('paused') else 'active'}, "
                         f"{hook.get('num_consecutive_times_failed') or 0} failures in a row, "
                         f"last attempt {e(hook.get('last_attempted_at') or 'never')}")
        except Exception as err:
            hook_text = f"could not check ({e(err)})"
        counts = store.query("SELECT patron_status s, COUNT(*) n FROM patrons WHERE deleted=0 GROUP BY 1")
        n = {c["s"]: c["n"] for c in counts}
        n_brokers = store.query("SELECT COUNT(*) n FROM brokers WHERE state<>'deleted'")[0]["n"]
        big = lambda v: f"<span class=big>{v}</span>"  # noqa: E731
        out = ["<div class=pagehead><h1>MaQiaTTo patrons</h1><form method=post action=/patreon/admin/sync>"
               "<button class='btn sm secondary'>Sync now</button></form></div>",
               tiles([("Paying", big(n.get("active_patron", 0))), ("Payment declined", big(n.get("declined_patron", 0))),
                      ("Free followers", big(n.get(None, 0))), ("Former", big(n.get("former_patron", 0))),
                      ("Private brokers", big(n_brokers))]),
               f"<p class=muted>Last full sync: {e(store.get_setting('last_sync', 'never'))} &middot; "
               f"Webhook: {hook_text}</p>",
               "<section class=card><h2>Paying patrons and their pages</h2><div class=tablebox><table>"
               "<tr><th>Patron</th><th>Tier now</th><th>Next period</th><th>Status</th><th>Accounts</th>"
               "<th>Private page</th></tr>"]
        for r in rows:
            tier = known.get(r["tier_id"]) or {}
            nxt = ""
            if r["patron_status"] == "active_patron" and (r["ending"] or (r["next_tier_id"]
                                                                       and r["next_tier_id"] != r["tier_id"])):
                t2 = known.get(r["next_tier_id"]) or {}
                nxt = ("<span class=bad>ends</span>" if r["ending"] else
                       f"<span class=warn>{e(t2.get('title', r['next_tier_id']))}</span>")
                nxt += f"<br><span class=muted>{e(date(r['next_charge_date']))}</span>"
            acc = []
            for tenant in config.TENANTS:
                try:
                    f = accounts.lookup(tenant, (r["perk_email"] if tenant == service.PERK_TENANT else None)
                                        or r["account_email"] or r["email"])
                except Exception:
                    f = {"site": False, "broker_user": None}
                if f["site"] or f["broker_user"]:
                    perk = (tenant == service.PERK_TENANT and f["broker_user"]
                            and f["broker_user"].lower() in perks)
                    acc.append(f"{e(tenant)}: {'site' if f['site'] else ''}{' + broker' if f['broker_user'] else ''}"
                               f"{' + <span class=ok>no prefix</span>' if perk else ''}")
            if r["perk_linked_at"]:
                acc.append(f"<span class=muted>linked {e(date(r['perk_linked_at']))}</span>")
            page = "-"
            if r["token"]:
                url = f"{config.PUBLIC_BASE}/p/{r['token']}"
                state = ("account created " + date(r["account_created_at"]) if r["account_created_at"] else
                         "opened " + date(r["last_viewed_at"]) if r["last_viewed_at"] else "not opened yet")
                page = (f"<input class=link type=text readonly value='{e(url)}' data-select>"
                        f"<br><span class=muted>{e(r['page_tenant'])} &middot; {e(state)}</span>"
                        f"<form method=post action=/patreon/admin/newlink "
                        f"onsubmit=\"return confirm('Replace this link? The old one stops working.')\">"
                        f"<input type=hidden name=member_id value='{e(r['member_id'])}'>"
                        f"<button class='btn sm secondary'>New link</button></form>")
            status = STATUS_TEXT.get(r["patron_status"], r["patron_status"])
            out.append(
                f"<tr><td>{e(r['full_name'])}<br><span class=muted>{e(r['email'])}</span><br>"
                f"<span class=muted>since {e(date(r['pledge_start']))}</span></td>"
                f"<td>{e(tier.get('title', '-'))}<br><span class=muted>{e(money(r['entitled_cents']))}</span></td>"
                f"<td>{nxt}</td><td>{e(status)}<br><span class=muted>{e(r['last_charge_status'])} "
                f"{e(date(r['last_charge_date']))}</span></td><td>{'<br>'.join(acc) or '-'}</td><td>{page}</td></tr>")
        out.append("</table></div></section>")
        out.append(_admin_brokers(known))
        out.append(_admin_servers(known))
        out.append(_admin_mail())
        events = store.query("SELECT ev.received_at, ev.event, ev.signature_ok, ev.processed, p.full_name "
                             "FROM events ev LEFT JOIN patrons p USING (member_id) ORDER BY ev.id DESC LIMIT 15")
        out.append("<section class=card><h2>Latest Patreon notifications</h2><div class=tablebox><table>"
                   "<tr><th>Received (UTC)</th><th>Event</th><th>Patron</th><th>Signature</th><th>Processed</th></tr>")
        for ev in events:
            out.append(f"<tr><td>{e(ev['received_at'])}</td><td>{e(ev['event'])}</td><td>{e(ev['full_name'])}</td>"
                       f"<td>{'ok' if ev['signature_ok'] else '<span class=bad>bad</span>'}</td>"
                       f"<td>{'yes' if ev['processed'] else 'no'}</td></tr>")
        out.append("</table></div></section>")
        return page_html("MaQiaTTo patrons", "".join(out), wide=True, head="<span class='pill accent'>Admin</span>")


def _admin_brokers(known):
    rows = store.query("SELECT b.*, p.full_name, p.patron_status, p.tier_id FROM brokers b "
                       "LEFT JOIN patrons p USING (member_id) ORDER BY b.id")
    n_logins = {r["broker_id"]: r["n"] for r in
                store.query("SELECT broker_id, COUNT(*) n FROM broker_users GROUP BY broker_id")}
    out = ["<section class=card><h2>Private brokers</h2>"
           f"<p class=muted>Containers mqc-&lt;n&gt; on {e(config.PRIVATE_HOST)}, applied by the host seconds after a "
           "change (maqiatto-brokers-now) and checked every minute (maqctl brokers-apply). Nothing is stopped "
           "automatically: stop brokers of ended memberships here. <i>API off</i> refuses a broker's tokens at once "
           "(the patron keeps the page).</p>"]
    if not rows:
        return "".join(out) + "<p>None yet.</p></section>"
    out.append("<div class=tablebox><table><tr><th>#</th><th>Patron</th><th>Name</th><th>Ports</th><th>Limits</th><th>Wanted</th>"
               "<th>On the host</th><th>Logins</th><th></th></tr>")
    for b in rows:
        ports = config.broker_ports(b["id"])
        tier = (known.get(b["tier_id"]) or {}).get("title", "-")
        host = (f"{e(b['applied_state'] or 'not yet')} (v{e(b['applied_version'])}/{e(b['version'])})"
                f"<br><span class=muted>{e(b['applied_at'] or '')}</span>"
                + (f"<br><span class=bad>{e(b['apply_error'])}</span>" if b["apply_error"] else ""))
        ops = {"active": [("stop", "Stop")], "stopped": [("start", "Start"), ("delete", "Delete")]}.get(b["state"], [])
        if b["state"] != "deleted":
            ops = ops + [("api-on", "API on") if b["api_off"] else ("api-off", "API off")]
        buttons = "".join(
            f"<form method=post action=/patreon/admin/broker style='display:inline'"
            + (" onsubmit=\"return confirm('Delete this broker and its stored messages?')\"" if op == "delete" else "")
            + f"><input type=hidden name=broker_id value='{b['id']}'><input type=hidden name=op value='{op}'>"
            f"<button class='btn sm secondary'>{label}</button></form> " for op, label in ops)
        out.append(f"<tr><td>{b['id']}</td><td>{e(b['full_name'])}<br><span class=muted>{e(tier)} &middot; "
                   f"{e(STATUS_TEXT.get(b['patron_status'], b['patron_status']))}</span></td>"
                   f"<td>{e(brokers.fqdn(b['name'])) if b['name'] else '-'}"
                   + (f"<br><span class=warn>certificate pending</span>" if b["name"] and b["name_applied"] != b["name"] else "")
                   + f"</td><td>{f'{min(ports.values())}-{max(ports.values())}' if b['shared'] else 'server only'}</td><td>{e(b['max_conn'])} conn, "
                   f"{e(b['mem_mb'])} MB</td><td>{e(b['state'])}</td><td>{host}</td>"
                   f"<td>{n_logins.get(b['id'], 0)}</td><td>{buttons}</td></tr>")
    return "".join(out) + "</table></div></section>"


def _admin_servers(known):
    rows = store.query("SELECT s.*, b.name, b.member_id, p.full_name, p.patron_status, p.tier_id FROM servers s "
                       "JOIN brokers b ON b.id=s.broker_id LEFT JOIN patrons p ON p.member_id=b.member_id "
                       "WHERE s.state <> 'deleted' OR s.applied_state IS NULL OR s.applied_state <> 'deleted' "
                       "ORDER BY s.id")
    how = ("scripts/servers.py applies them" if servers.automated() else
           "set up by hand for now: run <code>maqctl servers plan</code> on the host for the exact settings and "
           "cloud-init, create the server, then record it here")
    out = [f"<section class=card><h2>Dedicated servers</h2><p class=muted>Requests from tiers in SERVER_TIERS; {how}. "
           f"When a membership no longer includes a server, it is deleted after {servers.DELETE_AFTER_DAYS} days with "
           f"a final snapshot kept {servers.KEEP_SNAPSHOT_DAYS} more; a patron back by then gets it restored from "
           f"the snapshot. Stop doesn't save money: Lightsail bills stopped servers.</p>"]
    if not rows:
        return "".join(out) + "<p>None yet.</p></section>"
    regions = servers.region_names()
    out.append("<div class=tablebox><table><tr><th>#</th><th>Patron</th><th>Address</th><th>Location / size</th>"
               "<th>Listeners</th><th>Settings</th><th>Wanted</th><th>Exists</th><th></th></tr>")
    for r in rows:
        r["allow"] = [x for x in (r["allow_from"] or "").split(",") if x]
        tier = (known.get(r["tier_id"]) or {}).get("title", "-")
        ls = ", ".join(f"{k} {v}" for k, v in servers.ports(r).items() if v) or "443 only"
        settings = (f"{r['message_mb']} MB, queue {r['queued_messages']}, retain {'on' if r['retain'] else 'off'}, "
                    f"snapshot {r['snapshot_hour']:02d}:00<br><span class=muted>from: "
                    f"{e(', '.join(r['allow'])) if r['allow'] else 'anyone'}</span>")
        exists = (f"{e(r['applied_state'] or 'nothing yet')} (v{e(r['applied_version'])}/{e(r['version'])})"
                  + (f"<br>{e(r['public_ip'])} in {e(r['applied_region'])}" if r["public_ip"] else "")
                  + (f"<br><span class=bad>{e(r['apply_error'])}</span>" if r["apply_error"] else ""))
        dates = servers.lapse_dates(r)
        if r["state"] == "deleted" and r["keep_snapshot_until"]:
            wanted_note = (f"<br><span class=muted>take a final snapshot first; keep it until "
                           f"{r['keep_snapshot_until']:%d %b %Y}</span>")
        elif servers.restoring(r):
            wanted_note = (f"<br><span class=warn>patron is back: create it from its final snapshot (kept until "
                           f"{r['keep_snapshot_until']:%d %b %Y})</span>")
        elif dates:
            wanted_note = (f"<br><span class=bad>membership ended {r['lapsed_at']:%d %b}: deleted {dates[0]:%d %b}"
                           f"</span>")
        else:
            wanted_note = ""
        ops = {"active": [("stop", "Stop")], "stopped": [("start", "Start"), ("delete", "Delete")]}.get(r["state"], [])
        buttons = "".join(
            f"<form method=post action=/patreon/admin/server style='display:inline'"
            + (" onsubmit=\"return confirm('Delete this server? Take a final snapshot first; keep it 30 days.')\"" if op == "delete" else "")
            + f"><input type=hidden name=server_id value='{r['id']}'><input type=hidden name=op value='{op}'>"
            f"<button class='btn sm secondary'>{label}</button></form> " for op, label in ops)
        if not servers.automated():
            states = "".join(f"<option{' selected' if st == (r['applied_state'] or '') else ''}>{st}</option>"
                             for st in ("", "creating", "running", "moving", "stopped", "deleting", "deleted", "error"))
            buttons += (f"<details><summary>Record</summary><form method=post action=/patreon/admin/server class=stack>"
                        f"<input type=hidden name=server_id value='{r['id']}'><input type=hidden name=op value=applied>"
                        f"<select name=applied_state>{states}</select><input type=text name=ip placeholder='public IP' "
                        f"value='{e(r['public_ip'] or '')}'><input type=text name=error placeholder='error (optional)'>"
                        f"<button class='btn sm'>Save</button></form></details>")
        out.append(f"<tr><td>{r['id']}</td><td>{e(r['full_name'])}<br><span class=muted>{e(tier)} &middot; "
                   f"{e(STATUS_TEXT.get(r['patron_status'], r['patron_status']))} &middot; broker {r['broker_id']}"
                   f"</span></td><td>{e(servers.fqdn(r['name'])) if r['name'] else '-'}</td>"
                   f"<td>{e(regions.get(r['region'], r['region']))}<br><span class=muted>{e(r['size'])}</span></td>"
                   f"<td>{e(ls)}</td><td>{settings}</td><td>{e(r['state'])}{wanted_note}</td><td>{exists}</td><td>{buttons}</td></tr>")
    return "".join(out) + "</table></div></section>"


KIND_TEXT = {"welcome_paid": "Welcome (tiers above $3.30): how to set up their broker",
             "thanks_benefits": "Thank you ($3.30 tier) + what higher tiers add",
             "invite_free": "Invitation to free followers"}


def _admin_mail():
    mode = mailer.mode()
    counts = {}
    for r in mailer.counts():
        counts.setdefault(r["kind"], {})[r["status"]] = r["n"]
    optouts = store.query("SELECT COUNT(*) n FROM mail_optout")[0]["n"]
    test_to = store.get_setting("mail_test_to", "")

    def post(fields, label, confirm=None, cls="btn sm secondary"):
        hidden = "".join(f"<input type=hidden name={k} value='{e(v)}'>" for k, v in fields.items())
        conf = f" onsubmit=\"return confirm('{e(confirm)}')\"" if confirm else ""
        return (f"<form method=post action=/patreon/admin/mail style='display:inline'{conf}>{hidden}"
                f"<button class='{cls}'>{e(label)}</button></form> ")

    out = ["<section class=card><h2>Mail (Amazon SES)</h2>",
           f"<p>SMTP: {'<span class=ok>' + e(config.SES_SMTP_HOST) + '</span>' if config.SES_SMTP_HOST else '<span class=bad>not set</span>'}"
           f" &middot; From: <code>{e(config.MAIL_FROM)}</code> &middot; Unsubscribed: {optouts} &middot; "
           f"Existing members recorded on {e(store.get_setting('mail_baseline_at', '-'))}</p>",
           f"<p>Mode: <b class={'ok' if mode == 'on' else 'warn'}>{e(mode)}</b> &nbsp;"
           + post({"op": "mode", "mode": "off"}, "Off")
           + post({"op": "mode", "mode": "test"}, "Test (all mail to the test address)")
           + post({"op": "mode", "mode": "on"}, "On (mail members)", "Send mails to members from now on?")
           + "</p>"
           "<form method=post action=/patreon/admin/mail class=inline style='max-width:520px'>"
           "<input type=hidden name=op value=testto><input name=to type=email placeholder='test address' "
           f"value='{e(test_to)}'><button class='btn sm secondary'>Save test address</button></form>",
           "<div class=tablebox><table><tr><th>Mail</th><th>Sent</th><th>Test</th><th>Failed</th><th>Skipped</th>"
           "<th>Existing members</th><th></th></tr>"]
    for kind in mailer.KINDS:
        c = counts.get(kind, {})
        size = mailer.campaign_size(kind) if c.get("baseline") else 0
        actions = post({"op": "test", "kind": kind, "to": test_to}, "Send me a sample") if test_to else ""
        if size and mode != "off":
            actions += post({"op": "campaign", "kind": kind}, f"Send to {size} existing",
                            f"Send this mail to {size} existing members now?" + (" (TEST mode: they go to the test "
                                                                                  "address)" if mode == "test" else ""))
        out.append(f"<tr><td>{e(KIND_TEXT[kind])}</td><td>{c.get('sent', 0)}</td><td>{c.get('test', 0)}</td>"
                   f"<td>{c.get('failed', 0)}</td><td>{c.get('skipped', 0)}</td><td>{c.get('baseline', 0)}</td>"
                   f"<td>{actions}</td></tr>")
    out.append("</table></div><p class=muted>New members get their mail automatically while mail is on (once per "
               "kind). Existing members get nothing unless you send it here; existing free followers are never "
               "invited. The invitations carry a one-click unsubscribe.</p></section>")
    return "".join(out)


def api_docs_page():
    base = e(config.API_BASE)
    rows = [("GET", "/v1/token", "any", "This token: name, scopes, expiry"),
            ("GET", "/v1/broker", "read", "Status, host, ports, limits, connected clients, version (ETag)"),
            ("GET", "/v1/broker/logins", "read", "[{username}]"),
            ("POST", "/v1/broker/logins", "logins", "{username, password} &rarr; 201"),
            ("PUT", "/v1/broker/logins/{username}/password", "logins", "{password} &rarr; 202"),
            ("DELETE", "/v1/broker/logins/{username}", "logins", "&rarr; 202 (409 for the last login)"),
            ("GET", "/v1/broker/bridges", "read", "Bridges with their status"),
            ("GET", "/v1/broker/bridges/{id}", "read", "One bridge"),
            ("POST", "/v1/broker/bridges", "bridges", "A bridge (below) &rarr; 201 with its id"),
            ("PUT", "/v1/broker/bridges/{id}", "bridges", "Fields to change; others are kept &rarr; 202"),
            ("DELETE", "/v1/broker/bridges/{id}", "bridges", "&rarr; 202"),
            ("GET", "/v1/audit?limit=100", "read", "Recent changes from your page and the API")]
    table = "".join(f"<tr><td><code>{m}</code></td><td><code>{p}</code></td><td>{s}</td><td>{d}</td></tr>"
                    for m, p, s, d in rows)
    body = f"""<h1>MaQiaTTo API</h1><p class=lead>For patrons with a private broker. Base URL: <code>{base}/v1/</code></p>
<section class=card><h2>Authentication</h2><p>Make a token on your MaQiaTTo page (<a href='{e(config.PUBLIC_BASE)}/patreon/login'>sign in
with Patreon</a>), and send it with every request:</p><pre>curl -H "Authorization: Bearer mqa_..." {base}/v1/broker</pre>
<p>A token belongs to one broker and has scopes: <b>read</b> (always), <b>logins</b>, <b>bridges</b>. Revoke it on your page
at any time. HTTPS only; plain HTTP is refused. Keep tokens on your servers: the API doesn't answer browsers on other sites
(no CORS).</p></section>
<section class=card><h2>Endpoints</h2><div class=tablebox><table><tr><th>Method</th><th>Path</th><th>Scope</th><th>Body &rarr; answer</th></tr>
{table}</table></div></section>
<section class=card><h2>Examples</h2><pre>curl -X POST {base}/v1/broker/logins -H "Authorization: Bearer $TOKEN" \\
  -H "Content-Type: application/json" -d '{{"username": "sensor-12", "password": "a long secret"}}'

curl -X POST {base}/v1/broker/bridges -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{{
  "label": "cloud", "host": "broker.example.com", "port": 8883, "tls": true,
  "username": "site1", "password": "secret", "permission": true,
  "topics": [{{"dir": "out", "topic": "sensors/#", "qos": 1, "remote": "site1/"}},
             {{"dir": "in", "topic": "commands/#", "qos": 1, "local": "cloud/"}}]}}'</pre>
<p>Bridge fields: <code>host</code>, <code>port</code>, <code>topics</code> (required when adding), <code>label</code>,
<code>tls</code> (default true), <code>username</code>, <code>password</code>, <code>client_id</code>, <code>ca</code>,
<code>cert</code>, <code>key</code> (PEM), <code>clear_certificates</code>. Each topic: <code>dir</code> (out or in),
<code>topic</code>, <code>qos</code>, <code>local</code> and <code>remote</code> prefixes. Every bridge request needs
<code>"permission": true</code>: you own the other broker or have permission to connect to it
(<a href='{e(config.PUBLIC_BASE)}/patreon/terms'>Terms of Use</a>).</p></section>
<section class=card><h2>Answers</h2><ul>
<li>JSON. Errors: <code>{{"error": {{"code": "...", "message": "..."}}}}</code> with the HTTP status (400 invalid, 401 token,
403 scope or plan, 404, 409 conflict or limit, 412 version, 415 not JSON, 429 too many requests: see <code>Retry-After</code>,
503 the API is paused for maintenance). 20 failed authentications from one IP block it for 10 minutes.</li>
<li>Changes answer <b>202</b> with the broker's new <code>version</code>. They apply within seconds: poll
<code>GET /v1/broker</code> until <code>applied_version</code> equals it.</li>
<li><code>GET /v1/broker</code> sends <code>ETag: "&lt;version&gt;"</code>; send <code>If-Match</code> with a change to make
sure nobody changed the broker in between (412 otherwise).</li>
<li>Passwords, keys and certificates are never sent back.</li>
<li>Limits depend on your tier and are shown on your page and in <code>GET /v1/broker</code>. They count all of a
broker's tokens together.</li>
<li>Using the API means accepting the <a href='{e(config.PUBLIC_BASE)}/patreon/terms'>Terms of Use</a>.</li></ul></section>"""
    return page_html("MaQiaTTo API", body)


def serve():
    httpd = ThreadingHTTPServer(("0.0.0.0", config.LISTEN_PORT), Handler)
    log.info("listening on :%d", config.LISTEN_PORT)
    httpd.serve_forever()
