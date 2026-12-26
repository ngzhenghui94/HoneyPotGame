import unittest
from random import Random
from unittest.mock import patch

import game


def ring(witness, shifted):
    with patch('game.randbelow', side_effect=[int(dial, 16) for dial in witness] + [shifted]):
        return game.Ring()


def random_ring(rng):
    witness = random_code(rng)
    return witness, ring(witness, rng.randrange(12))


def random_code(rng):
    return ''.join(rng.choices('0123456789abcde', k=12))


class GameTests(unittest.TestCase):
    def setUp(self):
        # First reading wraps from e to 0; only the last target is 1.
        self.ring = ring('000000000001', 0)
        self.board = game.Game(self.ring)

    def test_start_and_circular_distance_extremes(self):
        start = self.board.status()
        self.assertEqual(start, {
            'level': 1, 'turn': 0, 'remaining': 64, 'elapsed_ms': 0,
            'code': '0' * 12, 'score': 9999,
            'best_score': 9999, 'best_code': '0' * 12,
            'nectar': 0, 'jackpot': 10000, 'milestones': [],
        })
        self.assertEqual(self.ring.gaps('0' * 12), [0] * 11 + [1])
        self.assertEqual(self.ring.gaps('08' * 6), [7] * 12)
        worst = self.board.guess('08' * 6)
        self.assertEqual(worst['score'], 10000 - 84 ** 2)
        self.assertEqual(worst['reward'], 0)

    def test_dials_run_from_0_to_e_and_wrap(self):
        for code in ('0' * 12, 'e' * 12, game.Ring.example):
            self.assertTrue(game.Ring.valid(code))
        for code in ('', '0' * 11, '0' * 13, 'f' + '0' * 11, 'E' + '0' * 11):
            with self.subTest(code=code):
                self.assertFalse(game.Ring.valid(code))
        # One step down from 0 is e, as close as one step up to 1.
        self.assertEqual(self.ring.gaps('e' + '0' * 11), [1, 1] + [0] * 9 + [1])
        self.assertEqual(self.ring.gaps('1' + '0' * 11), [1, 1] + [0] * 9 + [1])

    def test_ring_replies_show_only_the_score(self):
        public = set(self.board.status())
        self.assertEqual(self.ring.details(), {})
        for _ in range(64):
            self.assertEqual(set(self.board.guess('08' * 6)), public | {'reward'})
        for reply in (self.board.guess('0' * 12), self.board.status(), self.board.summary()):
            self.assertNotIn('gaps', reply)

    def test_witness_is_one_short_and_updates_best(self):
        witness = '0123456789ab'
        puzzle = ring(witness, 11)
        board = game.Game(puzzle)
        start = board.status()
        self.assertEqual(puzzle.gaps(start['code']), [4] + [1] * 10 + [2])
        self.assertEqual(puzzle.gaps(witness), [0] * 11 + [1])
        result = board.guess(witness)
        self.assertEqual(result['score'], 9999)
        self.assertEqual(result['best_score'], 9999)
        self.assertEqual(result['best_code'], witness)
        self.assertEqual(result['reward'], 9999 - start['score'])

    def test_every_ring_reaches_9999_and_never_closes(self):
        rng = Random(7)
        for _ in range(200):
            witness, puzzle = random_ring(rng)
            with self.subTest(witness=witness):
                self.assertEqual(sum(puzzle._targets) % 15, 1)
                self.assertEqual(game.Game(puzzle).guess(witness)['score'], 9999)

    def test_total_gap_can_be_even_or_odd_on_the_same_ring(self):
        rng = Random(8)
        for _ in range(50):
            witness, puzzle = random_ring(rng)
            with self.subTest(witness=witness):
                parities = {sum(puzzle.gaps(random_code(rng))) % 2 for _ in range(64)}
                self.assertEqual(parities, {0, 1})

    def test_repeated_improvements_below_best_can_earn_more_than_jackpot(self):
        for cycle in (1, 2):
            low = self.board.guess('08' * 6)
            self.assertEqual(low['reward'], 0)
            high = self.board.guess('000000000003')
            self.assertEqual(high['score'], 9975)
            self.assertEqual(high['reward'], 7031)
            self.assertEqual(high['nectar'], 7031 * cycle)
            self.assertEqual(high['milestones'], [8000, 9000, 9900])
            self.assertEqual(high['best_score'], 9999)
            self.assertEqual(high['best_code'], '0' * 12)
            self.assertEqual(high['jackpot'], 10000)
        self.assertEqual(self.board.guess(high['code'])['reward'], 0)

    def test_level_multiplies_rewards_but_not_scores(self):
        board = game.Game(self.ring, level=3)
        self.assertEqual(board.guess('08' * 6)['reward'], 0)
        high = board.guess('000000000003')
        self.assertEqual(high['level'], 3)
        self.assertEqual(high['score'], 9975)
        self.assertEqual(high['reward'], 21093)
        self.assertEqual(high['nectar'], 21093)

    def test_only_a_submitted_move_clears_the_board(self):
        self.assertEqual(self.board.status()['best_score'], 9999)
        self.assertFalse(self.board.cleared)
        self.board.guess('08' * 6)
        self.assertFalse(self.board.cleared)
        self.board.guess('0' * 12)
        self.assertTrue(self.board.cleared)
        self.board.guess('08' * 6)
        self.assertTrue(self.board.cleared)

    def test_only_submitted_scores_count_and_cycles_do_not_overlap(self):
        flags = []
        for i in range(4):
            low = self.board.guess('08' * 6)
            flags.append(self.board.score_cycle)
            self.assertEqual(low['milestones'], [] if not i else [8000, 9000, 9900, 9999])
            high = self.board.guess('0' * 12)
            flags.append(self.board.score_cycle)
        self.assertEqual(flags, [False, False, False, True] * 2)
        self.assertEqual(high['nectar'], 28220)

    def test_last_move_counts_and_rejection_preserves_state(self):
        for _ in range(63):
            self.board.guess('08' * 6)
        last = self.board.guess('0' * 12)
        self.assertEqual(last['turn'], 64)
        self.assertEqual(last['remaining'], 0)
        self.assertEqual(last.pop('reward'), 7055)
        self.assertIn('error', self.board.guess('08' * 6))
        self.assertEqual(self.board.status(), last)
