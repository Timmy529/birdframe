#!/usr/bin/env python3
"""
collage.py - several birds on one page, each with its name under it.

Birds heard more often are drawn larger. The page is filled by putting each bird, biggest
first, on the emptiest paper it fits on, right next to what is already there.

The placing (class Board and _cost) is adapted from Fugleramme's "voids" layout,
src/fugleramme/render/packing.py, https://github.com/arnegiacomo/fugleramme:

    MIT License. Copyright (c) 2026 Arne Giacomo Munthe-Kaas

    Permission is hereby granted, free of charge, to any person obtaining a copy of this
    software and associated documentation files (the "Software"), to deal in the Software
    without restriction, including without limitation the rights to use, copy, modify, merge,
    publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons
    to whom the Software is furnished to do so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included in all copies or
    substantial portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED,
    INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR
    PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE
    FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR
    OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER
    DEALINGS IN THE SOFTWARE.
"""
import functools

import numpy as np
from PIL import Image, ImageDraw, ImageFont

import birdframe as bf

K = 6                                            # placing is worked out on a grid of 6 x 6 px cells
SIGMA = 8.0                                      # cells over which "empty paper" is judged
PAD = int(3 * SIGMA) + 1
MARGIN = 10                                      # px kept clear around the page
GAP = 3                                          # px kept clear around each bird
NAME_SIZE = 16


# =============================================================== placing (adapted from Fugleramme)
class Board:
    def __init__(self, width, height):
        self.W, self.H, self.width, self.height = width // K, height // K, width, height
        self.occ = np.zeros((self.H, self.W), bool)
        yy, xx = np.mgrid[0:self.H, 0:self.W]
        self.yy, self.xx = yy.astype(float), xx.astype(float)
        h, w = self.H + 2 * PAD, self.W + 2 * PAD
        fy, fx = np.fft.fftfreq(h)[:, None], np.fft.rfftfreq(w)[None, :]
        self.gauss = np.exp(-2 * (np.pi * SIGMA) ** 2 * (fy ** 2 + fx ** 2))
        self.share = np.maximum(self._smooth(np.ones((self.H, self.W))), 1e-6)

    def _smooth(self, field):
        padded = np.pad(field, PAD)
        return np.fft.irfft2(np.fft.rfft2(padded) * self.gauss, s=padded.shape)[PAD:PAD + self.H, PAD:PAD + self.W]

    def against(self, field, mask):
        """What the bird would cover of `field`, for every position at once."""
        m = np.zeros((self.H, self.W))
        m[:mask.shape[0], :mask.shape[1]] = mask
        return np.fft.irfft2(np.fft.rfft2(field) * np.conj(np.fft.rfft2(m)), s=(self.H, self.W))

    def legal(self, mask):
        if mask.shape[0] > self.H or mask.shape[1] > self.W:
            return np.zeros((self.H, self.W), bool)
        ok = self.against(self.occ.astype(float), mask) < 0.5
        ok[self.H - mask.shape[0] + 1:] = False
        ok[:, self.W - mask.shape[1] + 1:] = False
        return ok

    def cost(self, mask, cling, pull):
        """Low = empty paper, touching a neighbour or the page's edge, and not far from the middle."""
        area = max(1.0, float(mask.sum()))
        empty = self.against(self._smooth((~self.occ).astype(float)) / self.share, mask) / area
        p = np.pad(self.occ, 2, constant_values=True)
        near = (p[1:-1, 1:-1] | p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:])[1:-1, 1:-1] & ~self.occ
        touch = self.against(near.astype(float), mask) / area ** 0.5
        middle = np.hypot(self.yy + mask.shape[0] / 2 - self.H / 2, self.xx + mask.shape[1] / 2 - self.W / 2)
        return -empty - cling * touch + pull * middle


