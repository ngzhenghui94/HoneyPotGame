import asyncio
import io
import json
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import server
from server import Hive

CLIENT = Path(__file__).with_name("honey-game")
RING = b"0123456789ab\n"
MOSAIC = b"play mosaic 11002030405060708090a0b0c0d0e0f0\n"
# With the ring targets fixed by fix_ring, LOW scores 3111 and HIGH scores 9999.
LOW, HIGH = b"080808080808\n", b"000000000000\n"
BOARD_KEYS = {"event", "game", "round", "level", "turn", "elapsed_ms", "score", "nectar"}


class HiveTests(unittest.TestCase):
    def setUp(self):
        self.hive = Hive()
        capture = patch("sys.stdout", new_callable=io.StringIO)
        self.log = capture.start()
        self.addCleanup(capture.stop)
        clock = patch("server.monotonic", return_value=0)
        self.clock = clock.start()
        self.addCleanup(clock.stop)

    def fix_ring(self):
        change = patch("game.randbelow", return_value=0)
        change.start()
        self.addCleanup(change.stop)

    def settled(self, uid, request, who=None):
        self.clock.return_value += 20
        return self.hive.play(uid, request, who)

    def events(self):
        return [json.loads(line) for line in self.log.getvalue().splitlines()]

    def test_separate_accounts_and_explicit_restart(self):
        first = self.settled(1000, b"ABCDE0123456\n")
        self.assertEqual(first["code"], "abcde0123456")
        other = self.hive.play(1001, b"status\n")
        self.assertEqual(other["turn"], 0)
        self.assertNotEqual(first["round"], other["round"])
        self.assertEqual(self.hive.play(1000, b"status\n")["turn"], 1)
        fresh = self.settled(1000, b"new\n")
        self.assertNotEqual(first["round"], fresh["round"])
        self.assertEqual(fresh["turn"], 0)
        self.assertEqual(self.hive.play(1001, b"status\n"), other)

    def test_bad_input_neither_spends_a_move_nor_reaches_the_journal(self):
        self.hive.play(1000, RING)
        before = self.hive.play(1000, b"status\n")
        for bad in (b"", b"new", b"invalid text\n", b"f" * 13 + b"\n", b"\xff" * 12 + b"\n"):
            self.assertEqual(self.hive.play(1000, bad)["error"], "Invalid move")
        self.assertEqual(self.hive.play(1000, b"status\n"), before)
        guess, _, *rest = self.events()
        self.assertEqual(guess, {"event": "guess", "round": before["round"], "game": "ring",
                                 "level": 1, "score": before["score"], "nectar": before["nectar"],
                                 "turn": 1, "elapsed_ms": 0})
        self.assertEqual(rest, [{"event": "invalid"}])

    def test_repeats_are_journaled_once_a_minute(self):
        for _ in range(50):
            self.hive.play(1, b"list\n")
            self.hive.play(1, b"bad\n")
        self.assertEqual(self.events(), [{"event": "list"}, {"event": "invalid"}])
        self.clock.return_value = 60
        self.hive.play(1, b"list\n")
        self.assertEqual(self.events()[2:], [{"event": "list"}])
        self.hive.play(1, RING)
        self.hive.play(1, RING)
        for _ in range(3):
            self.hive.play(1, RING)
            self.hive.play(1, MOSAIC)
        self.assertEqual([(e["event"], e["game"]) for e in self.events()[3:]],
                         [("guess", "ring")] * 2 + [("rate_limited", "ring"), ("rate_limited", "mosaic")])

    def test_independent_games_and_scores(self):
        listing = self.hive.play(1000, b"list\n")
        self.assertIn("mosaic", listing["games"])
        self.assertEqual(self.hive.play(1000, b"scores\n"), {"scores": {}, "total_nectar": 0})
        ring = self.settled(1000, RING)
        self.assertEqual(self.hive.play(1000, b"play ring\n")["round"], ring["round"])
        board = self.hive.play(1000, b"play mosaic\n")
        self.assertIn("tiles", board)
        for bad in (b"play mosaic 0123456789ab\n", b"play other new\n", b"play ring new extra\n"):
            self.assertEqual(self.hive.play(1000, bad)["error"], "Invalid move")
        mosaic = self.settled(1000, board["example"][len("honey-game "):].encode() + b"\n")
        self.assertEqual(mosaic["turn"], 1)
        summary = self.hive.play(1000, b"scores\n")
        self.assertEqual(summary["scores"]["mosaic"]["round"], mosaic["round"])
        self.assertEqual(summary["total_nectar"], ring["reward"] + mosaic["reward"])
        self.assertEqual(self.hive.play(1001, b"scores\n")["scores"], {})
        self.settled(1000, b"play mosaic new\n")
        self.assertEqual(self.hive.play(1000, b"status\n")["round"], ring["round"])

    @patch("game.monotonic_ns")
    def test_elapsed_time_only_moves_with_accepted_guesses(self, clock):
        clock.return_value = 0
        self.hive.play(1000, b"status\n")
        clock.return_value = 7_000_000_000
        self.assertEqual(self.settled(1000, RING)["elapsed_ms"], 0)
        clock.return_value = 9_200_000_000
        self.assertEqual(self.settled(1000, b"play ring 123456789abc\n")["elapsed_ms"], 2200)
        clock.return_value = 16_000_000_000
        self.hive.play(1000, b"invalid\n")
        self.assertEqual(self.hive.play(1000, RING)["error"], "Still scoring your last move")
        self.assertEqual(self.hive.play(1000, b"status\n")["elapsed_ms"], 2200)
        self.assertEqual(self.settled(1000, b"new\n")["elapsed_ms"], 0)

    @patch("server.MAX_PLAYERS", 2)
    def test_first_request_of_an_account_signals_at_most_once_a_minute(self):
        with TemporaryDirectory() as directory:
            pulse = Path(directory) / "pulse"
            self.hive = Hive(pulse)
            self.hive.play(1000, b"list\n")
            self.assertEqual(pulse.read_bytes(), b"")
            pulse.unlink()
            self.hive.play(1001, b"list\n")
            self.assertFalse(pulse.exists())
            for request in (b"list\n", b"scores\n", b"status\n", b"bad\n", RING, MOSAIC, b"new\n"):
                self.clock.return_value += 60
                self.hive.play(1000, request)
                self.assertFalse(pulse.exists())
            self.hive.play(1002, b"bad\n")
            self.assertTrue(pulse.exists())
            pulse.unlink()
            self.clock.return_value += 60
            self.hive.play(1000, b"list\n")
            self.assertFalse(pulse.exists())
            self.hive.play(1001, b"scores\n")
            self.assertTrue(pulse.exists())

    def test_failed_notification_does_not_lose_a_move(self):
        with TemporaryDirectory() as directory:
            self.hive = Hive(Path(directory) / "missing" / "pulse")
            self.assertEqual(self.hive.play(1000, RING)["turn"], 1)
            self.assertEqual(self.hive.play(1000, b"status\n")["turn"], 1)
            self.assertEqual([e["event"] for e in self.events()],
                             ["alert_signal_failed", "guess", "status"])

    def test_holds_grow_across_games_rounds_and_resets(self):
        held = [self.settled(1, request)["held_ms"] for request in
                (RING, b"play mosaic new\n", b"new\n", MOSAIC, RING, b"new\n")]
        self.assertEqual(held, [0, 5000, 10000, 15000, 20000, 20000])
        self.assertEqual(self.hive.play(2, RING)["held_ms"], 0)

    def test_settling_refuses_without_spending_or_flooding(self):
        self.clock.return_value = 100
        self.hive.play(1, RING)
        self.assertEqual(self.hive.play(1, RING)["held_ms"], 5000)
        board = self.hive.play(1, b"status\n")
        self.clock.return_value = 101.5
        for request in (RING, b"new\n", RING):
            self.assertEqual(self.hive.play(1, request),
                             {"error": "Still scoring your last move", "retry_after_ms": 3500})
        self.assertEqual([e for e in self.events() if e["event"] == "rate_limited"],
                         [{"event": "rate_limited", "game": "ring"}])
        self.assertIn("retry_after_ms", self.hive.play(1, MOSAIC))
        self.assertEqual(self.hive.play(1, b"status\n"), board)
        self.assertEqual(self.hive.play(2, RING)["turn"], 1)
        self.clock.return_value = 105
        accepted = self.hive.play(1, RING)
        self.assertEqual((accepted["turn"], accepted["held_ms"]), (3, 10000))

    def test_reads_and_invalid_input_are_free(self):
        self.hive.play(1, RING)
        self.hive.play(1, RING)
        for request in (b"list\n", b"scores\n", b"status\n", b"play mosaic\n", b"bad\n"):
            reply = self.hive.play(1, request)
            self.assertNotIn("held_ms", reply)
            self.assertNotIn("retry_after_ms", reply)
        self.assertEqual(self.settled(1, RING)["held_ms"], 10000)

    def test_exhausted_board_answers_at_once(self):
        for _ in range(64):
            last = self.settled(1, RING)
        self.assertEqual(last["remaining"], 0)
        self.assertEqual(last["next"], "honey-game play ring new")
        for _ in range(2):
            reply = self.hive.play(1, RING)
            self.assertEqual(reply["error"], "No moves remaining")
            self.assertEqual(reply["next"], "honey-game play ring new")
            self.assertNotIn("held_ms", reply)
        exhausted = [e for e in self.events() if e["event"] == "exhausted"]
        self.assertEqual([set(e) for e in exhausted], [BOARD_KEYS])
        self.assertEqual(self.hive.play(1, b"new\n")["retry_after_ms"], 20000)
        self.assertEqual(self.settled(1, b"new\n")["remaining"], 64)

    def test_only_a_cleared_board_opens_the_next_level(self):
        self.fix_ring()
        low = self.settled(1, LOW)
        self.assertNotIn("next", low)
        self.assertEqual(self.settled(1, b"new\n")["level"], 1)
        self.settled(1, LOW)
        cleared = self.settled(1, HIGH)
        self.assertEqual((cleared["reward"], cleared["next"]), (6888, "honey-game play ring new"))
        fresh = self.settled(1, b"new\n")
        self.assertEqual(fresh["level"], 2)
        self.assertNotIn("next", fresh)
        self.assertEqual(self.settled(1, b"play mosaic new\n")["level"], 1)
        self.settled(1, LOW)
        self.assertEqual(self.settled(1, b"new\n")["level"], 2)
        self.settled(1, LOW)
        self.assertEqual(self.settled(1, HIGH)["reward"], 13776)

    def test_nectar_survives_new_rounds(self):
        self.fix_ring()
        self.settled(1, LOW)
        self.settled(1, HIGH)
        self.settled(1, b"new\n")
        scores = self.hive.play(1, b"scores\n")
        self.assertEqual(scores["scores"]["ring"]["nectar"], 0)
        self.assertEqual(scores["total_nectar"], 6888)

    def test_cycle_logged_once_without_moves(self):
        self.fix_ring()
        for code in (LOW, HIGH) * 2:
            result = self.settled(1, code)
        self.assertEqual(result["nectar"], 13776)
        self.hive.play(1, b"status\n")
        self.assertEqual([e["event"] for e in self.events() if e.get("score_cycle")], ["guess"])

    def test_prize(self):
        for value, shown in (("A jar of honey", "A jar of honey"), ("x" * 300, "x" * 200),
                             ("  ", None), ("", None)):
            with self.subTest(value=value), patch.dict(os.environ, HONEY_GAME_PRIZE=value):
                self.hive = Hive()
                for request in (b"list\n", b"status\n", b"new\n"):
                    self.assertEqual(self.hive.play(1, request).get("prize"), shown)
                self.assertNotIn("prize", self.settled(1, RING))
        with patch.dict(os.environ):
            os.environ.pop("HONEY_GAME_PRIZE", None)
            self.assertNotIn("prize", Hive().play(1, b"list\n"))

    def test_journal_carries_identity_only_when_given_and_never_codes(self):
        requests = (b"list\n", b"scores\n", b"status\n", b"new\n", RING, RING, MOSAIC, b"secretword\n")
        for request in requests:
            self.hive.play(1234567, request)
        seen = {"list", "scores", "status", "new", "guess", "rate_limited", "invalid"}
        self.assertEqual({e["event"] for e in self.events()}, seen)
        for event in self.events():
            self.assertLessEqual(set(event), BOARD_KEYS)
        self.assertNotIn("1234567", self.log.getvalue())

        self.log.truncate(0)
        self.log.seek(0)
        who = {"uid": 7654321, "unit": "session-3.scope"}
        for request in requests:
            self.hive.play(7654321, request, who)
        self.assertEqual({e["event"] for e in self.events()}, seen)
        for event in self.events():
            self.assertEqual({key: event[key] for key in who}, who)
        for secret in ("0123456789ab", "11002030", "secretword"):
            self.assertNotIn(secret, self.log.getvalue())

    @patch("server.MAX_PLAYERS", 2)
    def test_only_the_least_recently_used_board_is_lost_under_pressure(self):
        for uid in (1000, 1001, 1000, 1002):
            self.settled(uid, RING)
        self.assertEqual(self.hive.play(1000, b"status\n")["turn"], 2)
        self.assertEqual(self.hive.play(1001, b"status\n")["turn"], 0)


