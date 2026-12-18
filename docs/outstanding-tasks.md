# Outstanding tasks — consolidated from the proposal record

> **Compiled:** 2026-12-18 from a review of proposals 001–016 (all
> `Implemented`) and [005](proposals/005-setup-config-flow-platform-coverage.md)
> (the direction record). **Baseline:** master `re95a167` — counts and line refs
> drift; re-verify before acting.
>
> This document is a tracker, not a proposal. Nothing here lands without an
> approved proposal first (repo rule); each actionable item below needs its own
> spec (or, for tests-only/docs-only work, the combined spec+implementation
> flow codified in AGENTS.md). Proposal IDs are stable; this file may be
> updated in place as items close.

---

## 1. Actionable open tasks

Roughly ordered by leverage/urgency, not strict priority.

### T1 — Publish the 4.0.10 tag and release (maintainer hold)

- **Source:** [012](proposals/archive/012-pychonet-2.8.3-uplift.md), README
  row for 012.
- **State:** master carries version **4.0.10** in `manifest.json` (verified at
  baseline: last tag is `4.0.9`); the tag/release was deliberately not
  published (maintainer hold, 2026-12-17).
- **Action:** tag and release 4.0.10 when the maintainer makes the publish
  decision. No code change.

### T2 — Climate `async_add_devices` migration (`climate.py:77-88`)

- **Source:** 005 rev 2 decision (D5), reiterated in
  [015](proposals/archive/015-climate-trait-mapping-tests.md) §5 and
  [016](proposals/archive/016-climate-finding-fixes.md) §3.
- **State:** the gating condition — trait-mapping tests existing — is met
  (015 landed, 31 tests). The deprecated `async_add_devices` API is still in
  use at `climate.py:77`/`:85` (verified at baseline).
- **Action:** a separate production change (its own proposal); the trait
  suite is the regression guard.

### T3 — Fix 013 F6: multi-instance `ha_ui_swing` default/options mix

- **Source:** [013](proposals/archive/013-options-flow-schema-tests.md) §4 F6;
  designated "directed first fix-proposal candidate" by the 013/015 reviews;
  explicitly **not** covered by 016 (sibling-but-different-layer, 016 §3).
- **State:** two HVAC instances in one config entry both write the
  `ha_ui_swing` key (`config_flow.py:517-524`): the first instance's
  default survives while the last instance's validator options win, so the
  form's own defaults can fail validation and the user **cannot save the
  options** without editing that field. Deliberately unpinned (a UI-blocking
  defect is not a contract to enshrine).
- **Action:** fix proposal (production change), test-first.

### T4 — WTY2001 special-case branch: dedicated follow-up

- **Source:** [014](proposals/archive/014-setup-and-discovery-tests.md) §6
  F1; PR #304 review directed a dedicated follow-up (tracked issue), not
  deletion.
- **State:** `config_flow.py:234-251` special-cases `WTY2001` + `eojcc
  0x91` (Panasonic adapter, issue #117), but `0x91 ∉ EOJX_CLASS[1]`, so the
  004 F2 guard skips it before the branch runs — dead behind the guard
  (verified: the branch is still present at baseline).
- **Action:** decide whether the adapter's objects live under a different
  EOC or the guard should exempt it; do not silently remove the branch.

### T5 — Sensor icon never reaches the entity (008 F2)

- **Source:** [008](proposals/archive/008-sensor-value-pipeline-tests.md)
  §4 F2 ("review confirmed, separate fix later").
- **State:** `IconProcessor` mutates `attributes[CONF_ICON]` per update, but
  `EchonetSensor` snapshots `self._attr_icon` once and no `icon` property
  override exists — HA keeps the init-time icon. Concrete impact: the 0x82
  /0xD3 triplet (no static `CONF_ICON`) always shows `None`.
- **Action:** fix proposal (production change + pin update).

### T6 — MPC upward batch-size recovery (007 trade-off)

- **Source:** [007](proposals/archive/007-connector-polling-findings.md)
  F3 trade-off section; README row ("Upward batch-size recovery would be a
  separate proposal").
- **State:** the shipped MPC shrink formula can pin a device at the MIN
  floor of 3 after one odd short response (a one-step jump to a bogus
  capacity); MPC only fires on failure, so the formula never recovers
  upward. The trade-off was a conscious choice at 007 landing.
- **Action:** separate proposal if/when upward recovery is wanted.

### T7 — pychonet 2.8.3 new device classes (candidate proposal)

- **Source:** [012](proposals/archive/012-pychonet-2.8.3-uplift.md)
  "Follow-ups" section.
- **State:** 2.8.3's `Factory` builds MailingSensor, VisitorSensor,
  FireSensor, RiceCooker, FrequencyRegulation, ElectricHeater, FanHeater,
  ElectricStorageHeater — entity/quirk support in this integration is a
  separate decision.
- **Action:** candidate future proposal per class family. (The 0xA7 rename
  is display-only via `EOJX_CLASS`; no integration code keys on the old
  string — no action.)

### T8 — Deferred style/defect sweep (batch candidate)

Deferred deliberately, kept out of tests-only batches per 005 rev 2 /
006 / 004. All verified still present at baseline:

- **006 F4** — dead "Fallback to connector data" branches in
  `number.py` `native_max_value` (~`:112`, `:122`): redundant duplicates
  from the 4.0.0 rewrite. Cleanup deferred per maintainer decision
  2026-12-16.
- **005 rev 2 style findings** — misplaced docstring at
  `config_flow.py:372` (after the signature, inside the function body) and
  `str.strip(x)` at `:182` (unbound-call style).
- **004 deferred** — the "no supported devices" config-flow text is a raw
  string with decimal EOC codes; a translation key and hex codes would be
  friendlier (optional, non-blocking per the PR #288 review).
- **008 F3 (low priority)** — the 255-char value guard sits in an `elif`
  chain after the temperature/humidity/power branches, so those classes
  never get the guard; whether that is a defect depends on intent (S3
  pins both sides).

## 2. Deliberate test-coverage gaps (recorded so they are not forgotten)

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

## 3. Record-only findings (no action proposed)

Kept here so a future reviewer can decide deliberately rather than
re-discovering them:

- **013 F1** — `async_step_misc` is dead code (call site commented out at
  `config_flow.py:624`); if revived, its `super_energy` default is a raw
  unresolved list, unlike the per-instance resolved version.
- **013 F2** — dead assignment `default_temp = ...` (`config_flow.py:528`).
- **013 F3** — unreachable empty-schema branch (`:620`).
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

## 4. Explicitly closed (do not re-open without new evidence)

- **008 F1** — optional multiplier invalidated like a required one: **fixed
  via 009** (PR #295, `bfd5bef`), spec-confirmed against APPENDIX Release R
  rev.4.
- **015 F1 / F3 / F4** — climate unknown-mode guard, startup scalar
  USER_OPTIONS coercion, horizontal-swing vertical fallback: **fixed via
  016** (PR #307, `6ef2e39`), test-first.
- **007 F1-F4** — dead `best_effort` docs, unreachable branches, MPC
  shrink formula, verification-timeout escape: **fixed via PR #291**
  (`57829f1`). (The residual upward-recovery trade-off is T6 above.)
- **005 D1-D5** — all five direction-level areas now have specs
  (008, 013, 014, 015); 005 remains the direction record. Its validation
  checklist's first box ("each chosen direction produces a spec") is
  satisfied; no production change ever landed without its own approved
  spec.