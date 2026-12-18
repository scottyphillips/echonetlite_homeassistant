# Outstanding tasks — consolidated from the proposal record

> **Compiled:** 2026-12-18 from a review of proposals 001–004 and 006–016
> (all `Implemented`) and [005](proposals/005-setup-config-flow-platform-coverage.md),
> which remains `Proposed` — it is the direction record whose five areas now
> all have specs. **Rev 2:** 2026-12-18, review of the initial version
> incorporated: re-ordered, items re-categorised, 008 F3 closed as moot, the
> async_add_devices item re-scoped (the "deprecated API" finding did not
> verify), icon-attrs trace completed. **Rev 3:** 2026-12-18, second review
> round incorporated: 008-F2 sharing paths corrected, contamination scope
> and fix-shape details added, impact line reworded to the named const.py
> entries, platform count fixed, WTY2001 moved to §2, sweep members and
> the rename given stable keys, §2 heading reworded.
> Item keys are **source-based and stable** (e.g. `013-F6`); the rev 1/2
> T-numbers are void. **Baseline:** master `b15c4bf` — counts and line refs
> drift; re-verify before acting.
>
> This document is a tracker, not a proposal. Production and test changes
> still need their own approved spec (repo rule), with the tests/docs-only
> combined flow per AGENTS.md as the fast track — the repo is in
> **maintenance mode** (root `README.md`: no active feature development;
> bug fixes and community PRs welcome), so that balance matters here.
> Proposal and item keys are stable; this file may be updated in place as
> items close.

---

## 1. Actionable open tasks

Recommended order: **013-F6 → 008-F2 → cosmetic sweep** (the 005-D5
rename: optional, only alongside other work).

### 013-F6 — multi-instance `ha_ui_swing` default/options mix

The only item that blocks users today: they cannot save the options.

- **Source:** [013](proposals/archive/013-options-flow-schema-tests.md) §4 F6;
  designated "directed first fix-proposal candidate" by the 013/015 reviews;
  explicitly **not** covered by 016 (sibling-but-different-layer, 016 §3).
- **State:** two HVAC instances in one config entry both write the
  `ha_ui_swing` key (`config_flow.py:511-524` at baseline `b15c4bf`; the
  block is replaced by PR #308): the first instance's
  default survives while the last instance's validator options win, so the
  form's own defaults can fail validation and the user **cannot save the
  options** without editing that field. Deliberately unpinned (a UI-blocking
  defect is not a contract to enshrine).
- **Action:** fix proposal (production change), test-first.

### 008-F2 — sensor icon never reaches the entity

Small real bug: HA keeps showing the init-time icon.

- **Source:** [008](proposals/archive/008-sensor-value-pipeline-tests.md)
  §4 F2 ("review confirmed, separate fix later").
- **Trace (rev 2, corrected rev 3, at baseline):** `ProcessingContext`
  receives `attributes=self._sensor_attributes` (`sensor.py:540`) and
  `__init__` stores it **without a copy** (`:481`) — so `IconProcessor`'s
  mutation (`:216-230`) lands in the entity's own dict, and an `icon`
  property reading `self._sensor_attributes.get(CONF_ICON)` would see it.
  **But the dict is frequently shared:** the setup paths pass
  `_enl_op_codes[op_code]` (`:278`) and `ENL_OP_CODES["default"]` (`:458`)
  by reference, and `:448`'s `_enl_op_codes.get(op_code, …)` returns the
  coordinator's own inner dict by reference on the found path (only its
  `| {…}` fallback builds a new dict) — the `|` at `:264` copies just the
  outer dict. So each update also mutates module-level config,
  contaminating any other entity sharing that op_code.
- **Contamination scope (rev 3):** `IconProcessor` only writes when
  `CONF_ICON_POSITIVE in attrs` (`:220-224`), and only two `const.py`
  entries define the triplet (`0xE0` solar, `0xD3` power — verified rev 3),
  so contamination is limited to those; the default dict is safe. The
  realistic victim is two devices of the same class (e.g. two batteries or
  two solar units) — each would show whichever device updated last, so a
  bare `icon` property reading the shared dict would make the symptom
  *worse*, not better. This is why the fix is both halves.
- **Fix shape:** a shallow `dict(attributes)` copy in `__init__` is enough
  (icon is a top-level string) **plus** the `icon` property (or stop
  mutating in the processor). Visible impacts (rev 3, verified at
  baseline): the `0xD3` power entry (`const.py:865-871` — battery-arrow
  triplet, no static `CONF_ICON`) always shows `None`; the solar `0xE0`
  entry (`const.py:639-646`) keeps its static outline icon and never
  switches to its filled "positive" icon.
