import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


REPORT = Path(__file__).with_name('report.py')
EMPTY = {'moves': 0, 'first_moves': 0, 'second_moves': 0, 'max_elapsed_ms': 0,
         'score_cycles': 0, 'limit_hits': 0}


class ReportTests(unittest.TestCase):
    def report(self, *records):
        lines = (r if isinstance(r, bytes) else json.dumps(r).encode() for r in records)
        result = subprocess.run([sys.executable, REPORT, '-'], input=b'\n'.join(lines),
                                capture_output=True, check=True)
        self.assertNotIn(b'private-marker', result.stderr)
        return json.loads(result.stdout)

    def test_empty_input(self):
        self.assertEqual(self.report(), {'ring': EMPTY, 'mosaic': EMPTY, 'rounds': []})

    def test_counts_only_observed_moves_even_when_repeated(self):
        first = dict(event='guess', game='ring', turn=1, elapsed_ms=0, code='private-marker')
        self.assertEqual(self.report(
            dict(event='guess', game='mosaic', turn=2, elapsed_ms=80),
            first,
            dict(event='guess', game='mosaic', turn=64, elapsed_ms=25),
            first,
            dict(event='guess', game='ring', turn=2, elapsed_ms=10, round=42),
        ), {
            'ring': dict(EMPTY, moves=3, first_moves=2, second_moves=1, max_elapsed_ms=10),
            'mosaic': dict(EMPTY, moves=2, second_moves=1, max_elapsed_ms=80),
            'rounds': [],
        })

    def test_signals_require_matching_events_and_boolean_flags(self):
        move = dict(event='guess', game='ring', turn=4, elapsed_ms=8, score_cycle=True)
        self.assertEqual(self.report(
            move, dict(event='rate_limited', game='ring'),
            dict(move, score_cycle=1), dict(move, event='status'),
        ), {
            'ring': dict(EMPTY, moves=2, max_elapsed_ms=8, score_cycles=1, limit_hits=1),
            'mosaic': EMPTY,
            'rounds': [],
        })

    def test_skips_noise_and_invalid_records_then_continues(self):
        guess = dict(event='guess', game='ring', turn=1, elapsed_ms=7)
        self.assertEqual(self.report(
            b'private-marker: not JSON', b'{', [],
            b'{"event":"guess","game":"ring","turn":1,"elapsed_ms":8,"code":"\xff"}',
            dict(guess, event='status'), dict(guess, game='unknown'), dict(guess, game=[]),
            *({k: v for k, v in guess.items() if k != missing} for missing in guess),
            *(dict(guess, turn=t) for t in (0, 65, True, 1.0, '1')),
            *(dict(guess, elapsed_ms=ms) for ms in (-1, False, 7.0, '7')),
            *(dict(guess, score=s) for s in (True, '7', 1.0, -1)),
            *(dict(guess, extra=n) for n in (float('nan'), float('inf'), -float('inf'))),
            dict(guess, uid=False), dict(guess, unit=[]),
            dict(guess, MESSAGE=None), dict(guess, MESSAGE=[65, 66]),
            guess,
        ), {
            'ring': dict(EMPTY, moves=1, first_moves=1, max_elapsed_ms=7),
            'mosaic': EMPTY,
            'rounds': [],
        })

    def test_interleaved_rounds_and_journal_timestamps(self):
        def journal(micros, record):
            return {'MESSAGE': json.dumps(record), '__REALTIME_TIMESTAMP': str(micros)}

        first = dict(event='guess', game='ring', round='a', level=3, turn=1,
                     elapsed_ms=50, score=9800, uid=1, unit='old.service')
        result = self.report(
            journal(1999999, first),
            dict(event='guess', game='mosaic', round='b', level=True, turn=1,
                 elapsed_ms=20, score=4000, uid=0, unit=None),
            journal(61000000, dict(first, turn=2, elapsed_ms=60000, score=8000,
                                   uid=2, unit='session-5.scope')),
            journal(90000000, dict(first, event='status')),
        )
        self.assertEqual(result['rounds'], [
            dict(round='a', game='ring', level=3, moves=2, best_score=9800, elapsed_ms=60000,
                 first='1970-01-01T00:00:01Z', last='1970-01-01T00:01:01Z',
                 uid=2, unit='session-5.scope'),
            dict(round='b', game='mosaic', level=1, moves=1, best_score=4000,
                 elapsed_ms=20, uid=0, unit=None),
        ])

    def test_keeps_recent_rounds_in_first_seen_order_without_truncating_totals(self):
        move = dict(event='guess', game='ring', turn=1, elapsed_ms=0, score=3)
        result = self.report(*(dict(move, round=str(i)) for i in range(1000)),
                             dict(move, round='0', turn=2), dict(move, round='1000'))
        self.assertEqual(result['ring']['moves'], 1002)
        self.assertEqual([r['round'] for r in result['rounds']],
                         ['0'] + [str(i) for i in range(2, 1001)])
        self.assertEqual(result['rounds'][0]['moves'], 2)
        self.assertEqual(result['rounds'][0]['level'], 1)

    def test_journalctl_options_and_read_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            def run(*options):
                return subprocess.run([sys.executable, REPORT, *options],
                                      env=dict(os.environ, PATH=directory), capture_output=True)

            missing = run()
            stub = Path(directory, 'journalctl')
            stub.write_text("""#!/bin/sh
echo '{"event":"guess","game":"ring","turn":1,"elapsed_ms":5}'
[ "$#" = 7 ] && [ "$*" = "-u honey-game.service -o json --no-pager --since 1 hour ago" ]
""")
            stub.chmod(0o755)
            success = run('--since', '1 hour ago')
            self.assertEqual(success.returncode, 0, success.stderr)
            self.assertEqual(json.loads(success.stdout)['ring']['moves'], 1)
            for failure in (missing, run()):
                self.assertEqual(failure.returncode, 1)
                self.assertEqual(failure.stdout, b'')
                self.assertEqual(len(failure.stderr.splitlines()), 1)
