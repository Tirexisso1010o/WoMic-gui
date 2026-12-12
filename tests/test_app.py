"""Tests for the GUI entry point that need no display."""

from __future__ import annotations

import contextlib
import io
import tkinter as tk
import unittest
from unittest import mock

from womic_gui import app as app_module


class RunWithoutDisplayTests(unittest.TestCase):
    def test_returns_two_and_explains_when_tk_cannot_open(self):
        # Deterministic stand-in for "no DISPLAY / no Wayland session".
        with mock.patch.object(
            app_module.tk, "Tk", side_effect=tk.TclError("no display name and no $DISPLAY")
        ):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = app_module.run()
        self.assertEqual(code, 2)
        message = out.getvalue()
        self.assertIn("graphical session", message)
        self.assertIn("--check", message)


class ClientExitHintTests(unittest.TestCase):
    """explain_client_exit is pure, so the hint logic is testable without Tk."""

    def test_snd_aloop_message_is_recognised(self):
        hint = app_module.explain_client_exit(
            2, "ALSA lib confmisc.c:165:(snd_config_get_card) Cannot get card index\n"
               "Please first load ALSA snd-aloop."
        )
        self.assertIn("snd-aloop", hint)
        self.assertIn("Load snd-aloop", hint)

    def test_bare_exit_code_two_still_gets_a_hint(self):
        hint = app_module.explain_client_exit(2, "")
        self.assertIn("loopback", hint.lower())

    def test_execution_failures_are_explained(self):
        for code in (126, 127):
            with self.subTest(code=code):
                self.assertIn("execute", app_module.explain_client_exit(code, ""))

    def test_clean_exit_needs_no_explanation(self):
        self.assertEqual(app_module.explain_client_exit(0, "phone disconnected"), "")

    def test_unknown_nonzero_code_needs_no_explanation(self):
        self.assertEqual(app_module.explain_client_exit(9, "something odd"), "")


class StatusPillTests(unittest.TestCase):
    def test_every_status_has_a_colour(self):
        for status in (
            app_module.STATUS_IDLE,
            app_module.STATUS_CONNECTING,
            app_module.STATUS_CONNECTED,
            app_module.STATUS_ERROR,
        ):
            self.assertIn(status, app_module.PILL_COLOURS)

    def test_log_tags_are_configured_for_every_tag_used(self):
        used = {"info", "muted", "good", "warn", "error", "client"}
        self.assertTrue(used.issubset(app_module.LOG_TAGS))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
