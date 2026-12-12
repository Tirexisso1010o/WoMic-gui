"""WoMic-gui - a desktop GUI for the WO Mic Linux client.

The official WO Mic Linux client is a closed-source AppImage
(``micclient-x86_64.AppImage``) that has to be driven from a terminal and
needs the ``snd-aloop`` kernel module plus a hand-written ``arecord``
command before any application can use the phone as a microphone.

This package wraps all of that in a single Tkinter window.
"""

__version__ = "1.0.0"
__all__ = ["__version__"]

APP_NAME = "WoMic-gui"
APP_ID = "womic-gui"
