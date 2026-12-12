"""Tests for the GUI entry point that need no display.

tkinter is a separate distro package (python3-tk / python3-tkinter), so the GUI
module may not be importable at all.  Everything here skips cleanly in that case
instead of failing the run - the CLI tests cover the friendly message a user gets.
"""

from __future__ import annotations

import contextlib
import io
import unittest
from unittest import mock

try:  # noqa: SIM105 - a plain try/except keeps the optional dependency obvious
    import tkinter as tk

    from womic_gui import app as app_module

    HAVE_TK = True
except ImportError:  # pragma: no cover - machine without python3-tk
    app_module = None
    HAVE_TK = False

requires_tk = unittest.skipUnless(HAVE_TK, "tkinter is not installed (python3-tk)")


@requires_tk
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


@requires_tk
class ClientExitHintTests(unittest.TestCase):
    """explain_client_exit is pure, so the hint logic is testable without a window."""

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

    def test_hint_topic_keys_deduplicate_related_text(self):
        """The line-level and exit-level diagnoses must collapse to one hint.

        Both describe the same missing module, so if their keys diverged the user
        would see the explanation twice.
        """
        from womic_gui import client as client_mod

        line_hint = client_mod.diagnose("Please first load ALSA snd-aloop.").hint
        exit_hint = app_module.explain_client_exit(
            2, "Please first load ALSA snd-aloop."
        )
        self.assertTrue(line_hint and exit_hint)
        self.assertEqual(app_module._hint_key(line_hint), app_module._hint_key(exit_hint))


class StatusConstantsTests(unittest.TestCase):
    """These are guarded by the same optional import, but they are pure data."""

    @requires_tk
    def test_every_status_has_a_colour(self):
        for status in (
            app_module.STATUS_IDLE,
            app_module.STATUS_CONNECTING,
            app_module.STATUS_CONNECTED,
            app_module.STATUS_ERROR,
        ):
            self.assertIn(status, app_module.PILL_COLOURS)

    @requires_tk
    def test_log_tags_are_configured_for_every_tag_used(self):
        used = {"info", "muted", "good", "warn", "error", "client"}
        self.assertTrue(used.issubset(app_module.LOG_TAGS))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
