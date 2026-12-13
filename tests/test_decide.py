"""The scanner's commit rule (live_scanner.decide_match) and card identity, without any catalog.

    ./venv/bin/python -m unittest discover -s tests -t . -v
"""
import unittest

from tests.camera_sim import ls

T, F, M = ls.MATCH_DISTANCE_THRESHOLD, ls.FAST_COMMIT_DISTANCE, ls.MATCH_MARGIN
NONE = (None, None, None)


class DecideMatch(unittest.TestCase):
    def test_votes_commit(self):
        v = [(7, 150, 40), NONE, (7, 155, 35), (8, 170, 5), (7, T, M)]
        self.assertEqual(ls.decide_match(v), 7)

    def test_too_few_votes(self):
        self.assertIsNone(ls.decide_match([(7, 150, 40)] * (ls.BEST_MIN_VOTES - 1)))

    def test_votes_but_too_far(self):
        self.assertIsNone(ls.decide_match([(7, T + 1, 60)] * 6))

    def test_votes_but_ambiguous(self):
        # an uncatalogued card: always the same nearest look-alike, close, but no clear winner
        self.assertIsNone(ls.decide_match([(7, 150, M - 1)] * 12))

    def test_margin_taken_from_the_best_frame(self):
        # best distance frame has a poor margin -> not enough, even if other frames look fine
        self.assertIsNone(ls.decide_match([(7, 140, 5), (7, 150, 40), (7, 155, 40)]))
        self.assertEqual(ls.decide_match([(7, 140, 40), (7, 150, 5), (7, 155, 5)]), 7)

    def test_fast_commit_two_frames(self):
        self.assertEqual(ls.decide_match([(7, 100, M), (7, F, M)]), 7)

    def test_no_fast_commit_beyond_limits(self):
        self.assertIsNone(ls.decide_match([(7, 100, M), (7, F + 1, M)]))
        self.assertIsNone(ls.decide_match([(7, 100, M), (7, 100, M - 1)]))
        self.assertIsNone(ls.decide_match([(7, 100, M), (8, 100, M)]))
        self.assertIsNone(ls.decide_match([(7, 100, M), NONE, (7, 100, M)]))

    def test_single_confident_frame(self):
        self.assertEqual(ls.decide_match([(7, ls.SINGLE_FRAME_DISTANCE, ls.SINGLE_FRAME_MARGIN)]), 7)
        self.assertIsNone(ls.decide_match([(7, ls.SINGLE_FRAME_DISTANCE + 1, 200)]))
        self.assertIsNone(ls.decide_match([(7, 40, ls.SINGLE_FRAME_MARGIN - 1)]))

    def test_empty(self):
        self.assertIsNone(ls.decide_match([]))
        self.assertIsNone(ls.decide_match([NONE] * 12))

    def test_why_not(self):
        self.assertEqual(ls.why_not(T + 1, 80), "far")
        self.assertEqual(ls.why_not(T, M - 1), "ambiguous")
        self.assertIsNone(ls.why_not(T, M))
        self.assertIsNone(ls.why_not(None, None))


class CardIdentity(unittest.TestCase):
    def test_printings_of_one_card_share_an_identity(self):
        same = [("onepiece", "Kaya"), ("onepiece", "Kaya (Reprint)"), ("onepiece", "Kaya (Alternate Art)"),
                ("onepiece", "Kaya - OP03-044 (Ultra Deck: The Three Captains)")]
        self.assertEqual(len({ls.card_identity(*x) for x in same}), 1)
        self.assertEqual(ls.card_identity("pokemon", "Professor's Research [Professor Oak]"),
                         ls.card_identity("pokemon", "Professor's Research"))

    def test_accents_case_punctuation(self):
        self.assertEqual(ls.card_identity("pokemon", "Pokémon Center Lady"), ls.card_identity("pokemon", "pokemon center lady"))
        self.assertEqual(ls.card_identity("onepiece", "Monkey.D.Luffy"), ls.card_identity("onepiece", "Monkey D Luffy"))

    def test_different_cards_stay_apart(self):
        self.assertNotEqual(ls.card_identity("pokemon", "Nidoran♀"), ls.card_identity("pokemon", "Nidoran♂"))
        self.assertNotEqual(ls.card_identity("pokemon", "Fire Energy"), ls.card_identity("pokemon", "Water Energy"))
        self.assertNotEqual(ls.card_identity("pokemon", "Koala"), ls.card_identity("onepiece", "Koala"))


if __name__ == "__main__":
    unittest.main()
