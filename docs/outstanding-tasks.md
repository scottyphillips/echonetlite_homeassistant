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
> the rename given stable keys, §2 heading reworded. **Rev 4:** 2026-12-18,
> issue #258 teardown recorded: 258-C (§4, latent upstream gaps), 258-D (§2,
> isolation decision), 258-E (§3, ESS Wire-profile candidate) added.
> Parts A/B of #258 verified fixed at master (`2415dec` crash fix in 4.0.3;
> Release R rev.4 tables in pychonet 2.8.3) — details in the issue comment.
> **Rev 5:** 2026-12-18, issue #280 triage recorded: 280-A (§1, accepted
> light brightness/ON suppression option — proposal deliberately deferred
> by the maintainer), 280-B (§4, report-only dead fallback branch in
> `light.py`); triage comment posted on the issue. **Rev 6:** 2026-12-18,
> PR #309 review round: 258-C re-run against the pychonet 2.8.3 wheel —
> the reviewer's reproduction held: the four ESS classes carry no F-range
> EPC names at all, so the entry's framing and source are corrected.
> Rebased onto master (`aaa11c4`, 017 merged + 4.0.10 released): 013-F6
> now closed in §1 by master's edit; the rev-4 cross-ref on the 4.0.10
> release bullet dropped as moot (release published, bullet closed).
> Review round 2: the bullet's tag attribution corrected — tag `4.0.10`
> sits at `cefc03e`, the post-merge docs commit; the 017 merge itself is
> `af9edb4` (the README row, the archived 017 and §5 already agree).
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

Recommended order: **008-F2 → cosmetic sweep** (the 005-D5
rename: optional, only alongside other work).

### 008-F2 — sensor icon never reaches the entity

Small real bug: HA keeps showing the init-time icon.

- **Source:** [008](proposals/archive/008-sensor-value-pipeline-tests.md)
  §4 F2 ("review confirmed, separate fix later").
- **Spec:** [018](proposals/018-sensor-dynamic-icon-fix.md) — approved via
  PR #311 (`da85be6`) after review rounds 1-2; implementation queued
  test-first (the spec's §4 G1-G4 plan supersedes the sketch below).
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

### 280-A — light: option to suppress the ON command when setting brightness (issue #280)

Accepted at triage (2026-12-18, comment posted on the issue); **proposal
deliberately deferred by the maintainer** — no spec drafted yet, no ETA.
Do not implement before the spec is approved.

- **Source:** issue #280 (Panasonic Advance Link controller MKN7531):
  `async_turn_on` sends ON (0x80) and brightness (0xB0) together; the
  device mishandles the combination, brightness alone works. The
  reporter's local workaround (drop `status: ENL_ON` from the states
  dict) verifies consistent with the code — see below.
