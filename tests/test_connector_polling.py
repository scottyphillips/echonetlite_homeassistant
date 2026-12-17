"""Proposal 003: ECHONETConnector polling test suite.

Covers the coordinator's failure paths — batch timeouts, singleton retry,
MPC batch-size backoff, activity-based availability, STATMAP pruning and
reconciliation, push-merge safety — through proposal 001's Wire loopback
where a real frame path exists, and at unit level (stubbed
``_instance.update``) where the proposal directs it: T3 (busy gate),
T5 (truncation), T6 (activity), T8 (merge).

Baseline: master ``1a49a3a`` (post-004). The proposal's line references
drifted with that merge; docstrings cite the actual lines at this
baseline. pychonet semantics verified while writing these tests (2.8.2;
pychonet line refs refreshed for 2.8.3 at the uplift, proposal 012):

* ``EchonetInstance.update()`` RAISES ``TimeoutError`` when
  ``echonetMessage`` returns False (EchonetInstance.py:291-293), so NAKed
  or dropped batches reach ``poll_pychonet`` through its TimeoutError
  catch (connectors.py:805-817), not the ``is False`` branch — both log
  the same "skipping batch" warning.
* ``update()`` returns a cached-state dict for multi-EPC batches and the
  bare decoded value for single-EPC batches (EchonetInstance.py:298-299);
  a bare ``None`` only comes from a single EPC that yielded no value, so
  the batch loop's ``is None``/``is False`` branches are defensive at
  unit level. T3/T4 pin the connector-side contract per proposal 003
  decision 3; proposal 007 F2 corrected the cause attribution the
  original "queue busy" wording got wrong.
* pychonet's reply-wait loop is tick-based (``range(message_timeout)`` x
  ``asyncio.sleep(0.1)``, echonetapiclient.py:422-441) — no
  ``time.monotonic`` deadlines — so tests control elapsed time through
  connector state (``_last_statmap_reconcile``) and a patched
  ``api.last_activity`` rather than monkeypatching the clock. The
  connector's own inter-batch backoff sleeps (connectors.py:801) are
  expected and kept; only Wire-dropped requests are kept short via
  ``api.configure(message_timeout=3)`` (proposal decision 2).

Findings from the PR #289 review were originally reported in the PR body
(no production changes then, per the review note) and have since landed
via proposal 007: F1 removed ``poll_pychonet``'s dead ``best_effort``
parameter and its misleading docs; F2 corrected the batch loop's
``is None``/``is False`` cause attribution and the "queue busy" log
wording; F3 replaced the MPC formula so the new batch size is the
(floored) demonstrated capacity. Proposal 007 F4 added the targeted-poll
verification guards in the F4 section below.
"""

import asyncio
import logging
import time
from types import SimpleNamespace

import pytest
import pytest_asyncio
from homeassistant.helpers.update_coordinator import UpdateFailed
from pychonet.echonetapiclient import EchonetMaxOpcError
from pychonet.HomeAirConditioner import ENL_AIR_VERT, ENL_FANSPEED, ENL_HVAC_MODE
from pychonet.lib.functions import decodeEchonetMsg

from custom_components.echonetlite import connectors
from custom_components.echonetlite.connectors import (
    ACTIVITY_TIMEOUT,
    STATMAP_RECONCILE_INTERVAL,
    DeviceTimeoutError,
)
from custom_components.echonetlite.const import (
    CONF_BATCH_SIZE_MAX,
    CONF_FORCE_POLLING,
)

LOGGER = "custom_components.echonetlite.connectors"


@pytest.fixture(autouse=True)
def _isolate_host_semaphores():
    """``connectors._host_semaphores`` is module-global and keyed by host,
    so it survives across tests. Snapshot and restore around each test so
    an injected counting semaphore can never leak into the next test."""
    saved = connectors._host_semaphores.copy()
    yield
    connectors._host_semaphores.clear()
    connectors._host_semaphores.update(saved)


class _OneShotDrop:
    """``drop_batches`` stand-in that drops only the first polled request.

    ``Wire._intersects`` (helpers.py:104-105) iterates the drop list once
    per incoming frame. This iterable yields its batches exactly once — on
    the first frame — then behaves as empty, so attempt 1 of T4's
    singleton times out while attempt 2 gets a response. The test arranges
    for the first frame after setup to be the singleton request
    (``batches_override=[]``), making "first iteration" unambiguous.
    """

    def __init__(self, batches):
        self._batches = [list(batch) for batch in batches]
        self._armed = True

    def __iter__(self):
        if not self._armed:
            return iter([])
        self._armed = False
        return iter(self._batches)


