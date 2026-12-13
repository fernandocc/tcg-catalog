"""The scanner's whole main loop -- frame reading, detection, voting, adding to the database, re-arming
between cards, duplicates -- run on a scripted video instead of the phone stream (OpenCV reads a file
through the same code path). Works on a copy of the database in a temporary folder.

    ./venv/bin/python -m unittest tests.test_live_loop -v
"""
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np

from tests import camera_sim as sim
from tests.camera_sim import ROOT

sys.path.insert(0, str(ROOT / "tools"))


@unittest.skipUnless(sim.have_catalog(), "needs collection.db and image_cache/")
class LiveLoop(unittest.TestCase):
    def test_scripted_session(self):
        import scan_bench as sb
        index = sim.load_index()
        a, b, c = (index["card_ids"][k] for k in sim.sample_rows(index, 3, seed=21))
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            shutil.copy(sim.DB, tmp / "collection.db")
            os.symlink(sim.IMAGES, tmp / "image_cache")
            db = sqlite3.connect(tmp / "collection.db")
            db.execute("DELETE FROM scan_log")
            db.execute("DELETE FROM collection")
            # card c becomes "uncatalogued": every printing of it loses its fingerprint
            ident = sim.ls.card_identity(c.split(":")[0], index["names"][index["card_ids"].index(c)])
            gone = [cid for cid, n in zip(index["card_ids"], index["names"]) if sim.ls.card_identity(cid.split(":")[0], n) == ident]
            db.executemany("DELETE FROM card_hashes WHERE card_id = ?", [(g,) for g in gone])
            db.commit()
            db.close()

            # the phone page streams landscape frames; the scanner turns them portrait
            empty, _ = sb.build_frame(None)
            script = [a] * 6 + [None] * 5 + [b] * 6 + [None] * 5 + [a] * 6 + [None] * 5 + [c] * 12 + [None] * 3
            out = cv2.VideoWriter(str(tmp / "session.avi"), cv2.VideoWriter_fourcc(*"MJPG"), 6, (1920, 1080))
            pics = {cid: sim.card_picture(cid) for cid in (a, b, c)}
            for k, cid in enumerate(script):
                frame = empty if cid is None else sb.build_frame(pics[cid], 1.0 if k % 2 else -1.0, (k % 5, 0))[0]
                out.write(cv2.rotate(frame, cv2.ROTATE_90_COUNTERCLOCKWISE))
            out.release()

            env = dict(os.environ, TORCH_PULSE="0", AUTO_RELOCK="0")
            r = subprocess.run([sys.executable, str(ROOT / "live_scanner.py"), str(tmp / "session.avi")],
                               cwd=tmp, env=env, capture_output=True, text=True, timeout=180)
            self.assertEqual(r.returncode, 0, r.stderr[-2000:])
            db = sqlite3.connect(tmp / "collection.db")
            added = [row[0] for row in db.execute("SELECT card_id FROM scan_log ORDER BY id")]
            qty = dict(db.execute("SELECT card_id, SUM(qty) FROM collection GROUP BY card_id"))
            db.close()
        print(f"\n  scripted session: {a}, {b}, {a} again, then uncatalogued {c} -> added {added}")
        self.assertEqual(len(added), 3, r.stdout[-2000:])
        same = lambda x, y: sim.ls.card_identity(x.split(":")[0], index["names"][index["card_ids"].index(x)]) == \
            sim.ls.card_identity(y.split(":")[0], index["names"][index["card_ids"].index(y)])  # noqa: E731
        self.assertTrue(same(added[0], a) and same(added[1], b) and same(added[2], a), added)
        self.assertEqual(qty.get(added[0]), 2)          # the second copy of card a counts as a duplicate copy
        self.assertNotIn(c, added)


if __name__ == "__main__":
    unittest.main()
