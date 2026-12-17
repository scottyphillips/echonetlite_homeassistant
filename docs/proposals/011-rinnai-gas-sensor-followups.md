# 011 — Rinnai gas sensor (PR #281) follow-up findings

> **Status:** Proposed (rev. 3 — PR #298 review round: F2's catch extended to the whole backfill and raised to warning (F2 §Review round); the two-phase disk tests stop phase 1 before phase 2 starts (F3 §Test impact). rev. 2 — F3's migration scoped after the maintainer follow-up: design added, recommendation flips to the scoped refactor, option A kept as fallback. F1/F4 unchanged.)
> **Created:** 2026-12-17
> **Source:** Review of PR #281 (leonunix, "Fix Rinnai gas usage spikes after reconnect"), merged as `53aa1e7` on 2026-12-17 at the maintainer's direction. The PR landed **without a prior proposal doc** — a deviation from the proposal-first rule, recorded here so the index stays accurate. The review hand-verified the `advance()` state machine against both scenarios, checked the pychonet side (`GasMeter` 0xE0 → `_int`; manufacturer 0x000059 → `"Rinnai"`, `pychonet/lib/const.py:146`) and the HA recorder/statistics API usage against the installed core (2026.12.2), and ran the full suite at the merge baseline. The items below are the residual findings.
> **Baseline:** master `53aa1e7` — suite 358 passed / 1 skipped (`.venv/bin/python -m pytest tests -q`, ~101 s). The merge tree is byte-identical to the reviewed PR head `2c9778e` (`git diff 2c9778e 53aa1e7` is empty). pychonet 2.8.2 and HA 2026.12.2 in the Python 3.14 venv (pins: `requirements-dev.txt`, `manifest.json`).
> **Related:** [007](archive/007-connector-polling-findings.md) (findings-proposal structure), [008](archive/008-sensor-value-pipeline-tests.md) (the value pipeline `RinnaiGasSensor` bypasses).

Three findings and one record-only note. The items are independent (the 002 pattern). Each section gives severity, the verified problem with line references and a reproduce command, options with a recommendation, and the test impact. All line references were verified at the baseline commit.

## F1 — `RinnaiGasSensor` ignores the `CONF_MULTIPLIER` attribute and hard-codes the liter→m³ divisor

**Severity:** divergence risk. No runtime effect today — the attribute value (0.001) and the hard-coded divisor (1000) agree.

### Problem (sensor.py:260-270, 621-625; const.py:961-968)

The setup branch passes the op-code's attribute dict — `ENL_OP_CODES[0x02][0x82][0xE0]`, which carries `CONF_MULTIPLIER: 0.001` (const.py:966) — to `RinnaiGasSensor` (sensor.py:267). But `EchonetSensor.__init__` never reads `CONF_MULTIPLIER` (it consumes CONF_ICON/CONF_TYPE/CONF_STATE_CLASS/CONF_UNIT_OF_MEASUREMENT/CONF_DISABLED_DEFAULT, sensor.py:459-487); only `MultiplierProcessor` (:139-140) applies it, and `RinnaiGasSensor.native_value` (:621-625) bypasses the pipeline entirely and hard-codes `total / 1_000` (:624). Reproduce the two sources of truth:

```
$ grep -n "CONF_MULTIPLIER: 0.001" custom_components/echonetlite/const.py | sed -n '2p'
966:                CONF_MULTIPLIER: 0.001,
$ grep -n "/ 1_000" custom_components/echonetlite/sensor.py
624:            return self._reading.total / 1_000
```

If the const.py multiplier is ever edited (a device variant reporting in different units, for instance), the standard path follows the attribute and the Rinnai path silently does not — the sensor would publish the wrong scale with no error. The union with `ENL_SUPER_CODES` cannot shadow 0xE0 (the super codes are 0x80-0x97), so the attribute is guaranteed present at the gated call site.

### Options

- **A (recommended) — derive the divisor from the attribute, once.** Add an `__init__` to `RinnaiGasSensor` (the class currently has none) that calls `super().__init__(...)` and then computes `self._divisor = round(1 / self._sensor_attributes[CONF_MULTIPLIER])`; `native_value` divides by it. Verified in the venv: `1/0.001 == 1000.0` exactly (`.venv/bin/python -c "print(1/0.001 == 1000)"` → `True`), so the derived divisor is identical to the hard-coded one today — behaviour-neutral, the 14 existing tests pass unchanged. Direct indexing (not `.get`) keeps a const.py regression loud.
- **B — strip `CONF_MULTIPLIER` from the attributes passed at the call site**, comment the hard-coded divisor, and add a guard test pinning `ENL_OP_CODES[0x02][0x82][0xE0][CONF_MULTIPLIER]` against the divisor. The guard catches future edits, but the two sources of truth remain.
- **C — do nothing;** the record here is the mitigation. Rejected: the divergence is silent.

### Test impact

None required (behaviour-neutral today). When it lands, the existing suite is the regression net: `test_reconnect_does_not_add_lifetime_total` (tests/test_rinnai_gas.py:99-118) pins 700_000 → 700 and 700_240 → 700.240, which would fail if the derived divisor were wrong.

## F2 — Recorder backfill: the catch is too narrow, so a non-DB exception loses the entity outright

**Severity:** robustness. Rare trigger, outsized impact; the fix is one line. → test-first.

### Problem (sensor.py:631-640, 642-679; entity_platform.py verified against 2026.12.2)

`_async_get_recorded_liters` catches only `SQLAlchemyError` (:677-679). Any other exception — an `AttributeError` if a future HA core refactors `Recorder.async_db_ready` (:652) or the statistics getters, or an unexpected failure inside `get_metadata` — propagates out of `async_added_to_hass` (:631-640).

Verified against the installed HA 2026.12.2 (`homeassistant/helpers/entity_platform.py`): `_async_add_entity` rolls the partially-added entity back and **re-raises** (:957-976), and `_async_add_entities` catches per entity, logs "Error adding entity", and continues with the rest (:708-736). Net effect: the gas sensor entity is **lost for that setup** — not a baseline miss — while sibling entities are still added. The backfill is best-effort by design: every already-caught failure path degrades to "baseline = first reading" (pinned by `test_unusable_recorder_history_keeps_first_reading`, tests/test_rinnai_gas.py:252-286, including the `SQLAlchemyError` parameter at :274), so entity loss is strictly worse than the failures already absorbed.

Secondary note (no action proposed): `await recorder.async_db_ready` (:652) runs inside `async_added_to_hass`, so entity addition waits for the recorder DB; the platform's add timeout (:737-742) absorbs a hang. Acceptable for a setup-path backfill.

### Options

- **A (recommended) — broaden the catch to `Exception`** (keep the debug log with `exc_info=True`, :678). Every backfill failure then degrades to the first-reading baseline, consistent with the other unusable-history paths.
- **B — catch `SQLAlchemyError` plus the specific API-surface errors** (`AttributeError`, `TypeError`). Narrower guessing about future refactors; the general escape stays open. Rejected.
- **C — do nothing;** the record here is the mitigation. Rejected: the failure mode (entity loss) outweighs the one-line cost.

### Review round (PR #298)

The implementation review refined option A twice (verified in the Python 3.14 venv, HA 2026.12.2, on the review-round tree — branch head `1c8aae4` merged with master `9d78631`):

- **Catch scope.** The first cut caught only the executor-job call, leaving `get_instance(self.hass)` and `await recorder.async_db_ready` above the `try` — an error from either still dropped the entity, contradicting the fix's own "any failure" comment. Both lines now sit inside the `try`, so the comment and the code agree. Guarded test-first: two parameters added to `test_unusable_recorder_history_keeps_first_reading` — `instance-error` (the patched `get_instance` raises `RuntimeError("boom")`) and `db-ready-error` (the stub's `async_db_ready` future is pre-set with the exception) — shown failing before the move (`.venv/bin/python -m pytest tests/test_rinnai_gas.py -q -k 'instance-error or db-ready-error'` → 2 failed, `RuntimeError` escaping `add_to_platform_finish`) and green after (whole file: 17 passed).
- **Log level.** Raised from `debug` to `warning`, keeping `exc_info=True` — this overrides option A's "keep the debug log". The broadened catch also swallows programming bugs, and a failed backfill can leave the meter with the wrong baseline; that must stay findable in the log. No test asserts the level (no `caplog` in the file).