def _stub_poll(connector, first_result, later_result):
    """Replace ``_instance.update``: the first call yields ``first_result``
    (raised when it is an Exception instance), later calls yield
    ``later_result`` the same way. Returns the list of requested EPC
    lists, for call-count assertions."""
    calls = []

    async def fake_update(epc_list, no_request=False):
        calls.append(list(epc_list))
        result = first_result if len(calls) == 1 else later_result
        if isinstance(result, Exception):
            raise result
        return result

    connector._instance.update = fake_update
    return calls


@pytest_asyncio.fixture
async def mpc_connector(fake_hass, make_connector):
    """Connector for the MPC tests (T5): reconcile clock parked so the
    retry path is not followed by a reconciliation poll, and
    ``config_entries`` stubbed with a recorder — a bare HomeAssistant has
    ``config_entries = None`` (core.py:452 class attribute), which would
    send the connector's persistence call into the catch-all. Returns
    ``(connector, recorded_updates)``."""
    connector = make_connector()
    await connector.startup()
    connector._last_statmap_reconcile = time.monotonic()
    updates = []
    fake_hass.config_entries = SimpleNamespace(
        async_update_entry=lambda entry, **kw: updates.append((entry, kw))
    )
    return connector, updates


@pytest_asyncio.fixture
async def activity_connector(wire, make_connector):
    """Connector for the availability tests (T6): seeded cache, all-NAK
    wire so every ``_async_update_data`` call reaches the
    DeviceTimeoutError activity gate (connectors.py:546-576).
    ``last_activity`` is patched per test — the Wire cannot produce
    "never" because any received packet (a NAK included) sets pychonet's
    ``_last_activity`` (echonetapiclient.py:83)."""
    connector = make_connector()
    await connector.startup()
    connector.data = {0x80: b"\x30", 0xA0: b"\x41"}
    wire.nack = True
    return connector


# ---------------------------------------------------------------- T1 ----


@pytest.mark.asyncio
async def test_t1_partial_batch_nak_serves_the_rest(wire, make_connector, caplog):
    """Three batches; Wire NAKs only the middle one. The other batches'
    EPCs are returned, no DeviceTimeoutError (only an all-batches failure
    raises, connectors.py:863-866), and the timed-out batch is logged as
    skipped (:811-817 via the TimeoutError catch, summary :850-856).

    Batch-selection constraint (proposal 003 T1, helpers.py:120-126):
    the NAKed batch must contain only data EPCs — pychonet's receiver
    never counts failures for map EPCs (0x9D/0x9E/0x9F) or identity EPCs
    (0x83/0x8A/0x8C), so a NAK on a mixed batch can be treated as
    success. 0xF2/0xF3 are class data EPCs. The single-EPC trailing batch
    also exercises the bare-value keying branch (:847-848).
    """
    connector = make_connector()
    await connector.startup()
    wire.nak_batches = [[0xF2, 0xF3]]
    caplog.set_level(logging.WARNING, logger=LOGGER)
    data = await connector.poll_pychonet(
        batches_override=[[0x80, 0xA0], [0xF2, 0xF3], [0xF1]]
    )
    assert {0x80, 0xA0, 0xF1} <= set(data)
    assert not {0xF2, 0xF3} & set(data)
    # The batch list is logged with plain %s → decimal ints (unlike the
    # singleton log, which formats with hex()).
    assert "did not respond to EPCs [242, 243] — skipping batch" in caplog.text
    assert "1 batch(es) timed out and were skipped" in caplog.text


@pytest.mark.asyncio
async def test_t1_skipped_values_stay_cached(make_connector):
    """Skipped values survive a partial poll: the normal-poll merge
    ``{**(self.data or {}), **new_data}`` (connectors.py:506) keeps
    cached entries the fresh poll did not return — here 0xF1, which a
    skipped batch would have carried. A regression to ``dict(new_data)``
    drops them and this test fails. Unit-level stub per proposal
    decision 3; reconcile clock parked so only the normal merge is
    exercised.
    """
    connector = make_connector()
    await connector.startup()
    connector._last_statmap_reconcile = time.monotonic()
    connector.data = {0xF1: b"cached"}
    _stub_poll(connector, {0x80: b"\x30"}, {0x80: b"\x30"})
    data = await connector._async_update_data()
    assert data[0xF1] == b"cached"
    assert data[0x80] == b"\x30"


# ---------------------------------------------------------------- T2 ----


