# Proposal 008: Sensor value pipeline processor tests (005 D4)

> **Status:** Implemented — merged via PR #294, `778cf38`, 2026-12-17. Spec
> materialising the 005 rev 2 review scoping for D4; the tests-only
> implementation rode in the same PR.
> **Created:** 2026-12-17 · **Rev 2:** 2026-12-17 (PR #294 review: S5 drives
> the real `get_attr_native_value` unbound, mutation-verified; duplicated
> heading fixed) · **Source:** [005](../005-setup-config-flow-platform-coverage.md)
> rev 2 review guidance ("D4 … test the processors directly")
> **Baseline:** master `bf0d3bc`
> **Related:** [002](002-pure-function-tests.md) — precedent for a tests-only
> pinning batch; [003](003-connector-polling-tests.md) — the "findings are
> report-only, not silent fixes" convention this proposal follows.

---

## 1. Background

The 005 rev 2 review scoped D4 (the sensor value pipeline,
`custom_components/echonetlite/sensor.py`) to land first among the five
direction-level areas, with the direction already decided: **test the
`ValueProcessor` chain directly** — it "affects the readings users see and
needs little faking". The processors are plain classes over the plain
`ProcessingContext` dataclass (`sensor.py:85-93`); nothing here needs Wire,
a `hass` instance, or entity construction.

All tests land in `tests/test_sensor_value_pipeline.py`.

## 2. What is under test

| # | Stage | Class | Lines | Consumes |
|---|---|---|---|---|
| 1 | Extraction | `ExtractionProcessor` | `sensor.py:104-124` | `raw_value` |
| 2 | Multiplier | `MultiplierProcessor` | `:127-155` | `current_value`, `coordinator.data` |
| 3 | Normalization | `NormalizationProcessor` | `:158-189` | `current_value` |
| 4 | Icon | `IconProcessor` | `:192-211` | `current_value`; mutates `attributes` |

`EchonetSensor.get_attr_native_value` (`:496-526`) initialises `raw_value` and
`current_value` both from `coordinator.data[op_code]` (`:506-512`) and runs
the four stages in the order above (`:515-520`).

## 3. Test specifications

### S1 — ExtractionProcessor

- dict payload + `dict_key`: the member is returned (`:111-113`).
- `dict_key` naming a missing member → `None` (`dict.get` default).
- `dict_key` on a non-mapping payload (int / str / list / float — no `.get`)
  → `None` (the `hasattr(val, "get")` gate, `:112`).
- `accessor_lambda` + `accessor_index`, payload not `None`: the lambda is
  called with `(payload, index)` and its result becomes the value; pin the
  call itself too (a wrong index silently misreads array sensors).
- `accessor_lambda` with `None` payload → `None`, and the lambda is **not
  called** (the absent-data guard, `:117-123`).
- Precedence: `dict_key` wins when both keys are present (`elif`, `:116`).
- Neither key present: `current_value` passes through untouched — `raw_value`
  is never consulted.

### S2 — MultiplierProcessor

- Direct `multiplier`: the shipping kWh scale `0.001` (`const.py:132`) on
  1234 → 1.234 (`pytest.approx`); an int multiplier is exact.
- Non-numeric `current_value` (str / None / list / dict) passes through
  untouched even with multipliers configured (the `isinstance` gate,
  `:132-133`).
- `multiplier_opcode` present in `coordinator.data` → value scaled.
- `multiplier_opcode` absent from data, **or** present-but-`None` → reading
  invalidated to `None` (`:146-152`).
- **F1 pin:** `multiplier_optional_opcode` alone, missing → also `None`.
  The "optional" opcode shares the required opcode's invalidation path —
  pinned as current behaviour, flagged as a finding (§4 F1).
- `multiplier_optional_opcode` present with a value → scaled.
- Direct + opcode multipliers compose (5 × 2 × 10 → 100).
- Short-circuit order: required opcode missing → `None` even when the
  optional opcode has a value (the loop returns at `:149-152`).

### S3 — NormalizationProcessor

- `None` → early return, stays `None` (`:163-164`).
- Temperature/humidity sentinel values 126 and 253 → `None` (`:169-173`);
  a float `126.0` also matches (`in` compares by `==`).
- Ordinary temperature/humidity values unchanged.
- Power: 65534 → 1 (underflow fix, `:175-179`); other power values unchanged.
- Generic branch (no/other device class): numeric unchanged; string kept
  below 255 chars, `None` at exactly 255 (`:184-187` boundary).
- **F3 pin:** the 255-char guard is unreachable for temperature/humidity/
  power — a 300-char string under those classes is returned unchanged,
  because the class branches return before the generic `elif` chain.

### S4 — IconProcessor

- Sign branches: positive → `icon_positive`, negative → `icon_negative`,
  zero → `icon_zero`; covers int, float and `-0.0` (neither `> 0` nor `< 0`
  → zero branch).
- The mutation is in place: the same context object and the same attributes
  dict come back out, with `icon` set. **F2 note:** at entity level this
  never surfaces — `EchonetSensor` snapshots `_attr_icon` once at init
  (`:459`) and nothing re-reads it (§4 F2).
- `None` or non-numeric value → attributes untouched.
- No `icon_positive` key → untouched even for numeric values (the gate at
  `:199-203`).