- **Verified at triage (baseline `a1671ea`, pychonet 2.8.3):**
  `light.py:221` unconditionally seeds `states = {"status": ENL_ON}`;
  all four light classes the platform instantiates (0x02-0x90/0x91/0xA3,
  0x01-0x3A) map to pychonet classes that define `setLightStates`
  (pychonet factory `__init__.py:110,137-139`; e.g.
  `GeneralLighting.py:136-149`), which bundles the truthy state keys
  into one multi-EPC SET frame — the combined ON+brightness frame.
  Dropping `status` yields a 0xB0-only frame (the reporter's fix).
- **Fix shape (for the future spec):** a new entry-level boolean in
  `MISC_OPTIONS` (default `False` — current behaviour; the
  `force_polling` precedent), rendered by the existing MISC loop
  (`config_flow.py:631-660`) and applied at startup (`connectors.py:355-357`)
  and in `update_listener` (`__init__.py:489-493`) — zero new plumbing;
  the light entity reads `self.coordinator._user_options` (the climate
  access pattern). Brightness path only: colour-temp-only / effect-only
  `turn_on` keeps sending 0x80, per the issue. Translation labels needed
  (en/ja/pt).
- **Limitations to record in the spec:** entry-level granularity — the
  flag applies to every light instance in the config entry; per-device
  granularity would need a new mechanism (cf. 017's multi-instance
  lessons). Suppressing 0x80 from the off state relies on the device
  powering on when 0xB0 is set — not ECHONET-guaranteed (the reporter's
  device does) — hence default off.
- **Test cost:** no Wire profile exists for any light class (existing:
  Sharp 0x01-0x35, Rinnai 0x02-0x82, HVAC 0x01-0x30 — cf. 258-E); the
  two SET-frame shapes (with/without 0x80) need a new GeneralLighting
  profile. Production change → full proposal-first, test-first flow.
- **Action (when picked up):** draft the proposal (next free ID at
  drafting time), spec-first; the V2 alternative (suppress 0x80 only
  when `is_on` is already True) was considered and set aside — the
  issue asks for the plain reporter-tested behaviour; record that
  rationale in the spec.

## 2. Pending maintainer decisions — decisions first; any fix follows the normal proposal flow

- ~~**Publish the 4.0.10 tag and release**~~ — **Done 2026-12-18**: tag
  `4.0.10` (at `cefc03e` — the post-merge docs commit recording 017; the
  merge itself is `af9edb4`) pushed and the GitHub release
  published ("4.0.10 - pychonet 2.8.3, new device support and reliability
  fixes"); suite 457 passed / 1 skipped and the static gates green at the
  tagged commit. HACS/marketplace picks the version up from the tag. The
  publish had been deliberately held (012, 2026-12-17).
- **014-F1 — WTY2001 special-case branch** (moved from §1, rev 3): a
  decision first, then a small fix if warranted — not silent deletion.
  [014](proposals/archive/014-setup-and-discovery-tests.md) §6 F1; PR #304
  review directed a dedicated follow-up (tracked issue). `config_flow.py:234-251`
  special-cases `WTY2001` + `eojcc 0x91` (Panasonic adapter, issue #117),
  but `0x91 ∉ EOJX_CLASS[1]`, so the 004 F2 guard skips it before the
  branch runs — dead behind the guard (verified still present at baseline).
  Decide whether the adapter's objects live under a different EOC or the
  guard should exempt it.
- **258-D — per-instance setup failure isolation** (issue #258 suggestion;
  decision first, then a fix proposal if warranted): a single bad instance
  still aborts the whole config entry. `ECHONETConnector(...)`/`startup()`
  sit outside any try (`__init__.py:331-332`), so an uncaught constructor
  error — the class of failure behind #258's original `KeyError: 161` —
  propagates out of `async_setup_entry`; timeout retries (×3) also fail the
  *whole* entry (`:385-388`), and any `KeyError` is reported as "IP address
  change" (`:394-397`). 014's two-pass design makes per-instance skipping
  tractable, but isolate-vs-fail-fast changes setup semantics (partial
  setup) — a decision before any spec.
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
- **258-E — ESS device Wire profiles from issue #258 data** — the reporter
  supplied full GET/SET/INF maps for the Nichicon tribrid classes 0x02-0x7D
  (storage battery), 0x02-0x79 (home solar), 0x02-0x7E (EV
  charger/discharger) and 0x02-0xA5 (multiple-input PCS), plus 0x01-0x30,
  0x02-0x6B and 0x05-0xFF, and offered raw EDT dumps (issue thread). No
  Wire profile exists for any ESS class (existing: Sharp 0x01-0x35, Rinnai
  0x02-0x82, HVAC 0x01-0x30); a 0x02-0x7E discharger profile would guard
  the class end-to-end. Tests-only — fast-track per AGENTS.md. Candidate
  follow-up; the data lives in the issue thread.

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
- **258-C — no F-range EPC names on the ESS classes (latent, upstream)** —
  **rev 6 correction (PR #309 review round):** re-run against the
  **pychonet 2.8.3 wheel** in `.venv` (the copy the suite runs against)
  after the reviewer could not reproduce the rev-4 framing. The rev-4
  wording ("0x02-0x7E still lacks 0xF5/0xF8" etc.) implied other F-range
  names existed — they do not: `EPC_CODE` (`lib/epc.py`) and
  `MRA_EPC_NAMES` (`lib/epc_mra.py`) carry **zero** 0xF0-0xFF keys for all
  four classes (max keys: 0xEF for 0x7D/0x7E, 0xE9 for 0x79, 0xE8 for
  0xA5); `EPC_SUPER` covers 0x80-0x9F only. Mirror divergence ruled out:
  the four class files and both name-table files are byte-identical
  between the wheel and the 012 local mirror (`2.8.3-5-gceb836d`; its
  post-tag commits touch none of them). The rev-4 list was derived from
  the #258 reporter's GET maps (2026-06-22 comment) — the F-range EPCs
  the devices actually report: 0x02-0x7D
  0xF0/0xF2/0xF4/0xF5/0xF8/0xF9/0xFA/0xFB/0xFC (nine); 0x02-0x7E 0xF5/0xF8;
  0x02-0xA5 0xF5/0xF6; 0x02-0x79 none (hence "clean"). Not user-visible
  today — entities are only created for EPCs in the update-flags list with
  op-code entries (`sensor.py:267-296`), and the reporter saw no warnings
  for these on 4.0.3 — but they would surface if entity support reaches
  those EPCs, or via the debug-level polling log. Upstream pychonet data
  gap, not integration code; the issue to file must say "no F-range names
  at all" for these classes, with the reporter's list as the evidence of
  what devices report.
- **280-B — `light.py` `async_turn_on` fallback branch effectively dead**
  (found during the #280 triage, baseline `a1671ea`): the
  `on()` → `setBrightness()`/`setColorTemperature()` fallback
  (`light.py:276-290`) is unreachable for platform-created light
  entities — all four classes the platform instantiates define
  `setLightStates`, so the `hasattr` dispatch at `:273` always takes the
  first path. Within that branch, a NAK'd `on()` (`if result:`) would
  also silently drop the brightness/colour commands. Report-only;
  revisit if a future class without `setLightStates` reaches the
  platform, or alongside 280-A's spec (the branch's fate is a spec
  decision, not a silent cleanup).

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
- **013 F6** — multi-instance `ha_ui_swing` default/options mix (was the
  only item blocking users today — they could not save the options):
  **fixed via 017** (PR #308, `af9edb4`), test-first — intersection-
  or-omit across instances + default clamp; review rounds added the R3
  scalar guard (+ mutation demo), the R7 submit-path pin and the R6
  consumer verification (`SWING_MODE` feature gate, climate.py:141-144).
- **007 F1-F4** — dead `best_effort` docs, unreachable branches, MPC
  shrink formula, verification-timeout escape: **fixed via PR #291**
  (`57829f1`). (The residual upward-recovery trade-off is in §4 above.)
- **005 D1-D5** — all five direction-level areas now have specs
  (008, 013, 014, 015); 005 remains the direction record (`Proposed` by
  design). Its validation checklist's first box ("each chosen direction
  produces a spec") is satisfied; no production change ever landed without
  its own approved spec.