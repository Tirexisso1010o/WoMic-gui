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
