"""
stats.py - the frame's stats page, drawn from BirdNET-Pi's database.

Which sections appear, and in what order, comes from the "stats_sections" setting
(chosen on the web page's Stats tab). Sections that don't fit on the panel are left off.
"""
import datetime as dt
import sqlite3

from PIL import Image, ImageDraw, ImageFont

import birdframe as bf

BLACK, WHITE, YELLOW, RED, BLUE, GREEN = range(6)      # ink indices, same order as bf.INKS

SECTIONS = {   # key: (label on the web page, short description)
    "today": ("Today so far", "Detections and species heard today"),
    "top": ("Most heard", "Top species for the chosen period, with bars"),
    "recent": ("Heard lately", "The last few birds and when"),
    "new": ("New for the yard", "Species heard today for the first time ever"),
    "week": ("Last 7 days", "Detections per day, as a bar chart"),
    "hours": ("Today by hour", "When the birds were busy today"),
    "totals": ("All-time totals", "Species and detections since the frame started"),
    "newest": ("Newest species", "The most recent first-ever species, and when"),
}
PERIODS = {"today": ("today", 0), "7d": ("last 7 days", 6), "30d": ("last 30 days", 29),
           "year": ("this year", None), "all": ("all time", None)}
DEFAULT_SECTIONS = ["today", "top", "new", "week", "recent"]


# ------------------------------------------------------------------ data
def gather(cfg, today=None):
    """Everything any section might show. Raises sqlite3.Error if the database can't be read."""
    today = today or dt.date.today()
    t = today.isoformat()
    ign = list(cfg["ignore"]) or ["-"]
    flt = f"Confidence >= ? AND Com_Name NOT IN ({','.join('?' * len(ign))})"
    base = [cfg["min_confidence"], *ign]
    uri = f"file:{cfg['db_path']}?mode=ro"
    with sqlite3.connect(uri, uri=True, timeout=5) as con:
        def q(sql, *args):
            return con.execute(sql.replace("{F}", flt), (*base, *args)).fetchall()

        out = {"date": today}
        out["today_n"], out["today_sp"] = q(
            "SELECT COUNT(*), COUNT(DISTINCT Sci_Name) FROM detections WHERE {F} AND Date = ?", t)[0]
        period = cfg.get("stats_period", "7d")
        label, days = PERIODS.get(period, PERIODS["7d"])
        if period == "all":
            since = "0000-00-00"
        elif period == "year":
            since = f"{today.year}-01-01"
        else:
            since = (today - dt.timedelta(days=days)).isoformat()
        n = int(cfg.get("stats_top_n", 5))
        out["top"] = q("SELECT Com_Name, COUNT(*) AS c FROM detections WHERE {F} AND Date >= ? "
                       "GROUP BY Sci_Name ORDER BY c DESC LIMIT ?", since, n)
        out["top_label"] = label
        out["recent"] = q("SELECT Com_Name, MAX(Date || ' ' || Time) AS last FROM detections WHERE {F} "
                          "GROUP BY Sci_Name ORDER BY last DESC LIMIT ?", n)
        firsts = q("SELECT Com_Name, MIN(Date) AS first FROM detections WHERE {F} GROUP BY Sci_Name")
        out["new"] = sorted(c for c, d in firsts if d == t)
        out["newest"] = max(firsts, key=lambda r: r[1]) if firsts else None
        week = dict(q("SELECT Date, COUNT(*) FROM detections WHERE {F} AND Date >= ? GROUP BY Date",
                      (today - dt.timedelta(days=6)).isoformat()))
        out["week"] = [((today - dt.timedelta(days=i)), week.get((today - dt.timedelta(days=i)).isoformat(), 0))
                       for i in range(6, -1, -1)]
        hours = dict(q("SELECT CAST(substr(Time, 1, 2) AS INTEGER), COUNT(*) FROM detections "
                       "WHERE {F} AND Date = ? GROUP BY 1", t))
        out["hours"] = [hours.get(h, 0) for h in range(24)]
        tot = q("SELECT COUNT(*), COUNT(DISTINCT Sci_Name), MIN(Date) FROM detections WHERE {F}")[0]
        out["total_n"], out["total_sp"], out["since"] = tot
    return out