@pytest.mark.parametrize("path", ["default_pruned", "include_ntf", "batches_override"])
@pytest.mark.asyncio
async def test_t2_all_batches_nakd_raises_device_timeout(wire, make_connector, path):
    """Wire NAKs everything: DeviceTimeoutError is raised, and the
    comparison at connectors.py:863 uses the *actually polled* batch list.

    CONF_BATCH_SIZE_MAX=4 gives each path a different shape: the pruned
    list is one batch, the full (include_ntf) list two, and the override
    case polls three batches while ``_update_flag_batches`` holds one —
    a regression comparing against ``_update_flag_batches`` instead of
    the polled list would not raise and this test fails. Every batch is
    data-EPC-only (0x80/0xA0/0xF1/0xF2/0xF3 all count as failures; the
    never-counted set is 0x9D/0x9E/0x9F/0x83/0x8A/0x8C — proposal 003
    T2 constraint).
    """
    connector = make_connector()
    await connector.startup()
    connector._user_options[CONF_BATCH_SIZE_MAX] = 4
    connector._make_batch_request_flags()
    assert connector._update_flag_batches == [[0xA0, 0xF1, 0xF2, 0xF3]]
    wire.nack = True
    kwargs = {
        "default_pruned": {},
        "include_ntf": {"include_ntf": True},
        "batches_override": {"batches_override": [[0xF1], [0xF2], [0xF3]]},
    }[path]
    with pytest.raises(DeviceTimeoutError):
        await connector.poll_pychonet(**kwargs)


# ---------------------------------------------------------------- T3 ----


@pytest.mark.asyncio
async def test_t3_queue_busy_none_is_cache_serve(make_connector, caplog):
    """A polled ``update()`` returning None is a silent cache-serve: the
    batch is skipped, other data is returned, no raise, debug logged
    (connectors.py:819-827 at baseline). Production reachability
    (proposal 007 F2): a bare None only comes from a single-EPC request
    whose EPC yielded no value (missing state entry, no lookup-table
    entry, or a None decoder result) — a multi-EPC batch always returns
    a dict, so this stub's 2-EPC None is a shape neither Wire nor
    production can produce.

    Unit-level stub per proposal 003 decision 3: it pins the
    connector-side contract (poll_pychonet's return-values note) rather
    than a shape pychonet can emit (verified at 2.8.2 and 2.8.3). PR finding F2.
    """
    connector = make_connector()
    calls = []

    async def fake_update(epc_list, no_request=False):
        calls.append(list(epc_list))
        return {0x80: b"\x30", 0xA0: b"\x41"} if len(calls) == 1 else None

    connector._instance.update = fake_update
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    data = await connector.poll_pychonet(batches_override=[[0x80, 0xA0], [0xF2, 0xF3]])
    assert data == {0x80: b"\x30", 0xA0: b"\x41"}
    assert calls == [[0x80, 0xA0], [0xF2, 0xF3]]
    assert "got no value for EPCs [242, 243]" in caplog.text  # decimal, %s


# ---------------------------------------------------------------- T4 ----


@pytest.mark.asyncio
async def test_t4_singleton_retry_succeeds_and_keys_under_epc(
    fake_api, wire, make_connector
):
    """Attempt 1 times out — produced by Wire's ``drop_batches`` with
    ``message_timeout=3`` so each dropped request costs ~0.3 s instead of
    the default ~20 s (proposal decision 2) — and attempt 2 succeeds: the
    value is stored under its EPC key, the explicit
    ``update_data[epc] = singleton_data`` at connectors.py:916. A
    single-EPC ``update()`` returns the bare decoded value, not a dict
    (EchonetInstance.py:289-290); a regression that loses the keying
    loses the reading entirely.
    """
    connector = make_connector()
    await connector.startup()
    fake_api.configure(message_timeout=3)
    connector._singleton_poll_epcs = [0xF2]  # no Sharp quirk marks one
    wire.drop_batches = _OneShotDrop([[0xF2]])
    # batches_override=[] isolates the singleton loop: the first frame
    # after setup is the singleton request, which _OneShotDrop drops.
    data = await connector.poll_pychonet(batches_override=[])
    expected = wire.profile.get_values(wire)[0xF2]
    assert isinstance(data[0xF2], bytes)
    assert data[0xF2] == expected  # sharp_raw passes bytes through


@pytest.mark.asyncio
async def test_t4_singleton_fails_both_attempts_serves_cache(
    fake_api, wire, make_connector, caplog
):
    """Both attempts time out: warning logged, no raise, the EPC is absent
    from the result so the coordinator merge keeps the cached value
    (connectors.py:879-911).
    """
    connector = make_connector()
    await connector.startup()
    fake_api.configure(message_timeout=3)
    connector._singleton_poll_epcs = [0xF2]
    wire.drop_batches = [[0xF2]]  # persistent: every attempt is dropped
    caplog.set_level(logging.WARNING, logger=LOGGER)
    data = await connector.poll_pychonet(batches_override=[])
    assert 0xF2 not in data
    assert "did not respond to singleton EPC 0xf2" in caplog.text


