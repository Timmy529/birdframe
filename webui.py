#!/usr/bin/env python3
"""
webui.py - the bird frame's web page.

Runs inside birdframe.py on the Pi (port 8765, next to BirdNET-Pi's own page):
    http://birdframe.local:8765        (the Pi's hostname, or its IP address)

From a phone or computer on the home network you can see what the frame shows,
skip or favourite photos, browse every species BirdNET-Pi has heard, hide photos,
add your own, preview how a photo will look on the panel, and change settings.
"""
import base64
import hmac
import io
import json
import pathlib
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image

import birdframe as bf

FRAME = None                     # the running birdframe.Frame
RENDER = threading.Semaphore(1)  # one preview render at a time (the Pi is also running BirdNET)
MAX_UPLOAD = 30 * 1024 * 1024


def png_data(img):
    b = io.BytesIO()
    img.save(b, "PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(b.getvalue()).decode()


def photo_urls(p):
    if p.get("custom"):
        return f"/photo/{p['id']}?thumb=1", f"/photo/{p['id']}"
    return p["url"].replace("/large.", "/medium."), p["url"]


class Api:
    def __init__(self, frame):
        self.f = frame
        self.src = frame.src

    def status(self, _):
        out = self.f.status()
        cur = self.f.current
        if out.get("showing") and cur and cur["photo"]:
            out["showing"]["thumb"], out["showing"]["full"] = photo_urls(cur["photo"])
        try:
            out["species"] = [{"sci": s, "common": c, "count": n, "date": d, "time": t}
                              for s, c, n, d, t in bf.species_summary(self.f.cfg, 80)]
            out["db"] = True
        except Exception as e:
            out["species"], out["db"] = [], False
            out["db_error"] = str(e)
        return out

    def settings(self, _):
        import stats
        out = {k: self.f.cfg[k] for k in bf.DEFAULTS if k not in ("db_path", "cache_dir", "font_common",
                                                                  "font_credit", "cutout_model_url")}
        out["_sections"] = [[k, label, desc] for k, (label, desc) in stats.SECTIONS.items()]
        return out

    def search(self, req):
        return {"results": self.src.search(req["q"])}

    def species(self, req):
        sci, common = req["sci"], req.get("common", "")
        self.src.remember_name(sci, common)
        st = self.src.state
        favs = set(st["favorites"].get(sci, []))
        recent = st["shown"].get(sci, [])
        photos = []
        for p in self.src.pool(sci, common):
            pid = p["id"]
            thumb, full = photo_urls(p)
            photos.append({
                "id": pid, "thumb": thumb, "full": full, "credit": p["credit"], "custom": bool(p.get("custom")),
                "favorite": pid in favs, "hidden": pid in st["blocked"],
                "skipped": st["rejected"].get(pid) if pid not in st["allowed"] else None,
                "allowed": pid in st["allowed"], "shown": pid in recent,
                "page": "" if p.get("custom") else f"https://www.inaturalist.org/photos/{pid}"})
        photos.sort(key=lambda x: (not x["favorite"], x["hidden"], bool(x["skipped"])))
        return {"sci": sci, "common": common, "photos": photos}

    def preview(self, req):
        photo = self.src.find(req["sci"], req["id"], req.get("common", ""))
        if not photo:
            return {"ok": False, "reason": "photo not found"}
        cfg = dict(self.f.cfg)
        cfg.update(clean_settings(req.get("settings") or {}))
        with RENDER:                             # show it even if it fails a check, and say why
            t0 = time.time()
            art, info = self.f.render(photo, cfg, checks="report")
            if art is None:
                return {"ok": False, "reason": info}
            checked = not info["would_skip"]
        credit = photo["credit"] if cfg["show_credit"] else ""
        frame = bf.compose(art, req["sci"], req.get("common", ""), "7:42 AM", credit, cfg)
        return {"ok": True, "frame": png_data(bf.preview_rgb(frame)), "info": info, "passes": checked,
                "seconds": round(time.time() - t0, 1)}

    def favorite(self, req):
        self.src.favorite(req["sci"], req["id"], req.get("on", True))
        return {"ok": True}

    def hide(self, req):
        self.src.block(req["id"], req.get("on", True), sci=req.get("sci"))
        if req.get("on", True):
            self.f.prefetched.pop(req.get("sci"), None)
        return {"ok": True}

    def allow(self, req):
        self.src.allow(req["id"], req.get("on", True))
        return {"ok": True}

    def show(self, req):
        err = self.f.request("show", req["sci"], req.get("common", ""), req.get("id"), req.get("time", ""))
        return {"ok": not err, "reason": err}

    def action(self, req):
        """The same four actions as the frame's buttons (plus prev and redraw)."""
        name = {"next": "new"}.get(req["name"], req["name"])
        if name not in ("skip", "new", "prev", "redraw", "favorite", "stats", "show_stats"):
            return {"ok": False, "reason": "unknown action"}
        if name == "favorite":
            cur = self.f.current
            if not cur or not cur["photo"] or self.f.mode != "bird":
                return {"ok": False, "reason": "There's no photo on the frame to favourite."}
            note = self.f.request("favorite", bool(req.get("on", True)))
        else:
            note = self.f.request(name)
        return {"ok": True, "reason": note}

    def gallery(self, req):
        kind = "favorites" if req.get("kind") != "hidden" else "hidden"
        st = self.src.state
        names = dict(st["names"])
        try:
            names.update({s: c for s, c, *_ in bf.species_summary(self.f.cfg, 500) if s not in names})
        except Exception:
            pass
        out = []
        for sci, p in self.src.gallery(kind):
            thumb, full = photo_urls(p)
            pid = p["id"]
            out.append({"id": pid, "sci": sci, "common": names.get(sci, ""), "thumb": thumb, "full": full,
                        "credit": p["credit"], "custom": bool(p.get("custom")),
                        "favorite": pid in st["favorites"].get(sci, []), "hidden": pid in st["blocked"],
                        "skipped": None, "allowed": pid in st["allowed"],
                        "page": "" if p.get("custom") else f"https://www.inaturalist.org/photos/{pid}"})
        out.sort(key=lambda x: (x["common"] or x["sci"]).lower())
        return {"kind": kind, "photos": out,
                "counts": {"favorites": sum(len(v) for v in st["favorites"].values()), "hidden": len(st["blocked"])}}

    def stats_preview(self, req):
        import stats
        cfg = dict(self.f.cfg)
        cfg.update(clean_settings(req.get("settings") or {}))
        try:
            img, skipped = stats.render(cfg)
        except Exception as e:
            return {"ok": False, "reason": f"Couldn't read BirdNET-Pi's database ({e})."}
        labels = {k: v[0] for k, v in stats.SECTIONS.items()}
        return {"ok": True, "image": png_data(bf.preview_rgb(img)), "skipped": [labels.get(k, k) for k in skipped]}

    def upload(self, req):
        data = req["data"].split(",", 1)[-1]
        img = Image.open(io.BytesIO(base64.b64decode(data)))
        pid = self.src.add_custom(req["sci"], img, req.get("credit", ""))
        self.src.favorite(req["sci"], pid, True)      # her own photos are favourites from the start
        return {"ok": True, "id": pid}

    def remove(self, req):
        self.src.remove_custom(req["sci"], req["id"])
        self.src.favorite(req["sci"], req["id"], False)
        return {"ok": True}

    def save(self, req):
        changed = self.f.update_settings(clean_settings(req.get("settings") or {}))
        msg = ""
        if req.get("redraw") == "stats":
            msg = self.f.request("show_stats")
        elif req.get("redraw") and self.f.current:
            msg = self.f.request("redraw")
        return {"ok": True, "changed": changed, "restart": self.f.restart_needed, "reason": msg}

    def clear_skipped(self, _):
        self.src.clear_rejections()
        return {"ok": True}


def clean_settings(s):
    """Coerce values from the page to the types in DEFAULTS; drop unknown keys."""
    out = {}
    for k, v in s.items():
        if k not in bf.DEFAULTS:
            continue
        d = bf.DEFAULTS[k]
        if isinstance(d, dict):
            out[k] = {str(a): b for a, b in v.items()} if isinstance(v, dict) else d
        elif isinstance(d, bool):
            out[k] = bool(v)
        elif isinstance(d, int) and not isinstance(d, bool):
            out[k] = int(float(v))
        elif isinstance(d, float):
            out[k] = float(v)
        elif isinstance(d, list):
            out[k] = [str(x).strip() for x in v if str(x).strip()] if isinstance(v, list) else []
        elif d is None:
            out[k] = v
        else:
            out[k] = str(v)
    return out


GETS = {"/api/status": "status", "/api/settings": "settings"}
POSTS = {"/api/search": "search", "/api/species": "species", "/api/preview": "preview",
         "/api/favorite": "favorite", "/api/hide": "hide", "/api/allow": "allow", "/api/show": "show",
         "/api/action": "action", "/api/upload": "upload", "/api/remove": "remove", "/api/save": "save",
         "/api/clear_skipped": "clear_skipped",
         "/api/gallery": "gallery", "/api/stats_preview": "stats_preview"}


class Handler(BaseHTTPRequestHandler):
    api = None

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json", cache=False):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "max-age=86400" if cache else "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _authorized(self):
        pw = FRAME.cfg.get("webui_password")
        if not pw:
            return True
        h = self.headers.get("Authorization", "")
        if h.startswith("Basic "):
            try:
                given = base64.b64decode(h[6:]).decode().split(":", 1)[-1]
                if hmac.compare_digest(given, pw):
                    return True
            except Exception:
                pass
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="Bird frame"')
        self.send_header("Content-Length", "0")
        self.end_headers()
        return False

    def do_GET(self):
        if not self._authorized():
            return
        url = urllib.parse.urlparse(self.path)
        if url.path == "/":
            return self._send(200, PAGE, "text/html; charset=utf-8")
        if url.path == "/frame.png":
            f = pathlib.Path(FRAME.cfg["cache_dir"]) / "last_frame.png"
            if not f.exists():
                return self._send(404, "{}")
            return self._send(200, f.read_bytes(), "image/png")
        if url.path.startswith("/photo/"):
            pid = url.path.rsplit("/", 1)[-1]
            for lst in FRAME.src.state["custom"].values():
                for p in lst:
                    if p["id"] == pid:
                        img = Image.open(FRAME.src.dir / "custom" / p["file"])
                        if "thumb" in url.query:
                            img.thumbnail((500, 500))
                        b = io.BytesIO()
                        img.convert("RGB").save(b, "JPEG", quality=85)
                        return self._send(200, b.getvalue(), "image/jpeg", cache=True)
            return self._send(404, "{}")
        if url.path in GETS:
            return self._call(GETS[url.path], {})
        self._send(404, "{}")

    def do_POST(self):
        if not self._authorized():
            return
        n = int(self.headers.get("Content-Length", 0))
        if n > MAX_UPLOAD:
            return self._send(413, json.dumps({"ok": False, "reason": "photo too large (30 MB max)"}))
        if self.path not in POSTS:
            return self._send(404, "{}")
        self._call(POSTS[self.path], json.loads(self.rfile.read(n) or b"{}"))

    def _call(self, name, req):
        try:
            out = getattr(self.api, name)(req)
            self._send(200, json.dumps(out))
        except Exception as e:
            bf.log.exception("web request %s failed", name)
            self._send(500, json.dumps({"ok": False, "reason": str(e)}))


def start(frame, host, port):
    """Serve the page in a background thread."""
    global FRAME
    FRAME = frame
    Handler.api = Api(frame)
    srv = ThreadingHTTPServer((host, port), Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    bf.log.info("web page on http://%s:%s", "localhost" if host in ("0.0.0.0", "127.0.0.1") else host, port)
    return srv


PAGE = (pathlib.Path(__file__).resolve().parent / "webui.html").read_text(encoding="utf-8")
