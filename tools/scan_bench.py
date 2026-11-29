#!/usr/bin/env python3
"""
Synthetic + replay benchmark for live_scanner.py (no camera needed).

  ./venv/bin/python tools/scan_bench.py                 # lighting sweep on synthetic frames + unit checks
  ./venv/bin/python tools/scan_bench.py --replay DIR    # run the pipeline over frames recorded with SCAN_RECORD=DIR
  options: --db PATH (default collection.db; opened read-only), --cards N (pokemon cards, default 8)

Synthetic frames are portrait 1080x1920 BGR (the orientation after main()'s 90-degree rotation): grey
background, a dark well, and a reference card from image_cache/ pasted inside. Lighting perturbations
(gain, gamma, offset, gradient, noise, combinations) are applied to the whole frame afterwards.
"""
import argparse
import sqlite3
import sys
import time
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import live_scanner as ls  # noqa: E402

W, H = 1080, 1920
WELL = (120, 330, 840, 1260)          # x, y, w, h of the dark well
CARD_H, CARD_W = 960, int(960 * 63 / 88)
ROTATIONS = (None, Image.ROTATE_90, Image.ROTATE_180, Image.ROTATE_270)


# ---------------------------------------------------------------- frame building
def build_frame(card_img, angle=0.0, shift=(0, 0)):
    frame = np.full((H, W, 3), 140, np.uint8)
    x, y, w, h = WELL
    frame[y:y + h, x:x + w] = 25
    if card_img is None:
        return frame, None
    card = cv2.resize(card_img, (CARD_W, CARD_H), interpolation=cv2.INTER_CUBIC)
    cx, cy = x + w / 2 + shift[0], y + h / 2 + shift[1]
    M = cv2.getRotationMatrix2D((CARD_W / 2, CARD_H / 2), angle, 1.0)
    M[0, 2] += cx - CARD_W / 2
    M[1, 2] += cy - CARD_H / 2
    mask = cv2.warpAffine(np.full((CARD_H, CARD_W), 255, np.uint8), M, (W, H))
    warped = cv2.warpAffine(card, M, (W, H), flags=cv2.INTER_CUBIC)
    frame[mask > 127] = warped[mask > 127]
    quad = cv2.transform(np.array([[[0, 0], [CARD_W, 0], [CARD_W, CARD_H], [0, CARD_H]]], np.float32), M)[0]
    bx0, by0 = quad.min(axis=0)
    bx1, by1 = quad.max(axis=0)
    return frame, (float(bx0), float(by0), float(bx1), float(by1))


def lut(fn):
    return lambda f: cv2.LUT(f, np.clip(fn(np.arange(256, dtype=np.float32)), 0, 255).round().astype(np.uint8))


def gain(g):
    return lut(lambda v: v * g)


def gamma(g):
    return lut(lambda v: 255 * (v / 255) ** g)


def offset(o):
    return lut(lambda v: v + o)


def gradient(f):
    ramp = np.linspace(0.6, 1.3, W, dtype=np.float32)[None, :, None]
    return np.clip(f.astype(np.float32) * ramp, 0, 255).astype(np.uint8)


def noise(f, sigma=4.0):
    rng = np.random.default_rng(7)
    return np.clip(f.astype(np.float32) + rng.normal(0, sigma, f.shape).astype(np.float32), 0, 255).astype(np.uint8)


def chain(*fns):
    def run(f):
        for fn in fns:
            f = fn(f)
        return f
    return run


PERTURBATIONS = [
    ("nominal", "nominal", lambda f: f),
    ("gain0.35", "gain", gain(0.35)), ("gain0.5", "gain", gain(0.5)), ("gain0.7", "gain", gain(0.7)),
    ("gain1.5", "gain", gain(1.5)), ("gain2.0", "gain", gain(2.0)),
    ("gamma0.6", "gamma", gamma(0.6)), ("gamma0.8", "gamma", gamma(0.8)),
    ("gamma1.3", "gamma", gamma(1.3)), ("gamma1.6", "gamma", gamma(1.6)),
    ("off-20", "offset", offset(-20)), ("off+30", "offset", offset(30)), ("off+60", "offset", offset(60)),
    ("gradient", "gradient", gradient),
    ("noise", "noise", noise),
    ("gain0.5+grad", "combo", chain(gain(0.5), gradient)),
    ("gamma1.6+noise", "combo", chain(gamma(1.6), noise)),
    ("gain1.5+off30", "combo", chain(gain(1.5), offset(30))),
    ("gain0.6+off-20+grad+noise", "combo", chain(gain(0.6), offset(-20), gradient, noise)),
    ("gamma0.6+gain1.4", "combo", chain(gamma(0.6), gain(1.4))),
]


