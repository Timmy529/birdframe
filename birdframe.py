#!/usr/bin/env python3
"""
birdframe.py v5 - BirdNET-Pi e-ink picture frame.

Every time BirdNET-Pi hears a bird, the frame pulls a fresh, openly licensed
iNaturalist photo of that species, cuts the bird out onto white "paper",
tunes it for the 6-ink Spectra 6 panel, and shows it with the scientific name
in italic script. A button skips a bad photo (and never shows it again).
A web page (http://<pi-name>.local:8765) lets you manage photos and settings.

On the Pi (normal use):        python3 birdframe.py
Try it on any PC, no Pi needed:
    python birdframe.py --demo "Cardinalis cardinalis" "Baeolophus bicolor"
    python birdframe.py --image some_bird.jpg --sci "Sialia sialis" --common "Eastern Bluebird"

Settings: copy config.example.json to config.json and edit.
"""
import argparse
import colorsys
import datetime as dt
import json
import math
import logging
import pathlib
import queue
import random
import re
import sqlite3
import threading
import time

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

HERE = pathlib.Path(__file__).resolve().parent
log = logging.getLogger("birdframe")

DEFAULTS = {
    "display": "auto",               # auto | inky | waveshare | none
    "orientation": "portrait",       # portrait (480x800) | landscape (800x480)
    "portrait_rotate": 90,           # 90 or 270: which way the frame hangs in portrait
    "db_path": str(pathlib.Path.home() / "BirdNET-Pi/scripts/birds.db"),
    "cache_dir": str(HERE / "cache"),
    "name_font": "script",           # script | formal-script | italic-serif | italic-lora
    "font_common": str(HERE / "fonts/Lora-Medium.ttf"),
    "font_credit": str(HERE / "fonts/SourceSans3-SemiBold.ttf"),
    "text_threshold": 80,            # lower = bolder text on the panel
    "show_common": True,
    "show_credit": True,             # photographer credit (required by CC BY licences)
    # photos
    "licenses": ["cc0", "cc-by", "cc-by-nc"],
    "pool_size": 80,                 # top-favourited research-grade photos per species
    "pool_max_age_days": 30,
    "max_tries": 6,                  # candidate photos tried before giving up
    # cut-out + quality checks
    "cutout_model": "u2netp",
    "cutout_model_url": "https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2netp.onnx",
    "min_bird_fraction": 0.04,       # bird must fill at least this much of the photo
    "max_bird_fraction": 0.80,       # more than this = cut-out probably failed
    "min_sharpness": 12.0,           # reject blurry photos (higher = stricter)
    "max_edge_cut": 0.20,            # reject if the photo's edge cuts off more than this much of the bird (1 = off)
    "max_straight_bottom": 0.45,     # reject a long straight cut along the bottom, e.g. belly hidden
                                     # behind a branch or feeder (share of bird width; 1 = off)
    "bird_fill": 0.86,               # how much of the picture area the bird fills
    "bird_fill_portrait": 0.95,      # same, in portrait (birds are usually wider than tall)
    "rim_strength": 0.22,            # soft shading inside the bird's outline (0 = off)
    "rim_scale": 1.0,                # width of that shading
    # look
    "sat_colourful": 1.45,           # saturation boost for colourful birds
    "sat_drab": 1.10,                # ...and for grey/brown birds
    "contrast": 1.12,
    "gamma": 0.88,                   # <1 lifts mid-tones
    "dither": "atkinson",            # atkinson | fs
    # behaviour
    "min_confidence": 0.75,
    "poll_seconds": 30,
    "min_refresh_seconds": 300,      # panel maker: >= 180 s between refreshes
    "skip_min_gap_seconds": 20,
    "daily_refresh_hours": 23,       # panel maker: refresh at least every 24 h
    "quiet_hours": [],               # e.g. ["23:00", "05:30"]
    "ignore": ["Engine", "Siren", "Dog", "Gun", "Fireworks", "Power tools",
               "Human vocal", "Human non-vocal", "Human whistle"],
    "favorite_share": 0.5,           # chance the next photo is one of the species' favourites (1 = only favourites)
    "mark_favorites": True,          # small red star in the corner when the photo is a favourite
    # buttons: what each one does (next | favorite | skip | stats | prev | none)
    "buttons": {"A": "next", "B": "favorite", "C": "skip", "D": "stats"},
    "button_pins": {"A": 5, "B": 6, "C": 16, "D": 24},   # BCM; Inky Impression 7.3 (13.3": C = 25)
    # stats page (see stats.py for the section names)
    "stats_sections": ["today", "top", "new", "week", "recent"],
    "stats_period": "7d",            # for "Most heard": today | 7d | 30d | year | all
    "stats_top_n": 5,
    "stats_title": "Backyard birds",
    "stats_return_minutes": 15,      # go back to the bird after this long (0 = stay until a button)
    # web page for managing the frame (runs alongside BirdNET-Pi)
    "webui": True,
    "webui_host": "0.0.0.0",         # 0.0.0.0 = reachable from phones/PCs on the home network
    "webui_port": 8765,
    "webui_password": "",            # optional; set one if the network isn't just family
}
# settings that only take effect after a restart of the service
RESTART_KEYS = {"display", "portrait_rotate", "cache_dir", "button_pins",
                "webui", "webui_host", "webui_port", "cutout_model", "cutout_model_url"}

# Spectra 6 inks: how they actually look (approx.) and the pure value sent to drivers
INKS = [("BLACK", (28, 28, 32)), ("WHITE", (236, 236, 230)), ("YELLOW", (236, 214, 40)),
        ("RED", (170, 30, 32)), ("BLUE", (40, 80, 170)), ("GREEN", (40, 100, 60))]
PURE = {"BLACK": (0, 0, 0), "WHITE": (255, 255, 255), "YELLOW": (255, 255, 0),
        "RED": (255, 0, 0), "BLUE": (0, 0, 255), "GREEN": (0, 255, 0)}
INK_ARR = np.array([c for _, c in INKS], np.float32)
WHITE_I, BLACK_I = 1, 0
W, H = 800, 480                       # panel's native size (landscape)


def layout(cfg):
    """(width, height, text band height) for the chosen orientation."""
    if cfg.get("orientation") == "portrait":
        return 480, 800, 176
    return 800, 480, 112
UA = {"User-Agent": "birdframe/5 (personal e-ink bird frame)"}


NAME_FONTS = {"script": "AlexBrush-Regular.ttf", "formal-script": "PetitFormalScript-Regular.ttf",
              "italic-serif": "EBGaramond-SemiBoldItalic.ttf", "italic-lora": "Lora-SemiBoldItalic.ttf",
              "thin-script": "PinyonScript-Regular.ttf"}


