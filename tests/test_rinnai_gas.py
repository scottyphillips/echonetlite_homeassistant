"""Regression tests for the Rinnai gas meter's cumulative reading.

Aligned with the shared fixture convention (proposal 011 F3): the
connector is a real ECHONETConnector built by conftest's make_connector
over the Rinnai gas Wire profile (indirect parametrisation — the
conftest-sanctioned device selection). Readings are injected through the
coordinator to keep the state-machine tests deterministic. The
entity-platform + restore_state bootstrap (prepare_registries) and the
Recorder stubs stay file-local — no shared counterpart exists (008 S5
and 010 B1-B3 likewise avoid the platform machinery).
"""

import logging
from datetime import timedelta

import pytest
from homeassistant.components import recorder
from homeassistant.components.recorder import statistics
from homeassistant.components.sensor import SensorStateClass
from homeassistant.config_entries import ConfigEntries
from homeassistant.const import STATE_UNAVAILABLE, UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry, entity_registry, restore_state
from homeassistant.helpers.entity_platform import EntityPlatform
from homeassistant.helpers.update_coordinator import UpdateFailed
from sqlalchemy.exc import SQLAlchemyError

from custom_components.echonetlite import sensor
from custom_components.echonetlite.const import DOMAIN
from helpers import RINNAI_GAS_METER

EPC = 0xE0
ENTITY_ID = "sensor.rinnai_gas"


async def prepare_registries(hass):
    """Load the registries the entity-platform lifecycle needs.

    Restore state waits for the entity registry, and adding an entity needs
    the device registry and config entries. Runs on top of the shared
    fake_hass so each test has exactly one HA instance (proposal 011 F3);
    the two-phase disk tests call it again on their second instance.
    """
    hass.config_entries = ConfigEntries(hass, {})
    await hass.config_entries.async_initialize()
    # Home Assistant 2026.12 creates the device registry separately from
    # loading it; earlier versions create it on first use.
    if hasattr(device_registry, "async_setup"):
        device_registry.async_setup(hass)
    await device_registry.async_load(hass)
    await entity_registry.async_load(hass)
    return hass


async def make_meter(
    monkeypatch, make_connector, liters, manufacturer="Rinnai", hass=None
):
    """Set up the gas entity using the sensor platform's normal entry point.

    The connector is a real ECHONETConnector built by the shared
    make_connector fixture over the gas Wire (proposal 011 F3); readings
    are injected through the coordinator (variant (a)) to keep the
    state-machine tests deterministic. Pass ``hass`` to run the platform
    lifecycle on an instance other than the connector's (the two-phase
    disk tests).
    """
    connector = make_connector(
        eojgc=0x02,
        eojcc=0x82,
        manufacturer=manufacturer,
        ntfmap=[],
        getmap=[EPC],
        setmap=[],
        uidi="test-meter",
    )
    await connector.startup()
    connector.async_set_updated_data({EPC: liters})
    if hass is None:
        hass = connector.hass
    config = connector._entry
    entries = hass.data.setdefault(DOMAIN, {}).setdefault(config.entry_id, [])
    entries.append(
        {
            "echonetlite": connector,
            "instance": {"eojgc": 0x02, "eojcc": 0x82, "setmap": []},
        }
    )
    platform = EntityPlatform(
        hass=hass,
        logger=logging.getLogger(__name__),
        domain="sensor",
        platform_name=DOMAIN,
        platform=sensor,
        scan_interval=timedelta(seconds=30),
        entity_namespace=None,
    )
    monkeypatch.setattr(
        sensor.entity_platform, "async_get_current_platform", lambda: platform
    )
    entities = []
    await sensor.async_setup_entry(
        hass, config, lambda added, _: entities.extend(added)
    )
    (entity,) = entities
    entity.entity_id = ENTITY_ID
    entity.add_to_platform_start(hass, platform, None)
    await entity.add_to_platform_finish()
    return entity, connector


@pytest.mark.asyncio
@pytest.mark.parametrize("wire", [RINNAI_GAS_METER], indirect=True)
async def test_reconnect_does_not_add_lifetime_total(
    fake_hass, monkeypatch, make_connector, wire
):
    hass = await prepare_registries(fake_hass)
    entity, coordinator = await make_meter(monkeypatch, make_connector, 700_000)
    assert isinstance(entity, sensor.RinnaiGasSensor)
    assert entity.unique_id == f"test-meter-{EPC}"
    assert entity.state_class == SensorStateClass.TOTAL_INCREASING
    assert entity.native_unit_of_measurement == UnitOfVolume.CUBIC_METERS
    assert entity.native_value == 700

    coordinator.async_set_update_error(UpdateFailed("offline"))
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
    for reading in (None, 0xFFFFFFFE, 0, 0, 699_999):
        coordinator.async_set_updated_data({EPC: reading})
        assert float(hass.states.get(ENTITY_ID).state) == 700

    coordinator.async_set_updated_data({EPC: 700_240})
    assert float(hass.states.get(ENTITY_ID).state) == pytest.approx(700.240)


