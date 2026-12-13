"""Number check (card_number.py): which printing a printed number points to, and -- when the OCR
package and high-resolution samples (tools/ocr_probe.py downloads them) are present -- how often it
reads numbers right at camera resolution.

    ./venv/bin/python -m unittest tests.test_number -v
"""
import sqlite3
import unittest

from tests.camera_sim import ROOT, ls
import card_number


def _db():
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE sets (id TEXT PRIMARY KEY, printed_total INTEGER, total INTEGER);
        CREATE TABLE cards (id TEXT PRIMARY KEY, game_id TEXT, set_id TEXT, name TEXT, number TEXT);
        INSERT INTO sets VALUES ('pokemon:a', 198, 258), ('pokemon:b', 182, 230), ('onepiece:OP-12', 120, 120), ('onepiece:ST-35', 17, 17);
        INSERT INTO cards VALUES
          ('pokemon:a-196', 'pokemon', 'pokemon:a', 'Ultra Ball', '196'),
          ('pokemon:b-158', 'pokemon', 'pokemon:b', 'Ultra Ball', '158'),
          ('pokemon:b-160', 'pokemon', 'pokemon:b', 'Pokégear 3.0', '160'),
          ('onepiece:OP12-090', 'onepiece', 'onepiece:OP-12', 'Belo Betty', 'OP12-090'),
          ('onepiece:OP12-090_r1', 'onepiece', 'onepiece:ST-35', 'Belo Betty', 'OP12-090');
    """)
    return db


class Resolve(unittest.TestCase):
    def test_fits_the_chosen_printing(self):
        self.assertEqual(card_number.resolve(_db(), "pokemon:a-196", ("pokemon", "196", 198), ls.card_identity), ("ok", "pokemon:a-196"))

    def test_same_artwork_reprint_switches(self):
        # the camera picked set a's Ultra Ball, the printed number says it's set b's
        self.assertEqual(card_number.resolve(_db(), "pokemon:a-196", ("pokemon", "158", 182), ls.card_identity), ("switch", "pokemon:b-158"))

    def test_set_total_can_be_the_full_total(self):
        self.assertEqual(card_number.resolve(_db(), "pokemon:a-196", ("pokemon", "158", 230), ls.card_identity)[0], "switch")

    def test_number_of_another_card_is_a_mismatch(self):
        # 160/182 is Pokégear, not an Ultra Ball: flag it, don't move it
        self.assertEqual(card_number.resolve(_db(), "pokemon:a-196", ("pokemon", "160", 182), ls.card_identity), ("mismatch", "pokemon:a-196"))

    def test_one_piece_reprints_share_the_number(self):
        db = _db()
        self.assertEqual(card_number.resolve(db, "onepiece:OP12-090", ("onepiece", "OP12-090", None), ls.card_identity)[0], "ok")
        self.assertEqual(card_number.resolve(db, "onepiece:OP12-090", ("onepiece", "OP12-091", None), ls.card_identity)[0], "mismatch")

    def test_nothing_read(self):
        self.assertEqual(card_number.resolve(_db(), "pokemon:a-196", None, ls.card_identity), ("unread", "pokemon:a-196"))

    def test_patterns(self):
        self.assertEqual(card_number.POKEMON.search("Illus. X 004/105 •").groups(), ("004", "105"))
        self.assertEqual(card_number.ONEPIECE.search("Dressrosa OP12-090 R").groups(), ("OP12", "090"))
        self.assertEqual(card_number.ONEPIECE.search("ST35-001").groups(), ("ST35", "001"))


HIRES = ROOT / "image_cache" / "hires"


@unittest.skipUnless(card_number.available() and len(list(HIRES.glob("*.png"))) >= 20,
                     "needs the OCR package and samples from tools/ocr_probe.py")
class ReadRate(unittest.TestCase):
    def test_sharp_stream_read_rate(self):
        import sys
        sys.path.insert(0, str(ROOT / "tools"))
        import ocr_probe
        cards = ocr_probe.sample(40)
        right, ms = ocr_probe.measure(cards, 820)
        print(f"\n  number check, sharp stream: {right}/{len(cards)} read right, {ms * 1000:.0f} ms per read")
        self.assertGreaterEqual(right / len(cards), 0.65)


if __name__ == "__main__":
    unittest.main()
