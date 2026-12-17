# Proposal 013: Options flow schema tests (005 D3)

> **Status:** Implemented — merged via PR #303 (merge `6c35018`,
> 2026-12-17): 14 tests (T1-T6 + T2b) in `tests/test_options_flow_schema.py`,
> tests-only at merge; suite 382 passed / 1 skipped.
> **Created:** 2026-12-17 · **Rev 2:** 2026-12-17 (PR #302 review round: F4
> corrected — 0xB0 is the normal HVAC path, not an edge case; F6 added
> report-only and deliberately not pinned; T1/T2b/T5 widened; probatio
> import-order note) · **Rev 3:** 2026-12-17 (implementation note:
> `cv.multi_select` probed behaviourally; PR #303) ·
> **Source:** [005](../005-setup-config-flow-platform-coverage.md)
> rev 2 review guidance ("D3 … tests-only", style fixes deferred)
> **Baseline:** master `615720b`
> **Related:** [008](008-sensor-value-pipeline-tests.md) — the D4 spec this
> mirrors in format (honest seams, mutation verification, findings report-only);
> [002](002-pure-function-tests.md) — precedent for a tests-only pinning
> batch.

---

## 1. Background

The 005 rev 2 review scoped D3 (the options flow schemas,
`custom_components/echonetlite/config_flow.py`) to land second among the five
direction-level areas, **tests-only**: the style findings (misplaced docstring,
now `config_flow.py:372`; `str.strip(x)` at `:182`) are deferred out of this
batch. 005's direction decision was already minimal — "instantiate
`OptionsFlowHandler` with a fake `ConfigEntry`, call the schema builders,
assert field sets/defaults" — so this spec materialises exactly that.

Line references were refreshed against master `615720b`: 005's original D3
range (`:420-597`) predates the 010/004 merges and also missed
`async_step_misc` entirely; the handler is now `:446-650`.

All tests land in `tests/test_options_flow_schema.py`.

## 2. What is under test

| # | Area | Location | Notes |
|---|---|---|---|
| 1 | HVAC schema branch (0x01/0x30) | `config_flow.py:457-565` | per-opcode `USER_OPTIONS` fields `:460-494`; `ha_ui_swing` aggregation `:496-524`; `TEMP_OPTIONS` fields `:526-543`; `other_mode` dropdown `:545-565` |
| 2 | AirCleaner schema branch (0x01/0x35) | `:567-587` | no temps / `other_mode` / `ha_ui_swing` |
| 3 | `MISC_OPTIONS` resolution | `:589-618` | incl. the list-default (`super_energy`) instance lookup |
| 4 | Submit / show-form dispatch | `:620-628` | `user_input` present → create entry |
| — | `async_step_misc` | `:630-650` | **dead code** — its call site is commented out (`:624`); finding F1, record-only, not spec'd |

The option tables live in `const.py`: `USER_OPTIONS` `:1460-1477`,
`TEMP_OPTIONS` `:1485-1516` (defaults from `DEFAULT_CLIMATE_TEMPERATURES`
`:1479-1483`), `MISC_OPTIONS` `:1518-1525`,
`ENABLE_SUPER_ENERGY_DEFAULT` `:1339-1344`. Opcode constants come from
pychonet by name (`HomeAirConditioner.py:94-99`: `ENL_FANSPEED=0xA0`,
`ENL_AUTO_DIRECTION=0xA1`, `ENL_SWING_MODE=0xA3`, `ENL_AIR_VERT=0xA4`,
`ENL_AIR_HORZ=0xA5`, `ENL_HVAC_MODE=0xB0`).

## 3. Test specifications

### Harness contract

- **Real `ConfigEntry`** — the `_make_entry` pattern from
  `test_unload_closure.py:56-70`. `OptionsFlowHandler.__init__` only reads
  `.data` and `.options`, but a real entry is cheap and faithful.
- **Capture stubs for `async_show_form` / `async_create_entry`** assigned on
  the instance, recording kwargs and returning a sentinel. Honest seam: HA's
  form plumbing (`flow_id`, manager initialisation) is not under test, and
  bypassing it keeps the suite independent of `FlowHandler` internals.
- **Schema assertion helper `_fields(schema)`** — walks
  `schema.schema.items()`: the marker's `.schema` is the field name
  (`vol` markers are not stable dict keys), the dict **value** is the field
  validator, and `.default` may be a **factory lambda** — voluptuous wraps
  plain defaults (`default_factory.<locals>.<lambda>`; verified against the
  installed HA/voluptuous while drafting this spec), so call it when
  callable. Defaults are additionally asserted behaviourally via
  `schema({})`; `Coerce`/`Range` behaviour via direct validator calls.
- **`cv.multi_select` returns the validator callable, not a selector
  instance** (implementation note, PR `fix/013-options-flow-schema-tests`):
  selector options are probed behaviourally — each expected key validates,
  each rejected key raises `Invalid`. (`SelectSelector` instances for
  `other_mode` do expose `.config["options"]`.)
- No Wire, no `hass`, no monkeypatching of the production option tables. The
  conftest autouse frame-helper fixture still runs (harmless, as in 002/008).
  The whole harness was prototyped outside the repo at draft time: real
  `ConfigEntry` + capture stubs run `async_step_init` to completion with no
  event-loop bootstrap beyond `asyncio.run`, and every expectation below was
  confirmed against master `615720b`.
- **Import order matters (HA 2026.12):** `homeassistant/__init__.py` calls
  `install_as_voluptuous()`, shadowing the already-imported `voluptuous`
  with probatio. Import `voluptuous` *after* the homeassistant/integration
  imports so `vol.Invalid` resolves to the patched class — a stale binding
  made before the shadowing will not catch the raised
  `probatio.error.MultipleInvalid` (verified while drafting rev 2: the F6
  repro and the temp-range checks raise through the patched stack).

### T1 — HVAC branch, full setmap

Entry: one instance `eojgc=0x01`, `eojcc=0x30`,
`setmap=[ENL_FANSPEED, ENL_AUTO_DIRECTION, ENL_SWING_MODE, ENL_AIR_VERT, ENL_AIR_HORZ, ENL_HVAC_MODE]`
(rev 2: `ENL_HVAC_MODE` included — it is in the setmap of real HVACs, see F4),
`options={}`. Assert:

- Field set: `fan_settings`, `swing_mode`, `auto_direction`, `swing_vert`,
  `swing_horiz`, `ha_ui_swing`, the six `TEMP_OPTIONS` fields, `other_mode`,
  plus the three misc fields (T5).
- `fan_settings` default = **all** `FAN_SPEED_OPTIONS` keys — the
  `isinstance(option_list, dict)` branch (`:480-484`) defaults to every key,
  not `[]`. Surprising; pinned as current behaviour.
- `ha_ui_swing` aggregation (`:497-524`): merged keys of the three swing
  opcodes present, minus the pop-list (`auto`, `non-auto`, `auto-horiz`,
  `not-used`, `horiz`, `vert-horiz`) because `ENL_AIR_VERT` ∈ setmap →
  remaining `{vert, auto-vert, upper, upper-central, central, lower-central,
  lower}`; default = all remaining keys; the selector rejects the popped
  keys (probed behaviourally — see harness note).
- Temp defaults from `DEFAULT_CLIMATE_TEMPERATURES`: `min_temp_heat=16`,
  `max_temp_heat=30`, `min_temp_cool=18`, `max_temp_cool=27`,
  `min_temp_auto=16`, `max_temp_auto=30`; all six `vol.Required`.
- `other_mode` (0xB0 ∈ setmap — the normal path, see F4): exactly **one**
  field, a dropdown selector of `HVAC_MODE_OPTIONS` values, default
  `"as_off"` (`:546`). The `USER_OPTIONS` loop (`:460-494`) inserts the key
  first (list branch → `option_list[0]["value"]` = `"as_off"`); the
  dropdown block's `dict.update` (`:549-565`) replaces **only the
  validator** — the original key, its default and its field position
  survive (verified on HA 2026.12.2). Assert the field count is 1.

### T2 — HVAC branch, minimal setmap

`setmap=[ENL_FANSPEED]` only → `ha_swing_list` empty (`:497`): **no** swing
fields, **no** `ha_ui_swing`; temps, `other_mode` and misc still present
(they are unconditional within the branch).

### T2b — swing without `ENL_AIR_VERT` (no keys popped; rev 2)

`setmap=[ENL_SWING_MODE, ENL_AUTO_DIRECTION]` → `ha_swing_list` non-empty
but the pop-list block (`:501-510`) is skipped (`ENL_AIR_VERT` ∉ setmap):
`ha_ui_swing` default = **all 8 merged keys** — `{vert, horiz, vert-horiz,
not-used, auto, non-auto, auto-vert, auto-horiz}` survive, including the
ones the T1 pop-list removes (verified). Selector behaviour: all 8
validate; an out-of-set key (the vertical-airflow `upper`) raises
`Invalid`.

### T3 — AirCleaner branch

Instance `eojgc=0x01`, `eojcc=0x35`, `setmap=[ENL_FANSPEED]` → only
`fan_settings`, default **`[]`** (`:570`) — pin the asymmetry vs T1's
all-keys default (finding F5). No temps, no `other_mode`, no `ha_ui_swing`,
plus the three misc fields.

### T4 — options overrides

Entry `options` carry `fan_settings=["high"]`, `min_temp_heat=20`,
`other_mode="as_idle"`, `ha_ui_swing=["vert"]`, `force_polling=True` on the
T1 instance → each default reflects the stored option instead of the table
default (`:466-473`, `:511-514`, `:529-530`, `:547-548`, `:615`).

### T5 — MISC_OPTIONS resolution (`:589-618`)

- `super_energy`: the list-default branch (`:597-608`) resolves the default
  per instance via `ENABLE_SUPER_ENERGY_DEFAULT.get(eojgc, {}).get(eojcc)`;
  the table is currently **empty** (`const.py:1339-1344`, all entries
  commented out) → lookup misses for every instance → fallback `True`
  (`:608`). Pin the shipped outcome (fallback `True`); exercising the
  hit-path via a monkeypatched table copy is out of scope.
- `batch_size_max`: `vol.Coerce(int)` + `vol.Range(1, 30)` — `"12"` coerces
  to `12`; `0` and `31` raise `vol.Invalid`; default `10`.
- Temperature fields enforce their `TEMP_OPTIONS` ranges (rev 2): for each
  of the six, one value below `min` and one above `max` raises `Invalid`
  (e.g. `min_temp_heat` range 10-25: `9` and `26`; bounds
  `const.py:1486-1516`).
- `force_polling`: `bool`, default `False` when unset.

### T6 — submit path and instance-less entry

- `user_input` not `None` → `async_create_entry` captured with
  `title=""` and `data == user_input` (`:620-623`); no form shown.
- `instances=[]` → no device branch runs; the form is still shown with only
  the three misc fields (the `not any(data_schema_structure)` short-circuit
  at `:620` never fires — finding F3).

## 4. Findings (report-only — no production change in this proposal)

Per the 003/008 convention, observations found while writing the pins are
recorded here and in the PR description, not fixed:

- **F1 — `async_step_misc` is dead code with a divergent default**
  (`config_flow.py:630-650`). Its call site is commented out (`:624`). If
  ever revived, its `super_energy` default is the **raw unresolved** list
  `[ENABLE_SUPER_ENERGY_DEFAULT, True]` (`:639`), unlike the per-instance
  resolved version in `async_step_init` (`:597-608`) — a revived step would
  put a list into a `bool` field. Record-only; not spec'd.
- **F2 — dead assignment** `default_temp = TEMP_OPTIONS[option]["min"]`
  (`:528`): always overwritten by the `:529-532` if/else.
- **F3 — unreachable empty-schema branch** (`:620`): `MISC_OPTIONS` always
  contributes three fields, so `data_schema_structure` is never empty and
  `not any(...)` never fires.
- **F4 — `other_mode` double-construction is the *normal* path, and the
  replacement keeps the original key** (`config_flow.py:460-494` vs
  `:549-565`; rev 2 correction per the PR #302 review). Real HVACs carry
  `ENL_HVAC_MODE` (0xB0) in their setmap whenever the operation mode is
  settable — `enumerate_instances` stores the device's whole setmap
  (`:230`, `:262`); `NON_SETUP_SINGLE_ENTITY` (`const.py:1347-1377`) only
  suppresses duplicate *entity* setup in the platform modules and never
  touches the config-entry data (rev 1 misread it as excluding 0xB0 from
  the flow). The `USER_OPTIONS` loop therefore adds an `other_mode`
  multi_select field first; the dropdown block's `dict.update` replaces
  **only the validator** — voluptuous markers compare equal, so the
  original key, its default and its field position survive (verified on
  HA 2026.12.2: one field, dropdown, default `"as_off"`). The outcome is
  correct because both construction paths compute the same default
  (override-aware at `:466-473` and `:547-548`); the construction is
  merely confusing. T1 pins the shipped result.
- **F5 — HVAC vs AirCleaner default asymmetry**: `fan_settings` defaults to
  all option keys for HVAC (T1) but `[]` for AirCleaner (T3). Pinned on both
  sides; intent unknown.
- **F6 — multi-instance `ha_ui_swing` mixes defaults and options**
  (`config_flow.py:517-524`; rev 2, report-only per the PR #302 review).
  Two HVAC instances in one entry both write the `ha_ui_swing` key:
  `dict.update` keeps the **first** instance's key/default but the **last**
  instance's validator options. Repro (verified on HA 2026.12.2; the
  reviewer hit it on 2025.1.4): instances with setmaps `[0xA3, 0xA4]` then
  `[0xA3]` — the surviving default is the **6 keys left after the first
  instance's pop** (`upper` included) while the selector only allows the
  second instance's 4 swing keys, so `schema({})` raises `Invalid: upper is
  not a valid option at 'ha_ui_swing'` — the form's own defaults fail
  validation and the user cannot save the options without editing that
  field. Probably
  uncommon, but a real dead-end. **Deliberately not pinned** (the one
  exception to §5.3): a behaviour that blocks the UI is a defect to fix in
  a later proposal, not a contract to enshrine.

## 5. Design decisions

1. **No Wire, no `hass`, no entity.** Schema construction is pure logic over
   config-entry data — exactly 005's prediction. The conftest autouse
   frame-helper fixture still runs (harmless, as in 002/008).
2. **Capture stubs at the HA boundary** (`async_show_form` /
   `async_create_entry`), real `ConfigEntry` for the data side. The seam is
   declared in the test docstrings (004 precedent: "honest seams").
3. **Pin current behaviour, including surprises**, with the finding flagged
   in the test docstring (002/008 precedent): the all-keys `fan_settings`
   default (T1) and the `[]` AirCleaner default (T3) are both pinned. A
   future fix must consciously update the pin. **Exception (rev 2):** F6's
   broken multi-instance behaviour is *not* pinned — see §4 F6.
4. **Mutation verification instead of red→green** (tests-only batch; 008's
   S5 precedent): see §7.

## 6. Non-goals

- No production change (tests-only batch; F1-F6 are findings for a future
  fix proposal). The deferred style fixes (misplaced docstring `:372`,
  `str.strip` `:182`) stay out per 005 rev 2.
- No `async_step_misc` coverage (dead code — F1).
- No fix for F6 (multi-instance `ha_ui_swing` default/options mix) — a
  later proposal; F6 is recorded and left unpinned here.
- No `ConfigFlow.async_step_user` / `init_discover` / IP-change logic — that
  is 005 D2 territory.
- No `async_setup_entry` budgets / two-pass setup — that is 005 D1.
- No climate trait-mapping tests — that is 005 D5.

## 7. Validation checklist

- [ ] `.venv/bin/python -m pytest tests/test_options_flow_schema.py -v`
      green from the repo root.
- [ ] Mutation demo (008/PR #294 precedent): (a) drop one key from the
      `ha_ui_swing` pop-list (`config_flow.py:502-509`), (b) change a
      `TEMP_OPTIONS` default (`const.py`) — T1 red both times, then reverted
      (`git diff` clean).
- [ ] Full suite (`.venv/bin/python -m pytest tests -v`) still green.
- [ ] `.venv/bin/black --check tests/ custom_components/` clean.
- [ ] `flake8 custom_components tests --count --select=E9,F63,F7,F82` and
      `python -m compileall -q custom_components tests` clean.
- [ ] `git diff --stat` touches only `docs/` and `tests/` (no production
      file).
