#!/usr/bin/env python3
"""
updater.py - "Check for updates" on the web page's Settings tab.

Compares the program's files with the latest ones on GitHub (a 0.3 MB zip). The new version has to
pass a test run before it replaces the old one, and if it doesn't keep running the old one is put
back. Settings, favourites and photos (config.json and the cache folder) are never touched.

GitHub's API isn't used: it answers a home network only 60 times an hour, all devices together.
"""
import html
import io
import json
import logging
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import zipfile

REPO, BRANCH = "Timmy529/birdframe", "main"
FEED = f"https://github.com/{REPO}/commits/{BRANCH}.atom"
ZIP = f"https://codeload.github.com/{REPO}/zip/"
HERE = pathlib.Path(__file__).resolve().parent
WORK = HERE / ".update"                          # new/ = being tested, previous/ = the version before, state.json
KINDS = {".py", ".html", ".txt", ".md", ".json", ".ttf"}
MAX_FILE = 20 * 1024 * 1024
PROVEN_AFTER = 90                                # seconds a new version has to keep running
log = logging.getLogger("birdframe")

_busy = threading.Lock()
_found = {"when": 0.0, "sha": ""}                # the latest version on GitHub, its files included
NOW = {"step": "", "error": ""}                  # for the web page


class Problem(Exception):
    """Something to tell the person at the web page, in plain words."""


# ------------------------------------------------------------------ small things
def ours(path):
    """Is this one of the program's own files (and not a setting, a photo or something hidden)?"""
    parts = path.split("/")
    return (len(parts) <= 2 and all(re.fullmatch(r"\w[\w.-]*", p) for p in parts) and parts[0] not in ("cache", "venv")
            and path != "config.json" and pathlib.PurePosixPath(path).suffix in KINDS)


def same(path, data):
    f = HERE / path                              # Windows may have changed the line ends
    return f.is_file() and f.read_bytes().replace(b"\r\n", b"\n") == data.replace(b"\r\n", b"\n")


def version_in(source):
    m = re.search(r'^VERSION = "([\d.]+)"', source, re.M)
    return m[1] if m else "?"


def number(version):
    return tuple(int(x) for x in re.findall(r"\d+", version))


def my_version():
    return version_in((HERE / "birdframe.py").read_text(encoding="utf-8"))


