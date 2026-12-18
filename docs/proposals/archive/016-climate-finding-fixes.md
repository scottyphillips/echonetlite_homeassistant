# Proposal 016: Climate finding fixes (015 F1/F3/F4)

> **Status:** Implemented — via PR #307 (merge `6ef2e39`): test-first implementation after the approved spec (PR #306; review rounds 1-4, landing order F1 → F3 → F4). Review verdicts: round 1 — mergeable, five follow-ups resolved (§7); round 2 — PR-text corrections; round 3 — body trimmed for the squash-merge history. Gates: 448 passed / 1 skipped; black, flake8, compileall clean.
> **Created:** 2026-12-18 · **Baseline:** master `f627b4a` (post-015)
> **Source:** [015](015-climate-trait-mapping-tests.md) §6
> findings F1/F3/F4 — recorded report-only when the 015 suite pinned
> them; F4 was reviewer-reported during the PR #305 round. The maintainer
> directed these into one fix proposal.
> **Related:** [013](013-options-flow-schema-tests.md) F6 — the
> sibling option-plumbing finding (different layer: flow schema vs
> startup consumption; F6 stays there); [005](../005-setup-config-flow-platform-coverage.md)
> rev 5 — the direction record that named F3/F4 directed fix-proposal
> candidates; [008](008-sensor-value-pipeline-tests.md) /
> [010](010-deprecated-climate-members.md) — existing climate
> pins the fixes below must not break.

---

## 1. Background

The 015 trait-mapping suite exercised the climate platform against a
real `EchonetClimate` over the Wire HVAC profile and surfaced four
behavioural findings. They shipped report-only (015 §6) because 015 is
tests-only and pinning broken behaviour as "current" was the agreed
treatment. Three are real bugs with production impact and this proposal
bundles them:

- **F3** — startup coerces scalar USER_OPTIONS values to `False`; an
  options save re-enables `other_mode` / `as_idle` (the listener stores
  scalars as-is) but only until the next restart (§2).
- **F1** — `hvac_mode` can return a raw pychonet decode string instead
  of an `HVACMode`, and `_set_attrs` stores it in `_last_mode`.
- **F4** — the horizontal swing list falls back to the *vertical*
  option list, and selecting a vertical position horizontally raises
  `KeyError`.

**F2 is deliberately out of scope** (§3). F1 and F3 interact (F1's
`_last_mode` half only becomes load-bearing through the `as_idle` path
once F3 lands — §6 records the resolved landing order: F1 first), so
one bundled proposal keeps them together.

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
from any config entry.

A second application site exists: `update_listener`
(`__init__.py:471-498`, registered at `:182`) applies the same
USER_OPTIONS loop on every options save, but its non-list branch
stores the scalar **as-is** — no coercion, no validation. So the
feature is not dead everywhere: `as_idle` is dead at startup and after
every reload (the connectors loop), and works only after an options
save — until the next restart.

**Fix:** mark the scalar entry explicitly in `USER_OPTIONS`
(`const.py:1460-1477`) — add `"scalar": True` to the `ENL_HVAC_MODE`
entry — and extract **one shared helper** that applies the schema to
an entry value, called from **both** application sites: the connectors
startup loop (`connectors.py:309-315`) and `update_listener`
(`__init__.py:474-498`). The two sites disagree today (startup coerces
to `False`, the listener stores as-is); the helper makes them agree,
validated:

- scalar entry: store the value only when it is one of
  `HVAC_MODE_OPTIONS` keys (`const.py:1456` — `{"as_off", "as_idle"}`);
  anything else (hand-edited entry, legacy value) falls back to `False`
  (today's behaviour).
- list entries: unchanged, including the empty-list → `False` rule.

Audit: today `other_mode` is the only non-list (Select) option — the
flow schema makes every other entry MultiSelect (always a list) — so
the helper's `False` fallback for non-list, non-scalar values changes
nothing for flow-produced entries (including the listener's as-is
branch, which today only ever fires for `other_mode`); it only
hardens hand-edited entries.

Rejected alternatives: shape-inference from `option_list` (the
`other_mode` entry's `option_list` is a list of `{"value", "label"}`
dicts while the others are dicts of strings — implicit and fragile);
hard-coding `option == ENL_HVAC_MODE` in the loop (works, but the
marker is self-documenting and keeps the schema in `const.py`).

No regression expected for existing behaviour: today `False` and the
stored `"as_off"` compare equal against `== "as_idle"` (both take the
OFF branch); the fix only makes `"as_idle"` survive.

Truthiness note: the only readers of `_user_options[ENL_HVAC_MODE]`
are the two `== "as_idle"` comparisons (`climate.py:193`, `:227`), so
storing `"as_off"` instead of `False` is safe there. The other
readers are `select.py:119-121` (`__init__`: `_user_options[epc_code]
is not False` → `_attr_options = ...`) and the `options` property
(`select.py:139-141`, the same `is not False` check returning the
stored value), and `SELECT_USING_USER_OPTIONS["0x1-0x30"]`
lists `ENL_HVAC_MODE` (`select.py:72-79`) — a stored string would
land in both. Currently unreachable: `ENL_HVAC_MODE` is in
`NON_SETUP_SINGLE_ENTITY` for 0x01/0x30 (`const.py:1347-1350`), so no
select entity is ever set up for 0xB0 — but `update_listener`'s as-is
storage already exposes this today after an options save. Latent trap
if that exclusion ever changes.

### F1 — unknown 0xB0 byte leaks a raw string out of `hvac_mode`

**Current** (`climate.py:183-199`): pychonet decodes a 0xB0 byte outside
`DICT_41_MODES` to the string `'Invalid setting'`
(`epc_functions.py:108`). `hvac_mode`'s final `else: return _val`
returns it verbatim — an `HVACMode`-typed property yielding a raw
string the HA UI cannot map. `hvac_action` handles the same input
safely (warning + `HVACAction.IDLE`, `climate.py:231-233`) — no type
violation there; its logging policy is brought in line below (return
value for unknown values unchanged). `_set_attrs`
(`climate.py:312-324`) excludes only
`"auto"`/`"other"` (`:323`), so it also stores
`'Invalid setting'` in `_last_mode` — which the `as_idle` path would
return verbatim once F3 lands.

**Fix:** validate against the `HVACMode` enum values in `hvac_mode`
and `_set_attrs`, and give `'off'` an explicit branch in
`hvac_action`:

- `hvac_mode` else-branch: the decoded values that are valid
  `HVACMode` strings (`HVACMode` is a StrEnum) return as-is —
  `cool`/`heat`/`dry`/`fan_only` **and `off`**: pychonet's table maps
  0xFF → `'off'` (`HomeAirConditioner.py:39-48`), a legitimate decode
  that must be accepted silently. Anything else → warning (policy
  below) + `HVACMode.OFF`. (`"auto"` and `"other"` never reach the
  else — handled above.) OFF is the safe mapping: the device is
  reporting a mode we cannot represent, and showing OFF lets the user
  re-assert a known mode. Alternative considered: IDLE-consistent
  mapping to match `hvac_action`'s unknown branch — rejected because
  `hvac_mode` must return a member of `hvac_modes`, and OFF is the
  only universally available one.
- `_set_attrs`: add the same membership guard alongside the existing
  exclusion, extended to `("auto", "other", "off")`, so `_last_mode`
  only ever holds valid `HVACMode` values. Settling the `'off'`
  question: **do not record it** — `'off'` is not a running mode, and
  recording it would make `as_idle` return OFF instead of the last
  running mode after a status-ON 0xFF reading. (Today `'off'` *is*
  recorded — it is not in the `("auto", "other")` exclusion — so this
  is a deliberate behaviour change, observable only under `as_idle`,
  the sole reader of `_last_mode` (`climate.py:195`); `hvac_mode`
  still returns `'off'` from its else-branch, the guard just skips
  recording it, silently like `"auto"`/`"other"`.) Correct
  standalone; load-bearing once F3 makes the `as_idle` return path
  live.
- `hvac_action`: exempt `'off'` from the unknown branch. With status
  ON and 0xB0 = `0xFF`, `'off'` currently falls into the unknown
  branch (warning + `HVACAction.IDLE`, `climate.py:231-233`) — a
  spurious warning for a legitimate decode, which is exactly what the
  silent `'off'` acceptance elsewhere is meant to solve. Add an
  `elif mode == "off"` branch returning `HVACAction.OFF` (the natural
  mapping) before the unknown branch. Unknown values still warn
  (once per decoded string) and return IDLE.
- Logging policy: `hvac_mode` is read on every state write, so a
  device persistently reporting an unknown byte would log a warning on
  every poll. Warn **once per distinct unknown decoded string**, then
  log at debug (review round 1 follow-up 2: pychonet's fallback maps
  every unknown byte to the same `'Invalid setting'` string and the raw
  byte is not reachable from the entity, so the seen set is keyed on
  the decode, not the byte). The seen-set lives on the entity instance
  and is shared by the `hvac_mode` guard and `hvac_action`'s unknown
  branch (`climate.py:231-233`), so a persistently unknown byte produces
  at most one warning per decoded string per entity — `hvac_action`'s
  warning is brought in line with the same policy (its IDLE return for
  unknown values unchanged; `'off'` now takes its own silent branch
  above).
  Implementation note: the seen-set is initialised in
  `EchonetClimate.__init__` next to `_last_mode` (`climate.py:149`) —
  the properties can be read before any lazy init would run.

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
  - update_listener path: an invalid scalar saved via the listener
    (stored as-is today, `__init__.py:495-498`) must now fall back to
    `False` like startup, and a valid `"as_idle"` must survive. No
    existing test calls `update_listener()` directly; reuse the real
    `ConfigEntry` harness pattern (tests/test_setup_budgets.py:71,
    tests/test_unload_closure.py:57) with `make_connector`.
- **F1** (`tests/test_climate_traits.py`): flip 015's pin
  (`test_finding_unknown_mode_byte`) — `hvac_mode` now returns
  `HVACMode.OFF`. The flipped pin reads both `hvac_mode` and
  `hvac_action` on the same unknown value, and the shared seen-set
  means **one warning total across the two properties** — assert the
  combined `caplog` count, not one per property (a second poll of the
  same value logs at debug). `_last_mode` keeps the last valid mode.
  New — the `_set_attrs` guard test, in three steps (an unknown byte
  alone cannot reach the `as_idle` path: it takes `hvac_mode`'s
  else-branch and returns OFF): wire.mode = `0x43` (heat) +
  `_set_attrs()`; then `0x50` (unknown) + `_set_attrs()`; then `0x40`
  (`'other'`) with `as_idle` → `hvac_mode == HVACMode.HEAT`, never
  `'Invalid setting'`. `as_idle` is set on `_user_options` directly —
  the F1 PR lands before F3 (§6), so the entry path is not live yet.
  New — the `'off'` decode (0xB0 = `0xFF`, status ON): `hvac_mode`
  returns `HVACMode.OFF` and `hvac_action` returns `HVACAction.OFF`,
  neither warns (red pre-fix via `hvac_action`: warning + IDLE). The
  same test pins the recording decision: set heat first, then read
  0xFF — `_last_mode` still holds HEAT, because `'off'` is not
  recorded (pre-fix it would be, so that assertion is red pre-fix
  too).
- **F4** (`tests/test_climate_traits.py`): new test — 0xA5 settable,
  `ha_ui_swing=["upper", "central"]`, no `swing_horiz`. No existing
  test depends on the fallback, so this is the only guard: assert the
  KeyError path directly — the horizontal list contains no vertical
  positions, and `async_set_swing_horizontal_mode("upper")` (a
  vertical position) does not raise. Red pre-fix (the fallback list
  yields `KeyError: 'upper'`), green post-fix.
- **Mutation demos** (executed, results recorded, reverted): (a) revert
  the F3 scalar branch (shared helper, both sites) → startup /
  listener tests red; (b) drop the F1 membership guard in `hvac_mode`
  and/or `_set_attrs` → flipped pin / three-step test red; (c) restore
  the F4 `elif` → F4 test red; (d) drop `"off"` from the `_set_attrs`
  exclusion or remove `hvac_action`'s `elif mode == "off"` branch →
  the new `'off'` test red (backs the recording decision and the
  silent-OFF mapping with a real guard).
  Results (implementation branch, executed 2026-12-18, all reverted,
  tree clean afterwards): (a) scalar branch storing raw →
  `test_f3_startup_unknown_scalar_coerces_to_false` and
  `test_f3_update_listener_other_mode` red — the valid-scalar pins
  unaffected, as expected; (b) `hvac_mode` guard dropped →
  `test_finding_unknown_mode_byte` red, `_set_attrs` guard dropped →
  `test_f1_invalid_setting_not_recorded_as_idle` red; (c) fallback
  `elif` restored →
  `test_f4_horizontal_list_excludes_vertical_positions` red; (d)
  `"off"` exclusion dropped → and the action `elif` removed →
  `test_f1_off_decode_is_silent_and_unrecorded` red both times.

## 5. Validation checklist (implementation PR)

- [x] Full suite green: `.venv/bin/python -m pytest tests -q` — 447
      passed / 1 skipped (440 baseline + 7 new; the flipped pin and the
      T3 flip are modifications, not additions).
- [x] `.venv/bin/black --check tests/ custom_components/` — clean.
- [x] `flake8 custom_components tests --count --select=E9,F63,F7,F82` — 0.
- [x] `python -m compileall -q custom_components tests` — clean.
- [x] Four mutation demos run and reverted; results recorded in §4.
- [x] 015's flipped pins/T3 case updated in place (the archived 015
      doc stays as the historical record; its §6 findings now point
      here via the README row).