# ------------------------------------------------------------------ drawing
def _font(name, size):
    return ImageFont.truetype(str(bf.HERE / "fonts" / name), size)


def _fit(name, text, max_w, size, min_size=12):
    while size > min_size:
        f = _font(name, size)
        if f.getlength(text) <= max_w:
            return f
        size -= 1
    return _font(name, min_size)


def _date(d):
    return f"{d.strftime('%b')} {d.day}, {d.year}"


def _clock(s):
    h, m = int(s[:2]), s[3:5]
    return f"{(h % 12) or 12}:{m} {'AM' if h < 12 else 'PM'}"


class Page:
    """An ink-index canvas where text is drawn anti-aliased and then snapped to solid ink."""

    def __init__(self, w, h, cfg):
        self.w, self.h, self.cfg = w, h, cfg
        self.img = Image.new("P", (w, h), WHITE)
        self.img.putpalette([v for _, c in bf.INKS for v in c])
        self.shapes = ImageDraw.Draw(self.img)
        self.masks = {}

    def text(self, xy, s, font, ink=BLACK, anchor="la"):
        m = self.masks.get(ink)
        if m is None:
            m = self.masks[ink] = Image.new("L", (self.w, self.h), 0)
        ImageDraw.Draw(m).text(xy, s, font=font, fill=255, anchor=anchor)

    def finish(self):
        thr = self.cfg.get("text_threshold", 80)
        for ink, m in self.masks.items():
            self.img.paste(ink, (0, 0), m.point(lambda v: 255 if v > thr else 0))
        return self.img


SERIF, SANS, SCRIPT = "Lora-Medium.ttf", "SourceSans3-SemiBold.ttf", None


def _heading(pg, x, y, w, text):
    f = _font(SANS, 17)
    pg.text((x, y), text.upper(), f, RED)
    pg.shapes.line((x, y + 24, x + w, y + 24), fill=BLACK, width=1)
    return y + 32


def _rows(pg, x, y, w, rows, right_ink=BLACK):
    f = _font(SERIF, 22)
    for left, right in rows:
        fr = _font(SANS, 20)
        rw = fr.getlength(right)
        fl = _fit(SERIF, left, w - rw - 14, 22)
        pg.text((x, y + 22), left, fl, BLACK, "ls")
        pg.text((x + w, y + 22), right, fr, right_ink, "rs")
        y += 31
    return y


def sec_today(pg, x, y, w, d):
    y = _heading(pg, x, y, w, "Today so far")
    big, lab = _font(SERIF, 64), _font(SANS, 18)
    for i, (n, label) in enumerate(((d["today_n"], "detections"), (d["today_sp"], "species"))):
        cx = x + w * (1 + 2 * i) // 4
        pg.text((cx, y + 58), f"{n:,}", big, BLUE, "ms")
        pg.text((cx, y + 82), label, lab, BLACK, "ms")
    return y + 96


def sec_top(pg, x, y, w, d):
    y = _heading(pg, x, y, w, f"Most heard · {d['top_label']}")
    if not d["top"]:
        return _rows(pg, x, y, w, [("Nothing yet", "")])
    most = max(c for _, c in d["top"])
    f, fr = _font(SERIF, 22), _font(SANS, 19)
    for name, c in d["top"]:
        bar = int((w - 70) * c / most)
        pg.shapes.rectangle((x, y + 28, x + max(bar, 3), y + 33), fill=GREEN)
        pg.text((x, y + 21), name, _fit(SERIF, name, w - 76, 22), BLACK, "ls")
        pg.text((x + w, y + 21), f"{c:,}", fr, BLACK, "rs")
        y += 40
    return y


def sec_recent(pg, x, y, w, d):
    y = _heading(pg, x, y, w, "Heard lately")
    rows = [(c, _clock(last[11:16]) if last[:10] == d["date"].isoformat() else _date(dt.date.fromisoformat(last[:10])))
            for c, last in d["recent"]]
    return _rows(pg, x, y, w, rows or [("Nothing yet", "")])


def sec_new(pg, x, y, w, d):
    y = _heading(pg, x, y, w, "New for the yard today")
    if not d["new"]:
        pg.text((x, y + 22), "No first-timers today", _font(SERIF, 22), BLACK, "ls")
        return y + 31
    return _rows(pg, x, y, w, [(c, "first time!") for c in d["new"][:4]], RED)


