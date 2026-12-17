# Proposal 015: Climate trait-mapping tests (005 D5)

> **Status:** Implemented — via PR #305, spec and implementation riding
> together in one PR per the AGENTS.md tests-only flow (014 precedent).
> Review verdict: approve after the review round's two test fixes — T9
> gained the downward .5 case and T3's as_idle test now re-runs
> `_set_attrs` after the switch to `other` (both reviewer mutations,
> (c)/(d) in §8, now fail); F1's pin extended to `_last_mode`; T7/T8
> pre-SET wire states strengthened; F4 recorded. Tests-only: the diff
> touches `docs/` and `tests/` and no production file; the
> `async_add_devices` migration stays a separate future change per 005
> rev 2.
> **Created:** 2026-12-18 · **Rev 2:** 2026-12-18 (PR #305 review
> round) · **Baseline:** master `66b4bfe` (post-014)
> **Source:** [005](005-setup-config-flow-platform-coverage.md) D5 — the
> last direction-level area, scoped last by 005 rev 2 ("D5 — climate
> last: the biggest job").
> **Related:** [008](archive/008-sensor-value-pipeline-tests.md) /
> [010](archive/010-deprecated-climate-members.md) — the existing climate
> pins this spec deliberately does not duplicate;
> [013](archive/013-options-flow-schema-tests.md) — F6's option-plumbing
> territory (F3 below is its sibling); [014](archive/014-setup-and-discovery-tests.md)
> — the combined spec+tests PR precedent; `tests/helpers.py` — the Wire
> profile infrastructure this spec extends with the first HVAC family.

---

## 1. Background

005 rev 2 scoped the remaining untested surface one area at a time:
D4 → D3 → D1 → D2 all landed (008/009, 013, 014). D5 — the climate
platform — is the last: the largest platform file (591 lines at
baseline), the most stateful mapping logic, and the only platform whose
device class (0x01/0x30 home air conditioner) had no Wire profile in
`tests/helpers.py` (`SharpAirCleaner` 0x01/0x35 and `RinnaiGasMeter`
0x02/0x82 only).

005 rev 2's two decisions frame this spec:

- **Scope:** full trait coverage was chosen over mode-mapping-only (the
  review's "mode mapping only" alternative would have left the setter
  routing, feature gating and option derivation — the bulk of the
  mapping logic — untested).
- **`async_add_devices` migration:** NOT bundled. `climate.py:69-88`'s
  setup entry keeps using the deprecated API; migrating it is a separate
  change that lands after these tests exist (which is what this PR
  delivers).

## 2. What is under test (`climate.py` at baseline `66b4bfe`)

| # | Surface | Lines |
|---|---|---|
| S1 | `__init__` feature gating + static attrs | `:94-157` (settable-EPC gates `:129-145`) |
| S2 | `hvac_mode` / `hvac_action` mapping (power gate, `auto`/`other` + `as_idle`, HEAT_COOL temp compare, unknown-mode branch) | `:183-233` |
| S3 | `min_temp`/`max_temp` per-mode bounds (TEMP_OPTIONS defaults + overrides) | `:287-310` |
| S4 | `swing_mode` / `swing_horizontal_mode` three-way getter priority (0xA1 → 0xA3 → 0xA4/0xA5) | `:255-284` |
| S5 | Setter EPC routing through `async_set_and_verify` (mode/power dual-EPC, swing three-way, temp+mode composite, fan/preset/humidity) | `:326-424` |
| S6 | `update_option_listener` derivation (ha_ui_swing priority, exclusion set, horizontal prepends) | `:450-550` |
| S7 | `_set_attrs` / `_last_mode` recording | `:312-324` |

**Deliberately NOT re-tested:** the `native_current_temperature` /
`native_target_temperature` sentinels and `_normalize_settemp` are
already pinned by 010 (`tests/test_climate_deprecated_members.py`,
B1-B3/G1/G2). T9 exercises the `.5` rounding once more, but only
because a setter consumes it — the arithmetic itself is not re-pinned.

## 3. Harness contract

### 3.1 New Wire profile: `HomeAirConditioner` (tests/helpers.py)

The first HVAC-family `DeviceProfile`. Mutable per-EPC state
(`status`, `mode`, `fan`, `auto_direction`, `swing_mode`, `air_vert`,
`air_horz`, `silent`, `set_temp`, `set_humidity`, `room_temp`); GET
values follow the spec tables in pychonet's `HomeAirConditioner.py`
header (Release R appendix refs); the initial state mirrors
`test_live_hvac.py`'s reference capture (on, Cool, 21 °C set, 23 °C
room) so expectations read naturally. The initialisation values are
synthetic — physical-device truth remains the live test's job
(hardware-gated, GET-only).

