#!/usr/bin/env python3
"""
birdframe.py v5.5 - BirdNET-Pi e-ink picture frame.

Every time BirdNET-Pi hears a bird, the frame pulls a fresh, openly licensed
Wikipedia or iNaturalist photo of that species, cuts the bird out onto white "paper",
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
import atexit
import collections
import datetime as dt
import faulthandler
import hashlib
import html
import io
import itertools
import json
import math
import logging
import logging.handlers
import pathlib
import platform
import queue
import random
import re
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import contextmanager

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

HERE = pathlib.Path(__file__).resolve().parent
log = logging.getLogger("birdframe")
VERSION = "5.6.1"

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
    # where pictures may come from, the first choice first (prints = other 1800s bird artists). When one has
    # nothing of a bird, the next one in this list is tried. A source that isn't listed is never used.
    "photo_sources": ["wikipedia", "inaturalist", "prints", "audubon"],
    # how often each is picked, relative to the others; 0 = only when the others have nothing
    "source_shares": {"audubon": 0, "prints": 0, "wikipedia": 50, "inaturalist": 50},
    "arrangement": "single",         # single (the last bird heard) | collage (all birds heard lately)
    "collage_span": "rolling",       # rolling (heard in the last collage_hours) | daily (heard since collage_reset)
    "collage_hours": 24,
    "collage_reset": "00:00",        # daily: when the collage starts over
    "collage_max": 8,
    "min_cutout_sure": 0.82,         # skip a photo when the cut-out is less sure than this (0 = never)
    "licenses": ["cc0", "cc-by", "cc-by-sa", "cc-by-nc", "cc-by-nc-sa"],      # iNaturalist only; Wikipedia's photos are all free to use
    "pool_size": 80,                 # top-favourited research-grade photos per species
    "pool_max_age_days": 30,
    "max_tries": 6,                  # candidate photos tried before giving up
    # cut-out + quality checks
    "cutout_model": "u2netp",
    "cutout_model_url": "https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2netp.onnx",
    "cutout_threads": 2,             # leave the Pi's other cores to BirdNET
    "cutout_idle_seconds": 120,      # free the model's memory when it hasn't been used for this long
    "min_bird_fraction": 0.04,       # bird must fill at least this much of the photo
    "max_bird_fraction": 0.80,       # more than this = cut-out probably failed
    "min_sharpness": 12.0,           # reject blurry photos (higher = stricter)
    "max_edge_cut": 0.20,            # reject if the photo's edge cuts off more than this much of the bird (1 = off)
    "max_straight_bottom": 0.45,     # reject a long straight cut along the bottom, e.g. belly hidden
                                     # behind a branch or feeder (share of bird width; 1 = off)
    "bird_fill": 0.86,               # how much of the picture area the bird fills
    "bird_fill_portrait": 0.95,      # same, in portrait (birds are usually wider than tall)
    "rim_strength": 0.12,            # soft shading inside the bird's outline (0 = off)
    "rim_scale": 1.0,                # width of that shading
    # look
    "sat_colourful": 1.15,           # saturation boost for colourful birds
    "sat_drab": 1.05,                # ...and for grey/brown birds
    "contrast": 1.04,
    "gamma": 0.95,                   # <1 lifts mid-tones
    "dither": "fs",                  # fs (truest colours) | atkinson (bolder, loses shading)
    # behaviour
    "min_confidence": 0.75,
    "poll_seconds": 30,
    "change_on": "detection",        # detection (only when a bird is heard, also the same one) | timer
    "change_seconds": 1800,          # timer: how often
    "min_refresh_seconds": 300,      # panel maker: >= 180 s between refreshes
    "skip_min_gap_seconds": 20,
    "daily_refresh_hours": 23,       # panel maker: refresh at least every 24 h
    "quiet_hours": [],               # e.g. ["23:00", "05:30"]
    "ignore": ["Engine", "Siren", "Dog", "Gun", "Fireworks", "Power tools",
               "Human vocal", "Human non-vocal", "Human whistle"],
    "favorite_share": 0.5,           # chance the next photo is one of the species' favourites (1 = only favourites)
    "mark_favorites": True,          # small red star in the corner when the photo is a favourite
    # buttons: what each one does (next | favorite | skip | stats | prev | layout | none)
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
                "webui", "webui_host", "webui_port", "cutout_model", "cutout_model_url", "cutout_threads"}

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
        saved = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        cfg.update(saved)
        if saved.get("photo_sources") and "source_shares" not in saved:
            # from before 5.5: the chosen sources were mixed evenly, with these as a hidden fallback
            spare = [s for s in ("prints", "wikipedia", "inaturalist") if s not in saved["photo_sources"]]
            cfg["source_shares"] = dict.fromkeys(saved["photo_sources"], 50) | dict.fromkeys(spare, 0)
            cfg["photo_sources"] = saved["photo_sources"] + spare
    return cfg


SOURCES = {"audubon": "Audubon's drawings", "prints": "other old prints", "wikipedia": "Wikipedia", "inaturalist": "iNaturalist"}


def picture_sources(cfg):
    """The sources in use, first choice first, each with its share: {"audubon": 70.0, "wikipedia": 0.0}."""
    names = [s for s in dict.fromkeys(cfg.get("photo_sources") or []) if s in SOURCES] or ["wikipedia", "inaturalist"]
    shares = cfg.get("source_shares") or {}
    out = {}
    for s in names:
        try:
            out[s] = max(0.0, float(shares.get(s, 50)))
        except (TypeError, ValueError):
            out[s] = 50.0
    return out


def save_config(changes):
    """Merge `changes` into config.json (keeps anything else already in it)."""
    cur = json.loads(CONFIG_FILE.read_text(encoding="utf-8")) if CONFIG_FILE.exists() else {}
    cur.update(changes)
    CONFIG_FILE.write_text(json.dumps(cur, indent=2), encoding="utf-8")


# =================================================================== logs
class LogBuffer(logging.Handler):
    """Keeps the latest log lines in memory for the web page's Logs tab."""

    def __init__(self, size=1500):
        super().__init__()
        self.lines, self.last = collections.deque(maxlen=size), 0

    def add(self, level, text):
        self.last += 1
        self.lines.append((self.last, level, text))

    def emit(self, record):
        try:
            self.add(record.levelname, self.format(record))
        except Exception:
            self.handleError(record)

    def after(self, n):
        self.acquire()
        try:
            if n > self.last:                    # the page is older than this run: send everything
                n = 0
            return [x for x in self.lines if x[0] > n]
        finally:
            self.release()


LOGS = LogBuffer()
STAGE = {"text": "", "since": 0.0}               # what the picture maker is doing right now


def stage(text, *args):
    """Log a step and remember it, so the web page can show what's going on."""
    text = text % args if args else text
    STAGE.update(text=text, since=time.time())
    if text:
        log.info("  %s", text)


def memory():
    """Memory used by the frame and left on the Pi, in MB (empty on a PC)."""
    try:
        rss = re.search(r"VmRSS:\s+(\d+)", pathlib.Path("/proc/self/status").read_text())
        info = pathlib.Path("/proc/meminfo").read_text()
        free = re.search(r"MemAvailable:\s+(\d+)", info)
        total = re.search(r"MemTotal:\s+(\d+)", info)
        return {"used": int(rss[1]) // 1024, "free": int(free[1]) // 1024, "total": int(total[1]) // 1024}
    except (OSError, TypeError):
        return {}


def memory_text():
    m = memory()
    return f"memory: frame {m['used']} MB, {m['free']} of {m['total']} MB free" if m else "memory: not measured here"


def _out_of_memory_kills():
    """After an unclean stop: did Linux kill something for lack of memory?"""
    try:
        r = subprocess.run(["journalctl", "-k", "--no-pager", "-o", "short", "--since", "-1day"],
                           capture_output=True, text=True, timeout=20)
        return [x for x in r.stdout.splitlines() if re.search(r"out of memory|oom-kill", x, re.I)][-3:]
    except (OSError, subprocess.SubprocessError):
        return []


def setup_logging(cfg):
    """Log to the console, to cache/birdframe.log and to the web page; report a crash of the previous run."""
    folder = pathlib.Path(cfg["cache_dir"])
    folder.mkdir(parents=True, exist_ok=True)
    path, crash, running = folder / "birdframe.log", folder / "crash.txt", folder / "running"
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S")
    if path.exists():                            # what happened before the restart
        level = "INFO"
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines()[-400:]:
            found = re.match(r"\d{4}-\S+ \S+ ([A-Z]+) ", line)
            level = found[1] if found else level
            LOGS.add(level, line)
    to_file = logging.handlers.RotatingFileHandler(path, maxBytes=500_000, backupCount=2, encoding="utf-8")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for h in (logging.StreamHandler(), to_file, LOGS):
        h.setFormatter(fmt)
        root.addHandler(h)

    log.info("=" * 60)
    log.info("bird frame %s starting: Python %s on %s %s", VERSION, platform.python_version(),
             platform.system(), platform.machine())
    log.info("settings: %s | cache: %s | %s", CONFIG_FILE if CONFIG_FILE.exists() else "defaults", folder, memory_text())
    if running.exists():
        log.warning("the last run ended unexpectedly (crash, out of memory, or power cut); "
                    "its last lines are just above")
        for line in _out_of_memory_kills():
            log.warning("from the system log: %s", line)
    if crash.exists() and crash.stat().st_size:
        log.error("crash report from the last run:\n%s", crash.read_text(encoding="utf-8", errors="replace")[-6000:])
    running.write_text(str(time.time()))

    def goodbye():
        log.info("stopped")
        running.unlink(missing_ok=True)
    atexit.register(goodbye)
    faulthandler.enable(crash.open("w", encoding="utf-8"))       # crashes inside native libraries

    def uncaught(kind, value, tb, where="the main program"):
        if issubclass(kind, KeyboardInterrupt):
            log.info("stopped with Ctrl+C")
        else:
            log.critical("CRASH in %s", where, exc_info=(kind, value, tb))
    sys.excepthook = uncaught
    threading.excepthook = lambda a: uncaught(a.exc_type, a.exc_value, a.exc_traceback,
                                              f"thread {a.thread.name if a.thread else '?'}")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))        # systemctl stop/restart is a clean stop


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


