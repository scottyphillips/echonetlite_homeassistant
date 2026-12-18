"""Entity-level icon tests for proposal 018 (sensor dynamic icon fix).

Sibling file to ``test_sensor_value_pipeline.py`` per 018 §4's harness
note: that module is processor-only (sync, no fixtures), while G1/G2/G2b/
G3/G3b need the entity harness — two real ``ECHONETConnector``s from the
shared ``make_connector`` fixture (``startup()`` awaited) and directly
constructed ``EchonetSensor``s. The 008 S4 processor pins stay in the
pipeline file; the round-2 review's G4 only refreshes its F2 docstring
there.

Harness facts verified against homeassistant 2026.12.2:

- ``BaseCoordinatorEntity`` registers ``_handle_coordinator_update`` in
  ``async_added_to_hass``, NOT in ``__init__``
  (``helpers/update_coordinator.py:738-745``), so a directly constructed
  entity has no coordinator listener: ``async_set_updated_data`` injection
  cannot trigger a state write, and ``hass`` is only needed for G2b's
  explicit ``async_write_ha_state()``.
- The attrs dicts are local mirrors of the two const.py triplet entries
  (``0xD3`` power at :865-871, ``0xE0`` solar at :639-646 — the only two,
  verified by grepping ``CONF_ICON_POSITIVE``), so G1's contamination
  assertion cannot poison module-level config across tests.
"""

import pytest
from homeassistant.components.sensor.const import (
    SensorDeviceClass,
    SensorStateClass,
)
from homeassistant.loader import DATA_INTEGRATIONS

from custom_components.echonetlite.const import (
    CONF_ICON,
    CONF_ICON_NEGATIVE,
    CONF_ICON_POSITIVE,
    CONF_ICON_ZERO,
    CONF_STATE_CLASS,
    CONF_TYPE,
)
from custom_components.echonetlite.sensor import EchonetSensor

pytestmark = pytest.mark.asyncio

# Mirror of the const.py 0xD3 entry (power): triplet, no static CONF_ICON.
POWER_TRIPLET = {
    CONF_ICON_POSITIVE: "mdi:battery-arrow-up",
    CONF_ICON_NEGATIVE: "mdi:battery-arrow-down",
    CONF_ICON_ZERO: "mdi:battery",
    CONF_TYPE: SensorDeviceClass.POWER,
    CONF_STATE_CLASS: SensorStateClass.MEASUREMENT,
}

# Mirror of the const.py 0xE0 entry (solar): static outline + triplet.
SOLAR_ATTRS = {
    CONF_ICON: "mdi:solar-power-variant-outline",
    CONF_ICON_POSITIVE: "mdi:solar-power-variant",
    CONF_ICON_NEGATIVE: "mdi:solar-power-variant-outline",
    CONF_ICON_ZERO: "mdi:solar-power-variant-outline",
    CONF_TYPE: SensorDeviceClass.POWER,
    CONF_STATE_CLASS: SensorStateClass.MEASUREMENT,
}


async def make_sensor(make_connector, attributes, op_code, number=1):
    """One real connector (startup awaited, per 018 §4) + one real entity."""
    connector = make_connector(number=number)
    await connector.startup()
    return EchonetSensor(connector, connector._entry, op_code, attributes), connector


# ---------------------------------------------------------------------------
# G1 — contamination guard (018 §4; red pre-fix on master)
# ---------------------------------------------------------------------------


async def test_g1_shared_dict_contamination_guard(make_connector):
    """Two entities sharing one op_code attrs dict must not contaminate it.

    The contamination guard leads (round-2 review): pre-fix the shared
    dict is contaminated to the last writer's icon (+5 then -5 →
    arrow-down) and the guard fails first; the icon assertions after it
    would also fail pre-fix (both entities serve the init-time ``None``
    snapshot — no ``icon`` override exists).
    """
    shared = dict(POWER_TRIPLET)
    a, conn_a = await make_sensor(make_connector, shared, 0xD3, number=1)
    b, conn_b = await make_sensor(make_connector, shared, 0xD3, number=2)

    conn_a.async_set_updated_data({0xD3: 5})
    conn_b.async_set_updated_data({0xD3: -5})

    assert a.get_attr_native_value() == 5
    assert b.get_attr_native_value() == -5
    # Guard first (round-2 review): the most direct contamination check —
    # mutation (a) must fail here, not only via the icon assertions.
    assert CONF_ICON not in shared
    assert a.icon == "mdi:battery-arrow-up"
    assert b.icon == "mdi:battery-arrow-down"


# ---------------------------------------------------------------------------
# G2 / G2b — the icon property and the same-write ordering (red pre-fix)
# ---------------------------------------------------------------------------


async def test_g2_static_icon_solar_pattern(make_connector):
    """Solar pattern: static outline + triplet; a positive reading flips it.

    Red pre-fix: ``entity.icon`` serves the init-time static outline
    snapshot (``_attr_icon``); post-fix the property re-reads the dict
    ``IconProcessor`` just updated.
    """
    attrs = dict(SOLAR_ATTRS)
    sensor, conn = await make_sensor(make_connector, attrs, 0xE0)

    conn.async_set_updated_data({0xE0: 5})

    assert sensor.get_attr_native_value() == 5
    assert sensor.icon == "mdi:solar-power-variant"  # filled variant