@pytest.mark.asyncio
async def test_t4_singleton_not_in_full_list_is_skipped(wire, make_connector):
    """A singleton EPC outside ``_update_flags_full_list`` is skipped
    without a request (connectors.py:873-874)."""
    connector = make_connector()
    await connector.startup()
    connector._singleton_poll_epcs = [0xF4]  # not in getmap
    assert 0xF4 not in connector._update_flags_full_list
    frames_before = len(wire.frames)
    data = await connector.poll_pychonet(batches_override=[])
    assert data == {}
    for frame in wire.frames[frames_before:]:
        request = decodeEchonetMsg(frame)
        assert all(opc["EPC"] != 0xF4 for opc in request["OPC"])


# ---------------------------------------------------------------- T5 ----


@pytest.mark.asyncio
async def test_t5_mpc_capacity_two_shrinks_to_three_at_batch_size_four(
    mpc_connector,
):
    """Capacity 2 at batch size 4: ``max(2, MIN_UPDATE_BATCH_SIZE)`` = 3
    (proposal 007 F3's formula) — the MIN floor binds, so this test does
    not discriminate the floor; its unique effect is covered by
    test_t5_mpc_min_floor_refuses_to_shrink. Under the old formula's
    ``batch_size_max - 1`` term, capacity 2 at the default 10 would have
    yielded 9, above the demonstrated capacity (PR finding F3).
    """
    connector, updates = mpc_connector
    connector._user_options[CONF_BATCH_SIZE_MAX] = 4
    connector._make_batch_request_flags()
    _stub_poll(connector, EchonetMaxOpcError(2), {0x80: b"\x30"})
    data = await connector._async_update_data()
    assert updates[-1][1]["options"] == {CONF_BATCH_SIZE_MAX: 3}
    assert connector._user_options[CONF_BATCH_SIZE_MAX] == 3
    assert data[0x80] == b"\x30"


@pytest.mark.asyncio
async def test_t5_mpc_min_floor_refuses_to_shrink(mpc_connector):
    """The MIN_UPDATE_BATCH_SIZE floor is the only thing preventing a
    shrink below 3: at batch size 3 with capacity 2, ``max(2, 3)`` = 3 >=
    3 → UpdateFailed "rejected batch even at minimum size" and nothing
    persisted (connectors.py:515-522 at baseline). Without the floor term,
    max(2, 2) = 2 would shrink below the minimum and this test fails. The
    floor binds for every capacity <= 3 regardless of the current batch
    size; PR finding F3.
    """
    connector, updates = mpc_connector
    connector._user_options[CONF_BATCH_SIZE_MAX] = 3
    connector._make_batch_request_flags()
    _stub_poll(connector, EchonetMaxOpcError(2), {0x80: b"\x30"})
    with pytest.raises(UpdateFailed, match="minimum size"):
        await connector._async_update_data()
    assert updates == []


@pytest.mark.parametrize("capacity", [0, 1, 2])
@pytest.mark.asyncio
async def test_t5_mpc_capacity_far_below_lands_at_min_floor(mpc_connector, capacity):
    """Capacity far below the default batch size 10 lands on the
    MIN_UPDATE_BATCH_SIZE floor in a single step: ``max(capacity, 3)`` = 3
    for capacities 0/1/2 (proposal 007 F3). The old formula's
    ``batch_size_max - 1`` term dominated instead — e.g. max(1, 3, 9) = 9,
    a size the device never demonstrated it can handle — and only
    converged one shrink per failed cycle. Capacity 0 covers the
    proposal's optional floor edge."""
    connector, updates = mpc_connector
    _stub_poll(connector, EchonetMaxOpcError(capacity), {0x80: b"\x30"})
    data = await connector._async_update_data()
    assert updates[-1][1]["options"] == {CONF_BATCH_SIZE_MAX: 3}
    assert data[0x80] == b"\x30"


@pytest.mark.asyncio
async def test_t5_mpc_jumps_straight_to_capacity(mpc_connector):
    """The one-step jump (proposal 007 F3): capacity 4 at the default
    batch size 10 lands on 4 in a single cycle. The old formula picked
    max(4, 3, 9) = 9 — above the demonstrated capacity — and needed four
    failed cycles to converge."""
    connector, updates = mpc_connector
    _stub_poll(connector, EchonetMaxOpcError(4), {0x80: b"\x30"})
    data = await connector._async_update_data()
    assert updates[-1][1]["options"] == {CONF_BATCH_SIZE_MAX: 4}
    assert data[0x80] == b"\x30"


