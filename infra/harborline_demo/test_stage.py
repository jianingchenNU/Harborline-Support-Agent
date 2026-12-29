"""Exercise source rendering without credentials, SMTP or network access."""

# Standard library only, like the other offline tests in this directory.
# ruff: noqa: PT009, PT027
import tempfile
import unittest
from dataclasses import make_dataclass
from pathlib import Path
from runpy import run_path
from unittest.mock import patch

import mailio
import stage


class Staging(unittest.TestCase):
    def setUp(self):
        self.dest = Path(self.enterContext(tempfile.TemporaryDirectory())) / "rendered"

    def test_unconfigured_account_cannot_log_in(self):
        with patch("socket.create_connection", side_effect=AssertionError("network")) as connect:
            for login in (mailio._imap, mailio._smtp):
                with self.assertRaises(mailio.MailError) as error:
                    login("")
                self.assertEqual(error.exception.code, "unconfigured_mailbox")
            connect.assert_not_called()

    def test_renders_each_role_without_state(self):
        stage.render(self.dest, "support.example", "testaccount")
        for role, expected in stage.FILES.items():
            folder = self.dest / role
            self.assertEqual({p.name for p in folder.iterdir()}, set(expected))
            for item in folder.iterdir():
                text = item.read_text("utf8")
                self.assertNotIn(stage.HOST, text)
                self.assertNotIn(stage.MAILBOX, text)
        source = (self.dest / "listener/mailio.py").read_text("utf8")
        self.assertIn("MAILBOX_CONFIGURED = True", source)
        self.assertIn("testaccount" + "@gmail.com", source)
        self.assertIn("support.example", (self.dest / "proxy/routes.caddy").read_text("utf8"))
        with self.assertRaises(FileExistsError):
            stage.render(self.dest, "support.example", "testaccount")

    def test_invalid_config_writes_nothing(self):
        for host, mailbox in (
            ("sentinel.example/path", "testaccount"),
            ("support.example", "visitor+alias"),
            ("support.example", stage.MAILBOX),
            (stage.HOST, "testaccount"),
        ):
            with self.assertRaises(ValueError):
                stage.render(self.dest, host, mailbox)
        self.assertFalse(self.dest.exists())

    def test_interactive_classifier_guidance_preserves_the_original_prompt(self):
        stage.render(self.dest, "support.example", "testaccount")
        worker = run_path(str(self.dest / "worker/order_context.py"))
        prompt = make_dataclass("Prompt", ["name", "version", "text"], frozen=True)
        baseline = prompt("classify", "3", "Keep all existing checks.")
        load = worker["_classification_prompt"](lambda _: baseline)
        guided = load("classify")
        self.assertTrue(guided.text.startswith(baseline.text))
        self.assertIn("one sentence", guided.text)
        self.assertIn("injection_suspected", guided.text)
        self.assertIn("demo-mail", guided.version)
        self.assertIs(load("other"), baseline)
        self.assertEqual(baseline.text, "Keep all existing checks.")