- **Test-first (rev 3):** the red test is a two-entity pair sharing one
  `_enl_op_codes[op_code]` dict with opposite-sign values — it shows the
  contamination and guards the `icon` property. 008's S4 pins assert the
  processor mutates `attrs` (`test_icon_sign_branches`,
  `test_icon_mutates_attributes_in_place`) — they need updating alongside
  the fix.

### Cosmetic sweep (batch: 006-F4, 005-style, 004-deferred)

All verified still present at baseline:

- **006-F4** — dead "Fallback to connector data" branches in
  `number.py` `native_max_value` (~`:112`, `:122`): redundant duplicates
  from the 4.0.0 rewrite. Cleanup deferred per maintainer decision
  2026-12-16.
- **005-style** — misplaced docstring at
  `config_flow.py:372` (after the signature, inside the function body) and
  `str.strip(x)` at `:182` (unbound-call style).
- **004-deferred** — the "no supported devices" config-flow text is a raw
  string with decimal EOC codes; a translation key and hex codes would be
  friendlier (optional, non-blocking per the PR #288 review).

  **Process note (rev 2 review):** the review recommends running this batch
  under the tests/docs-only combined flow (the AGENTS.md tests-only
  precedent) instead of a full spec — these cleanups are behaviour-neutral,
  and a spec per cosmetic batch is heavy for a maintenance-mode repo.
  Caveat: 006-F4 touches production code (`number.py`), so extending the
  shortcut is a maintainer decision about the standing proposal-first
  convention, not something this tracker can decide unilaterally.

### 005-D5 — `async_add_devices` naming alignment (cosmetic, optional)

- **Source:** 005 D5 recorded "it uses the deprecated `async_add_devices`
  API (review finding)".
- **Rev 2 verification — the finding does not hold:** against HA 2026.12.2
  (the installed venv), there is **no deprecation of `async_add_devices`**
  (HA core itself uses the name, e.g. `compit/climate.py`) and
  `update_before_add` remains a normal parameter with no deprecation
  warning (`homeassistant/helpers/entity_platform.py:134`/`:145`). In this
  repo `async_add_devices` is only a *parameter name* — HA passes the
  callback positionally, and `async_add_devices(entities, True)` is a
  normal call.
- **What is real:** an inconsistency, not a deprecation —
  `climate.py:77`/`:85`, `cover.py:42`/`:63`, `fan.py:30`/`:42`,
  `light.py:48`/`:106` name the callback `async_add_devices` while six
  platforms (`binary_sensor`, `number`, `select`, `sensor`, `switch`,
  `time`) name it `async_add_entities` — ten platforms in total.
  "Climate only" (005's framing) was the wrong scope either way.
- **Action:** optional cosmetic rename across those four files; no
  deprecation is being fixed. Low value in maintenance mode — do it only
  alongside other work.

## 2. Pending maintainer decisions — decisions first; any fix follows the normal proposal flow

- **Publish the 4.0.10 tag and release** — master carries version 4.0.10 in
  `manifest.json` (last tag: `4.0.9`); the publish was deliberately held
  (012, 2026-12-17). A release decision, not a code task.
- **014-F1 — WTY2001 special-case branch** (moved from §1, rev 3): a
  decision first, then a small fix if warranted — not silent deletion.
  [014](proposals/archive/014-setup-and-discovery-tests.md) §6 F1; PR #304
  review directed a dedicated follow-up (tracked issue). `config_flow.py:234-251`
  special-cases `WTY2001` + `eojcc 0x91` (Panasonic adapter, issue #117),
  but `0x91 ∉ EOJX_CLASS[1]`, so the 004 F2 guard skips it before the
  branch runs — dead behind the guard (verified still present at baseline).
  Decide whether the adapter's objects live under a different EOC or the
  guard should exempt it.
- **Cosmetic-sweep fast track** — whether the sweep may skip the full spec
  (see its process note above).

## 3. Deliberate test-coverage gaps (recorded so they are not forgotten)

- **005 D4 end-to-end half** — sensor **entity wiring** (full `EchonetSensor`
  construction through the platform machinery) stays deferred; 008 S5 drives
  `get_attr_native_value` unbound instead. Candidate follow-up under 005 D4.
- **Climate platform/entity lifecycle** — registry bootstrap,
  `async_added_to_hass`, state writes are out of scope per the 008 S5/010/
  Rinnai precedent; the D4 entity-wiring follow-up above is the analogue
  (015 §5).
- **`set_humidifier_during_heater` service pin** — a future test will need
  the HVAC Wire profile extended with 0xC1/0xC4 (the profile's `apply_set`
  raises on unexpected EPCs; 015 §5).
- **Legacy-config merge coverage** — `__init__.py:266-276` (pre-3.6.0
  entries without `uidi`) is deliberately uncovered (014 §8).

## 4. Record-only findings (no action proposed)

Kept here so a future reviewer can decide deliberately rather than
re-discovering them:

- **MPC upward batch-size recovery** (007 F3 trade-off): the shipped MPC
  shrink formula can pin a device at the MIN floor of 3 after one odd short
  response, and MPC only fires on failure, so it never recovers upward.
  "A separate proposal if/when wanted" — a maintenance-mode non-goal unless
  a user reports a device stuck at the floor.
- **pychonet 2.8.3 new device classes** (012 follow-up — MailingSensor,
  VisitorSensor, FireSensor, RiceCooker, FrequencyRegulation, ElectricHeater,
  FanHeater, ElectricStorageHeater): not a project task — the root README
  puts the repo in maintenance mode with no active feature development;
  support for these is community-PR territory (bug fixes and community PRs
  remain welcome). The 0xA7 rename is display-only via `EOJX_CLASS`; no
  integration code keys on the old string.
- **013 F1** — `async_step_misc` is dead code (call site commented out at
  `config_flow.py:666`, post-017); if revived, its `super_energy` default is a raw
  unresolved list, unlike the per-instance resolved version.
- **013 F2** — dead assignment `default_temp = ...` (`config_flow.py:570`, post-017).
- **013 F3** — unreachable empty-schema branch (`:662`, post-017).
- **013 F4** — HVAC `other_mode` double-construction is the *normal* path;
  outcome correct (rev 2 correction); construction merely confusing.
- **013 F5** — `fan_settings` default asymmetry: all option keys for HVAC,
  `[]` for AirCleaner; intent unknown; both pinned.
- **014 F2** — IP-change host rewrite semantics broader than "the matched
  instance" (`config_flow.py:143-145`); ranked low — an entry covers one
  host; shipped behaviour pinned by E6.
- **014 F3** — empty `finally` in `enumerate_instances` (`:108`,
  `:283-284`); cosmetic dead weight.
- **015 F2 (= 016 out-of-scope F2)** — horizontal-swing list insertions not
  gated on 0xA5; harmless today (feature flag stays off), pinned by 015
  T11; revisit only if the derivation block is reworked.
- **011 F4** — inherent ambiguity of the gas-meter reset heuristic (>5 m³
  inter-poll jump under-counts; rebound re-classification loses usage);
  documented in code comments and pinned; a >5 m³ jump is implausible for
  seconds-interval polling. No change proposed.
- **006 out-of-scope limitation** — label dicts of 1-2 entries are not
  select-style by the shared threshold, so a `TYPE_NUMBER` EPC carrying one
  would still crash on `int(label)`; no offline-inspectable offender found;
  threshold shared with `select.py`, changing it is a separate decision.
- **012 `_yyyy_mm_dd` (0x98)** — no consumer today; if a future profile
  decodes it, note the 4-byte shape.
- **001** — no CI change for the test foundation: static-only CI remains
  the maintainer's decision.

## 5. Explicitly closed (do not re-open without new evidence)

- **008 F1** — optional multiplier invalidated like a required one: **fixed
  via 009** (PR #295, `bfd5bef`), spec-confirmed against APPENDIX Release R
  rev.4.
- **008 F3 — closed as moot (rev 2)**: the 255-char guard sits after the
  temperature/humidity/power branches, but those branches only handle
  numeric sentinels and return early; numeric values pass through the
  `isinstance(val, (int, float))` arm anyway. The guard can therefore only
  bite for *string* values on temperature/humidity/power sensors — an
  unlikely case. Closed rather than kept as "depends on intent" (rev 2
  review).
- **015 F1 / F3 / F4** — climate unknown-mode guard, startup scalar
  USER_OPTIONS coercion, horizontal-swing vertical fallback: **fixed via
  016** (PR #307, `6ef2e39`), test-first.
- **007 F1-F4** — dead `best_effort` docs, unreachable branches, MPC
  shrink formula, verification-timeout escape: **fixed via PR #291**
  (`57829f1`). (The residual upward-recovery trade-off is in §4 above.)
- **005 D1-D5** — all five direction-level areas now have specs
  (008, 013, 014, 015); 005 remains the direction record (`Proposed` by
  design). Its validation checklist's first box ("each chosen direction
  produces a spec") is satisfied; no production change ever landed without
  its own approved spec.