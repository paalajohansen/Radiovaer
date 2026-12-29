from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def no_space_weather_network(monkeypatch):
    """Testene skal aldri hente røntgen-, proton-, Kp-, Es-, GFZ-, DONKI- eller riometerdata fra nettet."""
    from radiovaer import static_build

    monkeypatch.setattr(static_build, "fetch_events", lambda: {"errors": []})
    monkeypatch.setattr(static_build, "fetch_es", lambda: {"time": "2026-10-12T12:00:00Z", "window_min": 60, "cells": []})
    monkeypatch.setattr(static_build, "fetch_gfz", lambda **_k: {"errors": []})
    monkeypatch.setattr(static_build, "fetch_cme", lambda **_k: None)
    monkeypatch.setattr(static_build.riosrc, "update_history", lambda prev, now, client=None: (prev, ["riometer: frakoblet i test"]))