@pytest.mark.parametrize("capacity", [10, 12])
@pytest.mark.asyncio
async def test_t5_mpc_capacity_not_below_current_rejects(mpc_connector, capacity):
    """Shrinking is pointless when the demonstrated capacity is not below
    what we are already sending: UpdateFailed "rejected batch even at
    minimum size" (connectors.py:519-522), nothing persisted, no retry."""
    connector, updates = mpc_connector
    calls = _stub_poll(connector, EchonetMaxOpcError(capacity), {0x80: b"\x30"})
    with pytest.raises(UpdateFailed, match="rejected batch even at minimum size"):
        await connector._async_update_data()
    assert len(calls) == 1
    assert updates == []


@pytest.mark.asyncio
async def test_t5_mpc_retry_succeeds_under_single_semaphore_acquire(
    mpc_connector, monkeypatch
):
    """Rebuild + retry happen inside the one semaphore acquisition
    (connectors.py:498-544): a counting semaphore records exactly one
    acquire and is released after the cycle; the batch flags are rebuilt
    once before the retry."""
    connector, updates = mpc_connector

    class CountingSemaphore(asyncio.Semaphore):
        def __init__(self):
            super().__init__(1)
            self.acquires = 0

        async def acquire(self):
            self.acquires += 1
            return await super().acquire()

    semaphore = CountingSemaphore()
    connectors._host_semaphores[connector._host] = semaphore
    rebuilds = []
    original = connector._make_batch_request_flags

    def rebuild():
        rebuilds.append(1)
        return original()

    monkeypatch.setattr(connector, "_make_batch_request_flags", rebuild)
    _stub_poll(connector, EchonetMaxOpcError(5), {0x80: b"\x30"})
    data = await connector._async_update_data()
    assert semaphore.acquires == 1
    assert not semaphore.locked()
    assert len(rebuilds) == 1
    assert updates[-1][1]["options"] == {CONF_BATCH_SIZE_MAX: 5}
    assert data[0x80] == b"\x30"


@pytest.mark.asyncio
async def test_t5_mpc_retry_failure_raises_update_failed(mpc_connector):
    """A retry that itself fails surfaces as UpdateFailed "Retry failed
    after MPC adjustment: …" (connectors.py:540-544)."""
    connector, updates = mpc_connector
    _stub_poll(connector, EchonetMaxOpcError(5), DeviceTimeoutError("device gone"))
    with pytest.raises(UpdateFailed, match="Retry failed after MPC adjustment"):
        await connector._async_update_data()
    assert updates[-1][1]["options"] == {CONF_BATCH_SIZE_MAX: 5}


# ---------------------------------------------------------------- T6 ----


@pytest.mark.asyncio
async def test_t6_recent_activity_serves_cached_data(
    activity_connector, monkeypatch, caplog
):
    """DeviceTimeoutError + ``last_activity`` within ACTIVITY_TIMEOUT →
    the cached ``self.data`` is served with a debug log
    (connectors.py:553-566)."""
    connector = activity_connector
    monkeypatch.setattr(
        connector._api, "last_activity", lambda host: time.monotonic() - 10
    )
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    data = await connector._async_update_data()
    assert data == {0x80: b"\x30", 0xA0: b"\x41"}
    assert "serving cached data" in caplog.text


@pytest.mark.asyncio
async def test_t6_silence_beyond_threshold_raises_offline(
    activity_connector, monkeypatch, caplog
):
    """Silence beyond ACTIVITY_TIMEOUT → UpdateFailed "Offline: …" with
    the elapsed string (connectors.py:567-576)."""
    connector = activity_connector
    monkeypatch.setattr(
        connector._api,
        "last_activity",
        lambda host: time.monotonic() - (ACTIVITY_TIMEOUT + 1),
    )
    caplog.set_level(logging.WARNING, logger=LOGGER)
    with pytest.raises(UpdateFailed, match="Offline:"):
        await connector._async_update_data()
    assert "has been silent" in caplog.text
    assert "last activity: 301s" in caplog.text


@pytest.mark.asyncio
async def test_t6_never_active_raises_offline(activity_connector, monkeypatch, caplog):
    """``last_activity`` never set → UpdateFailed "Offline: …" with the
    "never" string (connectors.py:567)."""
    connector = activity_connector
    monkeypatch.setattr(connector._api, "last_activity", lambda host: None)
    caplog.set_level(logging.WARNING, logger=LOGGER)
    with pytest.raises(UpdateFailed, match="Offline:"):
        await connector._async_update_data()
    assert "last activity: never" in caplog.text


# ---------------------------------------------------------------- T7 ----


