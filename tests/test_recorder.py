"""'Save test frames' (scan_recorder.py): frames saved while scanning get labelled by what the sorting
session decided -- kept scans with their (possibly corrected) card, wrong adds for review.

    ./venv/bin/python -m unittest tests.test_recorder -v
"""
import sqlite3
import tempfile
import unittest
from pathlib import Path

import numpy as np

import tests.camera_sim  # noqa: F401  (puts the project on sys.path)
import scan_recorder


class Harvest(unittest.TestCase):
    def test_labels_from_the_batch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "recordings"
            rec = scan_recorder.Recorder(root)
            frame = np.zeros((40, 30, 3), np.uint8)
            rec.added(11, "pokemon:me6-4", frame)          # kept as is
            rec.added(12, "onepiece:OP12-090", frame)      # printing changed in the sorter
            rec.added(13, "pokemon:me1-49", frame)         # deleted as a wrong card
            db = sqlite3.connect(":memory:")
            db.execute("CREATE TABLE scan_log (id INTEGER PRIMARY KEY, card_id TEXT)")
            db.executemany("INSERT INTO scan_log VALUES (?, ?)", [(11, "pokemon:me6-4"), (12, "onepiece:OP12-090_r1")])
            self.assertEqual(scan_recorder.harvest(db, root), (2, 1))
            labeled = sorted(p.name.split("__")[0] for p in (root / "labeled").glob("*.jpg"))
            self.assertEqual(labeled, ["onepiece_OP12-090_r1", "pokemon_me6-4"])
            self.assertEqual([p.name.split("__")[1] for p in (root / "review").glob("wrong__*.jpg")], ["pokemon_me1-49"])
            self.assertEqual(list((root / "pending").glob("*")), [])
            self.assertEqual(scan_recorder.harvest(db, root), (0, 0))   # nothing left to do

    def test_unadded_card_saved_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "recordings"
            rec = scan_recorder.Recorder(root)
            frame = np.zeros((40, 30, 3), np.uint8)
            for _ in range(scan_recorder.UNADDED_AFTER * 3):
                rec.frame(True, frame, "pokemon:me1-49")
            self.assertEqual(len(list((root / "review").glob("unadded__*closest_pokemon_me1-49.jpg"))), 1)
            rec.frame(False, frame)                       # card taken away: the next one may be saved again
            for _ in range(scan_recorder.UNADDED_AFTER):
                rec.frame(True, frame, None)
            self.assertEqual(len(list((root / "review").glob("unadded__*.jpg"))), 2)

    def test_discard_drops_pending(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "recordings"
            scan_recorder.Recorder(root).added(5, "pokemon:me6-4", np.zeros((4, 4, 3), np.uint8))
            scan_recorder.discard_pending(root)
            self.assertEqual(list((root / "pending").glob("*")), [])


if __name__ == "__main__":
    unittest.main()