**One Wire extension, no fidelity divergence:** `Wire.send` now records
`wire.last_request` (the full decoded frame) before calling
`apply_set`. Reason: pychonet's `setMode`/`on`/`off` write 0x80 (+0xB0)
in a *single* frame (`HomeAirConditioner.py:444-452`,
`EchonetInstance.py:396-413`), but `apply_set`'s existing signature only
receives OPC[0]'s EDT — indistinguishable for multi-EPC writes. The HVAC
profile dispatches on every OPC of `wire.last_request`; existing profiles
keep their signature and behaviour untouched (suite green with them
unchanged). This mirrors real device semantics — the Wire still speaks
real pychonet frames through the real encoder/decoder.

### 3.2 Entity construction (tests/test_climate_traits.py)

`make_climate(make_connector, setmap=…, options=…)`:

- real `ECHONETConnector` via conftest's `make_connector` with
  `eojgc=0x01, eojcc=0x30`, HVAC getmap/setmap, indirect `wire`
  parametrisation (the conftest-sanctioned device selection);
- `options` seeds the config entry BEFORE `startup()`, so the real
  USER_OPTIONS/TEMP_OPTIONS application runs (013's schema-side
  counterpart);
- one real poll round, then a real `EchonetClimate` constructed directly
  — no platform machinery (the 008 S5 / 010 precedent; the entity's
  `hass` is None, so `update_option_listener`'s state-write guard at
  `climate.py:549` is naturally skipped).

**The publish seam:** `_async_update_data` only *returns* the merged
dict — the DataUpdateCoordinator assigns `data` on `async_refresh`, so a
bare call leaves the entity reading startup's None-initialised values
(`connectors.py:1050-1055`; the 003 suite asserts on the return value
for the same reason). The module's `refresh()` helper publishes through
`async_set_updated_data` — the sanctioned setter the Sharp verification
path uses (`connectors.py:476`) and the Rinnai fixture uses for
injection.

**The clock seam:** `async_set_and_verify`'s verification step waits
0.8 s before the targeted poll (`connectors.py:1002`). The module's
autouse fixture shrinks only delays ≥ 0.5 s; pychonet's 0.1 s
reply-wait ticks stay real (the 003 clock-policy precedent — no fake
clock). Setter tests capture the scheduled `verify()` tasks via
`hass.async_create_task` tracking and `await` them, then assert both the
SET frames the Wire received and the coordinator data the verification
poll refreshed.

## 4. Test specifications (`tests/test_climate_traits.py`, 31 tests)

Module-level `pytestmark`: `pytest.mark.asyncio` (strict mode) plus the
indirect `wire` parametrisation to `HOME_AIR_CONDITIONER`.

### T1 — feature gating and static attributes (`:94-157`)

- **T1 full profile** (all conditional EPCs settable): `supported_features`
  carries TURN_ON/TURN_OFF/TARGET_TEMPERATURE/FAN_MODE/SWING_MODE/
  SWING_HORIZONTAL_MODE/PRESET_MODE; `hvac_modes`/`preset_modes`/
  `fan_modes` equal the DEFAULT lists; Celsius, whole precision, step 1;
  `_enable_turn_on_off_backwards_compatibility is False`.
- **T1b minimal profile** (setmap `[0x80, 0xB0]`): the four conditional
  features absent; TARGET_TEMPERATURE and TURN_ON/OFF still present
  (unconditional).

### T2 — power gating (`:187-188`, `:204-205`, `:236-238`)

