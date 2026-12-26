import json
import unittest
from collections import Counter
from random import Random
from unittest.mock import patch

from game import Game
from mosaic import Mosaic


class RecordingRandom(Random):
    """Remember where each tile came from and how far it was turned."""

    def shuffle(self, board):
        self.homes = list(range(len(board)))
        super().shuffle(self.homes)
        board[:] = [board[home] for home in self.homes]
        self.turns = []

    def randrange(self, *args):
        self.turns.append(super().randrange(*args))
        return self.turns[-1]


def deal(seed):
    rng = RecordingRandom(seed)
    with patch('mosaic._rng', rng):
        board = Mosaic()
    placed = sorted(zip(rng.homes, '0123456789abcdef', rng.turns))
    return board, ''.join(f'{tile}{-turns % 4}' for _, tile, turns in placed)


class MosaicTests(unittest.TestCase):
    def setUp(self):
        self.board, self.witness = deal(42)

    def test_move_format(self):
        start = Mosaic.initial
        self.assertEqual(start, '00102030405060708090a0b0c0d0e0f0')
        self.assertTrue(Mosaic.valid(start))
        self.assertNotEqual(start, Mosaic.example)
        self.assertTrue(Mosaic.valid(Mosaic.example))
        for code in (None, '', start[:-1], start + '00', start.upper(),
                     '10' + start[2:], 'g0' + start[2:], '04' + start[2:],
                     '0a' + start[2:], '0²' + start[2:]):
            with self.subTest(code=code):
                self.assertFalse(Mosaic.valid(code))

    def test_every_board_reaches_9999_and_leaves_two_letters_unpaired(self):
        for seed in range(200):
            with self.subTest(seed=seed):
                board, witness = deal(seed)
                counts = Counter(''.join(board._tiles.values()))
                self.assertEqual(counts.pop('.'), 16)
                self.assertEqual(sum(count % 2 for count in counts.values()), 2)
                self.assertTrue(Mosaic.valid(witness))
                self.assertEqual(Game(board).guess(witness)['score'], 9999)

    def test_details_mask_face_down_tiles_and_are_fresh(self):
        tiles = self.board.details()['tiles']
        self.assertEqual(tiles, {**self.board._tiles, **dict.fromkeys('cdef', '????')})
        tiles['0'] = tiles['c'] = 'changed'
        self.assertNotIn('changed', self.board.details()['tiles'].values())
        self.assertEqual(sum(self.board.gaps(self.witness)), 1)

    def test_gaps_score_the_real_edges_of_face_down_tiles(self):
        with patch.dict(self.board._tiles, dict.fromkeys(Mosaic.initial[::2], 'AAAA')):
            shown, before = self.board.details(), self.board.gaps(Mosaic.initial)
            self.board._tiles['c'] = '....'  # Mends its two rim edges, breaks two seams.
            self.assertEqual(self.board.details(), shown)
            after = self.board.gaps(Mosaic.initial)
        self.assertEqual((before[8], before[12]), (1, 2))
        self.assertEqual((after[8], after[12]), (2, 1))

    def test_replies_show_gaps_but_never_face_down_edges(self):
        board = Game(self.board)
        replies = [board.status(), board.guess(self.witness), board.summary()]
        self.assertEqual(replies[0]['gaps'], self.board.gaps(Mosaic.initial))
        self.assertEqual(replies[1]['gaps'], self.board.gaps(self.witness))
        shown = json.dumps(replies)
        for tile in 'cdef':
            self.assertNotIn(self.board._tiles[tile], shown)
        replies[1]['gaps'][0] = 99
        self.assertEqual(board.status()['gaps'], self.board.gaps(self.witness))

    def test_dots_cannot_match_inside(self):
        with patch.dict(self.board._tiles, dict.fromkeys(Mosaic.initial[::2], '....')):
            self.assertEqual(self.board.gaps(Mosaic.initial),
                             [2, 2, 2, 1] * 3 + [1, 1, 1, 0])

    def test_clockwise_turn_and_rim_counts(self):
        tiles = dict.fromkeys(Mosaic.initial[::2], 'AAAA')
        tiles['0'] = 'AA..'  # One clockwise turn puts both dots on the rim.
        with patch.dict(self.board._tiles, tiles):
            rim = [2, 1, 1, 2] + [1, 0, 0, 1] * 2 + [2, 1, 1, 2]
            self.assertEqual(self.board.gaps(Mosaic.initial), rim)
            self.assertEqual(self.board.gaps('01' + Mosaic.initial[2:]), [0] + rim[1:])
