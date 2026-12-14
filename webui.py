#!/usr/bin/env python3
"""
webui.py - the bird frame's web page.

Runs inside birdframe.py on the Pi (port 8765, next to BirdNET-Pi's own page):
    http://birdframe.local:8765        (the Pi's hostname, or its IP address)

From a phone or computer on the home network you can see what the frame shows,
skip or favourite photos, browse every species BirdNET-Pi has heard, hide photos,
add your own, preview how a photo will look on the panel, change settings and read the logs.
"""
import base64
import hmac
import io
import json
import pathlib
import re
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image

import birdframe as bf
import updater

FRAME = None                     # the running birdframe.Frame
STARTED = time.time()
QUIET = {"status", "update", "collage", "settings", "logs", "progress"}    # asked for all the time: not logged unless slow
MAX_UPLOAD = 30 * 1024 * 1024


def image_data(img, kind="PNG", **opts):
    b = io.BytesIO()
    img.save(b, kind, **opts)
    return f"data:image/{kind.lower()};base64," + base64.b64encode(b.getvalue()).decode()


def photo_urls(p):
    if p.get("custom"):
        return f"/photo/{p['id']}?thumb=1", f"/photo/{p['id']}"
    return p.get("thumb") or p["url"].replace("/large.", "/medium."), p["url"]


def photo_page(p):
    return "" if p.get("custom") else p.get("page") or f"https://www.inaturalist.org/photos/{p['id']}"


class Api:
    def __init__(self, frame):
        self.f = frame
        self.src = frame.src
        self.newest = {}                         # browser -> number of its latest preview request
        self._heard = (0.0, None)
        self.picked = {}                         # species -> its picture on the collage page

    def heard(self):
        """Species heard, read from BirdNET-Pi's database at most every 15 s however many pages are open."""
        when, rows = self._heard
        if rows is None or time.time() - when > 15:
            rows = bf.species_summary(self.f.cfg, 80)
            self._heard = (time.time(), rows)
        return rows

    def progress(self, _):
        st = dict(bf.STAGE)
        return {"stage": st["text"], "seconds": round(time.time() - st["since"], 1) if st["text"] else 0}

    def logs(self, req):
        return {"lines": bf.LOGS.after(int(req.get("after", 0))), "version": bf.VERSION, "memory": bf.memory(),
                "uptime": int(time.time() - STARTED), **self.progress(req)}

    def status(self, _):
        out = self.f.status()
        cur = self.f.current
        if out.get("showing") and cur and cur["photo"]:
            out["showing"]["thumb"], out["showing"]["full"] = photo_urls(cur["photo"])
        try:
            out["species"] = [{"sci": s, "common": c, "count": n, "date": d, "time": t}
                              for s, c, n, d, t in self.heard()]
            out["db"] = True
        except Exception as e:
            out["species"], out["db"] = [], False
            out["db_error"] = str(e)
        return out

    def settings(self, _):
        import stats
        out = {k: self.f.cfg[k] for k in bf.DEFAULTS if k not in ("db_path", "cache_dir", "font_common",
                                                                  "font_credit", "cutout_model_url")}
        out["_fonts"] = bf.NAME_FONTS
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
                "print": bool(p.get("print")), "page": photo_page(p)})
        photos.sort(key=lambda x: (not x["favorite"], x["hidden"], bool(x["skipped"])))
        return {"sci": sci, "common": common, "photos": photos}

    def parts(self, req):
        """What the browser needs to draw a preview itself: the photo, the bird's outline and measurements."""
        who = req.get("_client")
        mine = self.newest[who] = self.newest.get(who, 0) + 1
        photo = self.src.find(req["sci"], req["id"], req.get("common", ""))
        if not photo:
            return {"ok": False, "reason": "photo not found"}
        try:
            a = self.f.analyse(photo, wanted=lambda: self.newest[who] == mine)
        except bf.Outdated:
            return {"ok": False, "stale": True, "reason": "A newer preview was asked for."}
        if a is None:
            return {"ok": False, "reason": "No bird found in this photo."}
        mask = Image.fromarray((a["mask"] * 255).astype("uint8"))
        return {"ok": True, "photo": image_data(a["photo"], "JPEG", quality=90), "mask": image_data(mask),
                "credit": photo["credit"], "print": bool(a.get("print")), **{k: a[k] for k in ("box", "bird", "edge", "side", "straight", "sure", "sharp",
                                                                "chroma", "middle")}}

    def collage(self, req):
        """Birds for the collage page. Those without a picture yet are asked for one by one (collage_pick)."""
        cfg = dict(self.f.cfg, collage_max=min(40, int(req.get("max", 24))))
        if req.get("hours"):                     # otherwise the same time as on the frame
            cfg.update(collage_span="rolling", collage_hours=max(1, int(req["hours"])))
        species, span = bf.collage_birds(cfg)
        now, birds = self.src.state["picture"], []
        for sci, common, n, date, t in species:
            pic = self.picked.get(sci)
            if pic and (now.get(sci) != pic["id"] or pic["id"] in self.src.state["blocked"]):
                pic = None                       # hidden, or the frame has chosen another one
            birds.append({"sci": sci, "common": common, "count": n, "date": date, "time": t, "pic": pic})
        return {"ok": True, "birds": birds, "span": span, "title": cfg.get("stats_title") or "Backyard birds"}

    def collage_pick(self, req):
        """Cut out a bird's current picture (the same one as on the frame) for the collage page, or choose another one."""
        sci, common = req["sci"], req.get("common", "")
        # what's on the frame stays as it is, so the page never disagrees with it
        cur = self.f.current
        on_frame = any(b["sci"] == sci for b in self.f.collage) if self.f.mode == "collage" else bool(cur) and cur["det"][2] == sci
        photo = self.f.collage_photo(sci, common, new=bool(req.get("again")) and not on_frame)
        if not photo:
            return {"ok": False, "reason": f"No usable picture of {common or sci}."}
        self.picked[sci] = {"id": photo["id"], "url": f"/cutout/{photo['id']}.webp", "credit": photo["credit"]}
        return {"ok": True, "pic": self.picked[sci], "on_frame": on_frame}

    def favorite(self, req):
        self.src.favorite(req["sci"], req["id"], req.get("on", True))
        return {"ok": True}

    def hide(self, req):
        self.src.block(req["id"], req.get("on", True), sci=req.get("sci"))
        if req.get("on", True):
            self.f.prefetched.pop(req.get("sci"), None)
        self.f.birds_changed.set()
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
        if name not in ("skip", "new", "prev", "redraw", "favorite", "stats", "show_stats", "layout"):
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
                        "page": photo_page(p)})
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
        return {"ok": True, "image": image_data(img), "skipped": [labels.get(k, k) for k in skipped]}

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
        msg, changes = "", set(changed)
        remake = "pictures" if changes & {"photo_sources", "source_shares"} else "colours" if changes & set(bf.LOOK) else ""
        if req.get("redraw") == "stats":
            msg = self.f.request("show_stats")
        elif req.get("redraw") and self.f.current:
            msg = self.f.request("new" if req["redraw"] == "new" else "redraw")
        return {"ok": True, "changed": changed, "restart": self.f.restart_needed, "reason": msg, "remake": remake}

    # updates (see updater.py)
    def update(self, _):
        return {"ok": True, **updater.status()}

    def update_check(self, req):
        try:
            return {"ok": True, **updater.status(), **updater.check(max_age=0 if req.get("now") else 600)}
        except updater.Problem as e:
            return {"ok": False, "reason": str(e), **updater.status()}

    def update_install(self, _):
        return self._in_background(updater.install)

    def update_undo(self, _):
        return self._in_background(updater.undo)

    def _in_background(self, job):
        def run():
            try:
                job(lambda: updater.restart_service(self.f))
            except Exception as e:
                if not isinstance(e, updater.Problem):
                    bf.log.exception("update failed")
                updater.NOW.update(step="", error=str(e))
        updater.NOW.update(step="starting", error="")
        threading.Thread(target=run, daemon=True, name="update").start()
        return {"ok": True}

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
        if k == "source_shares":
            out[k] = {s: min(100, max(0, int(float(v[s])))) for s in bf.SOURCES if s in v} if isinstance(v, dict) else d
        elif k == "collage_reset":
            if re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(v)):
                out[k] = v
        elif isinstance(d, dict):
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