@pytest.mark.asyncio
async def test_t7_statmap_pruned_from_normal_poll_batches(make_connector):
    """ntfmap EPCs are excluded from ``_update_flag_batches`` and batched
    separately into ``_statmap_flag_batches`` (connectors.py:1062-1112).
    Sharp exception: a verified-model air cleaner keeps 0xF3 in normal
    polling (:1068-1071)."""
    connector = make_connector()
    await connector.startup()
    normal = sum(connector._update_flag_batches, [])
    statmap = sum(connector._statmap_flag_batches, [])
    assert connector.is_sharp_air_cleaner  # FPS42Y verified via Wire model
    assert 0x80 not in normal and 0x80 in statmap
    assert 0xF3 in normal and 0xF3 not in statmap


@pytest.mark.asyncio
async def test_t7_without_verified_model_f3_is_pruned_too(make_connector):
    """The 0xF3 re-inclusion requires ``is_sharp_air_cleaner`` (a verified
    model). Without it, 0xF3 is pruned like any other ntfmap EPC."""
    connector = make_connector()
    await connector.startup()
    assert connector.is_sharp_air_cleaner
    connector._object_product_code = None  # lose the verification
    connector._make_batch_request_flags()
    normal = sum(connector._update_flag_batches, [])
    assert 0xF3 not in normal
    assert connector._statmap_flag_batches == [[0x80, 0xF3]]


@pytest.mark.asyncio
async def test_t7_force_polling_disables_the_prune(make_connector):
    """CONF_FORCE_POLLING=True keeps every GETMAP EPC in normal polling
    and leaves nothing to reconcile (connectors.py:1066-1067)."""
    connector = make_connector()
    await connector.startup()
    connector._user_options[CONF_FORCE_POLLING] = True
    connector._make_batch_request_flags()
    normal = sum(connector._update_flag_batches, [])
    assert 0x80 in normal and 0xF3 in normal
    assert connector._statmap_flag_batches == []


def _epcs_requested_in(frames):
    """Every EPC present in the request frames among ``frames``."""
    return {opc["EPC"] for frame in frames for opc in decodeEchonetMsg(frame)["OPC"]}


@pytest.mark.asyncio
async def test_t7_no_reconcile_before_interval(wire, make_connector):
    """Reconciliation fires only once STATMAP_RECONCILE_INTERVAL has
    elapsed (connectors.py:625-627); a pruned EPC is otherwise never
    requested. data[0x80] is deliberately NOT asserted: a successful poll
    whose response changes pychonet's state fires the update callback
    (echonetapiclient.py:232-236), which independently merges cached ntfmap
    values into coordinator.data — the frame check is the strict contract."""
    connector = make_connector()
    await connector.startup()
    connector._last_statmap_reconcile = time.monotonic()  # just reconciled
    frames_before = len(wire.frames)
    await connector._async_update_data()
    assert 0x80 not in _epcs_requested_in(wire.frames[frames_before:])


@pytest.mark.asyncio
async def test_t7_reconcile_fires_after_interval(wire, make_connector):
    """Once the interval has elapsed, the reconciliation poll requests
    the pruned EPC and its value lands in the merged data
    (connectors.py:637-643). 0x80 decodes via EPC_SUPER_FUNCTIONS
    ([_int, DICT_30_ON_OFF]) to "on"."""
    connector = make_connector()
    await connector.startup()
    connector._last_statmap_reconcile = (
        time.monotonic() - STATMAP_RECONCILE_INTERVAL - 1
    )
    frames_before = len(wire.frames)
    data = await connector._async_update_data()
    assert 0x80 in _epcs_requested_in(wire.frames[frames_before:])
    assert data[0x80] == "on"


@pytest.mark.asyncio
async def test_t7_reconcile_failure_never_fails_the_host_cycle(
    wire, make_connector, caplog
):
    """A reconciliation poll that fails is absorbed: the host cycle
    returns the regular data, the clock still advances (``finally``,
    connectors.py:658-661 at baseline), and the next cycle does not retry
    immediately. Note: the absorption is the surrounding ``except
    Exception`` (:644-657 at baseline) — PR finding F1 removed the dead
    ``best_effort=True`` argument that an earlier version of this note
    (and the production comment) wrongly credited with the absorption."""
    connector = make_connector()
    await connector.startup()
    connector._last_statmap_reconcile = (
        time.monotonic() - STATMAP_RECONCILE_INTERVAL - 1
    )
    wire.nak_batches = [[0x80]]  # data EPC only — the NAK truly fails
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    data = await connector._async_update_data()
    assert data[0xA0] is not None  # regular poll data intact
    # data[0x80] is unasserted — the update callback may merge cached
    # ntfmap values independently of reconciliation (see T7d).
    assert "reconciliation poll failed" in caplog.text
    frames_before = len(wire.frames)
    await connector._async_update_data()
    # the clock advanced: no second reconciliation attempt immediately
    assert 0x80 not in _epcs_requested_in(wire.frames[frames_before:])