Status 0x31 → `is_on` False, `hvac_mode` OFF, `hvac_action` OFF
regardless of 0xB0; back to 0x30 → on + the 0xB0 mode.

### T3 — 0xB0 mode mapping (`:183-233`)

- parametrised over the four concrete modes: cool/heat/dry/fan_only →
  matching `HVACMode` + action (COOLING/HEATING/DRYING/FAN).
- `auto` (0x41) → HEAT_COOL.
- `other` (0x40) without the option → OFF/OFF.
- `other` with `ENL_HVAC_MODE='as_idle'` in `_user_options` → reports
  `_last_mode` (recorded via `_set_attrs` while heating) + IDLE action.
  Set on `_user_options` directly, NOT via the config entry — see
  finding F3; the property mapping (`climate.py:193-195/227-228`) is
  what T3 exercises. The same test re-runs `_set_attrs` after the
  switch to `other` and pins that `'other'` is excluded from
  `_last_mode` recording (`climate.py:323`) — review round, mutation
  (d) in §8.
- **F1 pin** — unknown byte 0x50: decodes to pychonet's `_int` fallback
  string `'Invalid setting'` (`epc_functions.py:108`); `hvac_action`
  takes the unknown branch (warning + IDLE) but `hvac_mode` returns the
  raw string. The pin also asserts `_set_attrs` stores the raw string in
  `_last_mode` (review-round extension — see finding F1). Pinned as
  current behaviour.

### T4 — HEAT_COOL action compares set vs room (`:217-225`)

set < room → COOLING; set > room → HEATING; equal → IDLE; 0xBB missing
from the data (dropped post-publish — the profile always answers, so
this is the only honest offline route to the `:220` None guard) → IDLE.

### T5 — temperature bounds (`:287-310`)

Defaults per mode (cool 18/27, heat 16/30, dry/fan/off → the auto
range) from TEMP_OPTIONS applied at startup; option overrides
(`min_temp_heat`, `max_temp_cool`) via the config entry before startup.

### T6 — swing getter priority (`:255-284`)

- derived vertical list pinned exactly (no options, full setmap):
  `["vert", "auto-vert", "upper", "upper-central", "central",
  "lower-central", "lower"]` — the 0xA3 values minus the exclusion set,
  then auto-vert, then the 0xA4 positions (the derivation order of
  S6).
- priority 1: an 0xA1 value in the list wins (`auto-vert`);
  priority 2: else an 0xA3 value in the list (`vert`; `auto` is not in
  the derived list); priority 3: else the raw 0xA4 position (`upper`;
  `horiz` is excluded from the list).
- horizontal: list pinned (`vert-horiz`, `horiz`, `auto-horiz` prepended
  to the 0xA5 defaults, in insertion order); same three-way priority
  with the 0xA5 fallback (`rc-right`).

### T7 — mode/power setter frames (`:401-424`)