def name_font_path(cfg):
    if cfg.get("font_sci"):                      # explicit .ttf path wins
        return cfg["font_sci"]
    return str(HERE / "fonts" / NAME_FONTS.get(cfg.get("name_font"), NAME_FONTS["script"]))


CONFIG_FILE = HERE / "config.json"


def load_config():
    cfg = dict(DEFAULTS)
    if CONFIG_FILE.exists():
        cfg.update(json.loads(CONFIG_FILE.read_text(encoding="utf-8")))
    return cfg


def save_config(changes):
    """Merge `changes` into config.json (keeps anything else already in it)."""
    cur = json.loads(CONFIG_FILE.read_text(encoding="utf-8")) if CONFIG_FILE.exists() else {}
    cur.update(changes)
    CONFIG_FILE.write_text(json.dumps(cur, indent=2), encoding="utf-8")


# ================================================================ detections
def latest_detections(cfg, limit=50):
    uri = f"file:{cfg['db_path']}?mode=ro"
    with sqlite3.connect(uri, uri=True, timeout=5) as con:
        rows = con.execute(
            "SELECT Date, Time, Sci_Name, Com_Name, Confidence FROM detections "
            "WHERE Confidence >= ? ORDER BY Date DESC, Time DESC LIMIT ?",
            (cfg["min_confidence"], limit)).fetchall()
    ignore = set(cfg["ignore"])
    return [r for r in rows if r[3] not in ignore]


def recent_species(cfg):
    seen, out = set(), []
    for r in latest_detections(cfg, limit=500):
        if r[2] not in seen:
            seen.add(r[2])
            out.append(r)
    return out


def species_summary(cfg, limit=80):
    """Species heard, newest first: (sci, common, detections, last date, last time)."""
    uri = f"file:{cfg['db_path']}?mode=ro"
    with sqlite3.connect(uri, uri=True, timeout=5) as con:
        rows = con.execute(
            "SELECT Sci_Name, Com_Name, COUNT(*), MAX(Date || ' ' || Time) AS last FROM detections "
            "WHERE Confidence >= ? GROUP BY Sci_Name ORDER BY last DESC LIMIT ?",
            (cfg["min_confidence"], limit)).fetchall()
    ignore = set(cfg["ignore"])
    return [(s, c, n, *(last or " ").split(" ", 1)) for s, c, n, last in rows if c not in ignore]