# ---------------------------------------------------------------- T8 ----


@pytest.mark.asyncio
async def test_t8_push_updates_only_ntfmap_epcs_and_notifies(
    make_connector, monkeypatch
):
    """INF merge safety (connectors.py:665-728): an INF for an ntfmap EPC
    updates only that EPC in ``coordinator.data``; None values are
    dropped so good cached data is never overwritten (:714-716);
    listeners are notified once."""
    connector = make_connector()
    connector.data = {0x80: b"\x30", 0xA0: b"\x41", 0xF3: b"\x00" * 27}
    notified = []
    monkeypatch.setattr(connector, "async_update_listeners", lambda: notified.append(1))
    pushed = b"\x20" + b"\x00" * 26

    async def fake_update(epc_list, no_request=False):
        assert no_request is True
        assert list(epc_list) == [0x80, 0xF3]
        return {0x80: None, 0xF3: pushed}

    connector._instance.update = fake_update
    await connector.async_update_callback(isPush=True)
    assert connector.data[0xF3] == pushed
    assert connector.data[0x80] == b"\x30"  # None dropped, cache kept
    assert connector.data[0xA0] == b"\x41"  # non-ntfmap untouched
    assert len(notified) == 1


@pytest.mark.asyncio
async def test_t8_scalar_raw_single_epc(make_connector, monkeypatch):
    """A single-EPC ntfmap: ``update()`` returns the bare value, keyed
    under the ntfmap EPC (connectors.py:706-710)."""
    connector = make_connector(ntfmap=[0xF3])
    connector.data = {0xF3: b"\x00" * 27}
    notified = []
    monkeypatch.setattr(connector, "async_update_listeners", lambda: notified.append(1))
    pushed = b"\x20" + b"\x00" * 26

    async def fake_update(epc_list, no_request=False):
        return pushed  # scalar raw, not a dict

    connector._instance.update = fake_update
    await connector.async_update_callback(isPush=True)
    assert connector.data[0xF3] == pushed
    assert len(notified) == 1


@pytest.mark.asyncio
async def test_t8_all_none_push_is_a_noop(make_connector, monkeypatch):
    """Every pushed value None → nothing merged, no listener call
    (connectors.py:716-719)."""
    connector = make_connector()
    connector.data = {0x80: b"\x30", 0xF3: b"\x00" * 27}
    notified = []
    monkeypatch.setattr(connector, "async_update_listeners", lambda: notified.append(1))

    async def fake_update(epc_list, no_request=False):
        return {0x80: None, 0xF3: None}

    connector._instance.update = fake_update
    await connector.async_update_callback(isPush=True)
    assert connector.data == {0x80: b"\x30", 0xF3: b"\x00" * 27}
    assert notified == []


@pytest.mark.asyncio
async def test_t8_empty_ntfmap_is_a_noop(make_connector, monkeypatch):
    """Empty ntfmap → early return before any state read
    (connectors.py:679-681)."""
    connector = make_connector(ntfmap=[])
    touched = []

    async def fake_update(epc_list, no_request=False):
        touched.append("update")
        return {0x80: b"\x30"}

    connector._instance.update = fake_update
    monkeypatch.setattr(
        connector, "async_update_listeners", lambda: touched.append("listeners")
    )
    await connector.async_update_callback(isPush=True)
    assert touched == []


# ---------------------------------------------------------------- F4 ----


async def _run_verification(connector, monkeypatch, epcs, error):
    """Run ``async_set_and_verify`` with ``_instance.update`` stubbed to
    raise ``error``, and await the background verify() task.

    The task is captured through ``hass.async_create_task`` so awaiting it
    re-raises any escape: pre-fix, ``poll_pychonet_specific``'s bare
    ``update()`` lets TimeoutError / EchonetMaxOpcError propagate through
    verify() as an unhandled task exception (proposal 007 F4)."""

    async def boom(epc_list, no_request=False):
        raise error

    connector._instance.update = boom
    created = []

    def capture(coro):
        task = asyncio.ensure_future(coro)
        created.append(task)
        return task

    monkeypatch.setattr(connector.hass, "async_create_task", capture)

    async def set_coro():
        return None

    await connector.async_set_and_verify(epcs, set_coro())
    (task,) = created
    await task