def last_reset(cfg, now=None):
    """When the collage last started over (with "collage_span": "daily")."""
    now = now or dt.datetime.now()
    try:
        at = dt.datetime.strptime(cfg["collage_reset"], "%H:%M").time()
    except (ValueError, TypeError):
        at = dt.time()
    reset = dt.datetime.combine(now.date(), at)
    return reset if reset <= now else reset - dt.timedelta(days=1)


def collage_birds(cfg, now=None):
    """(the birds that belong in the collage now, newest first; which time that is, in words).
    After a daily reset the day before stays until the first bird is heard, so there's always something to show."""
    now = now or dt.datetime.now()
    if cfg["collage_span"] != "daily":
        hours = cfg["collage_hours"]
        return (collage_species(cfg, now - dt.timedelta(hours=hours)),
                "in the last hour" if hours == 1 else f"in {hours} hours" if hours < 48 else f"in {hours // 24} days")
    reset = last_reset(cfg, now)
    at = "midnight" if not (reset.hour or reset.minute) else "noon" if (reset.hour, reset.minute) == (12, 0) \
        else nice_time(reset.strftime("%H:%M:%S"))
    species = collage_species(cfg, reset)
    before = [] if species else collage_species(cfg, reset - dt.timedelta(days=1), reset)
    return (before, f"in the day up to {at}") if before else (species, f"since {at}")


def collage_species(cfg, since, until=None):
    """Birds heard in that time, newest first: (sci, common, detections, last date, last time)."""
    until = until.strftime("%Y-%m-%d %H:%M:%S") if until else "9999"
    with sqlite3.connect(f"file:{cfg['db_path']}?mode=ro", uri=True, timeout=5) as con:
        rows = con.execute(
            "SELECT Sci_Name, Com_Name, COUNT(*), MAX(Date || ' ' || Time) AS last FROM detections "
            "WHERE Date >= ? AND Date || ' ' || Time >= ? AND Date || ' ' || Time < ? AND Confidence >= ? "
            "GROUP BY Sci_Name ORDER BY last DESC",
            (since.strftime("%Y-%m-%d"), since.strftime("%Y-%m-%d %H:%M:%S"), until, cfg["min_confidence"])).fetchall()
    ignore = set(cfg["ignore"])
    return [(s, c, n, *last.split(" ", 1)) for s, c, n, last in rows if c not in ignore][:cfg["collage_max"]]


