"""Shared helpers for the scanner tests: a camera-damage model for catalog pictures, a read-only
index, and a scanning session that runs the scanner's own match_card + decide_match frame by frame.

The damage model (detector crop error + slight keystone, print-vs-render contrast/colour, white
balance, light falloff, glare, defocus, sensor noise, JPEG) is synthetic. Strength 1.6 is calibrated
to what the real camera produced: correct matches around 100-130 (Cacnea 110, Trumbeak ~130 on the
rig), strength 1.0 is a good day, 2.0 a bad one (glare/blur).
"""
import random
import sqlite3
import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import live_scanner as ls  # noqa: E402

DB = ROOT / "collection.db"
IMAGES = ROOT / "image_cache"


def have_catalog():
    """The catalog-backed tests need the card database and the cached reference pictures."""
    return DB.exists() and IMAGES.is_dir() and any(IMAGES.glob("pokemon_*.jpg"))


_INDEX = None


def load_index():
    """The scanner's hash index, loaded once per test run (read-only: the live database is never written)."""
    global _INDEX
    if _INDEX is None:
        db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
        _INDEX = ls.load_hash_index(db)
        db.close()
    return _INDEX


def card_picture(card_id):
    return cv2.imread(str(IMAGES / (card_id.replace(":", "_") + ".jpg")))


def sample_rows(index, n, seed):
    """n index rows (seeded) that have a cached picture."""
    have = {p.stem for p in IMAGES.glob("*.jpg")}
    pool = [k for k, c in enumerate(index["card_ids"]) if c.replace(":", "_") in have]
    return random.Random(seed).sample(pool, n)


def degrade(img, rng, strength=1.0):
    """BGR catalog picture -> what the scanner's warp of a camera frame looks like (WARP_SIZE)."""
    h, w = img.shape[:2]
    s = strength
    j = lambda: rng.uniform(-0.025, 0.025) * s  # noqa: E731  detector box a little off + keystone
    src = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
    dst = np.float32([[w * j(), h * j()], [w * (1 + j()), h * j()], [w * (1 + j()), h * (1 + j())], [w * j(), h * (1 + j())]])
    out = cv2.warpPerspective(img, cv2.getPerspectiveTransform(src, dst), (w, h),
                              borderMode=cv2.BORDER_CONSTANT, borderValue=(30, 30, 30)).astype(np.float32)
    out = (out - 128) * rng.uniform(0.75, 1.05) + 128 + rng.uniform(-25, 25) * s      # print vs render, exposure
    out *= np.array([rng.uniform(0.85, 1.15), rng.uniform(0.9, 1.1), rng.uniform(0.85, 1.15)]) ** s   # white balance
    gx = np.linspace(-1, 1, w)[None, :, None] * rng.uniform(-0.15, 0.15) * s           # light falloff
    gy = np.linspace(-1, 1, h)[:, None, None] * rng.uniform(-0.15, 0.15) * s
    out *= (1 + gx + gy)
    if rng.random() < 0.4 * s:                                                            # glare spot
        cx, cy, r = rng.uniform(0, w), rng.uniform(0, h), rng.uniform(0.1, 0.3) * w
        yy, xx = np.mgrid[0:h, 0:w]
        out += (np.exp(-((xx - cx) ** 2 + (yy - cy) ** 2) / (2 * r * r)) * rng.uniform(30, 90) * s)[:, :, None]
    out = np.clip(out, 0, 255).astype(np.uint8)
    out = cv2.GaussianBlur(out, (0, 0), max(0.3, rng.uniform(0.5, 2.2) * s))            # defocus
    out = np.clip(out.astype(np.float32) + rng.normal(0, 3 * s, out.shape), 0, 255).astype(np.uint8)
    ok, buf = cv2.imencode(".jpg", out, [cv2.IMWRITE_JPEG_QUALITY, int(rng.uniform(70, 92))])
    return cv2.resize(cv2.imdecode(buf, cv2.IMREAD_COLOR), ls.WARP_SIZE, interpolation=cv2.INTER_AREA)


def degrade_frame(img, srng, frng, strength, jitter=True):
    """One frame of a session: the session's lighting/geometry (srng, replayed every frame) plus this
    frame's own blur, noise and JPEG (frng), and -- unless the detector's corners are held still
    (jitter=False, the live deadband) -- a small crop wobble."""
    state = srng.bit_generator.state
    out = degrade(img, srng, strength)
    srng.bit_generator.state = state
    k = frng.uniform(0, 1.2) * strength
    if k > 0.3:
        out = cv2.GaussianBlur(out, (0, 0), k)
    out = np.clip(out.astype(np.float32) + frng.normal(0, 2.5 * strength, out.shape), 0, 255).astype(np.uint8)
    dx, dy = frng.uniform(-3, 3, 2) * strength if jitter else (0.0, 0.0)
    out = cv2.warpAffine(out, np.float32([[1, 0, dx], [0, 1, dy]]), (out.shape[1], out.shape[0]), borderValue=(30, 30, 30))
    ok, buf = cv2.imencode(".jpg", out, [cv2.IMWRITE_JPEG_QUALITY, int(frng.uniform(75, 92))])
    return cv2.imdecode(buf, cv2.IMREAD_COLOR)


def to_pil(bgr):
    return Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))


def without_card(index, row):
    """The index minus every row of the same card (all printings): stands in for a card from a set
    that isn't in the card data yet."""
    keep = index["ident"] != index["ident"][row]
    new_pos = np.cumsum(keep) - 1
    canon = index["canon"][keep]
    canon = np.where(keep[canon], new_pos[canon], np.arange(int(keep.sum())))
    sub = {k: [v for v, kk in zip(index[k], keep) if kk] for k in ("card_ids", "names", "sets", "games")}
    sub.update(phashes=index["phashes"][keep], dhashes=index["dhashes"][keep], ident=index["ident"][keep], canon=canon)
    sub["masked"] = np.flatnonzero([c.split(":", 1)[0] in ls.MASKED_GAMES for c in sub["card_ids"]])
    return sub


def run_session(index, img, seed, strength, frames=12, **matcher_options):
    """Feed `frames` damaged frames of one card through the live loop's own CardMatcher. The card sits
    still after landing (first frame moves, the rest are steady, as with the detector's deadband).
    Returns (committed index row or None, frames used)."""
    srng, frng = np.random.default_rng(1000 + seed), np.random.default_rng(2000 + seed)
    matcher = ls.CardMatcher(index, image_dir=IMAGES, **matcher_options)
    for f in range(frames):
        ci, _ = matcher.frame(degrade_frame(img, srng, frng, strength, jitter=f == 0), steady=f > 0)
        if ci is not None:
            return ci, f + 1
    return None, frames
