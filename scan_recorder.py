"""Real test frames from real scanning ("Save test frames" on the Scan & Sort page).

While it's on, the scanner saves the camera frame that made each card get added
(recordings/pending/<scan id>__<card id>.jpg) and one frame of any card that sat in view without
being added (recordings/review/unadded__...jpg). At Finish batch (or `python scan_recorder.py`),
harvest() labels the pending frames with what the sorting session decided:

  * the scan is still in the batch -> recordings/labeled/<its card id now>__<date>_<scan id>.jpg
    (a printing changed in the sorter counts: the label is the corrected card)
  * the scan was deleted as a wrong card -> recordings/review/wrong__<card it was added as>__...jpg
    (the true card is unknown -- rename it to the right card id, or to uncatalogued__..., and move
    it into recordings/labeled/ to keep it)

tests/test_matching.py (RealFrames) replays every frame in recordings/labeled/ through the scanner.
"""
import shutil
import sqlite3
import sys
import time
from pathlib import Path

import cv2

ROOT = Path("recordings")
MAX_SIDE = 1920        # frames are kept at stream size
UNADDED_AFTER = 12     # frames a card sits in view without being added before one frame of it is saved


def _name(card_id):
    return card_id.replace(":", "_")


class Recorder:
    def __init__(self, root=ROOT):
        self.root = Path(root)
        self.present = 0          # frames the current card has been in view without being added
        self.saved_unadded = False

    def _write(self, folder, name, frame):
        folder.mkdir(parents=True, exist_ok=True)
        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 88])
        if ok:
            (folder / name).write_bytes(buf.tobytes())

    def added(self, scan_id, card_id, raw_frame):
        """A card was just added: keep the frame that did it until the batch is sorted."""
        self._write(self.root / "pending", f"{scan_id}__{_name(card_id)}.jpg", raw_frame)
        self.present, self.saved_unadded = 0, True

    def frame(self, card_in_view, raw_frame, closest_id=None):
        """Every frame: a card that stays in view this long without being added gets one frame saved."""
        if not card_in_view:
            self.present, self.saved_unadded = 0, False
            return
        self.present += 1
        if self.present >= UNADDED_AFTER and not self.saved_unadded:
            tag = f"__closest_{_name(closest_id)}" if closest_id else ""
            self._write(self.root / "review", f"unadded__{time.strftime('%Y%m%d-%H%M%S')}{tag}.jpg", raw_frame)
            self.saved_unadded = True


def harvest(db, root=ROOT):
    """Label pending frames from the batch's scan_log (call BEFORE the batch is cleared).
    Returns (labeled, wrong)."""
    root = Path(root)
    pending = sorted((root / "pending").glob("*__*.jpg"))
    if not pending:
        return 0, 0
    now = {sid: cid for sid, cid in db.execute("SELECT id, card_id FROM scan_log")}
    stamp = time.strftime("%Y%m%d")
    labeled = wrong = 0
    for f in pending:
        sid_text, card = f.stem.split("__", 1)
        try:
            sid = int(sid_text)
        except ValueError:
            continue
        if sid in now and now[sid]:
            dest = root / "labeled" / f"{_name(now[sid])}__{stamp}_{sid}.jpg"
            labeled += 1
        else:
            dest = root / "review" / f"wrong__{card}__{stamp}_{sid}.jpg"
            wrong += 1
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(f), dest)
    return labeled, wrong


def discard_pending(root=ROOT):
    """The batch was thrown away (Discard scans): its frames were never checked, so drop them."""
    for f in (Path(root) / "pending").glob("*.jpg"):
        f.unlink()


if __name__ == "__main__":
    import appenv
    appenv.enter_data_dir()
    db = sqlite3.connect(sys.argv[1] if len(sys.argv) > 1 else "collection.db")
    labeled, wrong = harvest(db)
    print(f"{labeled} frames labeled, {wrong} wrong adds kept for review in {ROOT / 'review'}")
