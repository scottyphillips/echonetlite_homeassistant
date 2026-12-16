"""Shared pytest fixtures for the echonetlite offline test suite.

Two jobs:

1. The HA frame-helper bootstrap every test needs:
   ``homeassistant.helpers.frame.async_setup()`` is normally called during HA
   bootstrap, so a bare ``HomeAssistant(tmp_path)`` construction skips it —
   and then ``report_usage()`` (deprecated-API reporting, e.g. ``fan.py``'s
   ``async_add_devices``) raises ``RuntimeError: Frame helper not set up``
   (frame.py:185). The bootstrap reuses the shared ``fake_hass`` so the
   suite runs exactly one HA instance per test, and that instance is stopped
   at teardown.

   Verified 2026-12-16 (proposal 001, step 0): without this fixture the Sharp
   suite is 92 failed / 68 passed; with it, 160/160 pass on homeassistant
   2026.12.2 + Python 3.14.10.

2. The shared fixture set of proposal 001 §3.2 (rev. 2): ``wire``,
   ``fake_hass``, ``fake_api`` and the ``make_connector`` factory, so future
   connector-level suites (003) do not re-implement the Sharp file's inline
   scaffolding. ``HomeAssistant.__init__`` requires a running event loop
   (core.py:471), so every hass-producing fixture is an async
   ``pytest_asyncio`` fixture.
"""

from types import SimpleNamespace

import pytest
import pytest_asyncio
from homeassistant.core import HomeAssistant
from homeassistant.helpers import frame
from pychonet import ECHONETAPIClient

from custom_components.echonetlite.connectors import ECHONETConnector
from custom_components.echonetlite.const import DOMAIN
from helpers import SHARP_AIR_CLEANER, Wire

# Neutral default host for the shared fixtures; the Sharp file keeps its own.
TEST_HOST = "test-device.invalid"


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "live: opt-in tests that talk to real ECHONET hardware "
        "(requires ECHONETLIVE_HOST; skipped when unset)",
    )


@pytest.fixture
def wire(request):
    """A loopback Wire, Sharp profile by default.

    A different device family is selected by indirect parametrisation:
    ``@pytest.mark.parametrize("wire", [SomeProfile()], indirect=True)``.
    """
    return Wire(profile=getattr(request, "param", None) or SHARP_AIR_CLEANER)


@pytest_asyncio.fixture
async def fake_hass(tmp_path):
    """The one HomeAssistant instance for the test; stopped at teardown."""
    hass = HomeAssistant(str(tmp_path))
    yield hass
    await hass.async_stop()


@pytest_asyncio.fixture(autouse=True)
async def _frame_helper_setup(fake_hass):
    # HomeAssistant.__init__ needs a running loop (core.py:471), so this
    # runs inside each test's loop; re-binding the module-level frame
    # helper per test keeps it pointed at the live shared instance.
    frame.async_setup(fake_hass)
    yield


@pytest.fixture
def fake_api(wire):
    """ECHONETAPIClient over the Wire, logger silenced."""
    api = ECHONETAPIClient(wire)
    api._logger = lambda *args: None
    return api


@pytest.fixture
def make_connector(fake_hass, fake_api):
    """Factory mirroring the Sharp device fixture's make() closure
    (test_sharp_fps42y.py): publishes fake_api under hass.data[DOMAIN]["api"]
    (connectors.py reads it in ECHONETConnector.__init__), seeds fake_api's
    state under the *effective* eojgc/eojcc/eojci, and returns an
    ECHONETConnector whose config entry is reachable as ``connector._entry``.

    Device selection is NOT here: the Wire/profile is chosen on the ``wire``
    fixture (``@pytest.mark.parametrize("wire", [profile], indirect=True)``),
    so there is exactly one path to a Wire. Unknown keyword arguments raise
    TypeError instead of silently landing in the instance-data dict.
    """
    # Keys ECHONETConnector.__init__ (and this fixture's seeding) understands.
    allowed = {
        "host",
        "uid",
        "uidi",
        "name",
        "eojgc",
        "eojcc",
        "eojci",
        "manufacturer",
        "host_product_code",
        "ntfmap",
        "getmap",
        "setmap",
    }

    def make(number=1, **overrides):
        unknown = set(overrides) - allowed
        if unknown:
            hint = (
                " — profile selection lives on the wire fixture: "
                "@pytest.mark.parametrize('wire', [profile], indirect=True)"
                if "profile" in unknown
                else ""
            )
            raise TypeError(
                f"make_connector got unexpected keyword argument(s): "
                f"{sorted(unknown)}{hint}"
            )
        data = dict(
            host=TEST_HOST,
            eojgc=1,
            eojcc=0x35,
            eojci=number,
            manufacturer="Sharp",
            host_product_code="HW-A04",
            ntfmap=[0x80, 0xF3],
            getmap=[0x80, 0xA0, 0x8C, 0xF1, 0xF2, 0xF3],
            setmap=[0x80, 0xA0, 0xF3],
        )
        data.update(overrides)
        # Identity follows the effective eojci, whatever the override was.
        data.setdefault("uid", f"synthetic-node-{data['eojci']}")
        data.setdefault("uidi", f"synthetic-object-{data['eojci']}")
        fake_hass.data.setdefault(DOMAIN, {})["api"] = fake_api
        props = {0x80: b"\x30", 0xA0: b"\x41"}
        props[0x9F], props[0x9E] = data["getmap"], data["setmap"]
        instances = fake_api._state.setdefault(data["host"], {}).setdefault(
            "instances", {}
        )
        instances.setdefault(data["eojgc"], {}).setdefault(data["eojcc"], {})[
            data["eojci"]
        ] = props
        config = SimpleNamespace(title="Synthetic device", options={}, entry_id="test")
        return ECHONETConnector(data, fake_hass, config)

    return make
