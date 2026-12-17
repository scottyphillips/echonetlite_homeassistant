# 011 — Rinnai gas sensor (PR #281) follow-up findings

> **Status:** Proposed
> **Created:** 2026-12-17
> **Source:** Review of PR #281 (leonunix, "Fix Rinnai gas usage spikes after reconnect"), merged as `53aa1e7` on 2026-12-17 at the maintainer's direction. The PR landed **without a prior proposal doc** — a deviation from the proposal-first rule, recorded here so the index stays accurate. The review hand-verified the `advance()` state machine against both scenarios, checked the pychonet side (`GasMeter` 0xE0 → `_int`; manufacturer 0x000059 → `"Rinnai"`, `pychonet/lib/const.py:146`) and the HA recorder/statistics API usage against the installed core (2026.12.2), and ran the full suite at the merge baseline. The items below are the residual findings.
> **Baseline:** master `53aa1e7` — suite 358 passed / 1 skipped (`.venv/bin/python -m pytest tests -q`, ~101 s). The merge tree is byte-identical to the reviewed PR head `2c9778e` (`git diff 2c9778e 53aa1e7` is empty). pychonet 2.8.2 and HA 2026.12.2 in the Python 3.14 venv (pins: `requirements-dev.txt`, `manifest.json`).
> **Related:** [007](007-connector-polling-findings.md) (findings-proposal structure), [008](008-sensor-value-pipeline-tests.md) (the value pipeline `RinnaiGasSensor` bypasses).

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

### Test impact (test-first)

One parameter added to `test_unusable_recorder_history_keeps_first_reading`: `{"error": RuntimeError("boom")}` — the stub raises it from `get_metadata` (tests/test_rinnai_gas.py:186-190). Shown failing before the fix: the exception escapes `make_meter`'s `add_to_platform_finish` and the test errors; after broadening the catch it passes with the baseline = first reading (0.240). The existing `SQLAlchemyError` parameter keeps pinning the caught shape.

## F3 — `tests/test_rinnai_gas.py` departs from the shared-fixture convention

**Severity:** maintainability/consistency. No runtime effect.

### Problem (tests/test_rinnai_gas.py:27-95, 158-209; tests/conftest.py:50-86; AGENTS.md)

AGENTS.md describes `tests/` as the offline suite driven by the shared conftest fixtures (`wire` conftest.py:50-55, `fake_hass` :60-61, `fake_api` :77-78, `make_connector` :85-86) and the fake Wire UDP server that speaks real ECHONET Lite frames. This file instead bootstraps its own `HomeAssistant` plus registries (`start_hass` :27-42), grafts attributes onto a bare `DataUpdateCoordinator` (`make_meter` :45-65), and stubs Recorder (`StubRecorder` :158-169, `stub_recorder` :171-209) — it never goes through `ECHONETConnector` or Wire.

The departure is deliberate, and the maintainer's review comment on the PR endorsed the real-machinery approach (real `EntityPlatform`, real `restore_state` dump/load to disk). Two costs remain: (1) the exception to the fixture convention lives only in the PR conversation, not in the repo; (2) `make_meter`'s grafted attributes can drift silently from the real `ECHONETConnector` surface — a connector attribute rename breaks this file at runtime, not at fixture-construction time.

### Options

- **A (recommended) — record the exception, do not migrate.** Add a short note (the AGENTS.md testing section, or a module-docstring paragraph in the test file) stating that `test_rinnai_gas.py` intentionally bypasses the Wire/connector fixtures because it pins the entity-platform + restore_state lifecycle end-to-end. Cheapest; keeps the coverage the review valued.
- **B — migrate to the shared fixtures.** Rebuild on `fake_hass`/`fake_api`/`make_connector` with a gas-meter profile. Substantial rework; the connector fixtures add no restore-state or recorder helpers, so the disk round-trip tests would gain wiring without losing anything. Rejected for now.
- **C — hybrid drift guard:** a test asserting every attribute `make_meter` grafts exists on `ECHONETConnector`/`DataUpdateCoordinator`. Cheap, but its only value is catching refactors — consider only if B is ever revisited.

### Test impact

None (docs/process).

## F4 — Record only: inherent ambiguity of the reset heuristic (no action)

The `advance()` state machine (sensor.py:600-613) cannot distinguish "device replaying its pre-disconnect total" from "device reset and re-climbing":

- A real reset whose re-climb exceeds 5 m³ between two polls is not counted (`delta > MAX_GAS_RESET_DELTA_LITERS` → skipped, :611) — the total under-counts until the counter re-climbs above the old high.
- A real reset that re-climbs above the old high before the next poll is classified as a rebound (:601-605): usage between the reset and the old high is lost, while `total_at_high + liters - high` keeps the published total monotonic.

Both shapes are documented in the code comments (:602-603, :607-608) and pinned by tests. For a gas meter polled every few seconds a >5 m³ inter-poll jump is implausible; recorded here so a future reviewer can decide deliberately. No change proposed.

## Landing order

The items are independent. Recommended order: **F2 first** (the robustness fix, test-first guard shown failing), then **F1** (behaviour-neutral divisor derivation), then **F3** (docs note). All three touch the same region of `sensor.py`/one test file, so a single PR on one branch (`fix/011-rinnai-followups`) is reasonable — the 007 landing-override pattern — with the commit order: F2 guard (red) → F2 fix → F1 → F3. The PR description carries the review notes (repo rule: no PR-note files).