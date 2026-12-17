"""Probe branch only: main app plus a fixed-target icn1 reachability check."""

import os

if os.environ.get("LIBRARY_RELAY_MODE") == "1":
    from library_relay_app import app
else:
    from app_search import app

import icn1_probe  # noqa: E402

icn1_probe.register(app)
