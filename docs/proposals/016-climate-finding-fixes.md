# Proposal 016: Climate finding fixes (015 F1/F3/F4)

> **Status:** Proposed
> **Created:** 2026-12-18 · **Baseline:** master `f627b4a` (post-015)
> **Source:** [015](archive/015-climate-trait-mapping-tests.md) §6
> findings F1/F3/F4 — recorded report-only when the 015 suite pinned
> them; F4 was reviewer-reported during the PR #305 round. The maintainer
> directed these into one fix proposal.
> **Related:** [013](archive/013-options-flow-schema-tests.md) F6 — the
> sibling option-plumbing finding (different layer: flow schema vs
> startup consumption; F6 stays there); [005](005-setup-config-flow-platform-coverage.md)
> rev 5 — the direction record that named F3/F4 directed fix-proposal
> candidates; [008](archive/008-sensor-value-pipeline-tests.md) /
> [010](archive/010-deprecated-climate-members.md) — existing climate
> pins the fixes below must not break.

---

## 1. Background

The 015 trait-mapping suite exercised the climate platform against a
real `EchonetClimate` over the Wire HVAC profile and surfaced four
behavioural findings. They shipped report-only (015 §6) because 015 is
tests-only and pinning broken behaviour as "current" was the agreed
treatment. Three are real bugs with production impact and this proposal
bundles them:

- **F3** — startup coerces scalar USER_OPTIONS values to `False`, making
  the `other_mode` / `as_idle` feature dead in production.
- **F1** — `hvac_mode` can return a raw pychonet decode string instead
  of an `HVACMode`, and `_set_attrs` stores it in `_last_mode`.
- **F4** — the horizontal swing list falls back to the *vertical*
  option list, and selecting a vertical position horizontally raises
  `KeyError`.

**F2 is deliberately out of scope** (§3). F1 and F3 interact (F1's
`_last_mode` half only becomes reachable through the `as_idle` path
once F3 lands), so one bundled proposal keeps the fix ordering coherent.

Per AGENTS.md, production changes need an approved proposal first — this
PR is docs-only; the implementation follows as a separate test-first PR.

## 2. Fix designs

### F3 — scalar option values coerced to `False` at startup

**Current** (`connectors.py:309-315`): the USER_OPTIONS application loop
stores only non-empty *lists*; every other value lands as `False`:

```python
if isinstance(option_value, list) and len(option_value) > 0:
    self._user_options[option] = option_value
else:
    self._user_options[option] = False
```

`other_mode` is the one **scalar** (Select) option — `"as_idle"` /
`"as_off"`, written by the options-flow dropdown
(`config_flow.py:~545-565`; `:429` is the initial `as_off` default in
`async_step_finish`). Every discovered entry therefore carries
`other_mode: "as_off"` (pinned in `tests/test_discovery_flow.py`), which
the loop turns into `False` — and the `as_idle` branches in
`climate.py:193-195` (`hvac_mode`) and `climate.py:227-228`
(`hvac_action`) compare against `"as_idle"`, so they are unreachable
from any config entry. The feature is dead in production.

**Fix:** mark the scalar entry explicitly in `USER_OPTIONS`
(`const.py:1460-1477`) — add `"scalar": True` to the `ENL_HVAC_MODE`
entry — and branch on it in the connectors loop:

