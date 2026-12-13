"""Optional second check right after a card is added: read the printed card number from the camera
frame and compare it with the printings of the card the scanner chose.

  * Pokemon: "004/105" (number / set total). If it fits ANOTHER printing of the same card (a reprint
    with the same artwork -- the camera can't tell those apart) the scan is moved to that printing.
  * One Piece: "OP12-090". Reprints keep the number, so it can only confirm the card.
  * Fits no printing of that card -> the scan is flagged for a look in the sorter.

Only active when the OCR package is installed (pip install rapidocr-onnxruntime, ~90 MB, not part of
the app's requirements). Measured (tools/ocr_probe.py): number read right on ~77% of cards at the
'sharp' stream (card ~820 px tall), ~33% at the 'fast' 1280-wide stream; ~0.7-1.4 s per read, so it
runs on a background thread after the add and never slows scanning down. Results go to
number_checks.json, keyed by scan id, which the sorter pages show.
"""
import json
import re
import threading
from pathlib import Path

import cv2
import numpy as np

CHECKS = Path("number_checks.json")
CARD_SIZE = (630, 880)   # the card is warped to this size before reading (~ its size in a 'sharp' frame)
POKEMON = re.compile(r"(\d{1,3})\s*/\s*(\d{2,3})")
ONEPIECE = re.compile(r"\b([A-Z]{2,4}\d{0,2})-(\d{3})\b")
_lock = threading.Lock()
_engine = None


def available():
    try:
        import rapidocr_onnxruntime  # noqa: F401
        return True
    except ImportError:
        return False


def _ocr():
    global _engine
    if _engine is None:
        from rapidocr_onnxruntime import RapidOCR
        _engine = RapidOCR()
    return _engine


def card_picture(frame, corners, order):
    """The card warped flat at reading resolution; `order` = the scanner's corner ordering function."""
    w, h = CARD_SIZE
    src = order(corners)
    dst = np.array([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]], dtype="float32")
    return cv2.warpPerspective(frame, cv2.getPerspectiveTransform(src, dst), (w, h))


def read_number(card_bgr, rotation=0):
    """The printed number on an upright card picture (np.rot90 turns k=rotation first):
    ('pokemon', number, total) / ('onepiece', code, None) / None."""
    img = np.ascontiguousarray(np.rot90(card_bgr, k=rotation)) if rotation else card_bgr
    h, w = img.shape[:2]
    for x0, x1 in ((0.0, 0.5), (0.5, 1.0)):   # bottom-left (modern Pokemon) or bottom-right (older Pokemon, One Piece)
        res, _ = _ocr()(img[int(h * 0.88):int(h * 0.985), int(w * x0):int(w * x1)], use_cls=False)
        text = " ".join(r[1] for r in (res or []))
        m = ONEPIECE.search(text)
        if m:
            return ("onepiece", f"{m.group(1)}-{m.group(2)}", None)
        m = POKEMON.search(text.replace("O", "0").replace("o", "0"))
        if m:
            return ("pokemon", m.group(1).lstrip("0") or "0", int(m.group(2)))
    return None


def resolve(db, card_id, reading, identity):
    """Compare a reading with every printing of the scanned card ('identity' = live_scanner.card_identity).
    Returns (status, card id to use): 'ok' (fits the chosen printing, or can't tell), 'switch' (fits exactly
    one OTHER printing), 'mismatch' (fits no printing of this card), 'unread'."""
    if not reading:
        return "unread", card_id
    game = card_id.split(":", 1)[0]
    row = db.execute("SELECT name FROM cards WHERE id = ?", (card_id,)).fetchone()
    if row is None:
        return "unread", card_id
    ident = identity(game, row[0])
    printings = [r for r in db.execute("""
        SELECT c.id, c.name, c.number, s.printed_total, s.total FROM cards c LEFT JOIN sets s ON s.id = c.set_id
        WHERE c.game_id = ?""", (game,)) if identity(game, r[1]) == ident]
    kind, number, total = reading
    if kind == "onepiece":
        fits = [p[0] for p in printings if (p[2] or "").upper() == number]
    else:
        fits = [p[0] for p in printings if (p[2] or "").lstrip("0") == number and total in (p[3], p[4])]
    if card_id in fits or not printings:
        return "ok", card_id
    if len(fits) == 1:
        return "switch", fits[0]
    return ("mismatch", card_id) if not fits else ("ok", card_id)


def record(scan_id, entry):
    with _lock:
        try:
            data = json.loads(CHECKS.read_text())
        except (OSError, ValueError):
            data = {}
        data[str(scan_id)] = entry
        tmp = CHECKS.with_name(CHECKS.name + ".tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(CHECKS)


def load():
    try:
        return {int(k): v for k, v in json.loads(CHECKS.read_text()).items()}
    except (OSError, ValueError):
        return {}


def check_in_background(db_path, scan_id, card_id, card_bgr, rotation, identity, on_done=None):
    """Read, compare, record, then on_done(scan_id, status, card id to use) -- the caller moves the scan
    when status is 'switch' and refreshes what the pages show."""
    def run():
        import sqlite3
        try:
            reading = read_number(card_bgr, rotation)
            db = sqlite3.connect(db_path)
            try:
                status, use = resolve(db, card_id, reading, identity)
            finally:
                db.close()
            text = None if not reading else (reading[1] if reading[0] == "onepiece" else f"{reading[1]}/{reading[2]}")
            record(scan_id, {"read": text, "status": status, "from": card_id if status == "switch" else None})
        except Exception as e:   # a failed check must never disturb scanning
            status, use = "error", card_id
            record(scan_id, {"read": None, "status": status, "error": e.__class__.__name__})
        if on_done:
            on_done(scan_id, status, use)
    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t