## 6. Landing notes

Proposal-first: this PR carries the spec only. After review approval the
implementation lands as a separate test-first PR.

**Landing order (resolved in the PR #306 review round): F1 → F3 →
F4.** The reviewer's open question — F3 before F1 opens a window where
`as_idle` is live but the `_last_mode` validity guard has not landed,
so a device reporting an unknown byte between the two merges could
have `'Invalid setting'` returned through the `as_idle` path — is
resolved by reordering rather than by a release caveat: F1's guard is
correct standalone and independent of F3, so landing it first closes
the leak before the `as_idle` path goes live. F4 is independent of
both and lands last. Consequence for §4: the F1 PR's three-step test
sets `as_idle` directly on `_user_options` (the entry path is not live
until F3 lands); F3's T3 flip to the config-entry path follows in the
F3 PR. (Maintainer may override — if the order changes, only §4's
`as_idle` direct-set note needs revisiting.)

On merge: flip this row to Implemented, and add the pointer to 005's
rev-5 paragraph (findings "directed fix-proposal candidates" → 016).

## 7. Review round 1 (PR #307)

Reviewer verdict: mergeable, nothing blocking; five follow-ups, all
resolved on the implementation branch in a single review-round commit:

1. **Absent decode (`None`).** Status ON with `data.get(ENL_HVAC_MODE)`
   `None` (0xB0 not in getmap, or read before the first poll) fell into
   the unknown branch — a spurious "Unknown HVAC mode None" warning.
   Now an explicit guard in `hvac_mode` returns `HVACMode.OFF` silently,
   with a parallel silent `HVACAction.IDLE` branch in `hvac_action` (the
   shared seen-set would otherwise still warn from that property).
   Pinned by `test_f1_review_absent_mode_decode_is_silent` (T4's pop
   trick for the absent-data shape; red pre-fix on the warning
   assertion).
2. **Warn-once is per decoded string, not per byte.** The raw EPC byte
   is not reachable from the entity — coordinator data holds decoded
   strings and pychonet keeps no raw per-EPC cache — so the seen set
   stays keyed on the decode and the wording is corrected throughout
   (§2, the `climate.py` comments, the README row, test docstrings).
   The flipped pin now also reads a second distinct unknown byte
   (0x51): the same `'Invalid setting'` string, already seen, demoted
   to debug — documenting the consequence explicitly.
3. **OFF-mode / IDLE-action on an unknown byte is deliberate.** The two
   properties have different type contracts: `hvac_mode` must return an
   `HVACMode` and IDLE is not one (§2: OFF is the only universally
   available member), while `hvac_action`'s OFF stays reserved for
   status-OFF and the `'off'` decode — mapping an unrepresentable mode
   to OFF would conflate a decode gap with a real off state. Documented
   in both branches and the flipped pin; the asserted pairing is kept.
4. **`_set_attrs` cleanup**: the leading `mode and` was redundant
   (`""` is not in `_HVAC_MODE_VALUES`, and `None` fails membership
   too). Removed; black collapses the condition.
5. **Release notes** added to the PR description: F1 — a device that is
   ON with an unknown mode byte now reports OFF (behaviour change);
   F4 — users with `ha_ui_swing` set and `swing_horiz` unset see the
   horizontal list change from the leaked vertical positions to the
   full `AIRFLOW_HORIZ` defaults (intended fix, user-visible). The F3
   red-pin distinction is kept in the PR text:
   `test_f3_startup_unknown_scalar_coerces_to_false` passes pre-fix by
   design (it pins the preserved fallback for unknown scalars); the
   demonstrated red pins are the startup as_idle-survival test, the T3
   flip, as_off e2e, the listener bogus pin, and demo (a). Timestamp
   cosmetic checked: the branch commits are 2026-12-18 +1100, matching
   §4 — no doc change needed.
