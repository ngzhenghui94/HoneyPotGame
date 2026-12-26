import io
import json
import os
import ssl
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import call, patch

import relay


class RelayTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        env = patch.dict(os.environ, CREDENTIALS_DIRECTORY=directory.name)
        env.start()
        self.addCleanup(env.stop)
        self.file = Path(directory.name) / "relay.json"
        self.config = {"token": "123:fake_Token-1", "chat_id": "-987654"}
        self.file.write_text(json.dumps(self.config))

        sleep = patch("time.sleep")
        self.sleep = sleep.start()
        self.addCleanup(sleep.stop)
        transport = patch("http.client.HTTPSConnection")
        self.https = transport.start()
        self.addCleanup(transport.stop)
        self.connection = self.https.return_value
        self.response = self.connection.getresponse.return_value.__enter__.return_value
        self.response.status = 200
        self.response.read.return_value = b'{"ok":true}'

    def run_alert(self, error=None):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            status = relay.main()
        self.assertEqual(status, 1 if error else 0)
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(stderr.getvalue(), error + "\n" if error else "")

    def test_only_fixed_message_and_destination_sent_over_verified_tls(self):
        for chat_id in ("-987654", -987654, "987654", 987654):
            with self.subTest(chat_id=chat_id):
                self.https.reset_mock()
                self.file.write_text(json.dumps(dict(self.config, chat_id=chat_id)))
                self.run_alert()
                self.https.assert_called_once()
                args, options = self.https.call_args
                self.assertEqual(args, ("api.telegram.org",))
                self.assertTrue(0 < options["timeout"] <= 15)
                self.assertTrue(options["context"].check_hostname)
                self.assertEqual(options["context"].verify_mode, ssl.CERT_REQUIRED)
                self.connection.request.assert_called_once()
                method, path, body, headers = self.connection.request.call_args.args
                self.assertEqual((method, path), ("POST", "/bot123:fake_Token-1/sendMessage"))
                self.assertEqual(headers, {"Content-Type": "application/json"})
                self.assertEqual(json.loads(body), {
                    "chat_id": chat_id, "text": "Honey Game: a new account used the game."})

        self.sleep.assert_not_called()

    def test_host_label_in_message(self):
        for label in ("A", "Paris – VPS", "x" * 64):
            with self.subTest(label=label):
                self.file.write_text(json.dumps(dict(self.config, label=label)))
                self.run_alert()
                body = json.loads(self.connection.request.call_args.args[2])
                self.assertEqual(body["text"], f"Honey Game on {label}: a new account used the game.")

    def test_retries_stop_at_first_success(self):
        for waits in ([call(5)], [call(5), call(20)]):
            with self.subTest(waits=waits):
                self.https.reset_mock()
                self.sleep.reset_mock()
                self.connection.request.side_effect = [TimeoutError("private")] * len(waits) + [None]
                self.run_alert()
                self.assertEqual(self.connection.request.call_count, len(waits) + 1)
                self.assertEqual(self.sleep.call_args_list, waits)

    def test_bad_credentials_never_connect(self):
        error = "Honey Game: invalid Telegram configuration."
        self.file.unlink()
        self.run_alert(error)
        self.file.write_text('{"token":"123:fake_Token-1"')
        self.run_alert(error)
        for config in [None, {}, {"token": self.config["token"]},
                       dict(self.config, token="123:fake/other"),
                       dict(self.config, token=None), dict(self.config, chat_id=True),
                       dict(self.config, chat_id=1.5), dict(self.config, chat_id="@name")]:
            with self.subTest(config=config):
                self.file.write_text(json.dumps(config))
                self.run_alert(error)
        for label in ("", "x" * 65, "bad\nlabel", "bad\tlabel", None, 1):
            with self.subTest(label=label):
                self.file.write_text(json.dumps(dict(self.config, label=label)))
                self.run_alert(error)
        self.sleep.assert_not_called()
        self.https.assert_not_called()

    def test_rejections_and_invalid_responses_are_private_and_retried(self):
        for status, data, reason in [
                (302, b'{"ok":true}', "HTTP 302"), (403, b'{"ok":true}', "HTTP 403"),
                (200, b'{"ok":false,"description":"private error"}', "unexpected reply"),
                (200, b'{"ok":1}', "unexpected reply"), (200, b'private error', "JSONDecodeError"),
                (200, b'{"ok":true}' + b' ' * relay.RESPONSE_LIMIT, "unexpected reply")]:
            with self.subTest(status=status, size=len(data)):
                self.https.reset_mock()
                self.sleep.reset_mock()
                self.response.status = status
                self.response.read.return_value = data
                self.run_alert(f"Honey Game: Telegram alert failed ({reason}).")
                self.assertEqual(self.connection.request.call_count, 3)
                self.assertEqual(self.sleep.call_args_list, [call(5), call(20)])
                if status == 200:
                    self.assertEqual(self.response.read.call_args_list,
                                     [call(relay.RESPONSE_LIMIT + 1)] * 3)

    def test_transport_exception_never_reaches_logs(self):
        self.connection.request.side_effect = TimeoutError(
            "https://api.telegram.org/bot123:fake_Token-1/sendMessage chat_id=-987654")
        self.run_alert("Honey Game: Telegram alert failed (TimeoutError).")
        self.assertEqual(self.connection.close.call_count, 3)
        self.assertEqual(self.sleep.call_args_list, [call(5), call(20)])