def _cells(mask):
    """Pixels -> grid cells; a cell counts as covered if any pixel in it is."""
    mask = np.pad(mask, ((0, -mask.shape[0] % K), (0, -mask.shape[1] % K)))
    return mask.reshape(mask.shape[0] // K, K, mask.shape[1] // K, K).any(axis=(1, 3))


def pack(masks, width, height, cling=0.8, pull=0.02):
    """Top-left corner (x, y) for every mask, or None if they don't all fit.
    cling: how much birds like to touch each other or the edge; pull: how much they like the middle."""
    board, spots = Board(width, height), [None] * len(masks)
    for i in sorted(range(len(masks)), key=lambda i: -int(masks[i].sum())):
        cells = _cells(masks[i])
        ok = board.legal(cells)
        if not ok.any():
            return None
        y, x = np.unravel_index(np.argmin(np.where(ok, board.cost(cells, cling, pull), np.inf)), ok.shape)
        board.occ[y:y + cells.shape[0], x:x + cells.shape[1]] |= cells
        spots[i] = (int(x) * K, int(y) * K)
    return spots


# ================================================================== drawing
def _grow(mask, n):
    """The mask made n pixels larger on every side (the same as a MaxFilter, but much quicker)."""
    for _ in range(2):                           # sideways, then up and down
        wide = mask.copy()
        for k in range(1, n + 1):
            wide[:, k:] |= mask[:, :-k]
            wide[:, :-k] |= mask[:, k:]
        mask = wide.T
    return mask


def _footprint(found, scale, name, font):
    """The room a bird takes at this scale, its name included: (mask, offset of the picture, centre of the name)."""
    size, box = bf.crop_size(found, scale)
    small = found["mask"]
    h, w = small.shape
    pw, ph = found["photo"].size
    shape = Image.fromarray(((small > 0.35) * 255).astype(np.uint8)).resize(
        size, Image.BOX, box=(box[0] * w / pw, box[1] * h / ph, box[2] * w / pw, box[3] * h / ph))
    shape = np.asarray(shape) > 40
    rows = np.flatnonzero(shape.any(1))
    bottom = int(rows[-1]) + 1 if len(rows) else size[1]
    label = int(font.getlength(name)) + 8 if name else 0
    width = max(size[0], label) + 2 * GAP
    left = (width - size[0]) // 2
    room = np.zeros((bottom + (NAME_SIZE + 6 if name else 0) + 2 * GAP, width), bool)
    room[GAP:GAP + bottom, left:left + size[0]] = shape[:bottom]
    room = _grow(room, GAP)
    if name:                                     # the name sits under the middle of the bird, not of the picture
        cols = np.flatnonzero(shape.any(0))
        middle = left + int((cols[0] + cols[-1]) / 2) if len(cols) else width // 2
        middle = min(max(middle, label // 2), width - label // 2)
        room[GAP + bottom:, middle - label // 2:middle + label // 2] = True
        return room, (left, GAP), (middle, GAP + bottom + 2)
    return room, (left, GAP), None


def credits_text(photos):
    """One line crediting everyone: names grouped by licence and site."""
    groups = {}
    for p in photos:
        parts = [x.strip() for x in (p.get("credit") or "").split("·")]
        if not parts[0]:
            continue
        kind, _, who = parts[0].partition(": ")
        names = groups.setdefault((kind, *parts[1:]), [])
        if who and who not in names:
            names.append(who)
    out = []
    for (kind, *rest), names in groups.items():
        kind = "Photos" if kind == "Photo" and len(names) > 1 else kind
        tail = "\u00a0\u00b7\u00a0".join(x.replace(" ", "\u00a0") for x in rest if x)        # stays on one line
        out.append(f"{kind}: {', '.join(names)}" + (f" ({tail})" if tail else ""))
    return "; ".join(out)


def _wrap(text, font, width):
    lines, line = [], ""
    for word in text.split(" "):
        longer = f"{line} {word}".strip()
        if line and font.getlength(longer) > width:
            lines.append(line)
            line = word
        else:
            line = longer
    return lines + [line] if line else lines


def render(birds, cfg, when=""):
    """birds: [{"common", "sci", "count", "found", "photo"}], "found" from birdframe.analyse().
    Returns the whole page as an ink-index image."""
    w, h, _ = bf.layout(cfg)
    tall = h > w
    band = 122 if tall else 92
    room_w, room_h = w - 2 * MARGIN, h - band - MARGIN
    names = [(b["common"] or b["sci"]) if cfg.get("show_common", True) else "" for b in birds]
    font = ImageFont.truetype(cfg["font_common"], NAME_SIZE)
    weight = np.array([max(1, b["count"]) ** 0.35 for b in birds])
    weight = np.minimum(weight, weight.min() * 2.2)
    pixels = np.array([b["found"]["bird"] * b["found"]["photo"].width * b["found"]["photo"].height for b in birds])

    @functools.lru_cache(maxsize=2)              # the same for every style
    def sized(share):
        scales = np.sqrt(room_w * room_h * share * weight / weight.sum() / pixels)
        for i, b in enumerate(birds):            # no bird bigger than the page
            (cw, ch), _ = bf.crop_size(b["found"], 1.0)
            scales[i] = min(scales[i], room_w * 0.94 / cw, (room_h - NAME_SIZE - 14) * 0.94 / ch)
        return scales, [_footprint(b["found"], s, n, font) for b, s, n in zip(birds, scales, names)]

    def attempt(share, style):
        scales, prints = sized(share)
        spots = pack([p[0] for p in prints], room_w, room_h, *style)
        return spots and (scales, prints, spots)

    # the largest size at which everything fits, trying a few ways of placing the birds
    styles = ((0.8, 0.02), (0.3, 0.0), (0.0, 0.05))
    share, best = 0.60, None                     # share of the page covered by birds
    while best is None:
        for style in styles:
            best = attempt(share, style)
            if best:
                break
        else:
            share *= 0.88
            if share < 0.01:
                raise ValueError("the birds don't fit on the page")
    for step in (1.08, 1.04):
        for style in styles:
            bigger = attempt(share * step, style)
            if bigger:
                best, share = bigger, share * step
                break
    scales, prints, spots = best

    page = Image.new("RGB", (w, h - band), (255, 255, 255))
    # centre what's there
    down = (room_h - max(y + p[0].shape[0] for (x, y), p in zip(spots, prints)) - min(y for x, y in spots)) // 2
    right = (room_w - max(x + p[0].shape[1] for (x, y), p in zip(spots, prints)) - min(x for x, y in spots)) // 2
    spots = [(x + right, y + down) for x, y in spots]
    for b, s, p, (x, y) in zip(birds, scales, prints, spots):
        img, mask = bf.bird_picture(b["found"], cfg, float(s))
        at = (MARGIN + x + p[1][0], MARGIN + y + p[1][1])
        page.paste(img, at, mask.point(lambda v: 255 if v else 0))
    out = Image.new("P", (w, h), bf.WHITE_I)
    out.putpalette([v for _, c in bf.INKS for v in c])
    out.paste(bf.dither(page, cfg["dither"]), (0, 0))

    words = Image.new("L", (w, h), 0)
    d = ImageDraw.Draw(words)
    for n, p, (x, y) in zip(names, prints, spots):
        if n:
            d.text((MARGIN + x + p[2][0], MARGIN + y + p[2][1]), n, font=font, fill=255, anchor="mt")
    top = h - band
    title, size = cfg.get("stats_title") or "Backyard birds", 46 if tall else 38
    while True:                                  # some scripts have long tails: keep them off the line below
        script = bf.fit_font(bf.name_font_path(cfg), title, w - 60, size)
        if size <= 18 or script.getbbox(title, anchor="mt")[3] <= (52 if tall else 42):
            break
        size -= 2
    d.text((w // 2, top + 5), title, font=script, fill=255, anchor="mt")
    for size in (17, 16, 15, 14, 13, 12):
        small = ImageFont.truetype(cfg["font_common"], size)
        if small.getlength(when) <= w - 24:
            break
    d.text((w // 2, top + (70 if tall else 57)), when, font=small, fill=255, anchor="mm")
    text = credits_text([b["photo"] for b in birds]) if cfg.get("show_credit", True) else ""
    room = h - (top + (80 if tall else 67)) - 4
    for size in (14, 13, 12, 11, 10, 9):
        small = ImageFont.truetype(cfg["font_credit"], size)
        lines = _wrap(text, small, w - 24)
        if len(lines) * (size + 2) <= room:
            break
    lines = lines[:max(1, room // (size + 2))]
    for i, line in enumerate(lines):
        d.text((w // 2, h - 5 - (len(lines) - 1 - i) * (size + 2)), line, font=small, fill=255, anchor="ms")
    thr = cfg.get("text_threshold", 80)
    out.paste(bf.BLACK_I, (0, 0), words.point(lambda v: 255 if v > thr else 0))
    return out