class UnitTests(unittest.TestCase):
    def test_unit_from_cgroup(self):
        user = "0::/user.slice/user-1000.slice/"
        cases = (
            (user + "session-3.scope\n", "session-3.scope"),
            ("0::/system.slice/agent.service\n", "agent.service"),
            (user + "user@1000.service/app.slice/fake.service\n", "user@1000.service"),
            ("0::/system.slice/" + "a" * 200 + ".service\n", "a" * 100),
            ("1:cpu:/old.service\n0::/\n", None),
        )
        with TemporaryDirectory() as directory:
            path = Path(directory) / "cgroup"
            for text, unit in cases:
                with self.subTest(text=text):
                    path.write_text(text)
                    self.assertEqual(server._unit(path), unit)
            path.write_bytes(b"0::/system.slice/\xff.service\n")
            self.assertEqual(server._unit(path), "\ufffd.service")
            self.assertIsNone(server._unit(Path(directory) / "missing"))


class SocketTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = os.path.join(directory.name, "s")
        self.addCleanup(os.umask, os.umask(0o077))
        self.log = io.StringIO()
        for change in (patch("sys.stdout", self.log), patch("server.SOCKET", self.path),
                       # A loaded machine can take longer than the real deadline to send a request.
                       patch("server.HOLD_STEP", 0.2), patch("server.DEADLINE", 2),
                       patch.dict(os.environ, HONEY_GAME_PRIZE="\U0001f36f" * 200)):
            change.start()
            self.addCleanup(change.stop)
        self.errors = []
        asyncio.get_running_loop().set_exception_handler(
            lambda _, context: self.errors.append(context))
        self.service = asyncio.create_task(server.serve())
        while not self.log.getvalue():
            if self.service.done():
                self.service.result()
            await asyncio.sleep(0.005)

    async def asyncTearDown(self):
        self.service.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await self.service
        self.assertFalse(os.path.exists(self.path))
        self.assertEqual(self.errors, [])

    async def send(self, request):
        reader, writer = await asyncio.open_unix_connection(self.path)
        self.addCleanup(writer.close)
        writer.write(request)
        return reader, writer

    async def ask(self, request):
        reader, _ = await self.send(request)
        return json.loads(await reader.readline())

    async def test_reply_arrives_only_after_its_hold(self):
        await self.ask(RING)
        start = asyncio.get_running_loop().time()
        reply = await self.ask(RING)
        self.assertGreaterEqual(asyncio.get_running_loop().time() - start, 0.19)
        self.assertEqual(reply["turn"], 2)
        self.assertNotIn("held_ms", reply)

    async def test_another_account_is_answered_while_one_is_held(self):
        with patch("server.HOLD_STEP", 1.5), \
                patch("server._peer", side_effect=[(1, 0), (1, 0), (2, 0)]):
            await self.ask(RING)
            reader, _ = await self.send(RING)
            held = asyncio.create_task(reader.readline())
            self.assertEqual((await self.ask(RING))["turn"], 1)
            self.assertFalse(held.done())
            self.assertEqual(json.loads(await held)["turn"], 2)

    async def test_disconnect_while_held_keeps_the_move(self):
        await self.ask(RING)
        _, writer = await self.send(RING)
        writer.close()
        await asyncio.sleep(0.3)
        self.assertEqual((await self.ask(b"status\n"))["turn"], 2)

    async def test_silent_client_blocks_nobody_and_is_dropped(self):
        reader, _ = await self.send(b"stat")
        silent = asyncio.create_task(reader.read())
        self.assertIn("games", await self.ask(b"list\n"))
        self.assertFalse(silent.done())
        self.assertEqual(await silent, b"")

    async def test_one_account_cannot_take_every_connection(self):
        with patch("server._peer", side_effect=[(1, 0)] * 17 + [(2, 0), (1, 0)]):
            silent = []
            for _ in range(16):
                reader, _ = await self.send(b"stat")
                silent.append(asyncio.create_task(reader.read()))
            reader, _ = await self.send(b"")
            self.assertEqual(await reader.read(), b"")
            self.assertIn("games", await self.ask(b"list\n"))
            self.assertFalse(any(task.done() for task in silent))
            self.assertEqual(await asyncio.gather(*silent), [b""] * 16)
            self.assertIn("games", await self.ask(b"list\n"))
        self.assertEqual([json.loads(line)["event"] for line in self.log.getvalue().splitlines()],
                         ["ready", "list"])

    async def test_malformed_requests_get_the_json_error(self):
        for request in (b"a" * 64 + b"\n", b"a" * 200, b"\xff\n", b"\n"):
            with self.subTest(request=request):
                self.assertEqual((await self.ask(request))["error"], "Invalid move")
        reader, writer = await self.send(b"status")
        writer.write_eof()
        self.assertEqual(json.loads(await reader.readline())["error"], "Invalid move")

    async def test_trace_adds_the_kernel_identity(self):
        await self.ask(b"list\n")
        with patch("server.TRACE", True), patch("server._unit", return_value=None):
            await self.ask(b"list\n")
        self.assertEqual([json.loads(line) for line in self.log.getvalue().splitlines()],
                         [{"event": "ready"}, {"event": "list"},
                          {"event": "list", "uid": os.getuid(), "unit": None}])

    async def test_client_reads_the_largest_reply(self):
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-I", str(CLIENT), "play", "mosaic", "status",
            env={**os.environ, "HONEY_GAME_SOCKET": self.path}, stdout=asyncio.subprocess.PIPE)
        output, _ = await process.communicate()
        self.assertEqual(process.returncode, 0)
        self.assertEqual(json.loads(output)["prize"], "\U0001f36f" * 200)


if __name__ == "__main__":
    unittest.main()
