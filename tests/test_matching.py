"""Recognition accuracy and speed against the real card catalog (collection.db + image_cache/).
Skipped on a machine without them. Read-only: the database is opened read-only.

    ./venv/bin/python -m unittest discover -s tests -t . -v

Numbers are printed as well as checked, so a run doubles as a benchmark. Seeds are fixed: the same
catalog gives the same result every run (a new set can shift them slightly).
"""
import sys
import time
import unittest

import cv2
import numpy as np

from tests import camera_sim as sim
from tests.camera_sim import ROOT, ls

sys.path.insert(0, str(ROOT / "tools"))


@unittest.skipUnless(sim.have_catalog(), "needs collection.db and image_cache/ (the full card catalog)")
class Recognition(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = sim.load_index()

    def _same_card(self, row_a, row_b):
        return self.index["ident"][row_a] == self.index["ident"][row_b]

    def test_known_cards_single_frame(self):
        """One damaged frame of a catalog card: the right card wins, and clears the commit bar."""
        rows = sim.sample_rows(self.index, 120, seed=11)
        rng = np.random.default_rng(11)
        right = accepted = 0
        for k in rows:
            i, d, _, m = ls.match_card(self.index, sim.to_pil(sim.degrade(sim.card_picture(self.index["card_ids"][k]), rng, 1.0)))
            right += self._same_card(i, k)
            accepted += self._same_card(i, k) and d <= ls.MATCH_DISTANCE_THRESHOLD and m >= ls.MATCH_MARGIN
        print(f"\n  known cards, 1 frame: right {right}/{len(rows)}, clear to add {accepted}/{len(rows)}")
        self.assertGreaterEqual(right / len(rows), 0.97)
        self.assertGreaterEqual(accepted / len(rows), 0.95)

    def test_uncatalogued_cards_single_frame(self):
        """The same frames with the card removed from the catalog (a set newer than the card data): the
        nearest look-alike must almost never clear the bar. Before MATCH_MARGIN: ~43% did."""
        rows = sim.sample_rows(self.index, 120, seed=11)
        rng = np.random.default_rng(11)
        wrong = 0
        for k in rows:
            img = sim.degrade(sim.card_picture(self.index["card_ids"][k]), rng, 1.0)
            _, d, _, m = ls.match_card(sim.without_card(self.index, k), sim.to_pil(img))
            wrong += d <= ls.MATCH_DISTANCE_THRESHOLD and m >= ls.MATCH_MARGIN
        print(f"\n  uncatalogued cards, 1 frame: would be added as the wrong card {wrong}/{len(rows)}")
        self.assertLessEqual(wrong / len(rows), 0.03)

    def test_scanning_sessions(self):
        """12-frame sessions at real-camera quality through the live CardMatcher (averaging + second look).
        Measured on 150 cards: 99.3% added right, 0 wrong, ~2.9 frames; uncatalogued 0 added. Without
        the margin rule / second look: 86.7% right, 13.3% not added, uncatalogued ~11% added."""
        rows = sim.sample_rows(self.index, 60, seed=5)
        right = wrong = none = held_added = 0
        frames = []
        for s, k in enumerate(rows):
            img = sim.card_picture(self.index["card_ids"][k])
            ci, n = sim.run_session(self.index, img, seed=s, strength=1.6)
            if ci is None:
                none += 1
            elif self._same_card(ci, k):
                right += 1
                frames.append(n)
            else:
                wrong += 1
            held = sim.without_card(self.index, k)
            held_added += sim.run_session(held, img, seed=s, strength=1.6)[0] is not None
        print(f"\n  sessions ({len(rows)} cards): added right {right}, wrong {wrong}, not added {none}, "
              f"frames to add mean {np.mean(frames):.2f}; uncatalogued wrongly added {held_added}")
        self.assertGreaterEqual(right / len(rows), 0.93)
        self.assertLessEqual(wrong, 1)
        self.assertLessEqual(held_added, 2)
        self.assertLessEqual(np.mean(frames), 3.6)

    def test_second_look_helps_hard_cards(self):
        """Bad-day frames (strong glare/blur): the feature-point second look must find clearly more cards
        than the fingerprint alone, without adding uncatalogued ones. Measured on 150 cards: 63% -> 83%."""
        rows = sim.sample_rows(self.index, 40, seed=7)
        found = {False: 0, True: 0}
        held_added = 0
        for s, k in enumerate(rows):
            img = sim.card_picture(self.index["card_ids"][k])
            for rerank in (False, True):
                ci, _ = sim.run_session(self.index, img, seed=s, strength=2.0, rerank=rerank)
                found[rerank] += ci is not None and self._same_card(ci, k)
            held_added += sim.run_session(sim.without_card(self.index, k), img, seed=s, strength=2.0, rerank=True)[0] is not None
        print(f"\n  bad-day sessions ({len(rows)} cards): found {found[False]} without the second look, "
              f"{found[True]} with it; uncatalogued added {held_added}")
        self.assertGreaterEqual(found[True], found[False] + 3)
        self.assertLessEqual(held_added, 1)

    def test_end_to_end_frames(self):
        """Synthetic rig frames (dark well, card pasted in, slight tilt) through detect -> warp -> match
        -> decide, as the live loop runs them: the right card is added within 3 frames."""
        import scan_bench as sb
        rows = sim.sample_rows(self.index, 8, seed=3)
        rng = np.random.default_rng(3)
        for k in rows:
            cid = self.index["card_ids"][k]
            frame, _ = sb.build_frame(sim.card_picture(cid), float(rng.uniform(-3, 3)), (int(rng.integers(-10, 11)), 0))
            ls.reset_state()
            votes, last_rot, committed = [], None, None
            for f in range(3):
                corners, _ = ls.detect_card(frame)
                corners = ls.smooth_corners(corners)
                self.assertIsNotNone(corners, f"{cid}: no card detected")
                i, d, last_rot, m = ls.match_card(self.index, sim.to_pil(ls.warp_card(frame, corners)), last_rot)
                votes = (votes + [(i, d, m)])[-ls.BEST_WINDOW:]
                committed = ls.decide_match(votes)
                if committed is not None:
                    break
            self.assertIsNotNone(committed, f"{cid}: not added within 3 frames")
            self.assertTrue(self._same_card(committed, k), f"{cid}: added {self.index['card_ids'][committed]}")

    def test_speed(self):
        """Per-frame cost. The phone sends a frame every ~170 ms (6 fps), so anything well under that keeps up."""
        import scan_bench as sb
        cid = self.index["card_ids"][sim.sample_rows(self.index, 1, seed=9)[0]]
        frame, _ = sb.build_frame(sim.card_picture(cid), 1.0, (4, -3))
        ls.reset_state()
        for _ in range(25):   # let the well tracker lock, as it does on the rig
            ls.detect_card(frame)
        corners, _ = ls.detect_card(frame)
        pil = sim.to_pil(ls.warp_card(frame, corners))
        _, _, rot, _ = ls.match_card(self.index, pil)

        def ms(fn, n=20):
            fn()
            t = time.perf_counter()
            for _ in range(n):
                fn()
            return (time.perf_counter() - t) / n * 1000

        t_detect = ms(lambda: ls.detect_card(frame))
        t_match_cold = ms(lambda: ls.match_card(self.index, pil))
        t_match_warm = ms(lambda: ls.match_card(self.index, pil, rot))
        t_frame = ms(lambda: (ls.detect_card(frame), ls.match_card(self.index, sim.to_pil(ls.warp_card(frame, corners)), rot)))
        print(f"\n  per frame: detect {t_detect:.1f} ms, match 4 rotations {t_match_cold:.1f} ms, "
              f"match with rotation hint {t_match_warm:.1f} ms, whole frame {t_frame:.1f} ms")
        self.assertLess(t_frame, 60)


@unittest.skipUnless(sim.have_catalog(), "needs collection.db and image_cache/")
class RealFrames(unittest.TestCase):
    """Regression on real camera frames: tests/fixtures/real/ (see its README) and recordings/labeled/
    (labelled automatically from "Save test frames" sessions, see scan_recorder.py):
    <card id with ':' as '_'>__<anything>.jpg must be added as that card (any printing);
    uncatalogued__<anything>.jpg must not be added at all."""

    def test_real_frames(self):
        files = sorted((ROOT / "tests" / "fixtures" / "real").glob("*.jpg")) + sorted((ROOT / "recordings" / "labeled").glob("*.jpg"))
        if not files:
            self.skipTest("no real frames yet (tests/fixtures/real/, recordings/labeled/)")
        index = sim.load_index()
        row = {c: k for k, c in enumerate(index["card_ids"])}
        failures = []
        for f in files:
            expect = f.name.split("__")[0]
            frame = cv2.imread(str(f))
            if frame.shape[1] > frame.shape[0]:      # raw landscape camera frame -> the scanner's portrait view
                frame = cv2.rotate(frame, cv2.ROTATE_90_CLOCKWISE)
            ls.reset_state()
            matcher = ls.CardMatcher(index, image_dir=sim.IMAGES)
            committed = None
            for _ in range(8):                        # the same frame repeated, as when a card sits still
                corners, _ = ls.detect_card(frame)
                prev = ls._smooth_prev
                corners = ls.smooth_corners(corners)
                committed, _ = matcher.frame(None if corners is None else ls.warp_card(frame, corners),
                                             steady=corners is not None and corners is prev)
                if committed is not None:
                    break
            got = None if committed is None else index["card_ids"][committed]
            if expect == "uncatalogued":
                ok = got is None
            else:
                want = row.get(expect.replace("_", ":", 1))
                ok = got is not None and want is not None and index["ident"][committed] == index["ident"][want]
            print(f"\n  {f.name}: added {got}  {'ok' if ok else 'WRONG'}")
            if not ok:
                failures.append(f"{f.name} -> {got}")
        self.assertEqual(failures, [])


if __name__ == "__main__":
    unittest.main()