# ============================================================ iNaturalist
class PhotoSource:
    """Openly licensed Wikipedia and iNaturalist photos per species, plus photos added by hand.

    State (cache/photo_state.json), photo ids stored as strings:
      blocked   - hidden for good (skip button, or "hide" on the web page)
      rejected  - failed the automatic checks, with the reason (cleared when settings change)
      allowed   - shown even though the automatic checks don't like them
      favorites - species -> ids picked more often
      shown     - species -> recently shown ids (so photos rotate)
      custom    - species -> photos uploaded on the web page
    """
    API = "https://api.inaturalist.org/v1/"
    # v2 sends only the fields asked for: about 40 KB a species, where v1 sends 18 MB (enough to crash a small Pi)
    API2 = "https://api.inaturalist.org/v2/"
    FIELDS = ("(faves_count:!t,photos:(id:!t,url:!t,license_code:!t,attribution:!t,"
              "original_dimensions:(width:!t,height:!t)))")
    WIKI = "https://en.wikipedia.org/w/api.php"
    # 1800s bird plates already cut out and named by species, from the Fugleramme project (CC BY-SA 4.0).
    # Fixed to one version, so the index and the files always match.
    ART = ("https://raw.githubusercontent.com/arnegiacomo/fugleramme/"
           "69cefd5b457136771545f75d56337d3e0a589591/assets/artwork/classic/")
    ARTISTS = {"audubon": "John James Audubon", "gould": "John Gould", "vonwright": "von Wright brothers",
               "fuertes": "Louis Agassiz Fuertes", "dresser": "H. E. Dresser", "dekay": "J. W. Hill (De Kay)",
               "keulemans": "J. G. Keulemans", "wilson": "Alexander Wilson", "swainson": "William Swainson",
               "levaillant": "F. Levaillant", "baird": "S. F. Baird", "cassin": "John Cassin",
               "vieillot": "L. P. Vieillot", "bonaparte": "C. L. Bonaparte", "catesby": "Mark Catesby"}
    # pictures in bird articles that aren't a good portrait of the bird
    WIKI_SKIP = re.compile(r"\b(nests?|eggs?|map|range|distribution|chicks?|nestlings?|fledglings?|juveniles?|newborn|"
                           r"week old|skeleton|skull|feathers?|specimens?|museum|mhnt|stamp|illustration|painting|"
                           r"plate|drawing|pair|flock|feeding|habitat)\b", re.I)

    def __init__(self, cfg):
        import requests
        self.rq = requests
        self.cfg = cfg
        self.dir = pathlib.Path(cfg["cache_dir"])
        for sub in ("pools", "pools/wikipedia", "pools/inaturalist", "pools/prints", "photos", "custom", "masks", "cutouts", "ready"):
            (self.dir / sub).mkdir(parents=True, exist_ok=True)
        self.state_file = self.dir / "photo_state.json"
        self._prints = None
        self.state = json.loads(self.state_file.read_text(encoding="utf-8")) if self.state_file.exists() else {}
        st = self.state
        st["blocked"] = [str(x) for x in st.get("blocked", [])]
        for k in ("rejected", "favorites", "shown", "custom", "names", "blocked_sci"):
            st.setdefault(k, {})
        st.setdefault("allowed", [])
        st["shown"] = {s: [str(x) for x in v] for s, v in st["shown"].items()}
        # each bird's current picture: the same on its own, in the collage and on the collage page
        st.setdefault("picture", {s: v[-1] for s, v in st["shown"].items() if v})
        st.pop("collage", None)                  # 5.3 chose separate ones for the collage
        self.lock = threading.RLock()

    def _save(self):
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=1), encoding="utf-8")
        tmp.replace(self.state_file)

    def _get(self, path, params, api=API):
        t0 = time.time()
        r = self.rq.get(api + path, params=params, headers=UA, timeout=20)
        log.info("  iNaturalist answered %s for %s in %.1fs (%d KB)", r.status_code, path, time.time() - t0,
                 len(r.content) // 1024)
        r.raise_for_status()
        time.sleep(1.0)                          # be polite: <= 1 request/second
        return r.json()

    def _picked(self, taxon_id):
        """The photos iNaturalist's community chose for the species' own page: the bird at its most typical."""
        res = self._get(f"taxa/{taxon_id}", {"fields": "(taxon_photos:(photo:(id:!t,url:!t,license_code:!t,attribution:!t)))"},
                        self.API2).get("results", [])
        photos = [p["photo"] for p in res[0].get("taxon_photos", [])] if res else []
        return [{"id": str(ph["id"]), "url": ph["url"].replace("/square.", "/large."),
                 "credit": credit_line(ph.get("attribution", ""), ph["license_code"]),
                 "faves": 5 if n < 5 else 3}     # the first ones are the species' main photos
                for n, ph in enumerate(photos) if ph.get("license_code") in self.cfg["licenses"]]

    def _query(self, **taxon):
        params = dict(quality_grade="research", photos="true", per_page=self.cfg["pool_size"],
                      order_by="votes", photo_license=",".join(self.cfg["licenses"]), fields=self.FIELDS, **taxon)
        out = []
        for obs in self._get("observations", params, self.API2).get("results", []):
            for ph in obs.get("photos", [])[:2]:
                if ph.get("license_code") not in self.cfg["licenses"]:
                    continue
                dims = ph.get("original_dimensions") or {}
                if min(dims.get("width", 0), dims.get("height", 0)) < 600:
                    continue
                out.append({"id": str(ph["id"]), "url": ph["url"].replace("/square.", "/large."),
                            "credit": credit_line(ph.get("attribution", ""), ph["license_code"]),
                            "faves": min(obs.get("faves_count", 0), 1)})   # most-liked often means odd, not typical
        return out

    def search(self, q):
        res = self._get("taxa/autocomplete", {"q": q, "per_page": 8, "rank": "species", "iconic_taxa": "Aves"})
        return [{"sci": t["name"], "common": t.get("preferred_common_name") or ""}
                for t in res.get("results", [])]

    def inat_pool(self, sci, common=""):
        f = self.dir / "pools" / "inaturalist" / (sci.replace(" ", "_") + ".json")
        if f.exists() and time.time() - f.stat().st_mtime < self.cfg["pool_max_age_days"] * 86400:
            photos = json.loads(f.read_text(encoding="utf-8"))
            for p in photos:
                p["id"] = str(p["id"])
            return photos
        taxon = None
        for q in (sci, common):                  # by either name, in case the two sides name the bird differently
            found = self._get("taxa", {"q": q, "rank": "species", "iconic_taxa": "Aves", "per_page": 5,
                                       "fields": "(id:!t,name:!t)"}, self.API2).get("results", []) if q else []
            taxon = next((t for t in found if t["name"] == sci), found[0] if found else None)
            if taxon:
                break
        photos = []
        if taxon:
            photos = self._picked(taxon["id"])
            have = {p["id"] for p in photos}
            photos += [p for p in self._query(taxon_id=taxon["id"]) if p["id"] not in have]
        write_file(f, json.dumps(photos).encode())
        log.info("  iNaturalist: %d photos of %s", len(photos), common or sci)
        return photos

    def _wiki(self, **params):
        t0 = time.time()
        r = self.rq.get(self.WIKI, params=dict(params, action="query", format="json", formatversion=2, redirects=1),
                        headers=UA, timeout=20)
        log.info("  Wikipedia answered %s in %.1fs", r.status_code, time.time() - t0)
        r.raise_for_status()
        return r.json().get("query", {}).get("pages", [])

    def wiki_pool(self, sci, common=""):
        """Photos from the species' Wikipedia article: its main photo, then others that name the bird."""
        f = self.dir / "pools" / "wikipedia" / (sci.replace(" ", "_") + ".json")
        if f.exists() and time.time() - f.stat().st_mtime < self.cfg["pool_max_age_days"] * 86400:
            return json.loads(f.read_text(encoding="utf-8"))
        page = None
        for title in (sci, common):
            found = self._wiki(titles=title, prop="pageimages|images", piprop="name", pilicense="free",
                               imlimit=100) if title else []
            if found and not found[0].get("missing"):
                page = found[0]
                break
        photos = []
        if page:
            lead = page.get("pageimage", "").replace("_", " ")
            names = {x.lower().replace("-", " ") for x in (sci, common, page["title"]) if x}
            files = [lead] if lead else []
            for im in page.get("images", []):
                name = im["title"].split(":", 1)[-1]
                plain = " ".join(re.sub(r"[_\-.,()]+", " ", name.lower()).split())
                if name != lead and name.lower().endswith((".jpg", ".jpeg")) and not self.WIKI_SKIP.search(plain) \
                        and any(n in plain for n in names):
                    files.append(name)
            files = [n for n in files if n.lower().endswith((".jpg", ".jpeg", ".png"))][:20]
            for p in self._wiki(titles="|".join("File:" + n for n in files), prop="imageinfo",
                                iiprop="url|size|extmetadata", iiurlwidth=960,
                                iiextmetadatafilter="Artist|LicenseShortName") if files else []:
                info = (p.get("imageinfo") or [{}])[0]
                if not info.get("url") or min(info.get("width", 0), info.get("height", 0)) < 600:
                    continue
                name = p["title"].split(":", 1)[-1]
                url = (info.get("thumburl") or info["url"]).split("?")[0]
                meta = info.get("extmetadata") or {}
                who = re.sub(r"<[^>]+>", " ", meta.get("Artist", {}).get("value", ""))
                who = re.sub(r"https?://(www\.)?", "", " ".join(html.unescape(who).split()))
                lic = meta.get("LicenseShortName", {}).get("value", "free licence")
                photos.append({"id": "w" + hashlib.sha1(name.encode()).hexdigest()[:12], "url": url,
                               "thumb": url.replace("/960px-", "/500px-"), "credit": credit_line(who, lic, "Wikipedia"),
                               "faves": 5 if name == lead else 3, "page": info.get("descriptionurl", "")})
            photos.sort(key=lambda p: -p["faves"])
        write_file(f, json.dumps(photos).encode())
        log.info("  Wikipedia: %d photos of %s", len(photos), common or sci)
        return photos

    def prints(self, sci, audubon=None, online=True):
        """Cut-out drawings of a species from old bird books. audubon=True/False: only his / only the others'."""
        if self._prints is None:
            f = self.dir / "pools" / "prints" / "index.json"
            if not f.exists():
                if not online:
                    return []
                stage("getting the list of old bird prints (one time)")
                r = self.rq.get(self.ART + "manifest.json", headers=UA, timeout=30)
                r.raise_for_status()
                index = {}
                for path, entry in r.json().items():
                    stem = path.rsplit("/", 1)[-1].removesuffix(".webp")
                    index.setdefault(re.sub(r"-\d+$", "", stem), []).append([stem, entry["source"], entry.get("url", "")])
                write_file(f, json.dumps(index).encode())
                log.info("  old bird prints: %d drawings of %d species", sum(map(len, index.values())), len(index))
            self._prints = json.loads(f.read_text(encoding="utf-8"))
        return [{"id": "a-" + stem, "url": f"{self.ART}birds/{stem}.webp", "thumb": f"{self.ART}birds/{stem}.webp",
                 "credit": f"Art: {self.ARTISTS.get(who, who.title())} \u00b7 CC BY-SA 4.0 \u00b7 Fugleramme",
                 "faves": 5 if who == "audubon" else 4, "page": page, "print": True}
                for stem, who, page in self._prints.get(sci.lower().replace(" ", "-"), [])
                if audubon is None or (who == "audubon") == audubon]

    def _from(self, names, sci, common):
        """Pictures from the named sources: (pictures, last error)."""
        get = {"audubon": lambda: self.prints(sci, True), "prints": lambda: self.prints(sci, False),
               "wikipedia": lambda: self.wiki_pool(sci, common), "inaturalist": lambda: self.inat_pool(sci, common)}
        found, problem = [], None
        for name in names:
            try:
                found += get[name]() if name in get else []
            except Exception as e:
                log.warning("couldn't get %s pictures of %s: %s", name, common or sci, e)
                problem = e
        return found, problem

    def pool(self, sci, common=""):
        """Every picture the frame may use for a bird: hand-added photos first, then the chosen sources in order."""
        with self.lock:
            custom = [dict(p, custom=True, faves=0) for p in self.state["custom"].get(sci, [])]
        found, problem = self._from(picture_sources(self.cfg), sci, common)
        if problem and not found and not custom:
            raise problem
        return custom + found

    @staticmethod
    def source_of(p):
        pid = p["id"]
        return ("custom" if p.get("custom") else "wikipedia" if pid[0] == "w" else "inaturalist" if pid[:2] != "a-"
                else "audubon" if "Audubon" in p["credit"] else "prints")

    def usable(self, pid):
        pid = str(pid)
        with self.lock:
            if pid in self.state["blocked"]:
                return False
            return pid not in self.state["rejected"] or pid in self.state["allowed"]

    def candidates(self, sci, common="", other_than=None):
        """Usable pictures in the order to try, one at a time, so a source is only asked when it's its turn.

        Maybe a favourite first. Then one source is picked by its share; when it has nothing usable of this bird,
        the others follow in the order of the list. other_than: an id to leave out (what's showing now); a
        source with share 0 doesn't step in just because the only drawing of a bird is already showing."""
        with self.lock:
            shown = list(self.state["shown"].get(sci, []))
            favs, gone = set(self.state["favorites"].get(sci, [])), {other_than}
        recent, last, who = set(shown), shown[-1] if shown else None, common or sci
        shares, problem, only_one, count = picture_sources(self.cfg), None, False, 0

        def line_up(photos):
            """New ones before ones already shown, better ones more often first, the latest one shown last."""
            ok = [p for p in photos if p["id"] not in gone and self.usable(p["id"])]
            ok = [p for p in ok if p["id"] not in recent] or ok
            return sorted(ok, key=lambda p: (p["id"] == last, -min(p["faves"], 5) + random.random() * 4))

        def ask(name):
            nonlocal problem
            found, bad = self._from([name], sci, common)
            problem = problem or bad
            return line_up(found), any(p["id"] == other_than and self.usable(p["id"]) for p in found)

        mine = [p for p in self.cached_pool(sci) if p.get("custom")]
        if favs and random.random() < self.cfg.get("favorite_share", 0.5):
            fav = [p for p in self.cached_pool(sci) if p["id"] in favs and self.source_of(p) in ("custom", *shares)]
            for p in line_up(fav)[:1]:
                gone.add(p["id"])
                count += 1
                yield p

        groups, left = [], {s: n for s, n in shares.items() if n > 0}
        total = sum(left.values())
        while left:                              # pick a source by its share
            name = random.choices(list(left), list(left.values()))[0]
            pics, showing = ask(name)
            log.info("  picked %s (%.0f%% of the time)%s", SOURCES[name], shares[name] / total * 100,
                     "" if pics else ": it only has the one showing now" if showing else f": nothing usable of {who}")
            if pics or not showing:
                groups = [(name, pics)]
                break
            del left[name]
            only_one = True
        first = [name for name, _ in groups]
        spare = []
        for name, pics in groups + [("custom", None)] + [(s, None) for s in shares if s not in first]:
            if pics is None:
                if only_one and name != "custom" and not shares[name]:
                    continue                     # it's a fallback for birds the others don't have, not for variety
                pics = line_up(mine) if name == "custom" else ask(name)[0]
                if pics:
                    log.info("  next: %s", "your own photos" if name == "custom" else SOURCES[name])
            for p in pics[:4]:                   # a few from each before moving on, then the rest
                count += 1
                yield p
            spare += pics[4:]
        yield from spare
        if problem and not count and not only_one:
            raise problem

    def image(self, photo):
        if photo.get("custom"):
            return Image.open(self.dir / "custom" / photo["file"]).convert("RGB")
        f = self.dir / "photos" / f"{photo['id']}.jpg"
        for last in (False, True):
            if not f.exists():
                stage("downloading photo %s", photo["id"])
                t0 = time.time()
                r = self.rq.get(photo["url"], headers=UA, timeout=30)
                r.raise_for_status()
                write_file(f, r.content)
                log.info("  downloaded %d KB in %.1fs", len(r.content) // 1024, time.time() - t0)
            try:
                return Image.open(f).convert("RGBA" if photo.get("print") else "RGB")
            except OSError as e:                 # damaged file (e.g. the power went out): fetch it again
                log.warning("photo %s in the cache is damaged (%s)", photo["id"], e)
                f.unlink(missing_ok=True)
                if last:
                    raise

    def find(self, sci, pid, common=""):
        pid = str(pid)
        # known photos first: also finds ones from a source that has been switched off since
        return next((p for get in (lambda: self.cached_pool(sci), lambda: self.pool(sci, common))
                     for p in get() if p["id"] == pid), None)

    def picture(self, sci, common=""):
        """The bird's current picture, or None if it has none yet or it was hidden."""
        with self.lock:
            pid = self.state["picture"].get(sci)
            if not pid or pid in self.state["blocked"]:
                return None
        return self.find(sci, pid, common)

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
            st["picture"][sci] = pid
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
        name, known = sci.replace(" ", "_") + ".json", []
        for sub in ("wikipedia", "inaturalist", "."):        # "." = lists from before 5.3, for old favourites
            f = self.dir / "pools" / sub / name
            if f.exists():
                have = {p["id"] for p in known}
                known += [dict(p, id=str(p["id"])) for p in json.loads(f.read_text(encoding="utf-8")) if str(p["id"]) not in have]
        known += self.prints(sci, online=False)
        return [dict(p, custom=True, faves=0) for p in self.state["custom"].get(sci, [])] + known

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
            for f in (self.dir / "pools" / "inaturalist").glob("*.json"):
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


def credit_line(attr, lic, site="iNaturalist"):
    who = re.sub(r"^\(c\)\s*", "", attr or "")
    who = re.split(r",\s*(?:some|all|no) rights", who)[0].strip() or "unknown"
    if len(who) > 48:
        who = who[:47].rstrip() + "\u2026"
    if site == "iNaturalist":
        lic = "CC0" if lic == "cc0" else lic.upper().replace("CC-", "CC ", 1)
    return f"Photo: {who} \u00b7 {lic} \u00b7 {site}"


def write_file(path, data):
    """Write a whole file or nothing, so a crash can't leave half a photo or model behind."""
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(data)
    tmp.replace(path)


# ================================================================ cut-out
class Cutout:
    """Background removal with the small U2-Net model (same one rembg uses).

    The model is loaded when it's first needed and dropped again after a quiet spell, so its
    memory is free for BirdNET. Finished masks are kept on disk: redrawing a photo or trying
    other settings on it doesn't run the model again."""
    SIZE = 320

    def __init__(self, cfg):
        self.cfg, self.sess, self.used = cfg, None, 0.0
        self.lock = threading.RLock()

    def _load(self):
        path = pathlib.Path(self.cfg["cache_dir"]) / f"{self.cfg['cutout_model']}.onnx"
        if not path.exists():
            import requests
            stage("downloading the cut-out model (one time, ~5 MB)")
            path.parent.mkdir(parents=True, exist_ok=True)
            r = requests.get(self.cfg["cutout_model_url"], timeout=120)
            r.raise_for_status()
            write_file(path, r.content)
        stage("loading the cut-out model")
        t0 = time.time()
        import onnxruntime as ort
        so = ort.SessionOptions()
        so.intra_op_num_threads = int(self.cfg.get("cutout_threads", 2))
        so.inter_op_num_threads = 1
        so.enable_cpu_mem_arena = False          # give memory back after each photo
        so.add_session_config_entry("session.intra_op.allow_spinning", "0")     # don't burn CPU while waiting
        self.sess = ort.InferenceSession(str(path), so, providers=["CPUExecutionProvider"])
        self.inp = self.sess.get_inputs()[0].name
        log.info("  model ready in %.1fs; %s", time.time() - t0, memory_text())

    def release_if_idle(self):
        if self.sess is None or time.time() - self.used < self.cfg.get("cutout_idle_seconds", 120):
            return
        with self.lock:
            self.sess = None
        if sys.platform == "linux":              # hand the freed memory back to the system
            try:
                import ctypes
                ctypes.CDLL("libc.so.6").malloc_trim(0)
            except (OSError, AttributeError):
                pass
        log.info("cut-out model unloaded (not used lately); %s", memory_text())

    def mask(self, img, key=None):
        """How much each spot belongs to the bird: SIZE x SIZE array, 0 to 1. `key` names the photo."""
        saved = key and pathlib.Path(self.cfg["cache_dir"]) / "masks" / f"{self.cfg['cutout_model']}_{key}.png"
        if saved and saved.exists():
            try:
                m = np.asarray(Image.open(saved).convert("L"), np.float32) / 255
                log.info("  using the saved cut-out")
                return m
            except OSError:
                saved.unlink(missing_ok=True)
        with self.lock:
            if self.sess is None:
                self._load()
            stage("cutting the bird out of the photo")
            t0 = time.time()
            x = np.asarray(img.convert("RGB").resize((self.SIZE, self.SIZE), Image.LANCZOS), np.float32)
            x = x / max(float(x.max()), 1e-6)
            x = (x - np.array([0.485, 0.456, 0.406], np.float32)) / np.array([0.229, 0.224, 0.225], np.float32)
            p = self.sess.run(None, {self.inp: x.transpose(2, 0, 1)[None]})[0][0, 0]
            self.used = time.time()
        p = (p - p.min()) / max(float(p.max() - p.min()), 1e-6)
        out = Image.fromarray((p * 255).astype(np.uint8))
        log.info("  cut out in %.1fs", time.time() - t0)
        if saved:
            saved.parent.mkdir(parents=True, exist_ok=True)
            tmp = saved.with_suffix(".part")
            out.save(tmp, "PNG")
            tmp.replace(saved)
        return np.asarray(out, np.float32) / 255


# ============================================================ processing
def sharpness(gray):
    g = np.asarray(gray, np.float32)
    lap = g[1:-1, 1:-1] * 4 - g[:-2, 1:-1] - g[2:, 1:-1] - g[1:-1, :-2] - g[1:-1, 2:]
    return float(lap.var() ** 0.5)


def keep_main_shape(p):
    """Drop specks and stray pieces (bits of branch, feet) that aren't joined to the bird."""
    solid = p > 0.5
    if not solid.any():
        return p
    # horizontal runs of bird, row by row, joined to the runs they touch in the row above
    step = np.diff(np.pad(solid, ((0, 0), (1, 1))).astype(np.int8), axis=1)
    rows, starts = np.nonzero(step == 1)
    ends = np.nonzero(step == -1)[1]
    runs = list(zip(rows.tolist(), starts.tolist(), ends.tolist()))
    parent = list(range(len(runs)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    above, cur, row = [], [], -2
    for i, (y, a, b) in enumerate(runs):
        if y != row:
            above, cur, row = (cur if y == row + 1 else []), [], y
        for j in above:
            if runs[j][1] <= b and a <= runs[j][2]:
                parent[root(j)] = root(i)
        cur.append(i)
    # keep the shape nearest the centre of mass
    ys, xs = np.nonzero(solid)
    k = int(np.argmin((ys - ys.mean()) ** 2 + (xs - xs.mean()) ** 2))
    seed = root(next(i for i, (y, a, b) in enumerate(runs) if y == ys[k] and a <= xs[k] < b))
    keep = np.zeros(solid.shape, np.uint8)
    for i, (y, a, b) in enumerate(runs):
        if root(i) == seed:
            keep[y, a:b] = 255
    keep = Image.fromarray(keep).filter(ImageFilter.MaxFilter(3))
    return p * (np.asarray(keep) > 0)


def edge_cut(solid):
    """How much of the bird runs into the photo's edge: (share of the bird's width/height, side)."""
    ys, xs = np.where(solid)
    bw, bh = xs.max() - xs.min() + 1, ys.max() - ys.min() + 1
    sides = {"bottom": solid[-1].sum() / bw, "top": solid[0].sum() / bw,
             "left": solid[:, 0].sum() / bh, "right": solid[:, -1].sum() / bh}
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
    outline = [(int(x), int(y)) for y in np.unique(yy) for x in np.nonzero(m[y])[0][[0, -1]]]
    hull = [np.array(p, float) for p in _hull(outline)]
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


def analyse(photo, cutter, key=None):
    """Find the bird: everything about a photo that doesn't depend on the look settings.
    Uses the small mask, so it's quick once the cut-out exists. Returns None if there's no bird."""
    if photo.mode == "RGBA":
        return analyse_print(photo)
    photo = photo.convert("RGB")
    photo.thumbnail((1024, 1024), Image.LANCZOS)
    w, h = photo.size
    k = Cutout.SIZE / max(w, h)                  # mask in the photo's own proportions
    small = (max(1, round(w * k)), max(1, round(h * k)))
    p = Image.fromarray((cutter.mask(photo, key) * 255).astype(np.uint8)).resize(small, Image.BILINEAR)
    p = keep_main_shape(np.asarray(p, np.float32) / 255)
    solid = p > 0.5
    if not solid.any():
        return None
    frac = float(solid.mean())
    ys, xs = np.where(solid)
    y0, y1 = int(ys.min() * h / small[1]), min(h, math.ceil((ys.max() + 1) * h / small[1]))
    x0, x1 = int(xs.min() * w / small[0]), min(w, math.ceil((xs.max() + 1) * w / small[0]))
    cut, side = edge_cut(solid)
    # a smoother outline than the mask's own pixels, so curved bellies don't look straight
    fine = Image.fromarray(p.astype(np.float32)).resize((small[0] * 3, small[1] * 3), Image.BILINEAR)
    straight = straight_bottom(np.asarray(fine) > 0.5)
    bird_gray = photo.crop((x0, y0, x1, y1)).convert("L")
    bird_gray = bird_gray.resize((300, max(3, int(300 * bird_gray.height / bird_gray.width))))
    sh = sharpness(bird_gray)
    a = np.asarray(photo.resize(small, Image.NEAREST), np.float32)
    chroma = float(((a.max(2) - a.min(2)) / 255)[solid].mean())
    middle = int(np.asarray(photo.resize(small, Image.BOX).convert("L"), np.float32).mean() + 0.5)
    return {"photo": photo, "mask": p, "box": (x0, y0, x1, y1), "bird": frac, "edge": cut, "side": side,
            "straight": straight, "sure": float(p[p > 0.5].mean()), "sharp": sh, "chroma": chroma, "middle": middle}


def analyse_print(art):
    """Same as analyse() for a drawing that is already cut out: no model needed, and nothing to check."""
    art.thumbnail((1024, 1024), Image.LANCZOS)
    p = np.asarray(art.getchannel("A"), np.float32) / 255
    solid = p > 0.5
    if not solid.any():
        return None
    flat = Image.new("RGB", art.size, (255, 255, 255))
    flat.paste(art, mask=art.getchannel("A"))
    ys, xs = np.where(p > 0.05)
    a = np.asarray(flat, np.float32)
    return {"photo": flat, "mask": p, "box": (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1),
            "bird": float(solid.mean()), "edge": 0.0, "side": "", "straight": 0.0, "sure": 1.0, "sharp": 99.0, "print": True,
            "chroma": float(((a.max(2) - a.min(2)) / 255)[solid].mean()),
            "middle": int(np.asarray(flat.convert("L"), np.float32)[solid].mean() + 0.5)}


def problem_with(a, cfg):
    """Why the frame would skip an analysed photo under these settings, or None."""
    if a.get("print"):
        return None
    if a["bird"] < cfg["min_bird_fraction"]:
        return f"bird too small ({a['bird']:.0%} of the photo)"
    if a["bird"] > cfg["max_bird_fraction"]:
        return f"cut-out failed ({a['bird']:.0%} of the photo)"
    if a["sure"] < cfg["min_cutout_sure"]:
        return f"unsure what is bird and what is background ({a['sure']:.0%} sure)"
    if a["edge"] > cfg.get("max_edge_cut", 1.0):
        return f"bird cut off at the {a['side']} of the photo ({a['edge']:.0%})"
    if a["straight"] > cfg.get("max_straight_bottom", 1.0):
        return f"straight cut along the bottom, part of the bird hidden? ({a['straight']:.2f})"
    if a["sharp"] < cfg["min_sharpness"]:
        return f"too blurry ({a['sharp']:.1f})"
    return None


def prepare(photo, cutter, cfg, box=None, checks=True, key=None):
    """Photo -> RGB picture on white paper sized to `box`. Returns (img, info) or (None, reason).
    checks=False skips the automatic quality checks (for photos allowed by hand).
    The web page draws its previews with the same steps in JavaScript (drawPanel in webui.html):
    change one, change the other."""
    if box is None:
        lw, lh, lb = layout(cfg)
        box = (lw, lh - lb)
    found = analyse(photo, cutter, key)
    if found is None:
        return None, "no bird found"
    problem = problem_with(found, cfg)
    if problem and checks:
        return None, problem
    bw, bh = box
    portrait = bh > bw
    (cw, ch), _ = crop_size(found, 1.0)
    fill = cfg.get("bird_fill_portrait", 0.95) if portrait else cfg["bird_fill"]
    img, _ = bird_picture(found, cfg, min(bw * fill / cw, bh * fill / ch))
    canvas = Image.new("RGB", box, (255, 255, 255))
    # portrait: sit the bird lower, nearer its name, like a plate with a label
    canvas.paste(img, ((bw - img.width) // 2, int((bh - img.height) * (0.66 if portrait else 0.5)) + 4))
    return canvas, {"chroma": round(found["chroma"], 2), "sharp": round(found["sharp"], 1), "bird": round(found["bird"], 2),
                    "edge": round(found["edge"], 2), "straight": found["straight"]}


def crop_size(found, scale):
    """The bird with a little room around it: (size at this scale, box in the photo)."""
    (w, h), (x0, y0, x1, y1) = found["photo"].size, found["box"]
    pad = int(0.06 * max(x1 - x0, y1 - y0))
    box = (max(0, x0 - pad), max(0, y0 - pad), min(w, x1 + pad), min(h, y1 + pad))
    return (max(1, int((box[2] - box[0]) * scale)), max(1, int((box[3] - box[1]) * scale))), box


def outline(found, size, box):
    """The bird's shape within `box` of its photo, at this size: 255 = bird."""
    p, drawn, (w, h) = found["mask"], found.get("print"), found["photo"].size
    sx, sy = p.shape[1] / w, p.shape[0] / h
    m = np.asarray(Image.fromarray(p.astype(np.float32)).resize(
        size, Image.BOX if drawn else Image.BICUBIC, box=(box[0] * sx, box[1] * sy, box[2] * sx, box[3] * sy)))
    if drawn:                                    # already cut out by hand: keep every twig and leaf
        mi = Image.fromarray((m.clip(0, 1) * 255).astype(np.uint8))
    else:                                        # firm edge, pulled in 1 px so background colour doesn't fringe
        m = np.clip((m - 0.35) / 0.3, 0, 1)
        mi = Image.fromarray((m * 255).astype(np.uint8)).filter(ImageFilter.MinFilter(3))
        mi = mi.filter(ImageFilter.GaussianBlur(0.8))
    return mi


def cut_out(found, side=640):
    """The bird in full colour without its background, for the collage page."""
    size, box = crop_size(found, 1.0)
    size, box = crop_size(found, min(1.0, side / max(size)))
    img = found["photo"].resize(size, Image.LANCZOS, box=box)
    img.putalpha(outline(found, size, box))
    return img


# the settings that change a bird's colours; "ready" pictures are made again when one of them changes
LOOK = ("sat_colourful", "sat_drab", "contrast", "gamma", "rim_strength", "rim_scale")
READY_SIDE = 640                                 # a bird in a collage is rarely larger than this


def look_key(cfg):
    return hashlib.sha1(json.dumps(["1", *(float(cfg.get(k, DEFAULTS[k])) for k in LOOK)]).encode()).hexdigest()[:8]


def make_ready(found, cfg, path):
    """Save a bird with the look settings applied, so a collage only has to scale it and draw the dots."""
    size, box = crop_size(found, 1.0)
    s = min(1.0, READY_SIDE / max(size))
    size, box = crop_size(found, s)
    img = Image.fromarray(coloured(found, cfg, s, sharpen=False)[0].clip(0, 255).astype(np.uint8))
    p, (w, h) = found["mask"], found["photo"].size
    sx, sy = p.shape[1] / w, p.shape[0] / h      # the soft mask goes along; its outline is made at the final size
    m = np.asarray(Image.fromarray(p.astype(np.float32)).resize(
        size, Image.BILINEAR, box=(box[0] * sx, box[1] * sy, box[2] * sx, box[3] * sy)))
    img.putalpha(Image.fromarray((m.clip(0, 1) * 255).astype(np.uint8)))
    b = io.BytesIO()
    img.save(b, "WEBP", quality=93, method=2, exact=True)        # exact: keep the colours around the bird too
    write_file(path, b.getvalue())


def load_ready(path, drawn=False):
    """A picture saved by make_ready(), in the same form as analyse() gives."""
    with Image.open(path) as f:
        img = f.convert("RGBA")
    p = np.asarray(img.getchannel("A"), np.float32) / 255
    return {"photo": img.convert("RGB"), "mask": p, "box": (0, 0, *img.size), "bird": float((p > 0.5).mean()),
            "print": drawn, "ready": True}


def bird_picture(found, cfg, s):
    """An analysed bird at `s` times its size in the photo, with the look settings applied:
    (RGB picture on white paper, mask). Cut down to its final size before any colour work."""
    if found.get("ready"):                       # the colours are done already
        size, box = crop_size(found, s)
        a, mi = np.asarray(sharpened(found["photo"].resize(size, Image.LANCZOS, box=box), s), np.float32), outline(found, size, box)
    else:
        a, mi = coloured(found, cfg, s)
    m = np.asarray(mi, np.float32)[..., None] / 255
    a = a * m + 255 * (1 - m)
    a[a.min(2) > 238] = 255                      # paper stays paper: anything nearly white becomes white
    return Image.fromarray(a.clip(0, 255).astype(np.uint8)), mi


def sharpened(img, s):
    return img.filter(ImageFilter.UnsharpMask(radius=min(2.0, max(0.6, 1.2 * s)), percent=70, threshold=2))


def coloured(found, cfg, s, sharpen=True):
    """The part of the photo with the bird in its final colours, not cut out yet: (array, mask)."""
    photo, (x0, y0, x1, y1), drawn = found["photo"], found["box"], found.get("print")
    size, box = crop_size(found, s)
    img = photo.resize(size, Image.LANCZOS, box=box)
    mi = outline(found, size, box)
    m = np.asarray(mi, np.float32)[..., None] / 255

    # colour: strong for colourful birds, gentle for grey/brown ones
    sat, contrast = cfg["sat_colourful"] if found["chroma"] > 0.22 else cfg["sat_drab"], cfg["contrast"]
    if drawn:                                    # painted colours need only a touch of this
        sat, contrast = 1 + (sat - 1) * 0.35, 1 + (contrast - 1) * 0.35
    img = ImageEnhance.Color(img).enhance(sat)
    img = Image.blend(Image.new("RGB", size, (found["middle"],) * 3), img, contrast)   # contrast around the whole photo
    lut = [int(255 * (i / 255) ** cfg["gamma"]) for i in range(256)] * 3
    img = img.point(lut)
    a = np.asarray(sharpened(img, s) if sharpen else img, np.float32)
    if not drawn:
        # soft form shading just inside the silhouette, like a painted field-guide plate,
        # so white bellies and pale edges still read against the white paper
        r = max(3, int(0.012 * max(x1 - x0, y1 - y0) * cfg.get("rim_scale", 1.0))) * s
        inner = np.asarray(mi.filter(ImageFilter.GaussianBlur(r)), np.float32)[..., None] / 255
        a = a * (1 - cfg.get("rim_strength", 0.22) * np.clip((1 - inner) * 2.2, 0, 1) * m)
    return a, mi


# ------------------------------------------------------------------ dither
TAPS = {"atkinson": [(1, 0, 1 / 8), (2, 0, 1 / 8), (-1, 1, 1 / 8), (0, 1, 1 / 8), (1, 1, 1 / 8), (0, 2, 1 / 8)],
        "fs": [(1, 0, 7 / 16), (-1, 1, 3 / 16), (0, 1, 5 / 16), (1, 1, 1 / 16)]}


def dither(img, kind="atkinson"):
    """RGB image -> 'P' image of ink indices, matched against the panel's real colours.

    Dots are normally placed one pixel at a time, each depending on the pixels before it.
    Pixels on the slanted line x + 2y = t don't depend on each other, so a whole line is done
    at once: the same dots as the one-by-one way, without a slow Python loop over every pixel."""
    a = np.asarray(img, np.float32)
    h, w, _ = a.shape
    taps = TAPS.get(kind, TAPS["atkinson"])
    yy, xx = np.mgrid[0:h, 0:w]
    sheet = np.full((w + 2 * h + 4, h + 2, 3), 255, np.float32)      # sheet[t, y] = pixel (t - 2y, y)
    sheet[xx + 2 * yy, yy] = a
    out = np.full((h, w), WHITE_I, np.uint8)
    inks = INK_ARR[None]
    for t in range(w + 2 * h - 2):
        y0, y1 = max(0, (t - w + 2) // 2), min(h - 1, t // 2) + 1
        line = sheet[t, y0:y1]
        rows = np.flatnonzero(line.min(1) < 254.5)                  # the rest is untouched paper
        if not len(rows):
            continue
        px = line[rows]
        if kind == "fs":                         # fs passes on all of the error: without a limit, colours the
            px = px.clip(0, 255)                 # inks can't reach (vivid red) build up into yellow streaks
        rm = (px[:, :1] + inks[..., 0]) * 0.5
        d = (px[:, None] - inks) ** 2
        best = ((2 + rm / 256) * d[..., 0] + 4 * d[..., 1] + (2 + (255 - rm) / 256) * d[..., 2]).argmin(1)
        rows += y0
        out[rows, t - 2 * rows] = best
        err = px - INK_ARR[best]
        for dx, dy, share in taps:
            sheet[t + dx + 2 * dy, rows + dy] += err * share
    img = Image.fromarray(out)
    img.putpalette([v for _, c in INKS for v in c])
    return img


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
        idx_img.save(tmp)
        tmp.replace(out)                         # the web page reads this file
        if idx_img.size != (W, H):              # portrait: turn it to the panel's native shape
            rot = Image.Transpose.ROTATE_90 if self.cfg["portrait_rotate"] == 90 else Image.Transpose.ROTATE_270
            idx_img = idx_img.transpose(rot)
        t0 = time.time()
        if self.kind != "none":
            stage("sending the picture to the panel (it flashes for about 30 s; that's normal)")
        if self.kind == "inky":
            # Let the driver turn inks into the panel's own numbers: its BLUE and GREEN constants
            # aren't them on Spectra 6. At saturation 0 its palette is exactly PURE, so no dot changes.
            self.dev.set_image(pure_rgb(idx_img), saturation=0.0)
            self.dev.show()
        elif self.kind == "waveshare":
            self.dev.init()
            self.dev.display(self.dev.getbuffer(pure_rgb(idx_img)))
            self.dev.sleep()                     # maker: don't leave it powered between refreshes
        else:
            log.info("no panel: wrote %s", out)
            return
        log.info("panel finished in %.0fs", time.time() - t0)


# ============================================================ frame logic
class Outdated(Exception):
    """A preview that isn't needed any more."""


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
        self.work = threading.Lock()             # one picture is made at a time (the Pi is also running BirdNET)
        self.pick_lock = threading.RLock()       # one bird at a time gets its picture for the collage
        self.birds_changed = threading.Event()   # wakes keep_ready()
        self.getting_ready = None                # (done, of how many) while it's at work
        self.no_picture = {}                     # species -> when no usable picture was found
        self.restart_needed = False
        self.note = ""               # last thing that happened, for the web page
        self._db_warned = False
        self._back = 0
        self.mode = "bird"           # "bird", "collage" or "stats": what the panel shows
        self.collage = []            # birds in the collage on the panel
        self.last_try = 0.0          # last time an automatic change was tried, even if it failed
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
    @contextmanager
    def _turn(self, photo, why, wanted=lambda: True):
        """Wait until no other picture is being made. `wanted` is asked when the turn comes, so
        previews nobody is looking at any more are dropped (raises Outdated)."""
        if not self.work.acquire(blocking=False):
            log.info("photo %s%s: waiting, another picture is being made", photo["id"], why)
            self.work.acquire()
        try:
            if not wanted():
                log.info("photo %s%s: dropped, something newer was asked for", photo["id"], why)
                raise Outdated()
            log.info("photo %s%s: start (%s)", photo["id"], why, photo["credit"] or "no credit")
            yield
        finally:
            stage("")
            self.work.release()

    def render(self, photo, cfg=None, checks=True, why=""):
        """One photo -> (ink-index picture, info) or (None, reason)."""
        cfg = cfg or self.cfg
        with self._turn(photo, why):
            t0 = time.time()
            source = self.src.image(photo)
            t1 = time.time()
            img, info = prepare(source, self.cut, cfg, checks=checks, key=photo["id"])
            t2 = time.time()
            if img is None:
                log.info("photo %s%s: not used, %s (took %.1fs)", photo["id"], why, info, t2 - t0)
                return None, info
            stage("drawing it in the panel's six inks")
            art = dither(img, cfg["dither"])
            log.info("photo %s%s: done in %.1fs (getting it %.1f, cut-out and colours %.1f, dots %.1f); %s; %s",
                     photo["id"], why, time.time() - t0, t1 - t0, t2 - t1, time.time() - t2,
                     " ".join(f"{k}={v}" for k, v in info.items()), memory_text())
            return art, info

    def analyse(self, photo, wanted=lambda: True, why=" (preview)"):
        """Only find the bird. For the web page's previews (the browser does the drawing) and the collage."""
        with self._turn(photo, why, wanted):
            t0 = time.time()
            found = analyse(self.src.image(photo), self.cut, photo["id"])
            log.info("photo %s%s: %s in %.1fs; %s", photo["id"], why,
                     "bird found" if found else "no bird found", time.time() - t0, memory_text())
            return found

    # What's on the panel is remembered, so a restart doesn't change the picture: with
    # change_on = "detection" a change should only ever mean that a bird was heard.
    def _remember(self):
        cur = self.current and dict(self.current, info=None)
        write_file(self.src.dir / "showing.json", json.dumps({
            "layout": [self.cfg["orientation"], self.cfg["portrait_rotate"], self.cfg["arrangement"]], "mode": self.mode,
            "current": cur, "collage": self.collage, "last_det": self.last_det, "last_refresh": self.last_refresh}).encode())

    def _recall(self):
        f = self.src.dir / "showing.json"
        try:
            was = json.loads(f.read_text(encoding="utf-8"))
            if was["layout"] != [self.cfg["orientation"], self.cfg["portrait_rotate"], self.cfg["arrangement"]] \
                    or not (self.src.dir / "last_frame.png").exists():
                return
            self.mode, self.collage, self.last_refresh = was["mode"], was["collage"], min(was["last_refresh"], time.time())
            self.stats_since = self.last_refresh
            self.last_det = was["last_det"] and tuple(was["last_det"])
            self.current = was["current"] and dict(was["current"], det=tuple(was["current"]["det"]))
            log.info("the panel still shows %s from before the restart", {"stats": "the stats page", "collage": "the collage"}.get(
                self.mode) or self.current["det"][3] or self.current["det"][2])
        except FileNotFoundError:
            pass
        except Exception as e:
            log.warning("couldn't read what was on the panel: %s", e)

    def show_again(self):
        """Refresh the panel with exactly what is on it."""
        with self.draw_lock:
            with Image.open(self.src.dir / "last_frame.png") as f:
                img = f.copy()
            log.info("no change for %s hours; refreshing the panel with the same picture to protect it",
                     self.cfg["daily_refresh_hours"])
            self.panel.show(img)
            self.last_refresh = time.time()
            self._remember()

    def make_art(self, sci, common, why="", other_than=None):
        """Try candidate photos until one passes the checks. Returns (photo, art_idx, info)."""
        tries = 0
        allowed = set(self.src.state["allowed"])
        log.info("finding a photo of %s (%s)%s", common or sci, sci, why)
        for photo in self.src.candidates(sci, common, other_than):
            if tries >= self.cfg["max_tries"]:
                break
            tries += 1
            try:
                art, info = self.render(photo, checks=photo["id"] not in allowed and not photo.get("custom"),
                                        why=why)
            except Exception as e:
                log.warning("photo %s failed: %s", photo["id"], e)
                continue
            if art is None:
                self.src.reject(photo["id"], info)
                continue
            return photo, art, info
        log.warning("no usable photo of %s after %d tries%s", common or sci, tries, why)
        return None, None, None

    def prefetch(self, sci, common, other_than=None):
        def job():
            try:
                self.prefetched = {sci: self.make_art(sci, common, " (getting the next one ready)", other_than)}
            except Exception as e:
                log.warning("prefetch failed: %s", e)
        threading.Thread(target=job, daemon=True, name="prefetch").start()

    def draw(self, det, photo=None, heard=False):
        """Show `det`'s bird. With `photo`, show exactly that photo (picked by hand).
        heard: not asked for by hand, so the same picture may stay if its source has no other one of this bird."""
        date, t, sci, common, conf = det
        with self.draw_lock:
            art = info = None
            cur_id = self.current and self.current["photo"] and self.current["photo"]["id"]
            if photo is not None:
                art, info = self.render(photo, checks=False, why=" (for the frame)")
            elif not (heard and self.stays(sci, common)):
                photo, art, info = self.prefetched.pop(sci, (None, None, None))
                if photo is not None and (photo["id"] == cur_id or not self.src.usable(photo["id"])):
                    photo = None
                if photo is None:
                    try:
                        same = self.current and self.current["det"][2] == sci
                        photo, art, info = self.make_art(sci, common, other_than=cur_id if same else None)
                    except Exception as e:
                        log.warning("no photo for %s: %s", sci, e)
            cur = self.current
            if photo is None and cur and cur["photo"] and cur["det"][2] == sci and tuple(cur["det"]) != tuple(det):
                photo = cur["photo"]             # heard again, and this is its only picture: show the new time
                art, info = self.render(photo, checks=False, why=" (again)")
            if photo is None and self.current and self.current["det"][2] == sci:
                self.note = f"No other usable photo of {common or sci}; kept the current one."
                log.info(self.note)
                return
            credit = photo["credit"] if photo and self.cfg["show_credit"] else ""
            fav = bool(photo) and photo["id"] in self.src.state["favorites"].get(sci, [])
            stage("laying out the page")
            self.panel.show(compose(art, sci, common, nice_time(t), credit, self.cfg, favorite=fav))
            log.info("now showing %s, photo %s", common or sci, photo["id"] if photo else "none (name only)")
            if photo:
                self.src.mark_shown(sci, photo["id"], common)
            self.current = {"det": det, "photo": photo, "info": info, "time": time.time()}
            self.last_refresh = time.time()
            self.mode = "bird"
            self.note = f"Showing {common or sci}."
            self._remember()
        self.birds_changed.set()
        self.prefetch(sci, common, photo and photo["id"])        # next picture of this bird, ready for skip

    def stays(self, sci, common):
        """The bird on the frame was heard again: does the source picked for it only have the picture that's showing?"""
        cur = self.current
        if self.mode != "bird" or not cur or not cur["photo"] or cur["det"][2] != sci:
            return False
        try:
            return next((p["id"] for p in self.src.candidates(sci, common)), None) == cur["photo"]["id"]
        except Exception as e:
            log.warning("couldn't look for pictures of %s: %s", common or sci, e)
            return False

    def ready_file(self, photo):
        return self.src.dir / "ready" / f"{photo['id']}-{look_key(self.cfg)}.webp"

    def cutout_file(self, photo):
        return self.src.dir / "cutouts" / f"{photo['id']}.webp"

    def is_ready(self, photo):
        return self.ready_file(photo).exists() and self.cutout_file(photo).exists()

    def collage_photo(self, sci, common, new=False, heard=False, why=" (for the collage)"):
        """A bird's current photo with its ready-made pictures on disk: one in the frame's colours, and a cut-out
        for the collage page. The bird gets another photo if it has none yet or new=True, and maybe if heard=True."""
        with self.pick_lock:
            current = self.src.picture(sci, common)
            if current and not (new or heard) and self.is_ready(current):
                return current
            allowed = set(self.src.state["allowed"])

            def tries():
                if current and not (new or heard):
                    yield current
                yield from itertools.islice(self.src.candidates(sci, common, current["id"] if new and current else None), 6)
                if current and (new or heard):   # there is no other one
                    yield current
            for photo in tries():
                kept = bool(current) and photo["id"] == current["id"]
                if kept and self.is_ready(photo):
                    return photo
                try:
                    found = self.analyse(photo, why=why)
                except Exception as e:
                    log.warning("photo %s%s failed: %s", photo["id"], why, e)
                    continue
                problem = "no bird found" if found is None else problem_with(found, self.cfg)
                if found is None or (problem and not kept and photo["id"] not in allowed and not photo.get("custom")):
                    log.info("photo %s%s: not used, %s", photo["id"], why, problem)
                    self.src.reject(photo["id"], problem)
                    continue
                with self.work:
                    if not self.ready_file(photo).exists():
                        t0, cfg = time.time(), dict(self.cfg)
                        make_ready(found, cfg, self.src.dir / "ready" / f"{photo['id']}-{look_key(cfg)}.webp")
                        log.info("photo %s%s: colours done and saved in %.1fs", photo["id"], why, time.time() - t0)
                    if not self.cutout_file(photo).exists():
                        b = io.BytesIO()
                        cut_out(found).save(b, "WEBP", quality=84)
                        write_file(self.cutout_file(photo), b.getvalue())
                if not kept:
                    self.src.mark_shown(sci, photo["id"], common)
                self.no_picture.pop(sci, None)
                return photo
            self.no_picture[sci] = time.time()
            return None

    # The birds heard lately are kept ready on disk, so a collage (also the one on the web page) can be made
    # at once. After a change of the sources or the colours they are made again here, in the background.
    def get_ready(self):
        """Make what's missing. Stops for nothing, but lets go of the Pi between birds."""
        # daily: yesterday's birds too. They are shown until the first one of today, and most come back.
        hours = 48 if self.cfg["collage_span"] == "daily" else self.cfg["collage_hours"]
        species = collage_species(dict(self.cfg, collage_max=24), dt.datetime.now() - dt.timedelta(hours=hours))
        cur, keep, todo = self.current, set(), []
        for sci, common, *_ in species:
            photo = self.src.picture(sci, common)
            if photo is None and self.mode == "bird" and cur and cur["photo"] and cur["det"][2] == sci \
                    and self.src.usable(cur["photo"]["id"]):
                continue                         # it's on the frame, which is about to choose another one
            if photo is None or not self.is_ready(photo):
                if time.time() - self.no_picture.get(sci, 0) > 3600:
                    todo.append((sci, common))
        if todo:
            log.info("getting %d of the %d birds heard lately ready for the collage, in the background", len(todo), len(species))
        t0 = time.time()
        try:
            for i, (sci, common) in enumerate(todo):
                self.getting_ready = (i, len(todo))
                try:
                    self.collage_photo(sci, common, why=" (getting the day's birds ready)")
                except Exception as e:
                    self.no_picture[sci] = time.time()
                    log.warning("no picture of %s: %s", common or sci, e)
                time.sleep(0.5)                  # anyone waiting for a picture goes first
        finally:
            self.getting_ready = None
        if todo:
            log.info("the birds heard lately are ready (%.0fs); %s", time.time() - t0, memory_text())
        with self.pick_lock:                     # tidy up: other photos, other colours, birds from days ago
            for sci, common, *_ in species:
                photo = self.src.picture(sci, common)
                if photo:
                    keep.add(self.ready_file(photo).name)
            for f in (self.src.dir / "ready").glob("*.webp"):
                if f.name not in keep:
                    f.unlink(missing_ok=True)

    def keep_ready(self):
        while True:
            self.birds_changed.wait()
            time.sleep(3)                        # several changes in a row: do them in one go
            self.birds_changed.clear()
            try:
                self.get_ready()
            except sqlite3.Error as e:
                log.info("the day's birds have to wait: BirdNET-Pi's database isn't readable (%s)", e)
            except Exception:
                log.exception("getting the day's birds ready failed")

    def draw_collage(self, fresh=False, heard=None):
        """Show the birds heard lately together. fresh=True: with different pictures.
        heard: the bird that was just heard; it gets a different picture."""
        import collage
        with self.draw_lock:
            t0, (species, span) = time.time(), collage_birds(self.cfg)
            if not species:
                self.note = f"No birds heard {span}, so there's no collage to show."
                log.info(self.note)
                return
            log.info("making a collage of %d birds: %s", len(species), ", ".join(c or s for s, c, *_ in species))
            birds = []
            for sci, common, n, date, t in species:
                try:
                    photo = self.collage_photo(sci, common, new=fresh, heard=sci == heard)
                    if photo and not self.ready_file(photo).exists():        # the colours were changed just now
                        photo = self.collage_photo(sci, common)
                    found = photo and load_ready(self.ready_file(photo), photo.get("print"))
                except Exception as e:
                    log.warning("no picture of %s: %s", common or sci, e)
                    continue
                if not photo:
                    log.warning("no usable picture of %s; leaving it out", common or sci)
                    continue
                birds.append({"sci": sci, "common": common, "count": n, "photo": photo, "found": found})
            if not birds:
                self.note = "Couldn't get pictures for the collage."
                return
            with self.work:
                stage("arranging the collage")
                t1 = time.time()
                latest = f"Latest: {species[0][1] or species[0][0]}, {nice_time(species[0][4])}"
                page = collage.render(birds, self.cfg, f"{latest}  \u00b7  {len(birds)} bird{'s' * (len(birds) > 1)} {span}")
                log.info("collage arranged and drawn in %.1fs (%.1fs in all); %s", time.time() - t1, time.time() - t0, memory_text())
            self.panel.show(page)
            sci, common, n, date, t = species[0]
            self.collage = [{"sci": x["sci"], "common": x["common"], "count": x["count"], "credit": x["photo"]["credit"],
                             "id": x["photo"]["id"]} for x in birds]
            self.current = {"det": (date, t, sci, common, 1.0), "photo": None, "info": None, "time": time.time()}
            self.last_refresh, self.mode = time.time(), "collage"
            self.note = f"Showing a collage of {len(birds)} birds."
            self._remember()
            log.info("now showing the collage")
        self.birds_changed.set()

    def wants_collage(self):
        return self.cfg.get("arrangement") == "collage"

    # ------------------------------------------------------------ control
    def wait_seconds(self):
        """Seconds before the panel may change again on request (buttons, web page)."""
        if self.panel.kind == "none":            # simulation on a PC: no panel to rest
            return 0
        return max(0, int(self.cfg["skip_min_gap_seconds"] - (time.time() - self.last_refresh)))

    ACTIONS = {"next": "new", "favorite": "favorite", "skip": "skip", "stats": "stats", "prev": "prev",
               "layout": "layout"}

    def show_stats(self):
        import stats
        with self.draw_lock:
            img, skipped = stats.render(self.cfg)
            self.panel.show(img)
            self.mode, self.stats_since, self.last_refresh = "stats", time.time(), time.time()
            self._remember()
            self.note = "Showing the stats page." + (f" Didn't fit: {', '.join(skipped)}." if skipped else "")

    def handle(self, ev):
        kind = ev[0]
        if kind == "button":                     # a physical button: look up what it's set to do
            kind = self.ACTIONS.get(self.cfg.get("buttons", {}).get(ev[1], "none"))
            if not kind:
                return
            ev = (kind,)
        if self.mode == "collage" and kind in ("favorite", "skip"):
            self.note = "Favourite and skip work on one picture at a time: open a bird on the Birds page."
            log.info(self.note)
            return
        if kind == "layout":                     # one bird <-> collage
            self.update_settings({"arrangement": "single" if self.wants_collage() else "collage"})
            ev, kind = ("redraw",), "redraw"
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
        if self.wants_collage() and kind in ("new", "redraw", "back") and (self.mode != "bird" or kind == "redraw"):
            return self.draw_collage(fresh=kind == "new")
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
            sci, common = self.current["det"][2:4]
            self.draw(self.current["det"], self.current["photo"] or self.src.picture(sci, common))
        elif kind == "prev":
            try:
                sp = recent_species(self.cfg)
            except sqlite3.Error:
                sp = []
            if sp:
                self._back = (self._back + 1) % len(sp)
                det = sp[self._back]
                self.draw(det, self.src.picture(det[2], det[3]))
        elif kind == "show":                     # ("show", sci, common, photo_id or None, time)
            _, sci, common, pid, t = ev
            det = (dt.date.today().isoformat(), t or "", sci, common, 1.0)
            photo = self.src.find(sci, pid, common) if pid else self.src.picture(sci, common)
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
        sources = {"photo_sources", "source_shares"}
        if sources & changes.keys():             # these two belong together: always save both
            changes = {**{k: self.cfg[k] for k in sources}, **changes}
        save_config(changes)
        self.cfg.update(changes)
        if RESTART_KEYS & changes.keys():
            self.restart_needed = True
        if {"min_bird_fraction", "max_bird_fraction", "min_sharpness", "max_edge_cut",
                "max_straight_bottom", "min_cutout_sure", "licenses"} & changes.keys():
            self.src.clear_rejections()          # give photos another chance under the new rules
        log.info("settings changed: %s", ", ".join(sorted(changes)))
        if "licenses" in changes or "pool_size" in changes:
            for f in (self.src.dir / "pools" / "inaturalist").glob("*.json"):
                f.unlink()
        if sources & changes.keys():             # every bird gets a picture from the new sources
            log.info("pictures now come from: %s", ", ".join(
                f"{SOURCES[s]} ({n:g})" if n else f"{SOURCES[s]} (fallback)" for s, n in picture_sources(self.cfg).items()))
            with self.src.lock:
                self.src._edit(lambda st: st["picture"].clear())
        self.prefetched.clear()
        self.no_picture.clear()
        self.birds_changed.set()
        return sorted(changes)

    def status(self):
        cur = self.current
        out = {"display": self.panel.kind, "wait": self.wait_seconds(), "note": self.note,
               "restart_needed": self.restart_needed, "quiet": in_quiet_hours(self.cfg),
               "mode": self.mode, "pending": bool(self.deferred), "getting_ready": self.getting_ready,
               "collage": self.collage if self.mode == "collage" else None,
               "last_refresh": self.last_refresh,
               "timer": self.cfg["change_on"] == "timer",
               "next_auto": max(0, int(self.cfg["change_seconds" if self.cfg["change_on"] == "timer" else "min_refresh_seconds"]
                                       - (time.time() - self.last_refresh))),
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
        log.info("watching %s every %s s", self.cfg["db_path"], self.cfg["poll_seconds"])
        beat, waiting = time.time(), None
        self._recall()
        threading.Thread(target=self.keep_ready, daemon=True, name="ready").start()
        self.birds_changed.set()
        while True:
            self.cut.release_if_idle()
            if time.time() - beat > 900:         # a sign of life every 15 minutes
                beat = time.time()
                bird = self.current and (self.current["det"][3] or self.current["det"][2])
                log.info("still running; showing %s; %s", "the stats page" if self.mode == "stats" else bird or "nothing yet",
                         memory_text())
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
                finally:
                    stage("")
                continue
            now = time.time()
            try:
                dets = latest_detections(self.cfg, 20)
            except sqlite3.Error as e:
                if not self._db_warned:
                    log.warning("BirdNET-Pi database not readable (%s); waiting for it", e)
                    self._db_warned = True
                continue
            except Exception:
                log.exception("couldn't check for new birds")
                continue
            if self._db_warned:
                log.info("BirdNET-Pi database is readable again")
                self._db_warned = False
            if not dets:
                continue
            newest = dets[0]
            new, quiet = newest != self.last_det, in_quiet_hours(self.cfg)
            since = now - max(self.last_refresh, self.last_try)
            timer = self.cfg["change_on"] == "timer"
            gap = self.cfg["change_seconds" if timer else "min_refresh_seconds"]
            if new and newest != waiting and (quiet or since < gap):
                waiting = newest
                self.birds_changed.set()         # its picture can be made meanwhile
                log.info("heard %s at %s (%.0f%% sure); waiting %s", newest[3], newest[1], newest[4] * 100,
                         "for quiet hours to end" if quiet else f"{gap - since:.0f} s before changing the picture")
            if quiet or since < gap or not (new or timer):
                if since >= self.cfg["daily_refresh_hours"] * 3600 and self.current:
                    self.last_try = now
                    try:
                        self.show_again()
                    except Exception:
                        log.exception("refreshing the panel failed")
                    finally:
                        stage("")
                continue
            if new:
                log.info("heard %s at %s (%.0f%% sure); changing the picture", newest[3], newest[1], newest[4] * 100)
            else:
                log.info("%.0f minutes have passed; changing the picture", gap / 60)
            self._back = 0
            self.last_det, self.last_try = newest, now
            try:
                if self.wants_collage():
                    self.draw_collage(fresh=timer, heard=newest[2])
                else:
                    self.draw(newest, heard=new)
            except Exception:
                log.exception("drawing failed")
            finally:
                stage("")


def nice_time(t):
    try:
        return dt.datetime.strptime(t, "%H:%M:%S").strftime("%I:%M %p").lstrip("0")
    except (ValueError, TypeError):
        return t or ""


def in_quiet_hours(cfg, now=None):
    if not cfg["quiet_hours"]:
        return False
    now = (now or dt.datetime.now()).strftime("%H:%M")
    if len(cfg["quiet_hours"]) != 2:
        return False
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
            img, info = prepare(src.image(photo), cut, cfg, key=photo["id"])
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


def self_check():
    """Load every part and draw a page without a bird, without touching the panel or the cache."""
    import collage, stats, updater, webui        # noqa: E401, F401
    cfg = load_config()
    page = compose(None, "Cyanocitta cristata", "Blue Jay", "7:42 AM", "", cfg)
    assert page.size == layout(cfg)[:2] and "</html>" in webui.PAGE
    ids = re.findall(r'\bid="([\w-]+)"', webui.PAGE)
    assert len(ids) == len(set(ids)), "two things on the web page have the same id"
    print(f"bird frame {VERSION} is ready to run")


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
    ap.add_argument("--check", action="store_true", help="only see whether everything is there (used by updates)")
    a = ap.parse_args()
    if a.check:
        return self_check()
    if not (a.demo or a.image):
        import updater
        updater.guard()                          # puts the version before back if an update keeps failing
    cfg = load_config()
    if a.demo or a.image:
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    else:
        setup_logging(cfg)
        last = updater.state()
        if last.get("result") == "failed" and time.time() - last["when"] < 600:
            log.error("update: version %s kept stopping, so this is version %s again", last["old"], last["new"])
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
    sys.modules["birdframe"] = sys.modules["__main__"]     # webui.py and stats.py share this copy (and its logs)
    main()