### Test impact (test-first)

One parameter added to `test_unusable_recorder_history_keeps_first_reading`: `{"error": RuntimeError("boom")}` — the stub raises it from `get_metadata` (tests/test_rinnai_gas.py:186-190). Shown failing before the fix: the exception escapes `make_meter`'s `add_to_platform_finish` and the test errors; after broadening the catch it passes with the baseline = first reading (0.240). The existing `SQLAlchemyError` parameter keeps pinning the caught shape.

## F3 — `tests/test_rinnai_gas.py` departs from the shared-fixture convention

**Severity:** maintainability/consistency. No runtime effect.

### Problem (tests/test_rinnai_gas.py:27-95, 158-209; tests/conftest.py:50-86; AGENTS.md)

AGENTS.md describes `tests/` as the offline suite driven by the shared conftest fixtures (`wire` conftest.py:50-55, `fake_hass` :60-61, `fake_api` :77-78, `make_connector` :85-86) and the fake Wire UDP server that speaks real ECHONET Lite frames. This file instead bootstraps its own `HomeAssistant` plus registries (`start_hass` :27-42), grafts attributes onto a bare `DataUpdateCoordinator` (`make_meter` :45-65), and stubs Recorder (`StubRecorder` :158-169, `stub_recorder` :171-209) — it never goes through `ECHONETConnector` or Wire.