- `async_set_hvac_mode("cool")` → ONE SET frame `{0x80: 0x30, 0xB0:
  0x42}` (pychonet's `setMessages` dual-EPC write); wire state updated;
  the awaited verification poll refreshes `coordinator.data` so
  `hvac_mode` reads COOL without a re-poll.
- `"heat_cool"` → 0xB0=0x41 (the device's `auto`).
- `"off"` → pychonet's `setMode("off")` writes ONLY `{0x80: 0x31}`
  (single EPC — `HomeAirConditioner.py:445-446`).
- `async_turn_on/off` → `{0x80: 0x30}` / `{0x80: 0x31}`; `is_on`
  follows the verification refresh.

### T8 — swing setter three-way routing (`:339-373`)

`async_set_swing_mode`: `"auto-vert"` (in `_opc_data[0xA1]`) → `{0xA1:
0x43}`; `"vert"` (in `_opc_data[0xA3]`) → `{0xA3: 0x41}`; anything else
→ `{0xA4: 0x41}`. `async_set_swing_horizontal_mode`: `"auto-horiz"` →
`{0xA1: 0x44}`; `"horiz"` → `{0xA3: 0x42}`; else → `{0xA5: 0x41}`.

### T9 — temperature/fan/preset/humidity setters (`:326-399`)

- `async_set_temperature(hvac_mode=heat, temperature=24)` → mode SET
  first (`{0x80, 0xB0}`), then `{0xB3: 0x18}`.
- `.5` setpoints through a real SET, **both directions**: current
  target 21 °C, request 22.5 → `{0xB3: 0x17}` (23, directionally up);
  then current 25 °C, request 22.5 → `{0xB3: 0x16}` (22, down). The
  downward case is the one plain half-up rounding cannot produce
  (`floor(22.5 + 0.5) = 23`) — review round, mutation (c) in §8. The
  arithmetic itself stays 010's; T9 only pins that a setter consumes
  the directional branch.
- `async_set_fan_mode("high")` → `{0xA0: 0x36}`;
  `async_set_preset_mode("silent")` → `{0xB2: 0x43}`;
  `async_set_humidity(60)` → `{0xB4: 0x3c}`.

### T10 — vertical swing / fan derivation (`:450-521`)

- `ha_ui_swing` option present → wins verbatim.
- `swing_vert` option (no ha_ui_swing) → wins over the derivation.
- no 0xA4 in the setmap → the exclusion set does not apply: ALL 0xA3
  values advertised (`vert-horiz`, `horiz`, `vert`, `not-used`) then
  `auto-vert` — the climate-entity-docs rule quoted at `:485-490`.
- `fan_settings` option → `_attr_fan_modes` verbatim (default: the
  DEFAULT list, T1).

### T11 — horizontal swing derivation (`:523-547`)

- no 0xA5 in the setmap → the list is still populated with the
  `auto-horiz`/`horiz`/`vert-horiz` prepends (insertions are not gated
  on 0xA5) — finding F2, pinned as-is.
- `swing_horiz` option → option list, then the same prepends.

### T12 — `_set_attrs` / `_last_mode` (`:312-324`)

Records the mode only when ON and not `auto`/`other`; ON+heat records
HEAT; ON+auto and OFF leave the previous value. The `other` exclusion
is pinned in T3's as_idle test (review round), where `_set_attrs` runs
on the `other` state.

## 5. Out of scope

- **`async_add_devices` migration** (`climate.py:69-88`) — separate
  change after this lands (005 rev 2 decision).
- **Platform/entity lifecycle** (registry bootstrap, `async_added_to_hass`
  callbacks, state writes) — the 008 S5 / 010 / Rinnai precedent keeps
  entity construction off the platform machinery; the D4 end-to-end
  entity-wiring follow-up is the analogue for sensors.
- **Physical-device behaviour** — the hardware-gated GET-only
  `test_live_hvac.py` remains the truth source for a real 0x01/0x30.
- **The `set_humidifier_during_heater` service** (`:426-428`) — one-line
  delegation to pychonet's two-EPC `setHeaterHumidifier`; the HVAC
  profile's `apply_set` deliberately raises on unexpected EPCs, so a
  future pin for it will need the profile extended (0xC1/0xC4).

## 6. Findings (report-only — no production change in this PR)

- **F1 — `hvac_mode` can return a non-`HVACMode` value.** A 0xB0 byte
  outside `DICT_41_MODES` decodes to pychonet's `_int` fallback string
  `'Invalid setting'` (`epc_functions.py:108`); `hvac_mode`
  (`climate.py:198-199`) returns it verbatim — a `HVACMode`-typed
  property yielding a raw string the HA UI cannot map (`hvac_action`
  handles the same input safely: warning + IDLE). Review-round
  extension: `_set_attrs` excludes only `auto`/`other` (`climate.py:323`),
  so it also stores the raw string in `_last_mode` — which matters once
  F3 is fixed and `as_idle` can return it; the pin asserts this too.
  Pinned as current behaviour (`test_finding_unknown_mode_byte`); a fix
  (map unknown modes to OFF or IDLE-consistent values) is a follow-up
  proposal.
- **F2 — horizontal-swing list insertions are not gated on 0xA5.**
  `climate.py:538-547` prepends `auto-horiz`/`horiz`/`vert-horiz`
  whenever 0xA1/0xA3 are settable, even when 0xA5 is absent — the
  `SWING_HORIZONTAL_MODE` feature (`:137-141`) stays off, so HA never
  shows the list. Harmless today; pinned as-is
  (`test_t11_horizontal_without_air_horz`).
- **F3 — startup coerces scalar USER_OPTIONS to False, killing
  `other_mode`.** `connectors.py:309-315` keeps only *list* option
  values; every scalar (notably `"other_mode": "as_idle"/"as_off"`,
  written by the options flow's dropdown at `config_flow.py:~545-565`;
  `:429` is the initial `as_off` default in `async_step_finish`) lands
  as `False` in `_user_options`. Consequence: the `as_idle` branches in
  `climate.py:193-195/227-228` are unreachable from a config entry —
  the feature is dead in production. Sibling of 013's F6 (option
  plumbing); **directed first fix-proposal candidate** alongside it.
  T3 therefore sets `_user_options` directly to exercise the property
  mapping itself.
- **F4 — horizontal swing falls back to the vertical option list.**
  `climate.py:533-534`: when `swing_horiz` is unset, the horizontal
  list falls back to `ha_ui_swing` — the *vertical* option — producing
  a horizontal list of vertical positions (e.g. `["vert-horiz",
  "horiz", "auto-horiz", "upper", "central"]` with
  `ha_ui_swing=["upper", "central"]`). Selecting `upper` as the
  horizontal mode then raises `KeyError: 'upper'` in
  `async_set_swing_horizontal_mode` (`AIRFLOW_HORIZ` has no vertical
  key). Needs `swing_horiz` unset or empty, so many setups won't hit
  it; removing the two fallback lines keeps all 31 tests green (no
  test depends on the fallback). Recorded per the review; production
  fix is a follow-up proposal — broken behaviour not pinned (013 F6
  precedent).

## 7. Validation checklist

- [x] Full suite green: `440 passed / 1 skipped` (baseline 409 + 31 new;
      the review round strengthened existing tests, adding none) at
      branch head — `.venv/bin/python -m pytest tests -q`.
- [x] `.venv/bin/black --check tests/ custom_components/` — clean.
- [x] `flake8 custom_components tests --count --select=E9,F63,F7,F82` — 0.
- [x] `python -m compileall -q custom_components tests` — clean.
- [x] Tests-only: the diff touches `docs/` and `tests/` and no
      production file (all four mutation demos reverted, `git status`
      clean outside the new/edited test files).

## 8. Mutation demos (executed at baseline `66b4bfe`, reverted)

Initial round:

- **(a) exclusion-set drop** — remove `"horiz"` from the `_excluded`
  set (`climate.py:505-512`): `test_t6_swing_mode_priority` red — the
  derived-list assertion breaks (the list gains `"horiz"`, and the
  priority-3 fallback would return it). Reverted.
- **(b) priority swap** — check 0xA3 before 0xA1 in `swing_mode`
  (`climate.py:257-264`): `test_t6_swing_mode_priority` red at the
  priority-1 assertion. Reverted.

Review round (PR #305) — the reviewer's two surviving mutations, both
now killed by the round's test fixes:

- **(c) directional-branch disable** — `if abs(frac - 0.5) < 1e-9 ...`
  → `if False ...` in `_normalize_settemp` (`climate.py:580`): T9 red
  at the downward-phase assert (22.5 from 25 must floor to 22, not
  half-up to 23). Killed by the review round's T9 extension. Reverted.
- **(d) exclusion drop** — `("auto", "other")` → `("auto",)` in
  `_set_attrs` (`climate.py:323`): T3's as_idle test red at the
  `_last_mode` assert. Killed by the review round's T3 extension.
  Reverted.

All four demos confirm the pins guard the swing priority contract, the
derivation order and the two mapping branches the review flagged; none
survived.

## 9. Landing notes

Spec and implementation rode together in one PR (AGENTS.md tests-only
flow, 014 precedent). Review approved with two test fixes, landed in
the review-round commit; the §9 wrap-up is done: status flipped, this
file archived, 005 rev-5 link and README index row refreshed. F3 (with
F4) joins 013's F6 as directed fix-proposal candidates for the option
plumbing and the swing-list derivation.