# ============================================================ iNaturalist
class PhotoSource:
    """Openly licensed iNaturalist photos per species, plus photos added by hand.

    State (cache/photo_state.json), photo ids stored as strings:
      blocked   - hidden for good (skip button, or "hide" on the web page)
      rejected  - failed the automatic checks, with the reason (cleared when settings change)
      allowed   - shown even though the automatic checks don't like them
      favorites - species -> ids picked more often
      shown     - species -> recently shown ids (so photos rotate)
      custom    - species -> photos uploaded on the web page
    """
    API = "https://api.inaturalist.org/v1/"

    def __init__(self, cfg):
        import requests
        self.rq = requests
        self.cfg = cfg
        self.dir = pathlib.Path(cfg["cache_dir"])
        for sub in ("pools", "photos", "custom"):
            (self.dir / sub).mkdir(parents=True, exist_ok=True)
        self.state_file = self.dir / "photo_state.json"
        self.state = json.loads(self.state_file.read_text(encoding="utf-8")) if self.state_file.exists() else {}
        st = self.state
        st["blocked"] = [str(x) for x in st.get("blocked", [])]
        for k in ("rejected", "favorites", "shown", "custom", "names", "blocked_sci"):
            st.setdefault(k, {})
        st.setdefault("allowed", [])
        st["shown"] = {s: [str(x) for x in v] for s, v in st["shown"].items()}
        self.lock = threading.RLock()

    def _save(self):
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=1), encoding="utf-8")
        tmp.replace(self.state_file)

    def _get(self, path, params):
        r = self.rq.get(self.API + path, params=params, headers=UA, timeout=20)
        r.raise_for_status()
        time.sleep(1.0)                          # be polite: <= 1 request/second
        return r.json()

    def _query(self, **taxon):
        params = dict(quality_grade="research", photos="true", per_page=self.cfg["pool_size"],
                      order_by="votes", photo_license=",".join(self.cfg["licenses"]), **taxon)
        out = []
        for obs in self._get("observations", params).get("results", []):
            for ph in obs.get("photos", [])[:2]:
                if ph.get("license_code") not in self.cfg["licenses"]:
                    continue
                dims = ph.get("original_dimensions") or {}
                if min(dims.get("width", 0), dims.get("height", 0)) < 600:
                    continue
                out.append({"id": str(ph["id"]), "url": ph["url"].replace("/square.", "/large."),
                            "credit": credit_line(ph.get("attribution", ""), ph["license_code"]),
                            "faves": obs.get("faves_count", 0)})
        return out

    def search(self, q):
        res = self._get("taxa/autocomplete", {"q": q, "per_page": 8, "rank": "species", "iconic_taxa": "Aves"})
        return [{"sci": t["name"], "common": t.get("preferred_common_name") or ""}
                for t in res.get("results", [])]

    def inat_pool(self, sci, common=""):
        f = self.dir / "pools" / (sci.replace(" ", "_") + ".json")
        if f.exists() and time.time() - f.stat().st_mtime < self.cfg["pool_max_age_days"] * 86400:
            photos = json.loads(f.read_text(encoding="utf-8"))
            for p in photos:
                p["id"] = str(p["id"])
            return photos
        photos = self._query(taxon_name=sci)
        if not photos:                           # taxonomy mismatch: look the taxon up
            for q in (sci, common):
                if not q:
                    continue
                res = self._get("taxa", {"q": q, "rank": "species", "per_page": 1}).get("results", [])
                if res:
                    photos = self._query(taxon_id=res[0]["id"])
                    if photos:
                        break
        f.write_text(json.dumps(photos), encoding="utf-8")
        return photos

    def pool(self, sci, common=""):
        """Hand-added photos first, then iNaturalist's."""
        with self.lock:
            custom = [dict(p, custom=True, faves=0) for p in self.state["custom"].get(sci, [])]
        try:
            inat = self.inat_pool(sci, common)
        except Exception as e:
            if not custom:
                raise
            log.warning("iNaturalist unavailable (%s); using added photos only", e)
            inat = []
        return custom + inat

    def usable(self, pid):
        pid = str(pid)
        with self.lock:
            if pid in self.state["blocked"]:
                return False
            return pid not in self.state["rejected"] or pid in self.state["allowed"]

    def candidates(self, sci, common=""):
        """Usable photos in the order to try: maybe a favourite first, then fresh ones."""
        with self.lock:
            recent = set(self.state["shown"].get(sci, []))
            favs = set(self.state["favorites"].get(sci, []))
        pool = [p for p in self.pool(sci, common) if self.usable(p["id"])]
        fresh = [p for p in pool if p["id"] not in recent] or pool
        random.shuffle(fresh)
        fresh.sort(key=lambda p: -min(p["faves"], 5) + random.random() * 4)
        fav = [p for p in pool if p["id"] in favs]
        # never repeat what is on the frame right now
        last = (self.state["shown"].get(sci) or [None])[-1]
        fav = [p for p in fav if p["id"] != last] or fav
        if fav and random.random() < self.cfg.get("favorite_share", 0.5):
            random.shuffle(fav)
            first = fav[0]
            return [first] + [p for p in fresh if p["id"] != first["id"]]
        return fresh

    def image(self, photo):
        if photo.get("custom"):
            return Image.open(self.dir / "custom" / photo["file"]).convert("RGB")
        f = self.dir / "photos" / f"{photo['id']}.jpg"
        if not f.exists():
            r = self.rq.get(photo["url"], headers=UA, timeout=30)
            r.raise_for_status()
            f.write_bytes(r.content)
        return Image.open(f).convert("RGB")

    def find(self, sci, pid, common=""):
        pid = str(pid)
        return next((p for p in self.pool(sci, common) if p["id"] == pid), None)

    # --------------------------------------------------------- state edits
    def _edit(self, fn):
        with self.lock:
            fn(self.state)
            self._save()

    def mark_shown(self, sci, pid, common=""):
        self.remember_name(sci, common)
        pid = str(pid)

        def f(st):
            lst = [x for x in st["shown"].get(sci, []) if x != pid] + [pid]
            st["shown"][sci] = lst[-30:]
        self._edit(f)

    def block(self, pid, on=True, sci=None):
        pid = str(pid)

        def f(st):
            st["blocked"] = [x for x in st["blocked"] if x != pid] + ([pid] if on else [])
            if on and sci:
                st["blocked_sci"][pid] = sci
            elif not on:
                st["blocked_sci"].pop(pid, None)
        self._edit(f)

    def remember_name(self, sci, common):
        if common and self.state["names"].get(sci) != common:
            self._edit(lambda st: st["names"].__setitem__(sci, common))

    def cached_pool(self, sci):
        """Photos already known for a species, without going online."""
        f = self.dir / "pools" / (sci.replace(" ", "_") + ".json")
        inat = json.loads(f.read_text(encoding="utf-8")) if f.exists() else []
        for p in inat:
            p["id"] = str(p["id"])
        return [dict(p, custom=True, faves=0) for p in self.state["custom"].get(sci, [])] + inat

    def gallery(self, kind):
        """Favourite or hidden photos across all species: list of (sci, photo)."""
        with self.lock:
            st = self.state
            if kind == "favorites":
                wanted = [(sci, pid) for sci, ids in st["favorites"].items() for pid in ids]
            else:
                wanted = [(st["blocked_sci"].get(pid), pid) for pid in st["blocked"]]
        pools, out = {}, []
        unknown = [pid for sci, pid in wanted if not sci]
        if unknown:                              # hidden before v5: find the species in the cached pools
            for f in (self.dir / "pools").glob("*.json"):
                sci = f.stem.replace("_", " ")
                ids = {str(p["id"]) for p in json.loads(f.read_text(encoding="utf-8"))}
                for pid in unknown:
                    if pid in ids:
                        wanted.append((sci, pid))
        for sci, pid in wanted:
            if not sci:
                continue
            if sci not in pools:
                pools[sci] = {p["id"]: p for p in self.cached_pool(sci)}
            if pid in pools[sci]:
                out.append((sci, pools[sci][pid]))
        return out

    def reject(self, pid, reason):
        self._edit(lambda st: st["rejected"].__setitem__(str(pid), reason))

    def allow(self, pid, on=True):
        pid = str(pid)

        def f(st):
            st["allowed"] = [x for x in st["allowed"] if x != pid] + ([pid] if on else [])
        self._edit(f)

    def clear_rejections(self):
        self._edit(lambda st: st["rejected"].clear())

    def favorite(self, sci, pid, on=True):
        pid = str(pid)

        def f(st):
            lst = [x for x in st["favorites"].get(sci, []) if x != pid] + ([pid] if on else [])
            st["favorites"][sci] = lst
        self._edit(f)

    def add_custom(self, sci, img, credit=""):
        pid = f"u{int(time.time() * 1000)}"
        img = ImageOps.exif_transpose(img).convert("RGB")
        img.thumbnail((1600, 1600), Image.LANCZOS)
        name = f"{pid}.jpg"
        img.save(self.dir / "custom" / name, quality=92)
        credit = credit.strip()
        if credit and not credit.lower().startswith("photo"):
            credit = "Photo: " + credit
        self._edit(lambda st: st["custom"].setdefault(sci, []).append(
            {"id": pid, "file": name, "credit": credit, "url": ""}))
        return pid

    def remove_custom(self, sci, pid):
        pid = str(pid)

        def f(st):
            keep = []
            for p in st["custom"].get(sci, []):
                if p["id"] == pid:
                    (self.dir / "custom" / p["file"]).unlink(missing_ok=True)
                else:
                    keep.append(p)
            st["custom"][sci] = keep
        self._edit(f)


def credit_line(attr, lic):
    who = re.sub(r"^\(c\)\s*", "", attr or "")
    who = re.split(r",\s*(some|all|no) rights", who)[0].strip() or "unknown"
    lic = {"cc0": "CC0", "cc-by": "CC BY", "cc-by-nc": "CC BY-NC"}.get(lic, lic.upper())
    return f"Photo: {who} · {lic} · iNaturalist"


# ================================================================ cut-out
class Cutout:
    """Background removal with the small U2-Net model (same one rembg uses)."""

    def __init__(self, cfg):
        import onnxruntime as ort
        path = pathlib.Path(cfg["cache_dir"]) / f"{cfg['cutout_model']}.onnx"
        if not path.exists():
            import requests
            log.info("downloading cut-out model (one time, ~5 MB)")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(requests.get(cfg["cutout_model_url"], timeout=120).content)
        so = ort.SessionOptions()
        so.intra_op_num_threads = 4
        self.sess = ort.InferenceSession(str(path), so, providers=["CPUExecutionProvider"])
        self.inp = self.sess.get_inputs()[0].name

    def mask(self, img):
        x = np.asarray(img.convert("RGB").resize((320, 320), Image.LANCZOS), np.float32)
        x = x / max(x.max(), 1e-6)
        x = (x - np.array([0.485, 0.456, 0.406])) / np.array([0.229, 0.224, 0.225])
        x = x.transpose(2, 0, 1)[None].astype(np.float32)
        p = self.sess.run(None, {self.inp: x})[0][0, 0]
        p = (p - p.min()) / max(p.max() - p.min(), 1e-6)
        m = Image.fromarray((p * 255).astype(np.uint8)).resize(img.size, Image.BILINEAR)
        return np.asarray(m, np.float32) / 255