The departure is deliberate, and the maintainer's review comment on the PR endorsed the real-machinery approach (real `EntityPlatform`, real `restore_state` dump/load to disk). Two costs remain: (1) the exception to the fixture convention lives only in the PR conversation, not in the repo; (2) `make_meter`'s grafted attributes can drift silently from the real `ECHONETConnector` surface — a connector attribute rename breaks this file at runtime, not at fixture-construction time. The file is also the only test module that constructs `HomeAssistant(...)` directly (`tests/test_rinnai_gas.py:33`; verified: `grep -rn "HomeAssistant(" tests/ | grep -v conftest.py`) — the autouse `_frame_helper_setup` (`tests/conftest.py:68-74`) already hands every test the shared `fake_hass` (`:60-65`), so each test calling `start_hass(tmp_path)` runs a second HA instance on the same `tmp_path` as the shared one. It works today (the suite is green), but it duplicates the instance and couples the two through the shared storage path.

### Scoped refactor design (rev 2 — added after the maintainer follow-up)

Rev 1 rejected option B as "substantial rework" without scoping it. Specified concretely, the migration is smaller: the *construction* side aligns with the existing fixtures in ~60 changed lines; the *lifecycle* bootstrap stays local (no shared counterpart exists — step 4). Everything below was verified at the baseline commit.

**1. Device half → Wire + `make_connector` (the main win).** Add `RinnaiGasMeter(DeviceProfile)` to `tests/helpers.py` (~15 lines, the `SharpAirCleaner` pattern): `init_device` sets `wire.liters`; `get_values` returns `{0xE0: wire.liters.to_bytes(4, "big")}`; `apply_set` raises (no SET in these paths). Rebuild `make_meter` on the conftest-sanctioned pattern — indirect `wire` parametrisation (`tests/conftest.py:52-57`, `:93-96`: "exactly one path to a Wire") — plus `make_connector(eojgc=2, eojcc=0x82, manufacturer="Rinnai", ntfmap=[], getmap=[0xE0], setmap=[], uidi="test-meter")` and `await connector.startup()`. Verified:

- pychonet's `Factory` maps `"0x02-0x82"` → `GasMeter` (`pychonet/__init__.py:118`) and `GasMeter.EPC_FUNCTIONS` decodes 0xE0 via `_int` (`pychonet/GasMeter.py:12-14`) — a Wire-driven reading travels the real encoder/decoder path.
- `_make_update_flags_full_list()` filters super codes by getmap membership (`custom_components/echonetlite/connectors.py:1048-1051`), so `getmap=[0xE0]` yields exactly `[0xE0]` — the same list `make_meter` grafts today.
- `startup()` is safe for this profile: `_discover_sharp_model` early-returns for non-Sharp (`connectors.py:371-372`); `_load_quirk` builds `quirks/Rinnai/all/0282.py` (`:1217-1225`), which does not exist (the quirks tree holds Nichicon/Panasonic/Sharp only) → skipped at the `os.path.isfile` check (`:1227`); `make_connector`'s config already carries `options={}` (`conftest.py:151`).
- The STATMAP reconcile cannot poll past the profile: `_maybe_reconcile_statmap` returns at `:628-629` when `_statmap_flag_batches` is empty, and an empty `ntfmap` keeps it empty.
- `uidi="test-meter"` keeps the `unique_id` assertion as-is; every other assertion is entity-state and survives unchanged.

**2. Reading feed — two variants.**

