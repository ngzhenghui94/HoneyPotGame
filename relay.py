"""Send an alert when a new account first uses the game."""

import http.client
import json
import os
import re
import ssl
import sys
import time
from contextlib import closing
from pathlib import Path

RESPONSE_LIMIT = 16384


def credentials():
    directory = Path(os.environ["CREDENTIALS_DIRECTORY"])
    if not directory.is_absolute():
        raise ValueError
    config = json.loads((directory / "relay.json").read_text(encoding="utf-8"))
    token, chat_id = config["token"], config["chat_id"]
    if not re.fullmatch(r"[1-9][0-9]*:[A-Za-z0-9_-]+", token):
        raise ValueError
    if not re.fullmatch(r"-?[1-9][0-9]*", str(chat_id)):
        raise ValueError
    host = ""
    if "label" in config:
        label = config["label"]
        if not isinstance(label, str) or not 1 <= len(label) <= 64 or not label.isprintable():
            raise ValueError
        host = f" on {label}"
    text = f"Honey Game{host}: a new account used the game."
    return token, json.dumps({"chat_id": chat_id, "text": text})


def send(token, body):
    """Return None once Telegram accepts the message, else a reason that is safe to log."""
    with closing(http.client.HTTPSConnection(
        "api.telegram.org", timeout=5, context=ssl.create_default_context()
    )) as connection:
        connection.request("POST", f"/bot{token}/sendMessage", body,
                           {"Content-Type": "application/json"})
        with connection.getresponse() as response:
            if response.status != 200:
                return f"HTTP {response.status}"
            data = response.read(RESPONSE_LIMIT + 1)
            if len(data) <= RESPONSE_LIMIT and json.loads(data)["ok"] is True:
                return None
            return "unexpected reply"


def main():
    try:
        token, body = credentials()
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        print("Honey Game: invalid Telegram configuration.", file=sys.stderr)
        return 1

    for delay in (0, 5, 20):
        if delay:
            time.sleep(delay)
        try:
            reason = send(token, body)
        except (OSError, http.client.HTTPException, KeyError, TypeError, ValueError, RecursionError) as error:
            # The text of an error can contain the bot token or the destination. Its type cannot.
            reason = type(error).__name__
        if reason is None:
            return 0
    print(f"Honey Game: Telegram alert failed ({reason}).", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
