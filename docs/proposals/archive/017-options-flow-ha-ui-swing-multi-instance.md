# Proposal 017: Options flow — multi-instance `ha_ui_swing` fix (013 F6)

> **Status:** Implemented — via PR #308 (merge `af9edb4`): test-first
> implementation after approval on master (`4e33e01`); review rounds 1-2
> (index row added — it was missed at approval; R6 consumer verification
> via the `SWING_MODE` feature gate; R3 scalar-guard case + mutation (c);
> R7 submit-path pin; inline Appendix A repro; §5 refresh). Review
> verdict: approved. Gates: 457 passed / 1 skipped; CI green (test job
> 3m10s); black, flake8, compileall clean.
> **Created:** 2026-12-18 · **Rev 2:** 2026-12-18 (D1/D2 decided by the
> maintainer, §6) · **Baseline:** master `b15c4bf` (the tracker's
> baseline; line refs below were checked against that tree)
> **Source:** [013](013-options-flow-schema-tests.md) §4 F6 —
> recorded report-only, deliberately unpinned, and named the "directed first
> fix-proposal candidate" by the 013/015 reviews. Tracker key `013-F6`
> ([outstanding-tasks](../../outstanding-tasks.md) §1).
> **Related:** [016](016-climate-finding-fixes.md) §3 — explicitly
> left F6 out (sibling option-plumbing bug, different layer: flow schema vs
> startup consumption); [013](013-options-flow-schema-tests.md) —
> the harness this proposal reuses and the pins it must not break.

---

## 1. Background

`OptionsFlowHandler.async_step_init` (`config_flow.py:451`) builds one form
for the whole config entry by looping over `self._config_entry.data["instances"]`.
For each HVAC instance (0x01/0x30) with a swing opcode in its setmap
(`ha_swing_list`, `:460-464`) it builds a per-instance `ha_ui_swing`
choice list (`:496-524`): the merged option lists of 0xA1/0xA3/0xA4, minus a
pop-list when 0xA4 is settable.

That list is **instance-dependent**, but the field is written with
`data_schema_structure.update({vol.Optional("ha_ui_swing", default=…): cv.multi_select(option_list)})`.
Voluptuous markers with the same field name are equal, so for a second HVAC
instance `dict.update` keeps the **first** instance's marker (and its
default) and replaces only the **value** (the validator) with the **last**
instance's. The form then ships a default that its own validator rejects.

Reproduced offline (voluptuous + the repo's real `const.py` option tables;
Appendix A) for the 013 §4 repro, instance setmaps `[0xA3, 0xA4]` then
`[0xA3]`:

| | choices |
|---|---|
| instance 1 (0xA3+0xA4, after pop) | `vert, upper, upper-central, central, lower-central, lower` |
| instance 2 (0xA3 only) | `not-used, vert, horiz, vert-horiz` |
| surviving default (first) | instance 1's six keys |
| surviving validator (last) | instance 2's four keys |
| default keys the validator rejects | `upper, upper-central, central, lower-central, lower` |

`schema({})` therefore raises and the user **cannot save the options**
without editing the field. Swapping the instance order does **not** help:
the default becomes instance 2's four keys, of which `not-used`, `horiz`
and `vert-horiz` fall outside instance 1's validator (§ Appendix A, also
reproduced). The failure is order-independent whenever the two lists
differ.

Two further facts shape the design:

- **The option is per entry, applied to every HVAC entity.**
  `climate.update_option_listener` (`climate.py:524-533`) does
  `self._attr_swing_modes = list(_modes)` verbatim for each instance's
  entity, with no filtering by that instance's capabilities. Whatever is
  saved must therefore be valid for **every** HVAC instance.
- **An unsupported mode is not harmless.** `async_set_swing_mode`
  (`climate.py:402-416`) sends any mode that is not in the 0xA1/0xA3 sets
  to `setAirflowVert`, so offering instance 2 a vertical position it has no
  0xA4 for sends a SET for an EPC it does not implement — the same failure
  class 016 F4 closed for the horizontal list.

