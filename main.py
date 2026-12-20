"""Root entry point for the packaged Flet APK build.

Flet 1.0.3 requires the entry module to be ``<stem>.py`` at the root of the
packaged app path. This thin shim delegates to the shared ``flet_app`` UI used
by both the Android APK and the dev-only workshop.
"""

from __future__ import annotations

import flet as ft

from flet_app.main import main

if __name__ == "__main__":
    ft.run(main)