### S5 — Pipeline composition (rev 2: real method, unbound)

Drive the real `get_attr_native_value` (`:496-526`) unbound on a minimal
`SimpleNamespace` stub carrying `_op_code`, `_sensor_attributes` and
`coordinator.data` — the P4 pattern (`test_pure_functions.py:41-56`). No
entity is constructed (§5.3). Mutation-verified per the PR #294 review:
swapping extraction/normalisation fails case 2; removing the multiplier
stage fails case 1.

- dict payload + `dict_key` + direct multiplier + icon triplet: extract −3 →
  scale to −6 → generic normalisation passes → negative icon selected.
- dict payload + `dict_key` + temperature class **with the icon triplet
  present**: normalisation must see the **extracted** 126 (sentinel →
  `None`) and the icon stage must be skipped — the triplet makes the
  "icon skipped" assertion falsifiable.
- `op_code` absent from `coordinator.data` → the real guard (`:502-503`)
  returns `None` (unreachable through a local copy of the stage list).

## 4. Findings (report-only — no production change in this proposal)

Per the 003 convention, defects/observations found while writing the pins are
recorded here and in the PR description, not fixed:

- **F1 — `multiplier_optional_opcode` invalidates like a required one**
  (`sensor.py:143-152`). The loop treats both keys identically; a missing or
  `None` value nulls the reading, and the inline comment says "required
  multiplier". The name suggests a missing optional multiplier should be
  skipped. Shipping use: 0x88 low-voltage smart energy meter E0/E3 pair
  `CONF_MULTIPLIER_OPCODE: 0xE1` with `CONF_MULTIPLIER_OPTIONAL_OPCODE: 0xD3`
  (`const.py:1070-1071, 1080-1081`); when 0xD3 is absent from coordinator
  data the E0/E3 energy readings are nulled. S2 pins the current behaviour;
  the fix is proposal 009 (directed by the PR #294 review — the ECHONET
  APPENDIX confirms an unimplemented coefficient "shall be treated as 1")
  and it updates that pin.
- **F2 — the dynamic icon never reaches the entity** (`sensor.py:192-211`
  vs `:459`). `IconProcessor` mutates `attributes[CONF_ICON]` per update,
  but `EchonetSensor.__init__` snapshots `self._attr_icon` once and no
  `icon` property override exists in `sensor.py`, so HA keeps showing the
  init-time value. Concrete impact: 0x82/0xD3 (`const.py:865-871`)
  configures the triplet but no static `CONF_ICON` — its icon is always
  `None`; 0x79/0xE0 (`const.py:639-646`) stays on its static icon.
- **F3 — the 255-char guard is scoped away from the classed branches**
  (`sensor.py:170-187`). The generic length check sits in an `elif` chain
  after the temperature/humidity/power branches, so those classes never get
  the guard. Whether that is a defect depends on intent; S3 pins both sides.

## 5. Design decisions

1. **No Wire, no `hass`, no entity.** The processors are pure except that
   `MultiplierProcessor` reads `coordinator.data` — faked with
   `SimpleNamespace(data=...)`. The conftest autouse frame-helper fixture
   still runs (harmless, as in 002).
2. **Pin current behaviour, including suspected defects**, with the finding
   flagged in the test docstring (002 precedent: the dead-branch pin). A
   future fix must consciously update the pin.
3. **Composition via the real method, unbound (rev 2).** A local copy of
   the stage list proves nothing about `sensor.py` — reordering or deleting
   a stage there leaves the copy green (PR #294 review). Instead S5 calls
   `EchonetSensor.get_attr_native_value` unbound on a stub carrying only
   `_op_code`, `_sensor_attributes`, `coordinator.data` — the P4 pattern.
   Full entity construction (the `__init__` chain: `coordinator._api._state`,
   `get_device_name`, …) stays deferred per 005 ("Both have a place;
   processors first").
4. **Float expectations** use `pytest.approx` only where the shipped
   multiplier is decimal (0.001); int results are exact literals.

## 6. Non-goals

- No production change (tests-only batch; F1-F3 are findings for a future
  fix proposal).
- No full `EchonetSensor` construction (the `__init__` chain needs
  `coordinator._api._state`, `get_device_name`, …) — S5 drives
  `get_attr_native_value` unbound instead; entity-level wiring remains a
  candidate follow-up under 005 D4's deferred "end-to-end" half.
- No `async_setup_entry` sensor configuration logic (`sensor.py:214-430`) —
  that is 005 D1 territory.
- No D3/D1/D2/D5 work — 005 rev 2 keeps those separate.

## 7. Validation checklist

- [ ] `.venv/bin/python -m pytest tests/test_sensor_value_pipeline.py -v`
      green from the repo root.
- [ ] S5 mutation demo (PR #294 review): extraction↔normalisation swapped
      and multiplier stage removed in `sensor.py` — S5 red both times,
      then reverted (`git diff` clean).
- [ ] Full suite (`.venv/bin/python -m pytest tests -v`) still green.
- [ ] `.venv/bin/black --check tests/ custom_components/` clean.
- [ ] `flake8 . --count --select=E9,F63,F7,F82 --show-source --statistics`
      and `python -m compileall -q custom_components tests` clean.
- [ ] `git diff --stat` touches only `docs/` and `tests/` (no production
      file).