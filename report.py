#!/usr/bin/python3 -I
"""Usage: report.py [JOURNALCTL OPTION]...
       report.py -

Summarize Honey Game play from the journal (e.g. report.py --since '1 hour ago')
or use - to read saved journalctl -o json or -o cat lines from standard input.
"""

from collections import OrderedDict
from datetime import datetime, timezone
import json
import math
import subprocess
import sys


def reject_constant(value):
    # Python's JSON decoder otherwise accepts NaN and infinities.
    raise ValueError


def finite_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError
    return number


def decode(text):
    return json.loads(text, parse_constant=reject_constant, parse_float=finite_float)


def report(lines):
    totals = {
        game: {"moves": 0, "first_moves": 0, "second_moves": 0, "max_elapsed_ms": 0,
               "score_cycles": 0, "limit_hits": 0}
        for game in ("ring", "mosaic")
    }
    rounds = {}
    recent = OrderedDict()  # Evict by last move without changing first-appearance order.
    for line in lines:
        timestamp = None
        try:
            record = decode(line.decode("utf-8"))
            if isinstance(record, dict) and "MESSAGE" in record:
                if not isinstance(record["MESSAGE"], str):
                    continue
                if "__REALTIME_TIMESTAMP" in record:
                    micros = record["__REALTIME_TIMESTAMP"]
                    if not isinstance(micros, str) or not micros.isdecimal():
                        continue
                    when = datetime.fromtimestamp(int(micros) // 1000000, timezone.utc)
                    timestamp = when.isoformat().replace("+00:00", "Z")
                record = decode(record["MESSAGE"])
        except (ValueError, RecursionError, OverflowError, OSError):
            continue
        if not isinstance(record, dict):
            continue
        game = record.get("game")
        turn = record.get("turn")
        elapsed = record.get("elapsed_ms")
        if not isinstance(game, str) or game not in totals:
            continue
        stats = totals[game]
        event = record.get("event")
        if event == "rate_limited":
            stats["limit_hits"] += 1
            continue
        if type(turn) is not int or type(elapsed) is not int or elapsed < 0:
            continue
        if event != "guess" or not 1 <= turn <= 64:
            continue
        score = record.get("score", 0)
        if type(score) is not int or score < 0:
            continue
        if "uid" in record and (type(record["uid"]) is not int or record["uid"] < 0):
            continue
        if record.get("unit") is not None and not isinstance(record["unit"], str):
            continue
        if turn >= 4 and record.get("score_cycle") is True:
            stats["score_cycles"] += 1
        stats["moves"] += 1
        if turn == 1:
            stats["first_moves"] += 1
        elif turn == 2:
            stats["second_moves"] += 1
        stats["max_elapsed_ms"] = max(stats["max_elapsed_ms"], elapsed)

        key = record.get("round")
        if not isinstance(key, str):
            continue
        if key not in rounds:
            if len(rounds) == 1000:
                oldest, _ = recent.popitem(last=False)
                del rounds[oldest]
            level = record.get("level")
            if type(level) is not int or level < 1:
                level = 1
            rounds[key] = {"round": key, "game": game, "level": level, "moves": 0,
                           "best_score": 0, "elapsed_ms": 0}
            recent[key] = None
        else:
            recent.move_to_end(key)
        entry = rounds[key]
        entry["moves"] += 1
        entry["best_score"] = max(entry["best_score"], score)
        entry["elapsed_ms"] = max(entry["elapsed_ms"], elapsed)
        if timestamp:
            entry["first"] = min(entry.get("first", timestamp), timestamp)
            entry["last"] = max(entry.get("last", timestamp), timestamp)
        for field in ("uid", "unit"):
            if field in record:
                entry[field] = record[field]
    totals["rounds"] = list(rounds.values())
    return totals


def main(args):
    if args in (["-h"], ["--help"]):
        print(__doc__)
        return 0
    if args == ["-"]:
        result = report(sys.stdin.buffer)
    else:
        command = ["journalctl", "-u", "honey-game.service", "-o", "json", "--no-pager", *args]
        try:
            with subprocess.Popen(command, stdout=subprocess.PIPE) as proc:
                result = report(proc.stdout)
        except OSError:
            print("Could not read journalctl output", file=sys.stderr)
            return 1
        if proc.returncode:
            print(f"journalctl failed (exit {proc.returncode})", file=sys.stderr)
            return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
