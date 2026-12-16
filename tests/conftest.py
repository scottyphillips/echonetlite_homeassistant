"""Shared pytest fixtures for the echonetlite offline test suite.

Currently provides the HA frame-helper bootstrap the offline tests need:
``homeassistant.helpers.frame.async_setup()`` is normally called during HA
bootstrap, so a bare ``HomeAssistant(tmp_path)`` construction (as the test
fixtures do) skips it — and then ``report_usage()`` (deprecated-API reporting,
e.g. ``fan.py``'s ``async_add_devices``) raises
``RuntimeError: Frame helper not set up`` (frame.py:185).

Verified 2026-12-16 (proposal 001, step 0): without this fixture the Sharp
suite is 92 failed / 68 passed; with it, 160/160 pass on homeassistant
2026.12.2 + Python 3.14.10. Proposal 001 §3.2 grows this file into the full
shared-fixture set (wire, fake_api, make_connector).
"""

import pytest_asyncio
from homeassistant.core import HomeAssistant
from homeassistant.helpers import frame


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "live: opt-in tests that talk to real ECHONET hardware "
        "(requires ECHONETLIVE_HOST; skipped when unset)",
    )


@pytest_asyncio.fixture(autouse=True)
async def _frame_helper_setup(tmp_path):
    # HomeAssistant.__init__ needs a running loop (core.py:471), so this
    # runs inside each test's loop; re-binding the module-level frame
    # helper per test keeps it pointed at the live instance.
    hass = HomeAssistant(str(tmp_path))
    frame.async_setup(hass)
    yield