A related latent dead-end shares the root cause: the **default is not
constrained to the validator's choices**. A saved `ha_ui_swing` containing
a key no longer offered (e.g. after the device's setmap changed) fails the
same way even with a single instance. Reproduced in Appendix A.

## 2. Fix design

Make the invariant explicit: **the field's default is always a subset of
the field's allowed choices, and the allowed choices are valid for every
HVAC instance in the entry.**

1. **Compute the allowed choices once, across instances.** Extract the
   existing per-instance list-building logic (`:497-509`) unchanged into a
   helper returning the choice dict for one setmap, and take the
   **intersection** over all HVAC instances that have a non-empty list,
   preserving the first such instance's key order (and labels).
2. **Write the field with that one dict** at every instance that exposes
   the field today (same `ha_swing_list` gate), so the repeated
   `dict.update` writes identical key, default and validator — the
   collision becomes harmless instead of being the bug.
3. **Clamp the default to the allowed choices.** Fresh entry: all allowed
   keys (unchanged). Saved value present: `[k for k in saved if k in
   allowed]`, guarded by `isinstance(saved, list)` (a hand-edited scalar is
   treated as unset, matching 016 F3's hardening). An explicitly saved `[]`
   stays `[]`.
4. **Empty intersection ⇒ omit the field.** If the instances share no
   choices (e.g. an 0xA1-only unit and an 0xA4-only unit — reproduced, §
   Appendix A), `ha_ui_swing` is not offered. This is safe: with the option
   unset, `climate` already derives a per-instance list from each device's
   own setmap (`climate.py:534-580`).

Single-instance behaviour is **identical** to today for every input except
the stale-key case in (3), which today dead-ends. Existing pins T1/T2b/T4
are the regression guard (§4).

**Why an instance with no swing opcodes does not constrain (R6, review
round).** An HVAC instance with none of 0xA1/0xA3/0xA4 in its setmap has
no opinion on the option — its per-instance list is empty, so it is
excluded from the intersection rather than forcing it empty. Verified
safe at the consumer: `EchonetClimate.__init__` only enables the
`SWING_MODE` feature when 0xA4 or 0xA3 is settable
(`climate.py:141-144`), so such an instance's swing control is never
offered in the UI — a saved list applied verbatim to its
`_attr_swing_modes` (`climate.py:524-532`) is never surfaced. (An
0xA1-only instance also lacks the feature flag — a pre-existing quirk,
untouched here.)

Sketch (illustrative; the implementation PR owns the final shape):

```python
def _ha_ui_swing_choices(setmap):
    """Per-instance choices — the body of config_flow.py:497-509, unchanged."""

def _common_ha_ui_swing_choices(instances):
    lists = [
        c for i in instances
        if i["eojgc"] == 0x01 and i["eojcc"] == 0x30
        if (c := _ha_ui_swing_choices(i["setmap"]))
    ]
    if not lists:
        return {}
    first, *rest = lists
    return {k: v for k, v in first.items() if all(k in r for r in rest)}

# in async_step_init, once before the instance loop:
swing_choices = _common_ha_ui_swing_choices(self._config_entry.data["instances"])

# replacing :497-524 inside the HVAC branch:
if ha_swing_list and swing_choices:
    saved = self._config_entry.options.get(OPTION_HA_UI_SWING)
    default = (
        list(swing_choices)
        if not isinstance(saved, list)
        else [k for k in saved if k in swing_choices]
    )
    data_schema_structure.update(
        {vol.Optional(OPTION_HA_UI_SWING, default=default): cv.multi_select(swing_choices)}
    )
```

### Alternatives considered

| Option | Verdict |
|---|---|
| **Union** of instance choices | Rejected. Lets the user select a mode some instance cannot route (§1) — the 016 F4 failure class. |
| **Last (or first) instance wins**, replacing the marker consistently | Rejected. Fixes the dead-end but is order-dependent and still offers instances modes they cannot route. |
| **Per-instance option keys** (`ha_ui_swing_<uidi>`) | Out of scope for a maintenance-mode repo: new option schema, translations, migration of stored entries, and consumer changes in `connectors.py` / `climate.py`. Revisit only if users report the intersection as too restrictive. |

### Trade-off (decision D1 — **decided**, §6)

The intersection can be narrow: the 013 repro leaves only `vert`. That is
correct (it is the only mode both devices accept) but lossy for the
instance with 0xA4 positions. The escape hatch already exists — leave the
option unset and `climate` derives each device's full list. Confirm that
intersection-or-unset is acceptable for a configuration this uncommon.

## 3. Out of scope

- **No runtime/consumer change.** `climate.update_option_listener`
  still applies a stored value verbatim. Entries that already hold a value
  saved through the broken form are clamped only when the user next opens
  the form; no migration.
- No change to the other option fields: `fan_settings`, `swing_mode`,
  `auto_direction`, `swing_vert`, `swing_horiz`, the temps and
  `other_mode` use static, instance-independent choice lists, so the
  same-key `dict.update` is benign for them (verified: only
  `ha_ui_swing` builds its choices per instance).
- **Submitting with an empty intersection drops a saved value** (review
  round). With the field omitted, submitting the form replaces the
  entry's options wholesale, so a previously saved `ha_ui_swing` is
  dropped rather than carried over. That is the intended outcome — the
  value cannot be valid for the entry — and no migration is involved;
  pinned by R7.
- The AirCleaner branch (0x35) is untouched.
- The deferred style fixes in `config_flow.py` (`:182`, `:372`) and the
  record-only 013 findings F1-F5 stay as tracked.

## 4. Test plan (test-first)

All tests land in `tests/test_options_flow_schema.py`, reusing `_instance`,
`_make_entry`, `_run_step`, `_fields` and `_selector_options`. The
013 module docstring's "F6 deliberately NOT pinned" note is replaced by a
pointer to this proposal. Each **R** test is written and shown **red**
against current master before the fix.

| # | Scenario | Assertion | Pre-fix |
|---|---|---|---|
| R1 | instances `[A3, A4]` then `[A3]`, `options={}` | `schema({})` does not raise; default ⊆ allowed; allowed == `{"vert"}` | red (raises, §1) |
| R2 | same instances, order swapped | same assertions — order-independent | red |
| R3 | one instance `[A3, A4]`, `options={"ha_ui_swing": ["vert", "bogus"]}`; second case `["bogus"]` (D2) | `schema({})` passes; default == `["vert"]` / `[]` | red (stale-key dead-end) |
| R4 | instances `[A1]` and `[A4]` (disjoint lists) | no `ha_ui_swing` field in the schema | red (field present, broken) |
| R5 | saved `[]`, one instance | default stays `[]` | green (guard) |
| R6 | two instances where one has no swing opcodes (`[FANSPEED]`) | that instance does not constrain: field equals the other instance's single-instance field | green (guard) |

Green guards that must stay unchanged: T1 (single-instance field set,
default = all remaining keys, pop-list), T2/T2b, T4 (stored options override
table defaults) and T3 (AirCleaner). They fail if the refactor alters
single-instance output, including field order.

R1-R4 are the first tests that pin the multi-instance behaviour; unlike
013 they now pin the **fixed** contract, so there is nothing broken to
enshrine.

## 5. Validation checklist (implementation PR)

- [x] R1-R4 shown red on master `b15c4bf` with the real pytest output
      pasted (PR description; the branch head `4e33e01` carries no
      code drift from `b15c4bf` — `git diff b15c4bf..4e33e01 --
      custom_components tests` is empty), then green after the fix.
      Red on master: R1 `MultipleInvalid: upper is not a valid option
      at 'ha_ui_swing'`, R2 `not-used is not a valid option`, R3
      (both params) `bogus is not a valid option`, R4 field present —
      5 failed / 2 passed (R5/R6 green guards).
      Review-round additions, run against `4e33e01`'s `config_flow.py`:
      the new R3 scalar case is **red on master too** — the raw scalar
      survives as the default and the validator rejects it
      (`MultipleInvalid: Not a list at 'ha_ui_swing'`); post-fix a
      scalar is treated as unset → full default. R7 is a guard (the
      submit path is unchanged by the fix) and **passes on master** —
      no red run needed, per the convention.
- [x] `.venv/bin/python -m pytest tests/test_options_flow_schema.py -v`
      green (23 passed — T1-T6 + T2b/T5b unchanged, R1-R7 green); full
      suite (`.venv/bin/python -m pytest tests -q`) green — 457 passed
      / 1 skipped (016 baseline 448 + 9 new).
- [x] Mutation demo (013 §7 precedent): (a) replace the intersection with
      `first` only → R1 red (`['vert','upp'...] == ['vert']` assertion;
      R2 red symmetrically); (b) drop the default clamp → R3 red
      (both list params, `bogus is not a valid option`); (c) review
      round: drop the `isinstance(saved, list)` guard (`saved is None`
      instead) → R3 scalar case red (`[] == ['vert','upp'...]`); all
      reverted (`git diff` clean, module 23/23 green again).
- [x] `.venv/bin/black --check tests/ custom_components/` clean.
- [x] `flake8 custom_components tests --count --select=E9,F63,F7,F82` and
      `python -m compileall -q custom_components tests` clean.
- [x] On merge: 017 README row status → Implemented (done in the
      post-merge docs commit, `af9edb4`'s follow-up) and `013-F6` closed
      in `docs/outstanding-tasks.md` (§1 → §5).

## 6. Decisions

Both decided by the maintainer on 2026-12-18; the design above stands as
written.

- **D1 — decided:** intersection-or-unset semantics are accepted (§2
  trade-off). A narrow intersection (the 013 repro leaves only `vert`) is
  correct and, for a configuration this uncommon, acceptable; the
  unset-option path remains the escape hatch.
- **D2 — decided:** a saved non-empty list that clamps to empty stays
  `[]` (the climate then derives per-instance lists), rather than falling
  back to all allowed keys. R5 pins the explicit-`[]` case; add a
  clamp-to-empty case to R3's parametrisation (saved `["bogus"]` →
  default `[]`).

## Appendix A — reproduction

The drafting-time reproduction was a standalone script that loaded the
real `const.py` option tables behind a `homeassistant` stub and simulated
the `dict.update` marker collision. It is **not committed** — AGENTS.md
forbids PR-note files and requires every claim to be reproducible by the
command shown — so two committed reproductions cover the same ground:

1. **The mechanism** — self-contained (needs only `voluptuous`; the two
   choice lists are the real 0xA3/0xA4 tables after the six-key pop-list,
   the same constants the R tests pin):

   ```python
   import voluptuous as vol

   inst1 = ["vert", "upper", "upper-central", "central", "lower-central", "lower"]
   inst2 = ["not-used", "vert", "horiz", "vert-horiz"]

   schema = {}
   schema.update({vol.Optional("ha_ui_swing", default=inst1): vol.In(inst1)})
   schema.update({vol.Optional("ha_ui_swing", default=inst2): vol.In(inst2)})
   marker, validator = next(iter(schema.items()))
   default = marker.default
   default = default() if callable(default) else default
   print("surviving default:", default)
   print("validator allows:", validator.container)
   print("defaults outside validator:", [x for x in default if x not in validator.container])
   ```

   Observed:

   ```
   surviving default: ['vert', 'upper', 'upper-central', 'central', 'lower-central', 'lower']
   validator allows: ['not-used', 'vert', 'horiz', 'vert-horiz']
   defaults outside validator: ['upper', 'upper-central', 'central', 'lower-central', 'lower']
   ```

   Markers with the same field name are equal, so `dict.update` keeps the
   first key (and its default) and replaces only the value — the
   order-independent dead-end of §1. The drafting script additionally
   verified the reverse order (inst2's `not-used`/`horiz`/`vert-horiz`
   outside inst1's validator), the disjoint 0xA1-only × 0xA4-only case
   (intersection empty) and the stale-saved-key dead-end with a single
   instance; those are now pinned by R1-R4 on the fixed tree.

2. **The end-to-end defect** — the R tests drive the real
   `OptionsFlowHandler`; on master `4e33e01` (the approval commit — no
   code drift from the baseline `b15c4bf`) they fail with the
   `MultipleInvalid`s recorded in §5:

   ```bash
   .venv/bin/python -m pytest tests/test_options_flow_schema.py -k "r1 or r2 or r3 or r4" -v
   ```