# ============================================================ processing
def sharpness(gray):
    g = np.asarray(gray, np.float32)
    lap = g[1:-1, 1:-1] * 4 - g[:-2, 1:-1] - g[2:, 1:-1] - g[1:-1, :-2] - g[1:-1, 2:]
    return float(lap.var() ** 0.5)


def keep_main_shape(p):
    """Drop specks and stray pieces (bits of branch, feet) that aren't joined to the bird."""
    solid = (p > 0.5).astype(np.uint8) * 255
    if not solid.any():
        return p
    small = Image.fromarray(solid).resize((solid.shape[1] // 2, solid.shape[0] // 2), Image.NEAREST)
    s = np.asarray(small)
    ys, xs = np.nonzero(s)
    # seed the fill from the mask pixel nearest the bird's centre of mass
    cy, cx = ys.mean(), xs.mean()
    k = int(np.argmin((ys - cy) ** 2 + (xs - cx) ** 2))
    ImageDraw.floodfill(small, (int(xs[k]), int(ys[k])), 128)
    keep = Image.fromarray(((np.asarray(small) == 128) * 255).astype(np.uint8))
    keep = keep.filter(ImageFilter.MaxFilter(5)).resize((solid.shape[1], solid.shape[0]), Image.NEAREST)
    return p * (np.asarray(keep) > 0)


def edge_cut(solid):
    """How much of the bird runs into the photo's edge: (share of the bird's width/height, side)."""
    ys, xs = np.where(solid)
    bw, bh = xs.max() - xs.min() + 1, ys.max() - ys.min() + 1
    sides = {"bottom": solid[-2:, :].any(0).sum() / bw, "top": solid[:2, :].any(0).sum() / bw,
             "left": solid[:, :2].any(1).sum() / bh, "right": solid[:, -2:].any(1).sum() / bh}
    side = max(sides, key=sides.get)
    return float(sides[side]), side


def _hull(pts):
    """Convex hull (monotone chain) of integer (x, y) points."""
    pts = sorted(set(map(tuple, pts)))
    if len(pts) < 3:
        return pts

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
    lo, up = [], []
    for p in pts:
        while len(lo) >= 2 and cross(lo[-2], lo[-1], p) <= 0:
            lo.pop()
        lo.append(p)
    for p in reversed(pts):
        while len(up) >= 2 and cross(up[-2], up[-1], p) <= 0:
            up.pop()
        up.append(p)
    return lo[:-1] + up[:-1]


def straight_bottom(solid, size=240, max_turn=10):
    """Longest dead-straight stretch of outline facing downwards, as a share of the bird's width.
    Real bellies are curved; a long straight line usually means a branch, feeder or the photo
    edge is hiding part of the bird."""
    ys, xs = np.where(solid)
    crop = solid[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    s = size / max(crop.shape)
    im = Image.fromarray(crop.astype(np.uint8) * 255).resize(
        (max(1, int(crop.shape[1] * s)), max(1, int(crop.shape[0] * s))), Image.NEAREST)
    im = Image.fromarray(np.pad(np.asarray(im), 6))
    im = im.filter(ImageFilter.MinFilter(7)).filter(ImageFilter.MaxFilter(7))   # ignore legs and feet
    m = np.asarray(im) > 0
    if m.sum() < 50:
        return 0.0
    near = np.asarray(im.filter(ImageFilter.MaxFilter(5))) > 0
    yy, xx = np.where(m)
    hull = [np.array(p, float) for p in _hull(np.stack([xx, yy], 1))]
    n = len(hull)
    if n < 3:
        return 0.0
    centre, width = np.array([xx.mean(), yy.mean()]), xx.max() - xx.min() + 1
    ang = [np.degrees(np.arctan2(*(hull[(i + 1) % n] - hull[i])[::-1])) for i in range(n)]
    best = 0.0
    for i in range(n):
        j = i                                    # merge nearly collinear hull edges into one run
        while j + 1 < i + n and abs((ang[(j + 1) % n] - ang[i] + 180) % 360 - 180) <= max_turn:
            j += 1
        p, q = hull[i], hull[(j + 1) % n]
        d = q - p
        length = float(np.hypot(*d))
        if length < 4:
            continue
        nrm = np.array([d[1], -d[0]]) / length
        if np.dot(nrm, (p + q) / 2 - centre) < 0:
            nrm = -nrm
        if nrm[1] < 0.64:                        # only stretches facing downwards
            continue
        t = np.linspace(0, 1, int(length) + 1)
        pts = (p[None] + t[:, None] * d[None]).round().astype(int)
        touch = near[pts[:, 1].clip(0, near.shape[0] - 1), pts[:, 0].clip(0, near.shape[1] - 1)].mean()
        if touch >= 0.9:                         # the bird actually follows that line
            best = max(best, length / width)
    return round(float(best), 2)


def prepare(photo, cutter, cfg, box=None, checks=True):
    """Photo -> RGB picture on white paper sized to `box`. Returns (img, info) or (None, reason).
    checks=False skips the automatic quality checks (for photos allowed by hand);
    checks="report" makes the picture anyway and puts the reason it would be skipped in info["would_skip"]."""
    if box is None:
        lw, lh, lb = layout(cfg)
        box = (lw, lh - lb)
    photo = photo.convert("RGB")
    photo.thumbnail((1024, 1024), Image.LANCZOS)
    p = keep_main_shape(cutter.mask(photo))
    solid = p > 0.5
    if not solid.any():
        return None, "no bird found"
    frac = float(solid.mean())
    ys, xs = np.where(solid)
    y0, y1, x0, x1 = ys.min(), ys.max(), xs.min(), xs.max()
    h, w = solid.shape
    cut, side = edge_cut(solid)
    straight = straight_bottom(solid)
    bird_gray = photo.crop((x0, y0, x1 + 1, y1 + 1)).convert("L")
    bird_gray = bird_gray.resize((300, max(1, int(300 * bird_gray.height / bird_gray.width))))
    sh = sharpness(bird_gray)
    problem = None
    if frac < cfg["min_bird_fraction"]:
        problem = f"bird too small ({frac:.0%} of the photo)"
    elif frac > cfg["max_bird_fraction"]:
        problem = f"cut-out failed ({frac:.0%} of the photo)"
    elif cut > cfg.get("max_edge_cut", 1.0):
        problem = f"bird cut off at the {side} of the photo ({cut:.0%})"
    elif straight > cfg.get("max_straight_bottom", 1.0):
        problem = f"straight cut along the bottom, part of the bird hidden? ({straight:.2f})"
    elif sh < cfg["min_sharpness"]:
        problem = f"too blurry ({sh:.1f})"
    if problem and checks is True:
        return None, problem

    # clean mask: firm edge, pulled in 1 px so background colour doesn't fringe
    m = np.clip((p - 0.35) / 0.3, 0, 1)
    mi = Image.fromarray((m * 255).astype(np.uint8)).filter(ImageFilter.MinFilter(3))
    mi = mi.filter(ImageFilter.GaussianBlur(0.8))
    m = np.asarray(mi, np.float32)[..., None] / 255

    # colour: strong for colourful birds, gentle for grey/brown ones
    a = np.asarray(photo, np.float32)
    chroma = float(((a.max(2) - a.min(2)) / 255)[solid].mean())
    sat = cfg["sat_colourful"] if chroma > 0.22 else cfg["sat_drab"]
    img = ImageEnhance.Color(photo).enhance(sat)
    img = ImageEnhance.Contrast(img).enhance(cfg["contrast"])
    lut = [int(255 * (i / 255) ** cfg["gamma"]) for i in range(256)] * 3
    img = img.point(lut).filter(ImageFilter.UnsharpMask(radius=1.2, percent=70, threshold=2))
    a = np.asarray(img, np.float32)
    # soft form shading just inside the silhouette, like a painted field-guide plate,
    # so white bellies and pale edges still read against the white paper
    r = max(3, int(0.012 * max(w, h) * cfg.get("rim_scale", 1.0)))
    inner = np.asarray(mi.filter(ImageFilter.GaussianBlur(r)), np.float32)[..., None] / 255
    rim = np.clip((1 - inner) * 2.2, 0, 1) * m
    a = a * (1 - cfg.get("rim_strength", 0.22) * rim)
    a = a * m + 255 * (1 - m)
    img = Image.fromarray(a.clip(0, 255).astype(np.uint8))

    # crop to the bird and fit it in the box on white
    pad = int(0.06 * max(x1 - x0, y1 - y0))
    crop = img.crop((max(0, x0 - pad), max(0, y0 - pad), min(w, x1 + pad), min(h, y1 + pad)))
    bw, bh = box
    portrait = bh > bw
    fill = cfg.get("bird_fill_portrait", 0.95) if portrait else cfg["bird_fill"]
    s = min(bw * fill / crop.width, bh * fill / crop.height)
    crop = crop.resize((max(1, int(crop.width * s)), max(1, int(crop.height * s))), Image.LANCZOS)
    canvas = Image.new("RGB", box, (255, 255, 255))
    # portrait: sit the bird lower, nearer its name, like a plate with a label
    y = int((bh - crop.height) * (0.66 if portrait else 0.5)) + 4
    canvas.paste(crop, ((bw - crop.width) // 2, y))
    # paper stays paper: anything nearly white becomes white
    a = np.asarray(canvas, np.float32)
    a[(a.min(2) > 238)] = 255
    return Image.fromarray(a.astype(np.uint8)), {"chroma": round(chroma, 2), "sharp": round(sh, 1),
                                                  "bird": round(frac, 2), "sat": sat,
                                                  "edge": round(cut, 2), "straight": straight,
                                                  "would_skip": problem if checks == "report" else None}


# ------------------------------------------------------------------ dither
def _dither_py(a, taps, inks):
    h, w, _ = a.shape
    out = np.full((h, w), WHITE_I, np.uint8)
    rows = a.tolist()
    ink = [tuple(map(float, c)) for c in inks]
    for y in range(h):
        row = rows[y]
        for x in range(w):
            r, g, b = row[x]
            if r >= 254.5 and g >= 254.5 and b >= 254.5:
                continue                         # untouched paper
            best, bi = 1e18, 0
            for i, (ir, ig, ib) in enumerate(ink):
                rm = (r + ir) * 0.5
                dr, dg, db = r - ir, g - ig, b - ib
                d = (2 + rm / 256) * dr * dr + 4 * dg * dg + (2 + (255 - rm) / 256) * db * db
                if d < best:
                    best, bi = d, i
            out[y, x] = bi
            er, eg, eb = r - ink[bi][0], g - ink[bi][1], b - ink[bi][2]
            for dx, dy, k in taps:
                xx, yy = x + dx, y + dy
                if 0 <= xx < w and yy < h:
                    q = rows[yy][xx]
                    rows[yy][xx] = [q[0] + er * k, q[1] + eg * k, q[2] + eb * k]
    return out


try:                                             # optional: makes dithering ~100x faster
    import numba

    @numba.njit(cache=True)
    def _dither_nb(a, taps, inks):
        h, w, _ = a.shape
        out = np.full((h, w), 1, np.uint8)
        for y in range(h):
            for x in range(w):
                r, g, b = a[y, x, 0], a[y, x, 1], a[y, x, 2]
                if r >= 254.5 and g >= 254.5 and b >= 254.5:
                    continue
                best, bi = 1e18, 0
                for i in range(inks.shape[0]):
                    rm = (r + inks[i, 0]) * 0.5
                    dr, dg, db = r - inks[i, 0], g - inks[i, 1], b - inks[i, 2]
                    d = (2 + rm / 256) * dr * dr + 4 * dg * dg + (2 + (255 - rm) / 256) * db * db
                    if d < best:
                        best, bi = d, i
                out[y, x] = bi
                er, eg, eb = r - inks[bi, 0], g - inks[bi, 1], b - inks[bi, 2]
                for t in range(taps.shape[0]):
                    xx, yy = x + int(taps[t, 0]), y + int(taps[t, 1])
                    if 0 <= xx < w and yy < h:
                        k = taps[t, 2]
                        a[yy, xx, 0] += er * k
                        a[yy, xx, 1] += eg * k
                        a[yy, xx, 2] += eb * k
        return out
except Exception:                                # numba not installed
    _dither_nb = None

TAPS = {"atkinson": [(1, 0, 1 / 8), (2, 0, 1 / 8), (-1, 1, 1 / 8), (0, 1, 1 / 8), (1, 1, 1 / 8), (0, 2, 1 / 8)],
        "fs": [(1, 0, 7 / 16), (-1, 1, 3 / 16), (0, 1, 5 / 16), (1, 1, 1 / 16)]}


def dither(img, kind="atkinson"):
    """RGB image -> 'P' image of ink indices, matched against the panel's real colours."""
    a = np.asarray(img, np.float32).copy()
    taps = TAPS.get(kind, TAPS["atkinson"])
    if _dither_nb is not None:
        idx = _dither_nb(a, np.array(taps, np.float64), INK_ARR.astype(np.float64))
    else:
        idx = _dither_py(a, taps, INK_ARR)
    out = Image.fromarray(idx, "P")
    out.putpalette([v for _, c in INKS for v in c])
    return out


# ------------------------------------------------------------------- layout
def fit_font(path, text, max_w, start):
    size = start
    while size > 18:
        f = ImageFont.truetype(path, size)
        if f.getlength(text) <= max_w:
            return f
        size -= 2
    return ImageFont.truetype(path, size)


def star(draw, cx, cy, r, fill):
    pts = []
    for i in range(10):
        a = math.pi / 2 + i * math.pi / 5
        rr = r if i % 2 == 0 else r * 0.42
        pts.append((cx + rr * math.cos(a), cy - rr * math.sin(a)))
    draw.polygon(pts, fill=fill)


def compose(art_idx, sci, common, when, credit, cfg, favorite=False):
    """Picture (ink-index image) + crisp black text band -> full-size ink-index image."""
    w, h, band = layout(cfg)
    canvas = Image.new("P", (w, h), WHITE_I)
    canvas.putpalette([v for _, c in INKS for v in c])
    if art_idx is not None:
        canvas.paste(art_idx, (0, 0))
    if favorite and cfg.get("mark_favorites", True):
        star(ImageDraw.Draw(canvas), w - 26, 26, 13, 3)          # 3 = red ink
    fsci = name_font_path(cfg)
    f_sci = fit_font(fsci, sci, w - 40, 62)
    sci_lines = [sci]
    if f_sci.size < 40 and " " in sci:           # narrow layout: genus / species on two lines
        sci_lines = sci.split(" ", 1)
        f_sci = min((fit_font(fsci, t, w - 40, 56) for t in sci_lines), key=lambda f: f.size)
    f_com = fit_font(cfg["font_common"], common + "  \u00b7  heard 12:00 PM", w - 24, 24)
    f_cr = fit_font(cfg["font_credit"], credit or "x", w - 20, 16)

    def draw(d):
        top = h - band
        if art_idx is None:
            d.text((w // 2, top // 2), common, font=fit_font(cfg["font_common"], common, w - 80, 64),
                   fill=255, anchor="mm")
        y = top + 4
        for line in sci_lines:
            d.text((w // 2, y), line, font=f_sci, fill=255, anchor="mt")
            y += int(f_sci.size * 0.95)
        if cfg["show_common"]:
            line = common + (f"  \u00b7  heard {when}" if when else "")
            d.text((w // 2, h - 30), line, font=f_com, fill=255, anchor="mb")
        if cfg["show_credit"] and credit:
            d.text((w // 2, h - 6), credit, font=f_cr, fill=255, anchor="mb")

    mask = Image.new("L", (w, h), 0)
    draw(ImageDraw.Draw(mask))
    thr = cfg.get("text_threshold", 80)
    canvas.paste(BLACK_I, (0, 0), mask.point(lambda v: 255 if v > thr else 0))
    return canvas


def preview_rgb(idx_img):
    """Simulated look on the panel (real ink colours)."""
    return idx_img.convert("RGB")


def pure_rgb(idx_img):
    p = idx_img.copy()
    p.putpalette([v for n, _ in INKS for v in PURE[n]])
    return p.convert("RGB")


# ================================================================== panel
class Panel:
    def __init__(self, kind, cfg):
        self.kind, self.cfg, self.dev = kind, cfg, None
        if kind in ("auto", "inky"):
            try:
                from inky.auto import auto
                self.dev, self.kind = auto(ask_user=False, verbose=False), "inky"
            except Exception as e:
                if kind == "inky":
                    raise
                log.info("no Inky found (%s)", e)
        if self.dev is None and kind in ("auto", "waveshare"):
            try:
                from waveshare_epd import epd7in3e
                self.dev, self.kind = epd7in3e.EPD(), "waveshare"
            except Exception as e:
                if kind == "waveshare":
                    raise
                log.info("no Waveshare driver (%s)", e)
        if self.dev is None:
            self.kind = "none"
        log.info("display: %s", self.kind)

    def show(self, idx_img):
        out = pathlib.Path(self.cfg["cache_dir"]) / "last_frame.png"
        tmp = out.with_name("last_frame.tmp.png")
        preview_rgb(idx_img).save(tmp)
        tmp.replace(out)                         # the web page reads this file
        if idx_img.size != (W, H):              # portrait: turn it to the panel's native shape
            rot = Image.Transpose.ROTATE_90 if self.cfg["portrait_rotate"] == 90 else Image.Transpose.ROTATE_270
            idx_img = idx_img.transpose(rot)
        if self.kind == "inky":
            buf = getattr(self.dev, "buf", None)
            idx = np.array(idx_img, np.uint8)
            lut = np.array([getattr(self.dev, n) for n, _ in INKS], np.uint8)
            if buf is not None and buf.shape == idx.shape:
                buf[:, :] = lut[idx]
            else:
                self.dev.set_image(pure_rgb(idx_img), saturation=1.0)
            self.dev.show()
        elif self.kind == "waveshare":
            self.dev.init()
            self.dev.display(self.dev.getbuffer(pure_rgb(idx_img)))
            self.dev.sleep()                     # maker: don't leave it powered between refreshes
        else:
            log.info("no panel: wrote %s", out)


# ============================================================ frame logic
class Frame:
    """Runs the frame: watches BirdNET-Pi's detections, the buttons, and requests from the web page."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.src = PhotoSource(cfg)
        self.cut = Cutout(cfg)
        self.panel = Panel(cfg["display"], cfg)
        self.current = None          # {"det", "photo", "info", "time"}
        self.last_refresh = 0.0
        self.last_det = None
        self.events = queue.Queue()
        self.prefetched = {}         # sci -> (photo, art_idx, info)
        self.draw_lock = threading.RLock()
        self.restart_needed = False
        self.note = ""               # last thing that happened, for the web page
        self._db_warned = False
        self._back = 0
        self.mode = "bird"           # "bird" or "stats": what the panel shows
        self.stats_since = 0.0
        self.deferred = None         # an action waiting for the panel to finish resting
        self._buttons = self._setup_buttons()

    def _setup_buttons(self):
        try:
            from gpiozero import Button
        except ImportError:
            return []
        out = []
        for label, pin in (self.cfg.get("button_pins") or {}).items():
            if pin is None:
                continue
            try:
                b = Button(int(pin), pull_up=True, bounce_time=0.25)
                b.when_pressed = lambda lab=label, p=pin: self._pressed(lab, p)
                out.append(b)
                log.info("button %s on GPIO%s -> %s", label, pin, self.cfg.get("buttons", {}).get(label, "none"))
            except Exception as e:
                log.warning("button %s on GPIO%s unavailable: %s", label, pin, e)
        return out

    def _pressed(self, label, pin):
        log.info("button %s pressed (GPIO%s) -> %s", label, pin, self.cfg.get("buttons", {}).get(label, "none"))
        self.events.put(("button", label))

    # ------------------------------------------------------------ pictures
    def render(self, photo, cfg=None, checks=True):
        """One photo -> (ink-index picture, info) or (None, reason)."""
        cfg = cfg or self.cfg
        img, info = prepare(self.src.image(photo), self.cut, cfg, checks=checks)
        if img is None:
            return None, info
        return dither(img, cfg["dither"]), info

    def make_art(self, sci, common):
        """Try candidate photos until one passes the checks. Returns (photo, art_idx, info)."""
        tries = 0
        allowed = set(self.src.state["allowed"])
        log.info("finding a photo of %s (%s)", common or sci, sci)
        for photo in self.src.candidates(sci, common):
            if tries >= self.cfg["max_tries"]:
                break
            tries += 1
            try:
                art, info = self.render(photo, checks=photo["id"] not in allowed and not photo.get("custom"))
            except Exception as e:
                log.warning("photo %s failed: %s", photo["id"], e)
                continue
            if art is None:
                log.info("rejected photo %s: %s", photo["id"], info)
                self.src.reject(photo["id"], info)
                continue
            return photo, art, info
        return None, None, None

    def prefetch(self, sci, common):
        def job():
            try:
                self.prefetched[sci] = self.make_art(sci, common)
            except Exception as e:
                log.warning("prefetch failed: %s", e)
        threading.Thread(target=job, daemon=True).start()

    def draw(self, det, photo=None):
        """Show `det`'s bird. With `photo`, show exactly that photo (picked by hand)."""
        date, t, sci, common, conf = det
        with self.draw_lock:
            art = info = None
            cur_id = self.current and self.current["photo"] and self.current["photo"]["id"]
            if photo is not None:
                art, info = self.render(photo, checks=False)
            else:
                photo, art, info = self.prefetched.pop(sci, (None, None, None))
                if photo is not None and (photo["id"] == cur_id or not self.src.usable(photo["id"])):
                    photo = None
                if photo is None:
                    try:
                        photo, art, info = self.make_art(sci, common)
                    except Exception as e:
                        log.warning("no photo for %s: %s", sci, e)
            if photo is None and self.current and self.current["det"][2] == sci:
                self.note = f"No other usable photo of {common or sci}; kept the current one."
                log.info(self.note)
                return
            credit = photo["credit"] if photo and self.cfg["show_credit"] else ""
            fav = bool(photo) and photo["id"] in self.src.state["favorites"].get(sci, [])
            self.panel.show(compose(art, sci, common, nice_time(t), credit, self.cfg, favorite=fav))
            log.info("showing %s (%s) photo %s %s", sci, common, photo and photo["id"], info)
            if photo:
                self.src.mark_shown(sci, photo["id"], common)
            self.current = {"det": det, "photo": photo, "info": info, "time": time.time()}
            self.last_refresh = time.time()
            self.mode = "bird"
            self.note = f"Showing {common or sci}."
        self.prefetch(sci, common)               # next picture of this bird, ready for skip

    # ------------------------------------------------------------ control
    def wait_seconds(self):
        """Seconds before the panel may change again on request (buttons, web page)."""
        if self.panel.kind == "none":            # simulation on a PC: no panel to rest
            return 0
        return max(0, int(self.cfg["skip_min_gap_seconds"] - (time.time() - self.last_refresh)))

    ACTIONS = {"next": "new", "favorite": "favorite", "skip": "skip", "stats": "stats", "prev": "prev"}

    def show_stats(self):
        import stats
        with self.draw_lock:
            img, skipped = stats.render(self.cfg)
            self.panel.show(img)
            self.mode, self.stats_since, self.last_refresh = "stats", time.time(), time.time()
            self.note = "Showing the stats page." + (f" Didn't fit: {', '.join(skipped)}." if skipped else "")

    def handle(self, ev):
        kind = ev[0]
        if kind == "button":                     # a physical button: look up what it's set to do
            kind = self.ACTIONS.get(self.cfg.get("buttons", {}).get(ev[1], "none"))
            if not kind:
                return
            ev = (kind,)
        if kind == "favorite":                   # toggles at once; the star appears with the redraw
            cur = self.current
            if self.mode != "bird" or not cur or not cur["photo"]:
                return
            sci, pid = cur["det"][2], cur["photo"]["id"]
            on = ev[1] if len(ev) > 1 else pid not in self.src.state["favorites"].get(sci, [])
            self.src.favorite(sci, pid, on)
            self.note = ("Favourite: " if on else "No longer a favourite: ") + (cur["det"][3] or sci) + "."
            if not self.cfg.get("mark_favorites", True):
                return
            ev, kind = ("redraw",), "redraw"
        if kind in ("skip", "new", "redraw", "stats", "show_stats", "prev", "show", "back") and self.wait_seconds():
            self.deferred = ev                   # panel is resting; do it as soon as it may refresh
            log.info("%s: panel resting, will do it in %s s", kind, self.wait_seconds())
            return
        log.info("action: %s", kind)
        if kind == "show_stats":
            return self.show_stats()
        if kind == "stats":                      # the stats button toggles
            if self.mode == "stats":
                kind = "back"
            else:
                return self.show_stats()
        if kind in ("skip", "new", "redraw", "back") and not self.current:
            return
        if kind == "skip":                       # bad photo: hide it for good, show another
            if self.mode == "stats":             # nothing to hide on the stats page: just go back
                return self.draw(self.current["det"], self.current["photo"])
            if self.current["photo"]:
                sci, pid = self.current["det"][2], self.current["photo"]["id"]
                self.src.block(pid, sci=sci)
                self.src.favorite(sci, pid, False)
            self.draw(self.current["det"])
        elif kind == "new":                      # just a different photo
            self.draw(self.current["det"])
        elif kind in ("redraw", "back"):         # same photo (new settings, star, or back from stats)
            self.draw(self.current["det"], self.current["photo"])
        elif kind == "prev":
            try:
                sp = recent_species(self.cfg)
            except sqlite3.Error:
                sp = []
            if sp:
                self._back = (self._back + 1) % len(sp)
                self.draw(sp[self._back])
        elif kind == "show":                     # ("show", sci, common, photo_id or None, time)
            _, sci, common, pid, t = ev
            det = (dt.date.today().isoformat(), t or "", sci, common, 1.0)
            photo = self.src.find(sci, pid, common) if pid else None
            self.draw(det, photo)

    def request(self, *ev):
        """Queue an action from the web page. Returns a note for the page."""
        self.events.put(ev)
        wait = self.wait_seconds()
        return f"The panel just refreshed; this will happen in about {wait} s." if wait else ""

    def update_settings(self, changes):
        """Apply settings from the web page right away and save them to config.json."""
        changes = {k: v for k, v in changes.items() if k in DEFAULTS and self.cfg.get(k) != v}
        if not changes:
            return []
        save_config(changes)
        self.cfg.update(changes)
        if RESTART_KEYS & changes.keys():
            self.restart_needed = True
        if {"min_bird_fraction", "max_bird_fraction", "min_sharpness", "max_edge_cut",
                "max_straight_bottom", "licenses"} & changes.keys():
            self.src.clear_rejections()          # give photos another chance under the new rules
        if "licenses" in changes or "pool_size" in changes:
            for f in (self.src.dir / "pools").glob("*.json"):
                f.unlink()
        self.prefetched.clear()
        return sorted(changes)

    def status(self):
        cur = self.current
        out = {"display": self.panel.kind, "wait": self.wait_seconds(), "note": self.note,
               "restart_needed": self.restart_needed, "quiet": in_quiet_hours(self.cfg),
               "mode": self.mode, "pending": bool(self.deferred),
               "last_refresh": self.last_refresh,
               "next_auto": max(0, int(self.cfg["min_refresh_seconds"] - (time.time() - self.last_refresh))),
               "showing": None}
        if cur:
            date, t, sci, common, conf = cur["det"]
            ph = cur["photo"] or {}
            out["showing"] = {"sci": sci, "common": common, "heard": nice_time(t), "date": date,
                              "id": ph.get("id"), "credit": ph.get("credit", ""), "custom": bool(ph.get("custom")),
                              "favorite": ph.get("id") in self.src.state["favorites"].get(sci, []),
                              "since": cur["time"]}
        return out

    # ------------------------------------------------------------ main loop
    def run(self):
        while True:
            try:
                timeout = self.cfg["poll_seconds"]
                if self.deferred:                # wake up as soon as the panel may refresh again
                    timeout = min(timeout, max(1, self.wait_seconds()))
                ev = self.events.get(timeout=timeout)
            except queue.Empty:
                ev = None
            if ev is None and self.deferred and not self.wait_seconds():
                ev, self.deferred = self.deferred, None
            if ev is None and self.mode == "stats" and self.current and self.cfg.get("stats_return_minutes") \
                    and time.time() - self.stats_since > self.cfg["stats_return_minutes"] * 60:
                ev = ("back",)
            if ev:
                try:
                    self.handle(ev)
                except Exception as e:
                    log.exception("action %s failed", ev)
                    self.note = f"That didn't work: {e}"
                continue
            now = time.time()
            try:
                dets = latest_detections(self.cfg, 20)
            except sqlite3.Error as e:
                if not self._db_warned:
                    log.warning("BirdNET-Pi database not readable (%s); waiting for it", e)
                    self._db_warned = True
                continue
            if not dets:
                continue
            newest = dets[0]
            due = now - self.last_refresh >= self.cfg["min_refresh_seconds"]
            stale = now - self.last_refresh >= self.cfg["daily_refresh_hours"] * 3600
            if (newest != self.last_det and due and not in_quiet_hours(self.cfg)) or stale:
                self._back = 0
                self.last_det = newest
                try:
                    self.draw(newest)
                except Exception:
                    log.exception("drawing failed")


def nice_time(t):
    try:
        return dt.datetime.strptime(t, "%H:%M:%S").strftime("%I:%M %p").lstrip("0")
    except (ValueError, TypeError):
        return t or ""


def in_quiet_hours(cfg, now=None):
    if not cfg["quiet_hours"]:
        return False
    now = (now or dt.datetime.now()).strftime("%H:%M")
    a, b = cfg["quiet_hours"]
    return (a <= now < b) if a < b else (now >= a or now < b)


# ================================================================== demo
def demo(cfg, species, count, outdir):
    """Pull real photos for each species and save panel-accurate previews + a contact sheet."""
    outdir = pathlib.Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    src, cut = PhotoSource(cfg), Cutout(cfg)
    tiles, credits = [], []
    for sci in species:
        got = 0
        for photo in src.candidates(sci):
            if got >= count:
                break
            t0 = time.time()
            img, info = prepare(src.image(photo), cut, cfg)
            if img is None:
                print(f"  {sci}: skipped photo {photo['id']} - {info}")
                continue
            frame = compose(dither(img, cfg["dither"]), sci, "", "", photo["credit"], cfg)
            name = f"{sci.replace(' ', '_')}_{photo['id']}.png"
            preview_rgb(frame).save(outdir / name)
            tiles.append(preview_rgb(frame))
            credits.append(f"{name}: {photo['credit']}  {photo['url']}")
            got += 1
            print(f"  {sci}: {name}  ({time.time() - t0:.1f}s, {info})")
    if tiles:
        cols = 2
        sheet = Image.new("RGB", (cols * 820 + 20, ((len(tiles) + cols - 1) // cols) * 500 + 20), (60, 55, 50))
        for i, t in enumerate(tiles):
            sheet.paste(t, (20 + (i % cols) * 820, 20 + (i // cols) * 500))
        sheet.save(outdir / "contact_sheet.png")
        (outdir / "credits.txt").write_text("\n".join(credits), encoding="utf-8")
        print(f"\nSaved {len(tiles)} previews + contact_sheet.png in {outdir.resolve()}")


def main():
    ap = argparse.ArgumentParser(description="BirdNET-Pi e-ink frame")
    ap.add_argument("--demo", nargs="+", metavar="SCIENTIFIC_NAME", help="preview real iNaturalist photos")
    ap.add_argument("--count", type=int, default=3, help="photos per species in --demo")
    ap.add_argument("--out", default=str(HERE / "demo_output"))
    ap.add_argument("--image", help="process a local photo instead (with --sci/--common)")
    ap.add_argument("--sci", default="Baeolophus bicolor")
    ap.add_argument("--common", default="Tufted Titmouse")
    ap.add_argument("--dither", choices=["atkinson", "fs"])
    ap.add_argument("--portrait", action="store_true", help="480x800 layout")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = load_config()
    if a.dither:
        cfg["dither"] = a.dither
    if a.portrait:
        cfg["orientation"] = "portrait"
    if a.demo:
        demo(cfg, a.demo, a.count, a.out)
    elif a.image:
        img, info = prepare(Image.open(a.image), Cutout(cfg), cfg)
        print(info)
        out = pathlib.Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        frame = compose(dither(img, cfg["dither"]) if img else None, a.sci, a.common, "7:42 AM", "", cfg)
        preview_rgb(frame).save(out / "image_preview.png")
        print("wrote", out / "image_preview.png")
    else:
        frame = Frame(cfg)
        if cfg["webui"]:
            import webui
            webui.start(frame, cfg["webui_host"], cfg["webui_port"])
        frame.run()


if __name__ == "__main__":
    main()