def sec_week(pg, x, y, w, d):
    y = _heading(pg, x, y, w, "Last 7 days")
    days = d["week"]
    most = max(1, max(c for _, c in days))
    ch = 90
    slot = w / 7
    fs, fd = _font(SANS, 16), _font(SANS, 17)
    for i, (day, c) in enumerate(days):
        cx = int(x + slot * i + slot / 2)
        bh = int(ch * c / most)
        top = y + 18 + ch - bh
        pg.shapes.rectangle((cx - int(slot * 0.32), top, cx + int(slot * 0.32), y + 18 + ch), fill=BLUE)
        pg.text((cx, top - 3), f"{c:,}", fs, BLACK, "ms")
        pg.text((cx, y + 18 + ch + 20), day.strftime("%a")[:2] if i < 6 else "Today", fd,
                RED if i == 6 else BLACK, "ms")
    return y + ch + 46


def sec_hours(pg, x, y, w, d):
    y = _heading(pg, x, y, w, "Today by hour")
    hrs = d["hours"]
    most = max(1, max(hrs))
    ch, slot = 70, w / 24
    for h, c in enumerate(hrs):
        bh = int(ch * c / most)
        x0 = int(x + slot * h + 1)
        if bh:
            pg.shapes.rectangle((x0, y + ch - bh, int(x0 + slot - 2), y + ch), fill=GREEN)
    pg.shapes.line((x, y + ch, x + w, y + ch), fill=BLACK)
    f = _font(SANS, 15)
    for h, lab in ((0, "12a"), (6, "6a"), (12, "12p"), (18, "6p")):
        pg.text((int(x + slot * h + slot / 2), y + ch + 18), lab, f, BLACK, "ms")
    return y + ch + 26


def sec_totals(pg, x, y, w, d):
    y = _heading(pg, x, y, w, "All-time")
    since = _date(dt.date.fromisoformat(d["since"])) if d["since"] else "—"
    rows = [("Species", f"{d['total_sp']:,}"), ("Detections", f"{d['total_n']:,}"), ("Listening since", since)]
    return _rows(pg, x, y, w, rows)


def sec_newest(pg, x, y, w, d):
    y = _heading(pg, x, y, w, "Newest species")
    if not d["newest"]:
        return _rows(pg, x, y, w, [("Nothing yet", "")])
    c, first = d["newest"]
    return _rows(pg, x, y, w, [(c, _date(dt.date.fromisoformat(first)))])


DRAW = {"today": sec_today, "top": sec_top, "recent": sec_recent, "new": sec_new, "week": sec_week,
        "hours": sec_hours, "totals": sec_totals, "newest": sec_newest}


def _height(key, d):
    """Pixels a section needs (computed by drawing it on a scratch page)."""
    pg = Page(480, 1200, {"text_threshold": 80})
    return DRAW[key](pg, 0, 0, 440, d)


def render(cfg, data=None):
    """Stats page as a full-size ink-index image. Returns (image, sections left off)."""
    w, h, _ = bf.layout(cfg)
    d = data or gather(cfg)
    pg = Page(w, h, cfg)
    title = cfg.get("stats_title") or "Backyard birds"
    tf = _fit(bf.NAME_FONTS.get(cfg.get("name_font"), "AlexBrush-Regular.ttf"), title, w - 40, 60)
    pg.text((w // 2, 62), title, tf, BLACK, "ms")
    pg.text((w // 2, 92), d["date"].strftime("%A, ") + _date(d["date"]), _font(SERIF, 20), BLACK, "ms")
    top, margin, gap = 112, 22, 16
    cols = 1 if w < h else 2
    col_w = (w - margin * (cols + 1)) // cols
    ys, skipped = [top] * cols, []                # first fit: each section goes in the first column with room
    for key in cfg.get("stats_sections", DEFAULT_SECTIONS):
        if key not in DRAW:
            continue
        need = _height(key, d)
        col = next((c for c in range(cols) if ys[c] + need <= h - 12), None)
        if col is None:
            skipped.append(key)
            continue
        x = margin + col * (col_w + margin)
        ys[col] = DRAW[key](pg, x, ys[col], col_w, d) + gap
    return pg.finish(), skipped
