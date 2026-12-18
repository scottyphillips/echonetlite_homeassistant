# Proposal 005: Setup, config flow and platform coverage (direction-level)

> **Status:** Proposed — direction-level only. Rev 2 records the review scoping
> guidance (below); each area has its own spec — D4's is
> [008](archive/008-sensor-value-pipeline-tests.md), D3's is
> [013](archive/013-options-flow-schema-tests.md), D1+D2's is
> [014](archive/014-setup-and-discovery-tests.md), D5's is
> [015](archive/015-climate-trait-mapping-tests.md).
> **Created:** 2026-12-16 · **Rev 2:** 2026-12-17 (review scoping) ·
> **Rev 3:** 2026-12-17 (D3 spec'd as 013; stale line refs refreshed against
> master `615720b`) · **Rev 4:** 2026-12-17 (D1+D2 spec'd as 014) ·
> **Rev 5:** 2026-12-18 (D5 spec'd as 015) ·
> **Source:** December 2026 codebase review session
> **Related:** [001](archive/001-test-foundation.md) fixtures; [003](archive/003-connector-polling-tests.md)
> covers the connector internals this proposal deliberately excludes.

---

## Review scoping (rev 2, 2026-12-17)

The review directed scoping **one area at a time rather than approving this
proposal as a block**, in this order:

1. **D4 — sensor value pipeline** first: test the processors directly. "It
   affects the readings users see and requires almost no faking."
   → spec: [008](archive/008-sensor-value-pipeline-tests.md).
2. **D3 — options flow schema** next: also cheap. Keep it **tests-only** —
   the style findings (misplaced docstring at `config_flow.py:372`,
   `str.strip(x)` at `:182` — rev 3 refresh) are deferred out of D3 so the
   batch stays tests-only.
3. **D1 then D2 — setup and discovery**: these need more decisions about
   what to fake before they can be spec'd.
4. **D5 — climate** last: the biggest job. Keep the `async_add_devices`
   migration **separate** from the test work, and only after the trait tests
   exist.

## Why these are direction-level

The five areas below are the remaining untested surface. Unlike 002/003, each needs a
design decision first (what to fake, how deep to go, what the assertion contract is),
so per the pychonet precedent they are recorded as findings with proposed directions,
not as ready-to-implement specs.

## D1 — `async_setup_entry` budgets and two-pass setup (`__init__.py:179-445`)

**What it does:** a ~90 s wall-clock budget (`SETUP_BUDGET = 90.0` at `:65`, helper
`_remaining_setup_budget` at `:73-75`) guards discovery (`DISCOVERY_MIN/MAX_BUDGET`
`:66-67`, checked at `:232-238`) and per-instance initial fetches (`INSTANCE_MIN/MAX_BUDGET`
`:68-69`, checked at `:322-328`); failure paths raise `ConfigEntryNotReady` with distinct
messages (discovery budget `:234`, connection error `:246`, discovery timeout `:250`,
instance budget `:324`, IP-change `KeyError`→`ConfigEntryNotReady` `:380-383`). Pass 2
(`:401-426`) deliberately performs no network I/O — it registers schedulers via
`async_set_updated_data()` (`:416`).

**Why it matters:** budget exhaustion is the difference between "setup retries" and
"half-configured entry"; the two-pass split is the mechanism behind IP-change recovery
and queue-contention avoidance for many-instance IPs.

**Direction / decision needed:** monkeypatch the budget clock (as in 003 T6/T7) and
assert (a) exhaustion at each boundary raises the right exception, (b) pass 2 performs
no network calls. Decide whether the test drives real `async_setup_entry` (heavy, needs a
fake `hass` + platforms) or the helpers only (`_remaining_setup_budget` /
`_run_with_timeout`, cheap, misses the wiring).

**Decision (rev 4):** spec'd and implemented via 014 — see
[014](archive/014-setup-and-discovery-tests.md)
(tests-only, T0-T8). Both depths: the helpers are pinned directly (T0) *and*
the real `async_setup_entry` is driven offline via 004 F1's harness
(`test_unload_closure.py` pattern); budget exhaustion is forced through
module constants and a shrunk real `asyncio.timeout`, not a fake clock
(003's recorded rejection of `time.monotonic` patching).

## D2 — Discovery / config flow (`config_flow.py:61-253`)

**What it does:** `enumerate_instances` broadcasts UDP discovery (`lib.udpserver`),
polls every host for STATMAP/EPC maps with retries (`:196-202`), handles the
busy-wait loop and instance dedup, and returns a list the flow UI renders.

**Why it matters:** it is the entry point for every user; its failure modes are silent
(empty result → "no devices found" with no error).

**Direction / decision needed:** the busy-wait loop and UDP sockets make a naive fake
flaky. Decide between (a) Wire-backed fake hosts via a loopback UDP responder (most
realistic, needs an async socket fixture in 001), or (b) monkeypatching
`ECHONETAPIClient.discover`/`get_device_info` (fast, tests the dedup/retry logic only).
Recommend (b) first, (a) later.

**Decision (rev 4):** spec'd and implemented via 014 — see
[014](archive/014-setup-and-discovery-tests.md)
(tests-only, E1-E8). Neither option as written: 004 F2's existing harness
(`test_discovery_guard.py` — real `ECHONETAPIClient` + Wire, only the
`discover()` UDP round-trip stubbed) is strictly more real than (b) and
needs no new socket fixture; 014 extends it to the busy-wait, map retries,
IP-change path, `async_discover_newhost` dedup and the `ConfigFlow` steps.

## D3 — OptionsFlowHandler schemas (`config_flow.py:446-650` — rev 3 refresh;
the original `:420-597` range predates the 010/004 merges and missed
`async_step_misc` at `:630-650`)

**What it does:** builds the options form per device class (HVAC / air cleaner / misc),
including the conditional step schema and default values (`STEP_USER_DATA_SCHEMA`
shape at `:51-56`).

**Why it matters:** schema construction is pure logic over config-entry data — cheap
tests with high regression value (a broken schema bricks the options UI).

**Direction / decision needed:** minimal — instantiate `OptionsFlowHandler` with a fake
`ConfigEntry`, call the schema builders, assert field sets/defaults. Decide whether the
misplaced docstring at `:372` and `str.strip(x)` at `:182` (style findings from the
review; rev 3 refresh) are fixed here or deferred to a sweep.

**Decision (rev 2):** tests-only — the style fixes at `:372`/`:182` are
deferred out of this area so its spec stays tests-only.

**Decision (rev 3):** spec'd — see [013](archive/013-options-flow-schema-tests.md)
(tests-only, T1-T6, findings F1-F6 report-only; 013 rev 2 per the PR #302
review round).

## D4 — Sensor value pipeline (`sensor.py:96-230`, `EchonetSensor` at `:433+`)

**What it does:** the `ValueProcessor` chain (Extraction → Multiplier → Accessor/DictKey
→ Icon, `:104-230`) turns raw EPC payloads into display values; `get_attr_native_value`
(`:496+`) drives it per update.

**Why it matters:** every numeric reading users see flows through this chain; the
processing contexts are plain dataclasses, so processor-level tests are pure and fast.

**Direction / decision needed:** decide whether to test processors directly (recommended:
pure, covers the arithmetic and unit paths) or end-to-end through a constructed entity
(needs the 001 fixtures; covers wiring). Both have a place; processors first.

**Decision (rev 2):** processors directly — see
[008](archive/008-sensor-value-pipeline-tests.md). The end-to-end (entity-wiring)
half stays a possible follow-up.

## D5 — Climate platform (`climate.py`, 591 lines)

**What it does:** `EchonetClimate` (`:91+`) maps HVAC mode / swing / temperature /
humidity between HA traits and ECHONET setmaps, with `async_add_devices`-era setup
(`:69`).

**Why it matters:** the largest platform file, most stateful mapping logic, and it uses
the deprecated `async_add_devices` API (review finding). Highest value, highest effort.

**Direction / decision needed:** needs setmap-driven Wire fixtures per device class
(HVAC vs AirCleaner differ); decide scope (mode mapping only vs full trait coverage) and
whether the `async_add_devices` migration is bundled or separate.

**Decision (rev 2):** the `async_add_devices` migration is **not** bundled —
it stays a separate change, after the trait-mapping tests exist.

**Decision (rev 5):** spec'd and implemented via 015 — see
[015](archive/015-climate-trait-mapping-tests.md)
(tests-only, T1-T12 + finding pins; spec and implementation in one PR per
the AGENTS.md tests-only flow, 014 precedent; implemented via PR #305).
Full trait coverage chosen over mode-mapping-only; the suite drives a
real `EchonetClimate` over a new HVAC Wire profile (`HomeAirConditioner`
0x01/0x30 — the first family profile after Sharp/Rinnai) asserting real
SET-frame shapes and the verification-poll refresh. Findings F1-F4
report-only — F3 (startup coerces scalar USER_OPTIONS to False, killing
`other_mode`/`as_idle`) and F4 (horizontal swing falls back to the
vertical option list) join 013's F6 as directed fix-proposal candidates.
F1/F3/F4 were directed into 016 — implemented via PR #307 (merge
`6ef2e39`; [016](archive/016-climate-finding-fixes.md)); F2 stays
report-only (harmless, pinned).
The `async_add_devices` migration remains the separate next change.

## Validation checklist (applies to whichever spec emerges)

- [ ] Each chosen direction produces a spec with exact test cases before implementation.
- [ ] No production change without its own approved spec (this proposal is deliberately
      spec-free).