@pytest.mark.asyncio
@pytest.mark.parametrize("wire", [RINNAI_GAS_METER], indirect=True)
async def test_real_reset_and_restore_from_disk(
    fake_hass, tmp_path, monkeypatch, make_connector, wire
):
    hass = await prepare_registries(fake_hass)
    entity, coordinator = await make_meter(monkeypatch, make_connector, 700_000)
    coordinator.async_set_updated_data({EPC: 0})
    coordinator.async_set_updated_data({EPC: 180})
    assert entity.native_value == pytest.approx(700.180)
    coordinator.async_set_update_error(UpdateFailed("offline"))
    await restore_state.async_get(hass).async_dump_states()

    # Phase 2 runs on a second sequential instance over the same storage
    # path — fake_hass is per-test. The connector stays bound to fake_hass
    # (make_connector's factory closes over it); the entity platform and
    # the restore-state lifecycle run on this instance, which is what the
    # disk round-trip pins. Stop phase 1 first so the restart stays
    # sequential; async_stop ignores never-started instances (NOT_RUNNING,
    # HA 2026.12.2 core.py:1203), so the fixture's teardown stop remains
    # a safe no-op.
    await fake_hass.async_stop()
    hass = HomeAssistant(str(tmp_path))
    await prepare_registries(hass)
    try:
        await restore_state.async_get(hass).async_load()
        entity, coordinator = await make_meter(
            monkeypatch, make_connector, 240, hass=hass
        )
        assert entity.native_value == pytest.approx(700.240)
        coordinator.async_set_updated_data({EPC: 700_300})
        assert entity.native_value == pytest.approx(700.300)
    finally:
        await hass.async_stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("wire", [RINNAI_GAS_METER], indirect=True)
async def test_other_gas_meter_uses_standard_sensor(
    fake_hass, monkeypatch, make_connector, wire
):
    hass = await prepare_registries(fake_hass)
    entity, coordinator = await make_meter(
        monkeypatch, make_connector, 700_000, "Other"
    )
    assert type(entity) is sensor.EchonetSensor
    assert entity.native_value == 700
    coordinator.async_set_updated_data({EPC: 0})
    assert entity.native_value == 0


class StubRecorder:
    """The two Recorder members that the backfill path uses."""

    def __init__(self, hass, db_ready=True, db_ready_error=None):
        self.async_db_ready = hass.loop.create_future()
        if db_ready_error is not None:
            self.async_db_ready.set_exception(db_ready_error)
        else:
            self.async_db_ready.set_result(db_ready)
        self.jobs = 0

    async def async_add_executor_job(self, target, *args):
        self.jobs += 1
        return target(*args)


def stub_recorder(
    monkeypatch,
    hass,
    *,
    metadata=None,
    short_term=None,
    long_term=None,
    db_ready=True,
    db_ready_error=None,
    instance_error=None,
    error=None,
):
    """Serve the given statistics to _async_get_recorded_liters."""
    hass.config.components.add("recorder")
    instance = StubRecorder(hass, db_ready, db_ready_error)

    def get_instance(_hass):
        if instance_error is not None:
            raise instance_error
        return instance

    monkeypatch.setattr(recorder, "get_instance", get_instance)

    def get_metadata(_hass, *, statistic_ids):
        assert statistic_ids == {ENTITY_ID}
        if error is not None:
            raise error
        return {} if metadata is None else {ENTITY_ID: (1, metadata)}

    def last_rows(state):
        def get_statistics(_hass, number_of_stats, statistic_id, convert_units, types):
            assert (number_of_stats, statistic_id, convert_units, types) == (
                1,
                ENTITY_ID,
                False,
                {"state"},
            )
            return {} if state is None else {statistic_id: [{"state": state}]}

        return get_statistics

    monkeypatch.setattr(statistics, "get_metadata", get_metadata)
    monkeypatch.setattr(
        statistics, "get_last_short_term_statistics", last_rows(short_term)
    )
    monkeypatch.setattr(statistics, "get_last_statistics", last_rows(long_term))
    return instance


def meter_metadata(unit=UnitOfVolume.CUBIC_METERS, has_sum=True):
    return {"has_sum": has_sum, "unit_of_measurement": unit}