GETS = {"/api/status": "status", "/api/update": "update", "/api/settings": "settings", "/api/progress": "progress"}
POSTS = {"/api/search": "search", "/api/species": "species", "/api/parts": "parts", "/api/logs": "logs",
         "/api/favorite": "favorite", "/api/hide": "hide", "/api/allow": "allow", "/api/show": "show",
         "/api/action": "action", "/api/upload": "upload", "/api/remove": "remove", "/api/save": "save",
         "/api/clear_skipped": "clear_skipped", "/api/collage": "collage", "/api/collage_pick": "collage_pick",
         "/api/gallery": "gallery", "/api/stats_preview": "stats_preview", "/api/update_check": "update_check",
         "/api/update_install": "update_install", "/api/update_undo": "update_undo"}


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
        if url.path == "/birdframe.log":
            folder = pathlib.Path(FRAME.cfg["cache_dir"])
            text = b"".join(f.read_bytes() for f in (folder / "birdframe.log.1", folder / "birdframe.log") if f.exists())
            return self._send(200, text, "text/plain; charset=utf-8")
        if url.path.startswith("/font/"):
            name = url.path.rsplit("/", 1)[-1]
            if name in {f.name for f in (bf.HERE / "fonts").glob("*.ttf")}:
                return self._send(200, (bf.HERE / "fonts" / name).read_bytes(), "font/ttf", cache=True)
            return self._send(404, "{}")
        if url.path.startswith("/cutout/"):
            f = FRAME.src.dir / "cutouts" / url.path.rsplit("/", 1)[-1]
            if re.fullmatch(r"[\w-]+\.webp", f.name) and f.exists():
                return self._send(200, f.read_bytes(), "image/webp", cache=True)
            return self._send(404, "{}")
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
        t0 = time.time()
        what = " ".join(str(req[k]) for k in ("name", "kind", "q", "common", "sci", "id") if req.get(k))
        req["_client"] = self.client_address[0]
        if name not in QUIET:
            bf.log.info("web page: %s %s", name, what)
        try:
            code, out = 200, getattr(self.api, name)(req)
        except Exception as e:
            bf.log.exception("web page: %s %s failed", name, what)
            code, out = 500, {"ok": False, "reason": str(e)}
        took = time.time() - t0
        if took > 2:
            bf.log.info("web page: %s %s answered after %.1fs", name, what, took)
        elif name not in QUIET and out.get("ok") is False and code == 200:
            bf.log.info("web page: %s %s: %s", name, what, out.get("reason"))
        try:
            self._send(code, json.dumps(out))
        except ConnectionError:
            bf.log.info("web page: %s %s finished after %.1fs, but the browser had gone", name, what, took)


def start(frame, host, port):
    """Serve the page in a background thread."""
    global FRAME
    FRAME = frame
    Handler.api = Api(frame)
    srv = ThreadingHTTPServer((host, port), Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True, name="web page").start()
    bf.log.info("web page on http://%s:%s", "localhost" if host in ("0.0.0.0", "127.0.0.1") else host, port)
    return srv


PAGE = (pathlib.Path(__file__).resolve().parent / "webui.html").read_text(encoding="utf-8")