# ---------------------------------------------------------------- index + cards
def load_index(db_path):
    uri = f"file:{db_path}?mode=ro&immutable=1"
    db = sqlite3.connect(uri, uri=True)
    index = ls.load_hash_index(db)
    db.close()
    return index


def pick_cards(index, n_poke):
    by_stem = {cid.replace(":", "_"): cid for cid in index["card_ids"]}
    cache = ROOT / "image_cache"
    poke = sorted(p.stem for p in cache.glob("pokemon_me5-*.jpg") if p.stem in by_stem)
    op = sorted(p.stem for p in cache.glob("onepiece_*.jpg") if p.stem in by_stem and "_" not in p.stem[len("onepiece_"):])
    step = max(1, len(poke) // n_poke)
    chosen = poke[::step][:n_poke] + op[len(op) // 5::max(1, len(op) // 4)][:4]
    return [(by_stem[s], cache / (s + ".jpg")) for s in chosen]


# ---------------------------------------------------------------- pipeline
TIMES = {}


def _install_timers():
    orig = ls.find_well

    def timed(frame):
        t = time.perf_counter()
        r = orig(frame)
        TIMES["well"] = TIMES.get("well", 0.0) + time.perf_counter() - t
        return r
    ls.find_well = timed


def reset_state():
    for name, val in (("_last_well", None), ("_well_misses", 0), ("well_missing_run", 0), ("_smooth_prev", None)):
        setattr(ls, name, val)
    if hasattr(ls, "reset_state"):
        ls.reset_state()


def run_pipeline(index, frame, keep_state=False):
    """detect -> warp -> 4-rotation match, with per-stage timings (seconds)."""
    if not keep_state:
        reset_state()
    TIMES.clear()
    t0 = time.perf_counter()
    corners, well = ls.detect_card(frame)
    t_detect = time.perf_counter() - t0
    t_well = TIMES.get("well", 0.0)
    out = {"well": well, "corners": corners, "i": None, "dist": None, "base": getattr(ls, "last_well_base", None),
           "t": {"well": t_well, "card": t_detect - t_well, "warp": 0.0, "hash": 0.0}}
    if corners is None:
        return out
    corners = ls.smooth_corners(corners)
    t = time.perf_counter()
    warped = ls.warp_card(frame, corners)
    out["t"]["warp"] = time.perf_counter() - t
    out["warped"] = warped
    t = time.perf_counter()
    pil = Image.fromarray(cv2.cvtColor(warped, cv2.COLOR_BGR2RGB))
    for rot in ROTATIONS:
        i2, d2 = ls.best_match(index, pil if rot is None else pil.transpose(rot))
        if out["dist"] is None or d2 < out["dist"]:
            out["i"], out["dist"] = i2, d2
    out["t"]["hash"] = time.perf_counter() - t
    return out


def iou(a, b):
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    return inter / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter)


def quad_bbox(corners):
    p = corners.reshape(4, 2)
    return float(p[:, 0].min()), float(p[:, 1].min()), float(p[:, 0].max()), float(p[:, 1].max())


# ---------------------------------------------------------------- sweep
def sweep(index, cards):
    rows = []
    imgs = {cid: cv2.imread(str(p)) for cid, p in cards}
    rng = np.random.default_rng(3)
    params = {cid: (float(rng.uniform(-3, 3)), (int(rng.integers(-12, 13)), int(rng.integers(-12, 13)))) for cid, _ in cards}
    base_frames = {cid: build_frame(imgs[cid], *params[cid]) for cid, _ in cards}
    empty_frame, _ = build_frame(None)
    ids = {cid: i for i, cid in enumerate(index["card_ids"])}
    for pname, pclass, fn in PERTURBATIONS:
        for cid, _ in cards:
            frame, truth = base_frames[cid]
            out = run_pipeline(index, fn(frame))
            expect = index["card_ids"][int(index["canon"][ids[cid]])]
            r = {"pert": pname, "cls": pclass, "card": cid, "well": out["well"] is not None,
                 "corners": out["corners"] is not None, "iou": 0.0, "dist": out["dist"], "top1": False, "t": out["t"]}
            if out["corners"] is not None:
                r["iou"] = iou(quad_bbox(out["corners"]), truth)
                r["top1"] = index["card_ids"][out["i"]] == expect
            r["det"] = r["iou"] >= 0.9
            r["match"] = r["det"] and r["top1"] and out["dist"] <= ls.MATCH_DISTANCE_THRESHOLD
            rows.append(r)
        out = run_pipeline(index, fn(empty_frame))
        rows.append({"pert": pname, "cls": "empty", "card": "-", "well": out["well"] is not None,
                     "corners": out["corners"] is not None, "iou": 0.0, "dist": out["dist"], "top1": False,
                     "det": False, "match": False, "t": out["t"]})
        print(f"  {pname:28s} done", flush=True)
    return rows


def report(rows):
    def pct(rs, key):
        return f"{100 * sum(1 for r in rs if r[key]) / len(rs):5.1f}" if rs else "  n/a"

    print("\n== per perturbation (card frames): well%  corners%  det%(IoU>=.9)  match%  mean dist(correct)")
    for pname in dict.fromkeys(r["pert"] for r in rows):
        rs = [r for r in rows if r["pert"] == pname and r["cls"] != "empty"]
        good = [r["dist"] for r in rs if r["match"]]
        md = f"{np.mean(good):6.1f}" if good else "   n/a"
        e = next(r for r in rows if r["pert"] == pname and r["cls"] == "empty")
        print(f"  {pname:28s} {pct(rs, 'well')} {pct(rs, 'corners')} {pct(rs, 'det')} {pct(rs, 'match')}  {md}   empty-well card FP: {'YES' if e['corners'] else 'no'}")
    print("\n== per class: n  well%  det%  match%")
    for cls in dict.fromkeys(r["cls"] for r in rows if r["cls"] != "empty"):
        rs = [r for r in rows if r["cls"] == cls]
        print(f"  {cls:10s} {len(rs):4d}  {pct(rs, 'well')}  {pct(rs, 'det')}  {pct(rs, 'match')}")
    es = [r for r in rows if r["cls"] == "empty"]
    print(f"  empty-well false card detections: {sum(r['corners'] for r in es)} / {len(es)}")
    cs = [r for r in rows if r["cls"] != "empty"]
    print(f"  ALL        {len(cs):4d}  {pct(cs, 'well')}  {pct(cs, 'det')}  {pct(cs, 'match')}")
    print("\n== nominal distances per card")
    for r in rows:
        if r["pert"] == "nominal" and r["cls"] != "empty":
            print(f"  {r['card']:24s} det={int(r['det'])} dist={r['dist']}")
    print("\n== mean per-stage ms (frames where the stage ran)")
    for stage in ("well", "card", "warp", "hash"):
        vals = [r["t"][stage] * 1000 for r in rows if r["t"][stage] > 0]
        print(f"  {stage:5s} {np.mean(vals) if vals else 0:8.1f}")
    tot = [sum(r["t"].values()) * 1000 for r in rows if r["corners"]]
    print(f"  total per detected frame (4 rotations tried): {np.mean(tot):.1f} ms")


# ---------------------------------------------------------------- unit checks
def check(name, ok, detail=""):
    print(f"  [{'PASS' if ok else 'FAIL'}] {name} {detail}")
    return ok


def unit_tests(index, cards):
    print("\n== unit checks")
    ok = True
    # packed distances == unpacked distances
    if index["phashes"].dtype == np.uint64:
        from build_hash_index import fingerprint
        bits_p = np.unpackbits(index["phashes"].view(np.uint8), axis=1)
        bits_d = np.unpackbits(index["dhashes"].view(np.uint8), axis=1)
        same = True
        for cid, path in cards[:6]:
            for ang in (0, 3, 9):
                img = Image.fromarray(cv2.cvtColor(cv2.warpAffine(cv2.resize(cv2.imread(str(path)), ls.WARP_SIZE),
                        cv2.getRotationMatrix2D((120, 170), ang, 1.0), ls.WARP_SIZE), cv2.COLOR_BGR2RGB))
                ph, dh = fingerprint(img, False)
                old = (np.sum(bits_p != ls._hex_to_bits(ph), axis=1) + np.sum(bits_d != ls._hex_to_bits(dh), axis=1))
                same &= bool(np.array_equal(old, ls._distances(index, img, False)))
        ok &= check("packed Hamming distances identical to unpacked", same)
    else:
        print("  [skip] packed-distance equality (index is not packed)")
    # vote / fast-commit logic
    if hasattr(ls, "decide_match"):
        T, F = ls.MATCH_DISTANCE_THRESHOLD, ls.FAST_COMMIT_DISTANCE
        ok &= check("fast commit: 2 consecutive top-1 <=115", ls.decide_match([(7, 100), (7, 110)]) == 7)
        ok &= check("no fast commit at 116", ls.decide_match([(7, 100), (7, 116)]) is None)
        ok &= check("no fast commit when frames differ", ls.decide_match([(7, 100), (8, 100)]) is None)
        ok &= check("no fast commit across a gap", ls.decide_match([(7, 100), (None, None), (7, 100)]) is None)
        ok &= check("single frame never commits", ls.decide_match([(7, 50)]) is None)
        v = [(7, 150), (None, None), (7, 155), (8, 170), (7, T), (7, 158), (7, 140)]
        ok &= check(f"5 votes within window + best<={T} commits", ls.decide_match(v) == 7)
        ok &= check("5 votes but best distance > threshold", ls.decide_match([(7, T + 1)] * 5) is None)
        ok &= check("4 votes not enough", ls.decide_match([(7, 150)] * 4 + [(None, None)]) is None)
    else:
        print("  [skip] decide_match (not in code)")
    # auto-relock trigger
    if hasattr(ls, "RelockMonitor"):
        ok &= relock_tests()
    else:
        print("  [skip] RelockMonitor (not in code)")
    # well lock tracking
    ok &= well_tracker_test(index, cards)
    print("  unit checks:", "ALL PASS" if ok else "FAILURES")


def relock_tests():
    ok = True
    dt = 1 / 6

    def feed(m, t, n, **kw):
        fired = []
        for _ in range(n):
            t += dt
            r = m.update(t, **kw)
            if r:
                fired.append((t, r))
        return t, fired

    m = ls.RelockMonitor()
    t, f = feed(m, 0.0, 120, matched=True, base=100.0, card=True, sharp=500.0)
    t, f2 = feed(m, t, 120, matched=False, base=101.0, card=False, sharp=None)
    ok &= check("no relock under steady light", not f and not f2)
    t, f = feed(m, t, 11, matched=False, base=60.0, card=False, sharp=None)
    ok &= check("no relock before 12 frames", not f)
    t, f = feed(m, t, 3, matched=False, base=60.0, card=False, sharp=None)
    ok &= check("relock after sustained 40% brightness step", len(f) == 1, str(f))
    t_relock = f[0][0] if f else t
    ok &= check("relocking reported for ~4 s", m.relocking(t_relock + 3.5) and not m.relocking(t_relock + 4.5))
    # new light level becomes the reference after re-init; a second step inside the cooldown must not fire
    t, _ = feed(m, t, 60, matched=False, base=60.0, card=False, sharp=None)
    t, f = feed(m, t, 30, matched=False, base=100.0, card=False, sharp=None)
    ok &= check("no second relock inside the cooldown", not f and t - t_relock < 20)
    t, f = feed(m, t, 60, matched=False, base=100.0, card=False, sharp=None)
    ok &= check("relock again once cooldown has passed", len(f) == 1, f"(t-t_relock={t - t_relock:.1f}s)")
    # while a match is held
    m2 = ls.RelockMonitor()
    t, _ = feed(m2, 0.0, 60, matched=True, base=100.0, card=True, sharp=500.0)
    t, f = feed(m2, t, 120, matched=True, base=50.0, card=True, sharp=100.0)
    ok &= check("no relock while matched", not f)
    # blur: card detected, unmatched, sharpness collapsed
    t, f = feed(m2, t, 14, matched=False, base=100.0, card=True, sharp=100.0)
    ok &= check("relock on sharpness < 50% of reference", len(f) == 1, str(f))
    # small brightness wobble must not fire (<30% / <12 levels)
    m3 = ls.RelockMonitor()
    t, _ = feed(m3, 0.0, 60, matched=False, base=40.0, card=False, sharp=None)
    t, f = feed(m3, t, 60, matched=False, base=50.0, card=False, sharp=None)
    ok &= check("small brightness wobble (<30% and <12 levels) does not fire", not f)
    return ok


def well_tracker_test(index, cards):
    ok = True
    if not hasattr(ls, "well_is_locked"):
        print("  [skip] well lock (not in code)")
        return ok
    frame, _ = build_frame(cv2.imread(str(cards[0][1])))
    reset_state()
    seen = []
    for k in range(25):
        seen.append(ls.find_well(frame))
        if k == 18:
            ok &= check("not locked after 19 detections", not ls.well_is_locked())
    ok &= check("locked after 20 agreeing detections", ls.well_is_locked())
    calls = {"n": 0}
    orig = ls._find_well_raw

    def counting(f, *a, **k):
        calls["n"] += 1
        return orig(f, *a, **k)
    ls._find_well_raw = counting
    for _ in range(40):
        ls.find_well(frame)
    ok &= check("locked: raw detection every 10th frame", calls["n"] == 4, f"(calls={calls['n']})")
    # rig moved: well shifted 150 px -> unlocks after 5 checks (50 frames) and adopts the new position
    moved = np.roll(frame, 150, axis=1)
    got = None
    for _ in range(40):
        got = ls.find_well(moved)
    ok &= check("locked well kept through 4 moved checks", ls.well_is_locked() and got == seen[-1], f"{got}")
    for _ in range(30):
        got = ls.find_well(moved)
    ok &= check("moved rig re-acquired after 5 checks", got != seen[-1] and abs(got[0] - seen[-1][0] - 150) <= 8, f"{got}")
    # dark/empty frame: dropped after the equivalent of WELL_MISS_LIMIT frames
    reset_state()
    for _ in range(25):
        ls.find_well(frame)
    blank = np.full_like(frame, 140)
    outs = [ls.find_well(blank) for _ in range(30)]
    ok &= check("locked well dropped when nothing is found", outs[-1] is None and ls.well_missing_run > ls.WELL_MISS_LIMIT)
    ls._find_well_raw = orig
    reset_state()
    return ok


# ---------------------------------------------------------------- replay
def replay(index, folder):
    files = sorted(Path(folder).glob("*.jpg"))
    if not files:
        sys.exit(f"no .jpg frames in {folder}")
    reset_state()
    n_well = n_card = n_match = 0
    print(f"{'frame':36s} well  card  base    top1                          dist")
    for f in files:
        frame = cv2.imread(str(f))
        out = run_pipeline(index, frame, keep_state=True)
        n_well += out["well"] is not None
        n_card += out["corners"] is not None
        ok = out["dist"] is not None and out["dist"] <= ls.MATCH_DISTANCE_THRESHOLD
        n_match += ok
        name = index["names"][out["i"]] if out["i"] is not None else "-"
        base = out["base"]
        print(f"{f.name[:36]:36s} {int(out['well'] is not None):4d} {int(out['corners'] is not None):5d} "
              f"{'' if base is None else format(base, '5.1f'):>6s}  {name[:28]:28s} {out['dist'] if out['dist'] is not None else '-'}{' *' if ok else ''}")
    n = len(files)
    print(f"\n{n} frames: well {100 * n_well / n:.0f}%  card shape {100 * n_card / n:.0f}%  matched (<= {ls.MATCH_DISTANCE_THRESHOLD}) {100 * n_match / n:.0f}%")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--replay", metavar="DIR")
    ap.add_argument("--db", default=str(ROOT / "collection.db"))
    ap.add_argument("--cards", type=int, default=8)
    ap.add_argument("--no-unit", action="store_true")
    args = ap.parse_args()
    t = time.time()
    index = load_index(args.db)
    print(f"index: {len(index['card_ids'])} hashes ({time.time() - t:.1f}s)")
    _install_timers()
    if args.replay:
        replay(index, args.replay)
        return
    cards = pick_cards(index, args.cards)
    print(f"cards: {', '.join(c for c, _ in cards)}")
    rows = sweep(index, cards)
    report(rows)
    if not args.no_unit:
        unit_tests(index, cards)


if __name__ == "__main__":
    main()