def state():
    try:
        return json.loads((WORK / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(**values):
    WORK.mkdir(exist_ok=True)
    tmp = WORK / "state.part"
    tmp.write_text(json.dumps(values), encoding="utf-8")
    tmp.replace(WORK / "state.json")


def program_files():
    return [p for p in (f.relative_to(HERE).as_posix() for pattern in ("*", "fonts/*") for f in HERE.glob(pattern) if f.is_file())
            if ours(p)]


def copy_program(to):
    shutil.rmtree(to, ignore_errors=True)
    for p in program_files():
        (to / p).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(HERE / p, to / p)


def _get(url):
    import requests
    try:
        r = requests.get(url, headers={"User-Agent": "birdframe"}, timeout=30)
    except requests.RequestException as e:
        log.warning("update: %s", e)
        raise Problem("Couldn't reach GitHub. Is the frame online?") from e
    if r.status_code != 200:
        raise Problem(f"GitHub answered with an error ({r.status_code}). Try again later.")
    return r


# ------------------------------------------------------------------ is there anything new?
def unpack(data):
    """The program's files in GitHub's zip: {path: contents}. A damaged download is noticed here."""
    out = {}
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for f in z.infolist():
                path = f.filename.partition("/")[2]          # everything is in one folder
                if not f.is_dir() and ours(path) and f.file_size <= MAX_FILE:
                    out[path] = z.read(f)                    # checks the checksum
    except (zipfile.BadZipFile, EOFError, ValueError, OSError) as e:
        raise Problem("The download didn't arrive in one piece. Nothing was changed; try again.") from e
    if "birdframe.py" not in out:
        raise Problem("The program wasn't found on GitHub.")
    return out


def check(max_age=0):
    """Compare this copy with GitHub: {"newer", "version", "what", ...}."""
    if time.time() - _found["when"] > max_age:
        feed = _get(FEED).text                   # the latest commits, newest first
        entry = re.search(r"<entry>.*?Commit/([0-9a-f]{40}).*?<title>(.*?)</title>.*?<updated>(\d{4}-\d\d-\d\d)", feed, re.S)
        if not entry:
            raise Problem("GitHub's answer made no sense. Try again later.")
        sha, what, date = entry[1], " ".join(html.unescape(entry[2]).split())[:200], entry[3]
        if sha != _found["sha"]:
            files = unpack(_get(ZIP + sha).content)
            _found.update(sha=sha, files=files, what=what, date=date, version=version_in(files["birdframe.py"].decode()))
        _found["when"] = time.time()
    changed = [p for p, data in _found["files"].items() if not same(p, data)]
    mine = my_version()
    ahead = number(mine) > number(_found["version"])
    return {"version": _found["version"], "what": _found["what"], "date": _found["date"], "ahead": ahead,
            "newer": bool(changed) and not ahead, "changed": changed}


def status():
    """For the web page."""
    s = state()
    return {"mine": my_version(), "step": NOW["step"], "error": NOW["error"], "last": s or None,
            "undo": version_in((WORK / "previous/birdframe.py").read_text(encoding="utf-8"))
            if (WORK / "previous/birdframe.py").exists() else None}


# ------------------------------------------------------------------ installing
def _step(text):
    NOW["step"] = text
    if text:
        log.info("update: %s", text)


def can_update():
    if (HERE / ".git").exists():
        raise Problem("This copy is managed with git: use git pull instead.")


def put_together(changed, files):
    """Put the new version together in .update/new and make sure it starts."""
    new = WORK / "new"
    copy_program(new)
    for path in changed:
        (new / path).parent.mkdir(parents=True, exist_ok=True)
        (new / path).write_bytes(files[path])
    if "requirements.txt" in changed:
        _step("installing what the new version needs (this can take a few minutes)")
        r = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-r", str(new / "requirements.txt")],
                           capture_output=True, text=True, timeout=1200)
        if r.returncode:
            log.warning("update: pip said:\n%s", r.stderr[-2000:])
            raise Problem("The new version needs something that couldn't be installed. Nothing was changed.")
    _step("testing the new version")
    if (HERE / "config.json").exists():
        shutil.copy2(HERE / "config.json", new / "config.json")
    try:
        r = subprocess.run([sys.executable, "-B", str(new / "birdframe.py"), "--check"], cwd=new,
                           capture_output=True, text=True, timeout=180)
        good, said = r.returncode == 0 and "ready to run" in r.stdout, r.stderr
    except subprocess.TimeoutExpired:
        good, said = False, "no answer within 3 minutes"
    (new / "config.json").unlink(missing_ok=True)
    if not good:
        log.warning("update: the new version failed its test:\n%s", said[-3000:])
        raise Problem("The new version didn't pass its test, so the frame stays as it is. The Logs tab says why.")
    return new


def swap(new, paths):
    for p in paths:
        (HERE / p).parent.mkdir(parents=True, exist_ok=True)
        os.replace(new / p, HERE / p)


def install(restart):
    """Fetch, test and switch to the version on GitHub, then call restart()."""
    if not _busy.acquire(blocking=False):
        raise Problem("An update is already on its way.")
    try:
        can_update()
        NOW["error"] = ""
        _step("getting the new version from GitHub")
        found = check()
        if not found["newer"]:
            raise Problem("There's nothing newer on GitHub.")
        mine = my_version()
        log.info("update: from version %s to %s (%s)", mine, found["version"], ", ".join(found["changed"]))
        new = put_together(found["changed"], dict(_found["files"]))
        copy_program(WORK / "previous")
        save_state(result="trying", old=mine, new=found["version"], what=found["what"], when=time.time(), starts=0)
        swap(new, found["changed"])
        shutil.rmtree(new, ignore_errors=True)
        _step(f"restarting with version {found['version']}")
        restart()
    except Problem as e:
        NOW["error"] = str(e)
        log.warning("update: %s", e)
        _step("")
    except Exception as e:
        NOW["error"] = f"That didn't work: {e}"
        log.exception("update failed")
        _step("")
    finally:
        _busy.release()


def put_back(result):
    """Switch to the version that was here before the last update."""
    old = WORK / "previous"
    if not (old / "birdframe.py").exists():
        raise Problem("There's no earlier version to go back to.")
    was, names = my_version(), [f.relative_to(old).as_posix() for f in old.rglob("*") if f.is_file()]
    swap(old, names)
    shutil.rmtree(old, ignore_errors=True)
    save_state(result=result, old=was, new=my_version(), when=time.time())
    log.warning("update: went back from version %s to %s", was, my_version())


def undo(restart):
    with _busy:
        can_update()
        put_back("undone")
        _step("restarting with the earlier version")
        restart()


def restart_service(frame):
    """Let the panel finish, then stop; systemd starts the program again (Restart=always)."""
    if not os.environ.get("INVOCATION_ID"):      # started by hand, not by systemd
        _step("")
        NOW["error"] = "Done. Close the program and start it again to use the other version."
        return
    with frame.draw_lock:
        time.sleep(1)                            # the web page gets to see "restarting"
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(30)


def guard():
    """Called first at every start: a new version that keeps stopping is replaced by the one before."""
    s = state()
    if s.get("result") != "trying":
        return
    s["starts"] = s.get("starts", 0) + 1
    if s["starts"] > 3:
        put_back("failed")
        log.error("update: version %s kept stopping; starting %s again", s["new"], s["old"])
        logging.shutdown()
        os.execv(sys.executable, [sys.executable, *sys.argv])
    save_state(**s)

    def proven():
        save_state(**{**state(), "result": "ok"})
        log.info("update: version %s works", s["new"])
    t = threading.Timer(PROVEN_AFTER, proven)
    t.daemon = True
    t.start()
