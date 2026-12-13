#!/usr/bin/env python3
"""How well does the number check (card_number.py) read printed card numbers at camera resolution?

    ./venv/bin/python tools/ocr_probe.py [--cards 60]

Downloads high-resolution catalog pictures of modern Pokemon cards into image_cache/hires/ (once),
shrinks them to the size a card has in the camera frame ('sharp' stream ~820 px tall, 'fast' ~545 px),
adds blur/noise/JPEG, and reports how often card_number.read_number() gets number AND set total right.
Needs the optional OCR package: ./venv/bin/python -m pip install rapidocr-onnxruntime
"""
import argparse
import random
import sqlite3
import sys
import time
from pathlib import Path

import cv2
import numpy as np
import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import card_number  # noqa: E402

HIRES = ROOT / "image_cache" / "hires"


def sample(n, seed=4):
    """[(card id, number, set total, picture path)], downloading what's missing."""
    db = sqlite3.connect(f"file:{ROOT / 'collection.db'}?mode=ro", uri=True)
    rows = db.execute("""SELECT c.id, c.number, s.printed_total, c.image_url FROM cards c JOIN sets s ON s.id = c.set_id
        WHERE c.game_id = 'pokemon' AND c.image_url LIKE '%images.pokemontcg.io%' AND s.release_date >= '2017'
        ORDER BY c.id""").fetchall()
    random.Random(seed).shuffle(rows)
    HIRES.mkdir(parents=True, exist_ok=True)
    out = []
    for cid, num, total, url in rows:
        f = HIRES / (cid.replace(":", "_") + ".png")
        if not f.exists():
            r = requests.get(url.replace(".png", "_hires.png"), headers={"User-Agent": "TCG-Catalog/1.1"}, timeout=30)
            if r.status_code != 200:
                continue
            f.write_bytes(r.content)
        out.append((cid, num, total, f))
        if len(out) == n:
            break
    return out


def camera(img, card_h, rng):
    """A hi-res card picture as the camera sees it, at CARD_SIZE (what card_number warps to)."""
    h, w = img.shape[:2]
    out = cv2.resize(img, (int(w * card_h / h), card_h), interpolation=cv2.INTER_AREA)
    out = cv2.GaussianBlur(out, (0, 0), rng.uniform(0.6, 1.3))
    out = np.clip(out.astype(np.float32) + rng.normal(0, 3, out.shape), 0, 255).astype(np.uint8)
    out = cv2.imdecode(cv2.imencode(".jpg", out, [cv2.IMWRITE_JPEG_QUALITY, 85])[1], cv2.IMREAD_COLOR)
    return cv2.resize(out, card_number.CARD_SIZE, interpolation=cv2.INTER_CUBIC)


def measure(cards, card_h, seed=1):
    rng = np.random.default_rng(seed)
    right, times = 0, []
    for cid, num, total, f in cards:
        pic = camera(cv2.imread(str(f)), card_h, rng)
        t = time.perf_counter()
        r = card_number.read_number(pic)
        times.append(time.perf_counter() - t)
        right += bool(r) and r[0] == "pokemon" and r[1] == str(num).lstrip("0") and r[2] == int(total)
    return right, float(np.median(times))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--cards", type=int, default=60)
    args = ap.parse_args()
    if not card_number.available():
        sys.exit("OCR package not installed: ./venv/bin/python -m pip install rapidocr-onnxruntime")
    cards = sample(args.cards)
    for label, h in (("sharp stream", 820), ("fast stream", 545)):
        right, ms = measure(cards, h)
        print(f"{label:12s} (card {h} px tall): number + total right {right}/{len(cards)}, {ms * 1000:.0f} ms per read")