@pytest.mark.asyncio
@pytest.mark.parametrize("wire", [RINNAI_GAS_METER], indirect=True)
async def test_upgrade_uses_recorded_meter_reading(
    fake_hass, monkeypatch, make_connector, wire
):
    hass = await prepare_registries(fake_hass)
    instance = stub_recorder(
        monkeypatch, hass, metadata=meter_metadata(), short_term=700.0
    )
    entity, coordinator = await make_meter(monkeypatch, make_connector, 0)
    assert instance.jobs == 1
    assert entity.native_value == 700

    coordinator.async_set_updated_data({EPC: 700_240})
    assert entity.native_value == pytest.approx(700.240)


@pytest.mark.asyncio
@pytest.mark.parametrize("wire", [RINNAI_GAS_METER], indirect=True)
async def test_upgrade_falls_back_to_long_term_statistics(
    fake_hass, monkeypatch, make_connector, wire
):
    hass = await prepare_registries(fake_hass)
    stub_recorder(
        monkeypatch,
        hass,
        metadata=meter_metadata(UnitOfVolume.LITERS),
        long_term=700_000.0,
    )
    entity, coordinator = await make_meter(monkeypatch, make_connector, 0)
    assert entity.native_value == 700

    coordinator.async_set_updated_data({EPC: 700_240})
    assert entity.native_value == pytest.approx(700.240)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "recorded",
    [
        pytest.param({}, id="no-metadata"),
        pytest.param(
            {"metadata": meter_metadata(has_sum=False), "short_term": 700.0},
            id="no-sum",
        ),
        pytest.param(
            {"metadata": meter_metadata("kWh"), "short_term": 700.0},
            id="not-a-volume",
        ),
        pytest.param({"metadata": meter_metadata()}, id="no-rows"),
        pytest.param(
            {"metadata": meter_metadata(), "short_term": -1.0, "long_term": 1e6},
            id="out-of-range",
        ),
        pytest.param(
            {"metadata": meter_metadata(), "short_term": 700.0, "db_ready": False},
            id="database-not-ready",
        ),
        pytest.param({"error": SQLAlchemyError("locked")}, id="database-error"),
        pytest.param({"error": RuntimeError("boom")}, id="non-db-error"),
        pytest.param({"instance_error": RuntimeError("boom")}, id="instance-error"),
        pytest.param({"db_ready_error": RuntimeError("boom")}, id="db-ready-error"),
    ],
)
@pytest.mark.parametrize("wire", [RINNAI_GAS_METER], indirect=True)
async def test_unusable_recorder_history_keeps_first_reading(
    fake_hass, monkeypatch, make_connector, wire, recorded
):
    hass = await prepare_registries(fake_hass)
    stub_recorder(monkeypatch, hass, **recorded)
    entity, _coordinator = await make_meter(monkeypatch, make_connector, 240)
    assert entity.native_value == pytest.approx(0.240)


@pytest.mark.asyncio
@pytest.mark.parametrize("wire", [RINNAI_GAS_METER], indirect=True)
async def test_restored_reading_takes_precedence_over_recorder(
    fake_hass, tmp_path, monkeypatch, make_connector, wire
):
    hass = await prepare_registries(fake_hass)
    entity, coordinator = await make_meter(monkeypatch, make_connector, 700_000)
    coordinator.async_set_update_error(UpdateFailed("offline"))
    await restore_state.async_get(hass).async_dump_states()

    # Sequential restart: stop phase 1 before phase 2 starts (the no-op
    # safety note lives in test_real_reset_and_restore_from_disk).
    await fake_hass.async_stop()
    hass = HomeAssistant(str(tmp_path))
    await prepare_registries(hass)
    try:
        await restore_state.async_get(hass).async_load()
        instance = stub_recorder(
            monkeypatch, hass, metadata=meter_metadata(), short_term=900.0
        )
        entity, _coordinator = await make_meter(
            monkeypatch, make_connector, 0, hass=hass
        )
        assert instance.jobs == 0
        assert entity.native_value == 700
    finally:
        await hass.async_stop()


def test_reset_increase_limit_is_inclusive():
    limit = sensor.MAX_GAS_RESET_DELTA_LITERS
    reading = sensor.RinnaiGasReading(700_000, 700_000, 700_000, 700_000)
    reading = reading.advance(0)
    assert reading.total == 700_000

    reading = reading.advance(limit)
    assert reading.total == 700_000 + limit

    reading = reading.advance(2 * limit + 1)
    assert (reading.previous, reading.total) == (2 * limit + 1, 700_000 + limit)

    reading = reading.advance(2 * limit + 2)
    assert reading.total == 700_000 + limit + 1
