"""Social images for MaQiaTTo (Rising steam logo). Writes src/*.html and the SVG marks next to this file;
render the PNGs with render.sh. Fonts come from app/public/fonts."""
import os
out = os.path.dirname(os.path.abspath(__file__))
src = os.path.join(out, "src")
os.makedirs(src, exist_ok=True)
PAL = {"light": dict(bg="#F6F7F9", card="#FFFFFF", ink="#0F172A", muted="#475569", accent="#1A64C8", brew="#8F4E12", soft="#E3EEFB", brewsoft="#F7ECE0", line="#E2E8F0"),
       "dark":  dict(bg="#0B0F14", card="#121821", ink="#E6EAF0", muted="#9AA6B5", accent="#5AA9FF", brew="#F0B27A", soft="#122640", brewsoft="#2A1C10", line="#263142")}
def mark(p, size, vb="2.45 0.5 28 28"):
    return (f"<svg xmlns='http://www.w3.org/2000/svg' width='{size}' height='{size}' viewBox='{vb}'>"
            f"<path d='M7 16.5h15v4.5a6.5 6.5 0 0 1-6.5 6.5h-2A6.5 6.5 0 0 1 7 21z' fill='{p['brew']}'/>"
            f"<path d='M21 18h2.6a2.9 2.9 0 0 1 0 5.8H20.7' fill='none' stroke='{p['brew']}' stroke-width='2.2'/>"
            f"<path d='M14.5 14C14.5 10.5 8.5 10.5 8.5 7M14.5 14c-1.8-2.4 1.8-4.6 0-8.4M14.5 14C14.5 10.5 20.5 10.5 20.5 7' fill='none' stroke='{p['accent']}' stroke-width='2' stroke-linecap='round'/>"
            f"<circle cx='8.5' cy='5' r='2.1' fill='{p['accent']}'/><circle cx='14.5' cy='3.6' r='2.1' fill='{p['accent']}'/><circle cx='20.5' cy='5' r='2.1' fill='{p['accent']}'/></svg>")
FONTS = ("@font-face{font-family:Inter;font-weight:400 700;src:url(../../app/public/fonts/inter-latin.woff2) format('woff2')}"
         "@font-face{font-family:'Space Grotesk';font-weight:500 700;src:url(../../app/public/fonts/space-grotesk-latin.woff2) format('woff2')}")
def page(name, w, h, body, p, extra=""):
    html = (f"<!doctype html><html><head><meta charset=utf-8><style>{FONTS}html,body{{margin:0;width:{w}px;height:{h}px;overflow:hidden}}"
            f"body{{background:{p['bg']};font-family:Inter,sans-serif;color:{p['ink']};display:flex;align-items:center;justify-content:center;position:relative}}{extra}</style></head>"
            f"<body>{body}</body></html>")
    open(os.path.join(src, name + ".html"), "w", encoding="utf-8").write(html)
jobs = []
for mode, p in PAL.items():
    # Profile picture: mark centred, safe inside a circle crop.
    page(f"avatar-{mode}", 1024, 1024, mark(p, 640), p, f"body{{background:{p['card'] if mode=='light' else p['bg']}}}")
    jobs.append((f"avatar-{mode}", 1024, 1024))
    # Banners: content kept in the middle (Twitter puts the profile picture over the bottom left).
    for name, w, h, ms, ws, ts in (("twitter-header", 1500, 500, 150, 92, 26), ("patreon-cover", 1600, 400, 128, 80, 24)):
        dots = "".join(f"<i style='left:{x}%;top:{y}%'></i>" for x, y in ((5,25),(11,72),(16,14),(85,20),(90,68),(95,42),(77,86),(24,88)))
        body = (f"<div class=glow></div><div class=dots>{dots}</div><div class=g>{mark(p, ms)}<div><div class=wm>MaQiaTTo</div>"
                f"<div class=tl>A free MQTT broker, online and ready for your devices.</div>"
                f"<div class=pills><span>MQTT</span><span>TLS</span><span>WebSocket</span><span class=b>Private brokers for patrons</span></div></div></div>")
        css = (f".g{{display:flex;align-items:center;gap:{int(ms*0.22)}px;position:relative}}"
               f".wm{{font:700 {ws}px/1 'Space Grotesk',sans-serif;letter-spacing:-1px}}"
               f".tl{{margin-top:12px;font-size:{ts}px;color:{p['muted']}}}"
               f".pills{{margin-top:18px;display:flex;gap:10px}}.pills span{{padding:6px 14px;border-radius:999px;background:{p['soft']};color:{p['accent']};font-weight:600;font-size:{ts-8}px}}"
               f".pills span.b{{background:{p['brewsoft']};color:{p['brew']}}}"
               f".glow{{position:absolute;inset:0;background:radial-gradient(ellipse at 50% 120%,{p['soft']} 0,transparent 60%)}}"
               f".dots i{{position:absolute;width:10px;height:10px;border-radius:50%;background:{p['accent']};opacity:.18}}")
        if name.startswith("patreon"):
            css += ".g{top:-36px}"  # Patreon puts the profile picture over the bottom centre
        page(f"{name}-{mode}", w, h, body, p, css)
        jobs.append((f"{name}-{mode}", w, h))
    # SVG masters: the mark alone and the lockup (text needs Space Grotesk installed to look right).
    open(os.path.join(out, f"maqiatto-mark-{mode}.svg"), "w", encoding="utf-8").write(mark(p, 512))
for j in jobs: print(*j)