@pytest.mark.asyncio
async def test_f4_verification_timeout_degrades_gracefully(
    make_connector, monkeypatch, caplog
):
    """A genuine device timeout during post-set verification (update()
    raises TimeoutError — it never returns False) must not escape the
    background task: the "Targeted poll failed" warning fires, poll returns
    {} so verify()'s ``if confirmed:`` skips the merge, and self.data /
    listeners are untouched (proposal 007 F4 escape shape 1). Unit-level
    stub per the proposal's test impact."""
    connector = make_connector()
    connector.data = {0x80: b"\x30", 0xA0: b"\x41"}
    notified = []
    monkeypatch.setattr(connector, "async_update_listeners", lambda: notified.append(1))
    caplog.set_level(logging.WARNING, logger=LOGGER)
    await _run_verification(
        connector,
        monkeypatch,
        [0x80, 0xB0],
        TimeoutError("Pychonet UDP request timeout."),
    )
    assert "Targeted poll failed for EPCs [128, 176]" in caplog.text
    assert connector.data == {0x80: b"\x30", 0xA0: b"\x41"}
    assert notified == []


@pytest.mark.asyncio
async def test_f4_verification_max_opc_degrades_gracefully(
    make_connector, monkeypatch, caplog
):
    """A truncated verification (device rejects the batch size → update()
    raises EchonetMaxOpcError, e.g. climate's dual-EPC [0x80, 0xB0] checks)
    escapes the background task the same way as a timeout. Same graceful
    contract: warning, no raise, data and listeners untouched. No batch-size
    adjustment here — MPC belongs to the regular poll path (proposal 007
    F4 escape shape 2)."""
    connector = make_connector()
    connector.data = {0x80: b"\x30", 0xA0: b"\x41"}
    notified = []
    monkeypatch.setattr(connector, "async_update_listeners", lambda: notified.append(1))
    caplog.set_level(logging.WARNING, logger=LOGGER)
    await _run_verification(connector, monkeypatch, [0x80, 0xB0], EchonetMaxOpcError(1))
    assert "Targeted poll failed for EPCs [128, 176]" in caplog.text
    assert connector.data == {0x80: b"\x30", 0xA0: b"\x41"}
    assert notified == []


# ---------------------------------------------------------------- F1 ----


@pytest.mark.asyncio
async def test_f1_setup_data_fetch_raises_on_all_nak_host(wire, make_connector):
    """F1's optional pin: the setup fetch shares poll_pychonet's
    unconditional all-batches DeviceTimeoutError raise, and setup has no
    absorption — an all-NAK host fails entity setup loudly instead of
    completing with empty data. The removed dead ``best_effort=True``
    argument never changed this behaviour (no decision path read it);
    this test pins the fail-loud contract the rewritten docstring claims.
    """
    connector = make_connector()
    await connector.startup()
    wire.nack = True
    with pytest.raises(DeviceTimeoutError):
        await connector.async_setup_data_fetch()


# --------------------------------------------------------------- 016 F3 ----


def _make_hvac_connector(make_connector):
    """An HVAC-class connector over the (unused-by-startup) default Wire.

    startup() does no wire I/O for this class — _discover_sharp_model
    early-returns for anything but 0x01/0x35 — so the Sharp default
    profile never answers; the same construction test_climate_traits's
    make_climate exercises with a full poll on top."""
    return make_connector(
        eojgc=0x01,
        eojcc=0x30,
        manufacturer="Mitsubishi Electric",
        host_product_code="MR-COIL",
        ntfmap=[],
        getmap=[0x80, 0x8C, 0xB0],
        setmap=[0x80, 0xB0],
    )


@pytest.mark.asyncio
async def test_f3_startup_other_mode_survives(make_connector):
    """016 F3 startup half: the USER_OPTIONS application loop must not
    coerce the scalar 'other_mode' option to False — the 'scalar' marker
    routes it through HVAC_MODE_OPTIONS validation (016 §2). List
    options keep the non-empty-list-or-False rule (regression pin).
    Red pre-fix: startup stored False for every non-list value."""
    connector = _make_hvac_connector(make_connector)
    connector._entry.options = {
        "other_mode": "as_idle",
        "fan_settings": ["low"],
        "swing_vert": [],
    }
    await connector.startup()
    assert connector._user_options[ENL_HVAC_MODE] == "as_idle"
    assert connector._user_options[ENL_FANSPEED] == ["low"]  # list unchanged
    assert connector._user_options[ENL_AIR_VERT] is False  # empty list -> False


@pytest.mark.asyncio
async def test_f3_startup_unknown_scalar_coerces_to_false(make_connector):
    """016 F3: an invalid scalar (hand-edited entry, legacy value) falls
    back to False — today's coercion behaviour, now validated against
    HVAC_MODE_OPTIONS instead of shape-inferred. Passes pre-fix too;
    it pins the preserved fallback."""
    connector = _make_hvac_connector(make_connector)
    connector._entry.options = {"other_mode": "bogus"}
    await connector.startup()
    assert connector._user_options[ENL_HVAC_MODE] is False
