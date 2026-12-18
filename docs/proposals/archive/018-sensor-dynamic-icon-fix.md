# Proposal 018: Sensor dynamic icon fix (008-F2)

> **Status:** Implemented — via PR #312 (merge `b77ba25`): test-first
> implementation after approval on master (`406e937`, spec PR #311
> `da85be6`); review round 1 (2026-12-19): stale line refs dropped from
> the new code comment (reviewer-directed), stale-icon persistence pinned
> (G3b sequence), G2b HA-bump note added, bookkeeping flipped in-PR (this
> file, the README row, tracker 008-F2 §1 → §5); round 2: archived
> Source link fixed, G1 guard leads (mutation (a) fails there), §6 boxes
> ticked. Verdict: approved — nothing blocks the merge. Gates: 465 passed
> / 1 skipped; black, flake8, compileall clean; CI green (test 3m7s).
> **Created:** 2026-12-18
> **Source:** [outstanding-tasks](../../outstanding-tasks.md) §1 (008-F2,
> trace completed rev 2/3), originating from
> [008](008-sensor-value-pipeline-tests.md) §4 F2 ("review confirmed,
> separate fix later").
> **Baseline:** master `aaa11c4` (4.0.10 released — the first release after
> the held-publish decision closed).
> **Release:** 4.0.11 candidate (manifest bump deferred to release time —
> decision recorded in §6).

---

## 1. Background

The sensor value pipeline (`sensor.py`) ends with `IconProcessor`
(`:216-232`), which rewrites `attributes[CONF_ICON]` on every update based
on the sign of the value (`:225-230`). The entity, however, never sees it:
`EchonetSensor.__init__` snapshots `self._attr_icon` once (`:490`) and
`sensor.py` defines no `icon` override, so HA's `Entity.icon` — a
`cached_property` reading `_attr_icon` (HA 2026.12.2
`helpers/entity.py:899-900`, not overridden by `SensorEntity`) — keeps
serving the init-time value forever.

Visible impact at baseline (verified, outstanding-tasks rev 3):

- The power entry `0xD3` (`const.py:865-871`) configures the icon triplet
  with **no static `CONF_ICON`** — its icon is always `None`.
- The solar entry `0xE0` (`const.py:639-646`) has a static outline icon
  plus the triplet — it keeps the outline icon and never switches to the
  filled "positive" variant.

Those are the only two `const.py` entries defining the triplet; the
`ENL_OP_CODES["default"]` dict is safe.

## 2. Why the fix is two halves

The setup paths hand attribute dicts to entities **by reference**:
`_enl_op_codes[op_code]` (`sensor.py:278`), the found path of
`_enl_op_codes.get(op_code, …)` (`:446-450` — only its `| {…}` fallback
builds a new dict; the `|` at `:264` copies just the outer dict), and
`ENL_OP_CODES["default"]` (`:458`). `get_attr_native_value` passes
`_sensor_attributes` into the `ProcessingContext` without a copy (`:540`),
so `IconProcessor`'s per-update mutation lands in **module-level config**.
Contamination scope is limited to the two triplet entries above, but the
realistic victim is two devices of the same class (two batteries, two
solar units): each update overwrites the shared dict, so every entity
sharing the op_code would show whichever device updated last.

Consequences for fix shape:

- **A bare `icon` property alone makes the symptom worse** — it would
  faithfully surface the contamination (last-writer-wins across devices).
- **A copy at the `ProcessingContext` boundary (`:540`) is the wrong
  half-fix** — it stops the contamination, but the entity's `icon`
  property reads `self._sensor_attributes` (the entity's own dict) while
  the mutation lands in the throwaway context copy; the icon still never
  reaches the entity, and plumbing it back through the context adds
  moving parts.

The tracker's rev-3 shape fixes both halves with two small edits and no
processor change:

1. **Shallow copy at the entity boundary** — `sensor.py:481` becomes
   `self._sensor_attributes = dict(attributes)`. Icon is a top-level
   string, so a shallow copy is sufficient. The mutated dict is then the
   entity's own private dict; module-level config is never touched.
2. **An `icon` property** re-reading the (now private) dict on each
   access:

   ```python
   @property
   def icon(self):
       """Return the icon, re-read each access so the dynamic sign-based
       icon written by IconProcessor reaches the entity. Shadows HA's
       Entity.icon cached_property, which would serve the init-time
       _attr_icon snapshot forever."""
       return self._sensor_attributes.get(CONF_ICON)
   ```

   For triplet-only entries the dict has no `CONF_ICON` key until the
   first numeric update — the property then returns `None`, identical to
   today's init snapshot. For the solar entry the static icon shows until
   the first update flips it. A plain `@property` shadows the base
   `cached_property` and is re-evaluated on every access. HA's
   `__async_calculate_state` computes the state value
   (`self._stringify_state` → `self.state` → `native_value` → pipeline)
   **before** reading `self.icon` (HA 2026.12.2 `helpers/entity.py`
   ~:1162 vs ~:1187), so the sign-based icon lands in the **same state
   write** as the value — pinned by G2b (§4).

Considered and rejected: **stop mutating in the processor** (return the
chosen icon via the context and have `get_attr_native_value` store it on
the entity). More invasive for no gain in maintenance mode; the
`__init__` copy makes the existing in-place flow correct as-is.

Considered and rejected, second alternative: **HA range-based icon
translations**. The icon machinery in HA 2026.12.2 (`helpers/icon.py`)
covers **service** icons (`icons.json`, services only) plus two
hardcoded ladders (`icon_for_battery_level`, `icon_for_signal_level`) —
there is no config-driven range-icon mechanism for entity states, so
nothing idiomatic exists to delegate the sign-based icon to. Rejected
for the same maintenance-mode reason: the two-halves fix is smaller
and stays inside the existing pipeline.

Knock-on effects, all behaviour-neutral:

- `RinnaiGasSensor` (`:627`) inherits both halves. It bypasses the
  pipeline (overrides `native_value`) and the gas `0xE0` entry carries no
  triplet, so its icon is unchanged. Subclass audit: `RinnaiGasSensor`
  is the **only** `EchonetSensor` subclass and neither assigns
  `_attr_icon` nor defines `icon` (grep-verified) — the new property
  cannot silently override anything. `SharpSensor` is a separate
  hierarchy (`SharpFieldEntity, SensorEntity`), and `EchonetSelect`'s
  `icon` property lives on an unrelated class.
- **Stale icon is deliberate**: whenever the pipeline produces no new
  sign-based icon — no reading for the op_code (early return; the
  pipeline does not run at all), or a reading that is `None` or
  non-numeric (`IconProcessor` skips both, `sensor.py:220-223`; the
  upstream processors pass `None` through unchanged) — the last icon
  (static or sign-based) persists. G3 pins both cases. The value itself
  is `None` (HA renders the state unknown) in those situations, so the
  persisted icon is not load-bearing.
- `binary_sensor.py:247` also stores attributes without a copy, but no
  binary-sensor code path mutates them — out of scope (§7).
- 008's S4 pins stay **behaviourally** green: the processors keep
  mutating the dict they are given. Only the stale F2 docstring note in
  `test_icon_mutates_attributes_in_place` needs rewording (§4 G4). S5's
  unbound stubs bypass `__init__`, so `test_pipeline_dict_key_multiplier_
  then_icon` (asserts mutation of the dict it passes in) is unaffected.

## 3. Repro (verified at baseline)

Both trace claims hold at `aaa11c4`; the inline repro below is the
evidence. Run from the repo root:

```python
# /tmp/008f2_repro.py — .venv/bin/python /tmp/008f2_repro.py
import sys
sys.path.insert(0, ".")
from types import SimpleNamespace
from homeassistant.helpers.entity import Entity
from custom_components.echonetlite.const import (
    CONF_ICON, CONF_ICON_NEGATIVE, CONF_ICON_POSITIVE, CONF_ICON_ZERO,
)
from custom_components.echonetlite.sensor import (
    EchonetSensor, IconProcessor, ProcessingContext,
)

# Stands in for the const.py 0xD3 triplet entry (const.py:865-871) — the
# setup paths hand this dict to entities by reference (sensor.py:278/448/458).
shared = {
    CONF_ICON_POSITIVE: "mdi:battery-arrow-up",
    CONF_ICON_NEGATIVE: "mdi:battery-arrow-down",
    CONF_ICON_ZERO: "mdi:battery",
}

# Claim 1 — contamination: get_attr_native_value passes _sensor_attributes
# by reference (sensor.py:540), so IconProcessor's per-update mutation
# lands in the shared module-level dict. Two entities sharing one op_code
# entry (two batteries) overwrite each other's icon.
coord = SimpleNamespace(data={}, _getPropertyMap=[])
for value in (5, -5):  # entity A reads +5, entity B reads -5
    ctx = ProcessingContext(
        raw_value=value, current_value=value, attributes=shared,
        coordinator=coord, op_code=0xD3,
    )
    IconProcessor().process(ctx)
assert shared[CONF_ICON] == "mdi:battery-arrow-down", "last writer wins"

# Claim 2 — the icon never reaches the entity: no `icon` override, so HA
# reads Entity.icon (cached_property -> _attr_icon, snapshotted once at
# init, sensor.py:490).
assert "icon" not in EchonetSensor.__dict__
assert EchonetSensor.icon is Entity.icon
```

Output at baseline: claim 1 leaves `shared[CONF_ICON]` at
`mdi:battery-arrow-down` after a `+5`/`-5` pair (entity A would show
arrow-down too); claim 2 resolves `EchonetSensor.icon` to the base
`cached_property`.

## 4. Test specification (test-first)

New tests in `tests/test_sensor_value_pipeline.py` (or a sibling file if
the entity-level harness makes the processor-only module the wrong home —
implementation PR decides, convention noted either way). Harness: two
**real** `ECHONETConnector`s from the shared `make_connector` fixture
(`startup()` awaited — `__init__` reads `coordinator._api._state[host]`),
two `EchonetSensor`s constructed directly on them sharing **one**
attributes dict; values injected via `coordinator.async_set_updated_data`.
No platform machinery (the 008 S5 / 011 F3 precedent); if direct
construction trips on the `__init__` chain, fall back to the
`test_rinnai_gas.py` platform path and note the deviation in the PR.

- **G1 — contamination guard (red pre-fix on master).** `shared` = the
  0xD3 triplet; entity A and B share it; A's coordinator data reads `+5`,
  B's `-5`. After both `get_attr_native_value()` calls:
  `A.icon == "mdi:battery-arrow-up"`, `B.icon == "mdi:battery-arrow-down"`
  and `CONF_ICON not in shared`. Pre-fix all three assertions fail:
  `shared` is contaminated to arrow-down (last writer wins) and both
  entities serve the init-time `None`.
- **G2 — icon property with a static icon (solar pattern; red pre-fix).**
  attrs = static outline `CONF_ICON` + triplet; positive reading →
  `entity.icon` is the filled variant. Pre-fix the icon stays the
  static outline value.
- **G2b — same-write icon through `async_write_ha_state()` (red
  pre-fix).** Pins the HA ordering the fix relies on (§2): after one
  `async_write_ha_state()`, the written state carries the new
  sign-based icon (`ATTR_ICON` in the state attributes), not the
  init-time snapshot. Harness: `fake_hass` is a real `HomeAssistant`
  (conftest.py:61) — assign `entity.hass`/`entity.entity_id` and read
  the written state back via `hass.states.async_get(...)`; the
  no-platform warning (`helpers/entity.py:1057` ff) does not block the
  write and the default `_platform_state = NOT_ADDED` passes the guard
  (:1229 ff). This is the suite's first `async_write_ha_state`
  precedent — if the write path demands more scaffolding than the note
  allows, fall back to `entity._async_calculate_state()` (the same
  computation path, no hass) and note the deviation in the PR.
  Implementation PR decides, convention noted either way.
- **G3 — no-data passthrough (green pre- and post-fix; regression
  guard).** Parametrized (round-2 nit): (i) `op_code` absent from
  coordinator data (early return) and (ii) reading present but `None`
  (pipeline passes it through; `IconProcessor` skips) — both →
  `get_attr_native_value()` is `None` and the icon is unchanged (static
  value when present, `None` for triplet-only attrs).
- **G4 — 008 pin refresh.** `test_icon_mutates_attributes_in_place`
  stays green (processor semantics unchanged); reword its docstring —
  the F2 note ("at entity level this never surfaces … dead code as
  wired") becomes false with the fix and should point at 018.

Mutation demos for the implementation PR:

- (a) drop the `dict()` copy at `:481` → G1's `CONF_ICON not in shared`
  goes red.
- (b) delete the `icon` property → G1/G2 icon assertions go red.
- (c) keep the property but return `self._attr_icon` instead of
  re-reading the dict → G1/G2 icon assertions go red (triplet serves
  the init-time `None`, solar the static outline) — pins the re-read
  semantics specifically, not just the property's existence.
  (Actual: `AttributeError` — `_attr_icon` is never assigned after the
  §5 removal, so every icon read raises; details in §6.)

## 5. Production change summary

`custom_components/echonetlite/sensor.py` only:

1. `:481` — `self._sensor_attributes = dict(attributes)` (comment: the
   setup paths share module-level config dicts by reference;
   `IconProcessor` mutates per update).
2. New `icon` property (§2 code) next to `native_value` (`:522`).
3. **Remove** the now-dead `self._attr_icon =
   self._sensor_attributes.get(CONF_ICON)` at `:490` (maintainer
   decision, review round 1). Once the property shadows HA's `icon`
   cached_property, nothing reads `_attr_icon` for our entities: the
   only `_attr_icon` readers in HA core are that shadowed property
   (`helpers/entity.py:902-903`, HA 2026.12.2) plus unrelated
   integrations, and the sole subclass `RinnaiGasSensor` neither
   assigns nor reads it (§2 audit). Removal keeps the icon story in one
   place (the dict + property) instead of leaving a vestigial
   assignment that looks load-bearing.

No other production file changes. No const.py changes.

## 6. Validation checklist

- [x] G1 (+ G2, G2b) written and run **red** on master before the fix
      (command shown in the PR). — run at `406e937` + the tests-only
      commit: 3 failed / 4 passed — G1 `None == arrow-up`, G2/G2b
      `outline == filled`; G3 4/4 green by design (no-data paths must
      not change). Re-run at review round 1 against the 8-test file
      (G3b added): 4 failed / 4 passed — the same three snapshot
      assertions plus G3b. Round-2 re-run (G1's guard moved ahead of
      the icon assertions): 4 failed / 4 passed — G1 via the guard
      (`assert 'icon' not in {...}`, contaminated to the last writer),
      G2/G2b `outline == filled`, G3b `None == arrow-up`.
- [x] Fix landed; G1–G3 + G2b green; G4 docstring reworded; suite green
      (`.venv/bin/python -m pytest tests -q`; baseline 457 passed /
      1 skipped at `aaa11c4` — re-count at merge). — 465 passed /
      1 skipped; the `tests/` diff `aaa11c4..406e937` is empty, so the
      branch-point count equals the baseline and the +8 are exactly the
      new guards (G1/G2/G2b/G3×4/G3b).
- [x] Mutation demos (a)/(b)/(c) red, then reverted (`git diff` clean).
      — Re-run verbatim at review rounds 1-2 against the 8-test file
      (G3b added; G1 guard-first from round 2): (a) drop the copy:
      1 red — G1 via the guard (`assert 'icon' not in {...}`: B's
      last-write leaked into the shared dict); the round-2 reorder
      moved the guard ahead of the icon assertions so this is the
      failure (a) now hits (round-1 order: the icon assertions failed
      first — `'mdi:battery-arrow-down' == 'mdi:battery-arrow-up'` —
      guard unreached). (b) disable the property: 6 red — G1/G2/G3b
      `None == expected`, G2b `KeyError: 'icon'`, G3-solar ×2
      `None != static` (Entity.icon falls back to None: entity.py:899-
      906 — no `_attr_icon`, no entity_description); G3-triplet ×2
      stay green (`None == None`). (c) serve `_attr_icon` from the
      property: every icon read raises `AttributeError` — all 8 red;
      `_attr_icon` is annotation-only (entity.py:629) and no value
      materialises on Python 3.14.10, so it never "returns None"; the
      stronger variant (re-add the `:490` assignment, property serves
      it): 4 red — G1/G2/G2b/G3b clean assertion reds, G3×4 green.
- [x] G2b harness declared in the PR (round-2 nit): which path was used
      — `async_write_ha_state()` or the `_async_calculate_state()`
      fallback — and why. — `async_write_ha_state()` path; deviations
      (DATA_INTEGRATIONS seed, `_attr_translation_key` cleared) declared
      in the test docstring and the PR.
- [x] Post-fix repro demonstration for reviewers (round-2 nit): the §3
      scenario re-run against the fixed code — `shared` carries no
      `CONF_ICON` (G1 green) and the two entities serve their own icons
      (arrow-up / arrow-down); the baseline last-writer-wins outcome is
      visibly gone. — G1 is the §3 scenario at entity level; the
      red-pre-fix and green-post-fix outputs are both in the PR.
- [x] `.venv/bin/black --check tests/ custom_components/` clean.
- [x] `flake8 custom_components tests --count --select=E9,F63,F7,F82`
      and `python -m compileall -q custom_components tests` clean.
- [x] `git diff --stat` touches `custom_components/echonetlite/sensor.py`,
      `tests/`, `docs/` only. — verified at round 2 against `406e937`:
      `sensor.py`, `tests/test_sensor_icon_entity.py` (new),
      `tests/test_sensor_value_pipeline.py` (G4 docstring), the
      archived proposal (+ rename), `docs/proposals/README.md`,
      `docs/outstanding-tasks.md` — nothing else.
- [x] On merge: outstanding-tasks §1 008-F2 item moves to §5 (closed),
      README row updated. Manifest bump to 4.0.11 — in this PR or at
      release time is the maintainer's call (012 precedent: bumped in
      the uplift PR; 4.0.10 tag is already published, so master now
      runs ahead of the tag). — Tracker §1 → §5 + README row +
      proposal header flipped in-PR per the round-1 review direction
      (`f755a02`); merge-sha backfilled post-merge in the header + README
      row (`b77ba25`, `cefc03e`/`406e937` precedent). Manifest bump:
      decided post-review — deferred to release time (the approved PR
      merged without it; master is ahead of the published 4.0.10 tag;
      the next release carries 4.0.11).

## 7. Non-goals

- No `binary_sensor.py` attribute-copy symmetry — it stores the shared
  dict but never mutates it (verified: only `IconProcessor` writes
  `CONF_ICON`). Revisit only if a binary-sensor mutation path appears.
- No processor redesign (the "stop mutating" alternative, §2) and no
  `ProcessingContext` API change.
- No entity-wiring end-to-end coverage — 005 D4's deferred half stays
  deferred (outstanding-tasks §3).
- No change to how the setup paths pass dicts by reference — with the
  `__init__` copy that is now safe by design.