async def test_g2b_same_write_icon_through_state_write(make_connector, fake_hass):
    """The sign-based icon lands in the SAME state write as the value.

    Pins the HA ordering the fix relies on (018 §2): ``__async_calculate_state``
    computes the state value (``_stringify_state`` → ``native_value`` →
    pipeline) before reading ``self.icon`` (entity.py ~:1162 vs ~:1187,
    HA 2026.12.2). Red pre-fix: the written state carries the init-time
    outline snapshot.

    Harness declaration (018 §6 gate): the ``async_write_ha_state()``
    path — not the ``_async_calculate_state()`` fallback. ``fake_hass``
    is a real ``HomeAssistant`` (conftest.py:61); ``entity.hass`` and
    ``entity_id`` are assigned directly (no platform — the default
    ``_platform_state = NOT_ADDED`` passes the guard at entity.py:1229
    ff). The written state is read back through the public
    ``hass.states.get`` API.

    Deviation noted per 018 §4: ``_attr_translation_key`` is cleared for
    the write. HA forbids a translation key without ``platform_data``
    (entity.py:730 raises), which direct construction cannot have, and
    the ValueError lands inside ``__async_calculate_state``'s state
    computation (``SensorEntity.state`` → ``unit_of_measurement``), so
    the fallback path would hit it too. The translation/unit machinery
    is orthogonal to the icon ordering being pinned. Expect this
    scaffolding to need adjusting on HA bumps — the write path's
    platform/translation requirements are HA-version-specific.
    """
    attrs = dict(SOLAR_ATTRS)
    sensor, conn = await make_sensor(make_connector, attrs, 0xE0)
    sensor.hass = fake_hass
    sensor.entity_id = "sensor.test_icon_g2b"
    sensor._attr_translation_key = None
    # The bare fake_hass lacks the integrations cache that HA's bootstrap
    # populates, and the no-platform warning path (async_suggest_report_issue
    # → async_get_issue_integration → async_get_loaded_integration, reached
    # from entity.py:1063 ff) would KeyError on it. Seed an empty cache:
    # HA's async_get_issue_integration suppresses IntegrationNotLoaded, so
    # the warning completes with its generic blurb and the write proceeds.
    fake_hass.data[DATA_INTEGRATIONS] = {}

    conn.async_set_updated_data({0xE0: 5})
    sensor.async_write_ha_state()

    state = fake_hass.states.get("sensor.test_icon_g2b")
    assert state is not None
    # Attribute key: EntityStateAttribute.ICON == "icon" (StrEnum,
    # homeassistant/const.py:489 ff).
    assert state.attributes["icon"] == "mdi:solar-power-variant"


# ---------------------------------------------------------------------------
# G3 — no-data passthrough (green pre- AND post-fix; regression guard)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "op_code, inject, expected_icon",
    [
        (0xD3, {}, None),
        (0xD3, {0xD3: None}, None),
        (0xE0, {}, "mdi:solar-power-variant-outline"),
        (0xE0, {0xE0: None}, "mdi:solar-power-variant-outline"),
    ],
    ids=["absent-triplet", "none-triplet", "absent-solar", "none-solar"],
)
async def test_g3_no_data_passthrough(make_connector, op_code, inject, expected_icon):
    """No new sign-based icon → value None, icon unchanged.

    Parametrized per the round-2 review: (i) op_code absent from
    coordinator data (early return) and (ii) reading present but
    ``None`` — the pipeline passes None through (Multiplier and
    Normalization early-return on it) and ``IconProcessor`` skips it.
    """
    attrs = dict(POWER_TRIPLET if op_code == 0xD3 else SOLAR_ATTRS)
    sensor, conn = await make_sensor(make_connector, attrs, op_code)

    conn.async_set_updated_data(dict(inject))

    assert sensor.get_attr_native_value() is None
    assert sensor.icon == expected_icon


# ---------------------------------------------------------------------------
# G3b — stale-icon persistence (round-1 review suggestion)
# ---------------------------------------------------------------------------


async def test_g3b_sign_icon_persists_when_data_goes_away(make_connector):
    """A sign-based icon persists after the data goes away (§2 deliberate
    behaviour): ``IconProcessor`` skips None/non-numeric readings and the
    absent-op_code early return never reaches it, so the dict keeps the
    last written icon. Sequence: +5 → arrow-up; a None reading, then an
    absent op_code — the value goes None both times but the icon stays
    arrow-up. Without this, someone could 'fix' the persistence and no
    test would fail. (Red pre-fix like G1: the first icon assertion
    serves the init-time None snapshot.)
    """
    attrs = dict(POWER_TRIPLET)
    sensor, conn = await make_sensor(make_connector, attrs, 0xD3)

    conn.async_set_updated_data({0xD3: 5})
    assert sensor.get_attr_native_value() == 5
    assert sensor.icon == "mdi:battery-arrow-up"

    conn.async_set_updated_data({0xD3: None})
    assert sensor.get_attr_native_value() is None
    assert sensor.icon == "mdi:battery-arrow-up"  # None skips IconProcessor

    conn.async_set_updated_data({})
    assert sensor.get_attr_native_value() is None
    assert sensor.icon == "mdi:battery-arrow-up"  # early return, dict untouched