- **(a) Injection (recommended):** keep `connector.async_set_updated_data({0xE0: v})` and `async_set_update_error(UpdateFailed(...))` — now real methods on the real connector. Deterministic; the tests stay focused on the sensor state machine.
- **(b) Full Wire drive:** set `wire.liters = v`, then `await connector.async_refresh()` (refresh notifies listeners like a real poll; 003's direct `_async_update_data()` calls — `tests/test_connector_polling.py:201` — are for data-dict assertions only). The offline step via `wire.drop_batches = [[0xE0]]` + `fake_api.configure(message_timeout=3)` (003 decision 2; `tests/helpers.py:112-115` warns the 20 s default burns ~20 s per drop). Most faithful to the suite, but couples the state-machine tests to batching/timeout semantics (AGENTS.md trap #1 — safe here: the batch is the single data EPC 0xE0) and adds async timing.
- Middle ground: one Wire round-trip for the first reading (proves the real stack end to end), injection for the rest.

**3. hass half — reuse `fake_hass`.** Request the autouse-provided `fake_hass` instead of constructing a second instance, and keep only the registry/config-entries bootstrap local — the body of `start_hass` minus the `HomeAssistant(...)` construction. `tests/test_connector_polling.py:133` already extends `fake_hass` locally the same way (`fake_hass.config_entries = ...`). This removes the double-instance situation from the Problem section. The two-phase disk tests (`test_real_reset_and_restore_from_disk`, `test_restored_reading_takes_precedence_over_recorder`) still need a second sequential `HomeAssistant(str(tmp_path))` for phase 2 — `fake_hass` is per-test.

**4. What stays local, and why.** The `EntityPlatform`/registry/restore_state bootstrap and the Recorder stubs have no shared counterpart — no other test drives the platform lifecycle (008's S5 and 010's B1–B3 deliberately use unbound stubs to avoid it), and the stubs are file-specific; `test_sharp_fps42y.py:50-56` likewise keeps device-specific scaffolding in the test file. Promote to conftest only if a second lifecycle test appears.

Effort: ~60 changed lines (`tests/helpers.py` profile + `make_meter`/`start_hass` rework); all 14 tests preserved.

### Options (rev 2)

- **A — record the exception, do not migrate** (rev-1 recommendation). Still the cheapest path: a short note (the AGENTS.md testing section, or a module-docstring paragraph in the test file) stating that `test_rinnai_gas.py` intentionally bypasses the Wire/connector fixtures because it pins the entity-platform + restore_state lifecycle end-to-end. The grafting/drift risk remains.
- **B — the scoped refactor above (now recommended).** Removes the drift risk, exercises the real construction path (Factory, `ENL_OP_CODES`, update flags, the `_enl_op_codes | _enl_super_codes` union), and honours the "exactly one path to a Wire" rule. Land with variant (a) + `fake_hass` reuse; (b) is optional garnish.
- **C — hybrid drift guard:** a test asserting every attribute `make_meter` grafts exists on `ECHONETConnector`/`DataUpdateCoordinator`. Only worth it if B is rejected.

### Test impact

B: no assertion changes (construction only, plus the `uidi` override noted in step 1); the suite must stay green at 358 passed / 1 skipped. If variant (b) lands: lower `message_timeout` per 003 decision 2, and the offline step's `DeviceTimeoutError` path replaces `async_set_update_error`. A: none (docs/process).

Review round (PR #298): the two-phase disk tests stop phase 1 (`await fake_hass.async_stop()`) before phase 2 starts, restoring the sequential restart shape. Verified no-op-safe: a never-started `HomeAssistant` sits in `NOT_RUNNING` and `async_stop` returns immediately on it (HA 2026.12.2 `core.py:1203`; confirmed in the venv — the state is unchanged across double calls), so the fixture's teardown stop remains safe. The pre-refactor code's between-phases stop was equally ceremonial (those instances were never `async_start`ed); the tweak is shape fidelity, not a runtime change.

## F4 — Record only: inherent ambiguity of the reset heuristic (no action)

The `advance()` state machine (sensor.py:600-613) cannot distinguish "device replaying its pre-disconnect total" from "device reset and re-climbing":

- A real reset whose re-climb exceeds 5 m³ between two polls is not counted (`delta > MAX_GAS_RESET_DELTA_LITERS` → skipped, :611) — the total under-counts until the counter re-climbs above the old high.
- A real reset that re-climbs above the old high before the next poll is classified as a rebound (:601-605): usage between the reset and the old high is lost, while `total_at_high + liters - high` keeps the published total monotonic.

Both shapes are documented in the code comments (:602-603, :607-608) and pinned by tests. For a gas meter polled every few seconds a >5 m³ inter-poll jump is implausible; recorded here so a future reviewer can decide deliberately. No change proposed.

## Landing order

The items are independent. Recommended order: **F2 first** (the robustness fix, test-first guard shown failing), then **F1** (behaviour-neutral divisor derivation), then **F3** (rev 2: a test-code refactor if option B is approved — `tests/helpers.py` + `tests/test_rinnai_gas.py`, no production change; otherwise option A's docs note). F1/F2 touch `sensor.py` and one test file; F3-as-B touches only test files — a single PR on one branch (`fix/011-rinnai-followups`) is still reasonable, the 007 landing-override pattern, with the commit order: F2 guard (red) → F2 fix → F1 → F3. The PR description carries the review notes (repo rule: no PR-note files).