- scalar entry: store the value only when it is one of
  `HVAC_MODE_OPTIONS` keys (`const.py:1456` — `{"as_off", "as_idle"}`);
  anything else (hand-edited entry, legacy value) falls back to `False`
  (today's behaviour).
- list entries: unchanged, including the empty-list → `False` rule.

Rejected alternatives: shape-inference from `option_list` (the
`other_mode` entry's `option_list` is a list of `{"value", "label"}`
dicts while the others are dicts of strings — implicit and fragile);
hard-coding `option == ENL_HVAC_MODE` in the loop (works, but the
marker is self-documenting and keeps the schema in `const.py`).

No regression expected for existing behaviour: today `False` and the
stored `"as_off"` compare equal against `== "as_idle"` (both take the
OFF branch); the fix only makes `"as_idle"` survive.

### F1 — unknown 0xB0 byte leaks a raw string out of `hvac_mode`

**Current** (`climate.py:183-199`): pychonet decodes a 0xB0 byte outside
`DICT_41_MODES` to the string `'Invalid setting'`
(`epc_functions.py:108`). `hvac_mode`'s final `else: return _val`
returns it verbatim — an `HVACMode`-typed property yielding a raw
string the HA UI cannot map. `hvac_action` handles the same input
safely (warning + `HVACAction.IDLE`, `climate.py:231-233`) — no type
violation there, unchanged by this fix. `_set_attrs` (`climate.py:312`
-`324`) excludes only `"auto"`/`"other"` (`:323`), so it also stores
`'Invalid setting'` in `_last_mode` — which the `as_idle` path would
return verbatim once F3 lands.

**Fix:** validate against the `HVACMode` enum values in both places:

- `hvac_mode` else-branch: `cool`/`heat`/`dry`/`fan_only` (the decoded
  values that are valid `HVACMode` strings — `HVACMode` is a StrEnum)
  return as-is; anything else → `_LOGGER.warning` + `HVACMode.OFF`.
  (`"auto"` and `"other"` never reach the else — handled above.) OFF
  is the safe mapping: the device is reporting a mode we cannot
  represent, and showing OFF lets the user re-assert a known mode.
  Alternative considered: IDLE-consistent mapping to match
  `hvac_action`'s unknown branch — rejected because `hvac_mode` must
  return a member of `hvac_modes`, and OFF is the only universally
  available one.
- `_set_attrs`: add the same membership guard alongside the existing
  `("auto", "other")` exclusion, so `_last_mode` only ever holds valid
  `HVACMode` values. Correct standalone; load-bearing once F3 makes the
  `as_idle` return path live.

### F4 — horizontal swing list falls back to the vertical option

**Current** (`climate.py:529-536`): when `swing_horiz` is unset, the
`elif` at `:533-534` falls back to `ha_ui_swing` — the *vertical*
option — producing a horizontal list of vertical positions (e.g.
`["vert-horiz", "horiz", "auto-horiz", "upper", "central"]` with
`ha_ui_swing=["upper", "central"]`). Selecting `upper` as the
horizontal mode then raises `KeyError: 'upper'` in
`async_set_swing_horizontal_mode` (`AIRFLOW_HORIZ` has no vertical
key). Needs `swing_horiz` unset or empty, so many setups won't hit it.
The PR #305 review verified that removing the two fallback lines keeps
all 31 climate tests green — no test depends on the fallback.

**Fix:** delete the `elif _modes := ...get(OPTION_HA_UI_SWING)` branch
(`climate.py:533-534`); an unset `swing_horiz` falls through to
`DEFAULT_SWING_HORIZ_MODES` (`:536`). `ha_ui_swing` stays
vertical-only — its derivation use in the vertical block is unaffected.
The reviewer's code-reading found no intended purpose for the fallback
(copy-paste from the vertical block); if a future device genuinely
shares the lists, that belongs in option plumbing, not here.

## 3. Out of scope

- **F2 — horizontal list insertions not gated on 0xA5.** Harmless as
  recorded (015 §6): the derived list is unused unless the
  SWING_HORIZONTAL_MODE feature flag is on, and 015 T6/T8 pin the
  current derivation. A "fix" changes nothing observable; revisit only
  if the derivation block is reworked (e.g. together with the F4 area).
- **`async_add_devices` migration** (`climate.py:69-88`) — 005 rev 2
  keeps it the separate next change.
- **013 F6** — stays in the options-flow-schema territory; F3 here is
  its sibling but a different layer (startup consumption vs flow
  schema).

## 4. Test plan (test-first)

Each guarding test is written, run and shown **failing** before its fix,
per AGENTS.md.

- **F3** (`tests/test_connector_polling.py` for the startup half,
  `tests/test_climate_traits.py` for the end-to-end half):
  - startup: connector from a fake entry with
    `options={"other_mode": "as_idle"}` →
    `_user_options[ENL_HVAC_MODE] == "as_idle"`; invalid value
    (`"bogus"`) → `False`.
  - end-to-end on Wire: 0xB0 = `0x40` with `as_idle` → `hvac_mode`
    returns the last concrete mode, `hvac_action` IDLE; `as_off` → OFF.
  - regression: list options unchanged (fan/swing lists still stored;
    empty list → `False`).
  - flip 015 T3's as_idle case to go through the config entry instead
    of setting `_user_options` directly — 015 §4 noted the direct-set
    was a workaround for F3.
- **F1** (`tests/test_climate_traits.py`): flip 015's pin
  (`test_finding_unknown_mode_byte`) — `hvac_mode` now returns
  `HVACMode.OFF` + warning; `_last_mode` keeps the last valid mode.
  New: unknown byte while heating under `as_idle` → `hvac_mode`
  returns the last valid mode, never `'Invalid setting'` (exercises
  the `_set_attrs` guard through the F3 path).
- **F4** (`tests/test_climate_traits.py`): new test — 0xA5 settable,
  `ha_ui_swing=["upper", "central"]`, no `swing_horiz` → the horizontal
  list contains no vertical positions; setting a horizontal mode never
  raises.
- **Mutation demos** (executed, results recorded, reverted): (a) revert
  the F3 scalar branch → startup test red; (b) drop the F1 membership
  guard in `hvac_mode` → flipped pin red; (c) restore the F4 `elif` →
  F4 test red.

## 5. Validation checklist (implementation PR)

- [ ] Full suite green: `.venv/bin/python -m pytest tests -q`.
- [ ] `.venv/bin/black --check tests/ custom_components/` — clean.
- [ ] `flake8 custom_components tests --count --select=E9,F63,F7,F82` — 0.
- [ ] `python -m compileall -q custom_components tests` — clean.
- [ ] Three mutation demos run and reverted; results recorded in §4.
- [ ] 015's flipped pins/T3 case updated in place (the archived 015
      doc stays as the historical record; its §6 findings now point
      here via the README row).

## 6. Landing notes

Proposal-first: this PR carries the spec only. After review approval the
implementation lands as a separate test-first PR (§4 order: F3 → F1 →
F4, so each fix's guards can ride the previous one's plumbing — F1's
`_last_mode` guard is load-bearing only once F3 makes `as_idle` live).
On merge: flip this row to Implemented, and add the pointer to 005's
rev-5 paragraph (findings "directed fix-proposal candidates" → 016).