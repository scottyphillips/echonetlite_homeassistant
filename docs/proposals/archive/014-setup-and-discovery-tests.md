# Proposal 014: Setup budgets and discovery/config-flow tests (005 D1 + D2)

> **Status:** Implemented — via PR #304, spec and implementation riding
> together in one PR at the maintainer's direction (2026-12-17),
> deviating from the two-step proposal-first flow (011 recorded a
> similar deviation for its merge; the combined flow for tests/docs-only
> work is now codified in AGENTS.md). Review verdict (PR #304): approve
> after one T7 fix — the review round strengthened T7 to a two-instance
> setup (pins the two-pass design and the discovery write-back; the
> reviewer's two surviving mutations now fail) and added mutation demos
> (c)/(d) to §9. Tests-only: the diff touches `docs/` and `tests/` and
> no production file.
> **Created:** 2026-12-17 · **Rev 2:** 2026-12-17 (PR #304 review round:
> T7 strengthened, E8 letters aligned to test names, F1/F2 annotated)
> · **Baseline:** master `0d0f718` (post-013)
> **Source:** [005](../005-setup-config-flow-platform-coverage.md) rev 2
> review guidance ("D1 then D2 — setup and discovery"), whose open harness
> decisions this spec resolves.
> **Related:** [008](008-sensor-value-pipeline-tests.md) and
> [013](013-options-flow-schema-tests.md) — format precedent
> (honest seams, findings report-only, mutation verification);
> `tests/test_unload_closure.py` (004 F1) — the harness that drove the real
> `async_setup_entry` offline; `tests/test_discovery_guard.py` (004 F2) — the
> harness that drove the real `enumerate_instances` through Wire.

---

## 1. Background

005 rev 2 scoped the remaining direction-level areas one at a time: D4
(→ 008, merged) and D3 (→ 013, merged) are done; **D1 (setup budgets and
two-pass setup) and D2 (discovery / config flow)** are next, with D5
(climate) last. 005 grouped D1 and D2 as one review step ("D1 then D2 —
setup and discovery"), and both turn out to be achievable **tests-only**
with harness patterns the repo already proves, so this spec covers both and
lands as a single PR.

The two decisions 005 left open are resolved from precedent, not invention:

- **D1 "drive real `async_setup_entry` vs helpers only" — both, and the real
  thing is affordable.** `test_unload_closure.py` (004 F1) already drives the
  real `async_setup_entry` offline: a Wire-backed `ECHONETAPIClient` published
  as `hass.data[DOMAIN]["api"]` (the reuse branch at `__init__.py:205-208`,
  so no UDP socket is ever bound), a stub config-entries manager for the two
  manager calls, a real `ConfigEntry`, and `enumerate_instances` stubbed.
  The cheap helper pins (`_remaining_setup_budget` / `_run_with_timeout`) are
  added on top as T0; the wiring tests are the point.
- **D2 "(a) Wire-backed hosts vs (b) monkeypatched client" — a third option
  the repo already runs beats both.** `test_discovery_guard.py` (004 F2)
  drives the **real** `enumerate_instances` through the real
  `ECHONETAPIClient` + Wire, stubbing only the `discover()` UDP round-trip
  and seeding the state it would have populated. That is strictly more real
  than 005's option (b) (which stubbed `discover`/`get_device_info` and
  tested dedup/retry logic only), and it is the harness this spec extends.

Line references were verified against master `0d0f718`.

## 2. What is under test

| # | Area | Location | Notes |
|---|------|----------|-------|
| 1 | Budget helpers | `__init__.py:65-81` | `SETUP_BUDGET`/`DISCOVERY_MIN/MAX`/`INSTANCE_MIN/MAX`/`INSTANCE_RETRY_DELAY` constants, `_remaining_setup_budget` `:73-75`, `_run_with_timeout` `:78-81` |
| 2 | Setup discovery guard + budgets | `:227-262` | discovery-min check `:242-246`, `discovery_budget` `:248`, `ErrorConnect`→`ConfigEntryNotReady` `:255-258`, timeout→`ConfigEntryNotReady` `:259-262` |
| 3 | First-entry server creation | `:209-225` | `UDPServer` + `ECHONETAPIClient` built and registered in `hass.data` |
| 4 | Pass 1 per-instance budgets/retries | `:334-396` | instance-min check `:335-339`, 3-attempt retry `:334-389`, `KeyError`→IP-change message `:393-396` |
| 5 | Pass 2 (no network I/O) | `:414-439` | `async_set_updated_data()` `:429`, `hass.data` append `:437-439` |
| 6 | `enumerate_instances` happy path + normalisation | `config_flow.py:62-284` | instance dict `:253-268`, manufacturer/product-code handling `:179-190` |
| 7 | Discovery busy-wait + map retries | `:118-125`, `:214-221` | 1000×0.01 s wait, `getAllPropertyMaps` 3-strike loop |
| 8 | IP-change path | `:130-177` | uid match, host rewrite, entry update + reload, `ErrorIpChanged` |
| 9 | `async_discover_newhost` | `:287-319` | dedup via `_detected_hosts`, error swallowing |
| 10 | `ConfigFlow.async_step_user` / `async_step_finish` | `:368-430` | form steps, defaults, `not_found`, entry creation |

pychonet 2.8.3 facts the tests lean on (verified in the venv while drafting):

- `echonetMessage` creates the host's `_state` entry as a side effect
  (`echonetapiclient.py:357-358`) — the real `discover()` path does this
  before `enumerate_instances` reads `server._state[host]` (`config_flow.py:120`).
- The receiver stores decoded map EPCs into `_state`
  (`echonetapiclient.py:165-167`), so `getAllPropertyMaps` over Wire populates
  the `getmap`/`setmap`/STATMAP that `enumerate_instances` reads at `:226-230`.
- A dropped reply is a genuine `False` from `echonetMessage` (the reply-wait
  tick loop `:422-441` expires; AGENTS.md trap #1's "NAK on map EPCs counts
  as success" does **not** apply — drops are not NAKs).
- `register_multicast` delegates to `_server.register_multicast_from_host`
  (`:695-703`) — the Wire already mirrors that no-op (`helpers.py:121-124`).
- `ConfigFlow` has no custom `__init__` (`config_entries.py:3251`;
  `FlowHandler.hass`/`flow_id` are manager-set class attributes,
  `data_entry_flow.py:676-696`), so a bare `ConfigFlow()` plus instance-level
  capture stubs on `async_show_form`/`async_create_entry` (013's pattern)
  drives the real step methods.

## 3. Harness contract

### D1 — `tests/test_setup_budgets.py`

- **Real `async_setup_entry`**, driven exactly as `test_unload_closure.py`
  does: Wire-backed `ECHONETAPIClient` (`_message_timeout = 3`) published as
  `hass.data[DOMAIN]["api"]`, `_StubConfigEntries` (data write-back +
  platform forwarding) replacing `hass.config_entries`, real `ConfigEntry`
  (`_make_entry` pattern), `enumerate_instances` monkeypatched on the
  `custom_components.echonetlite` namespace (`einit.enumerate_instances`).
- **Budget exhaustion is forced through module constants, never a fake
  clock.** 003's header (`test_connector_polling.py:27-34`) records the
  deliberate rejection of `time.monotonic` patching; `_remaining_setup_budget`
  and every comparison read the module globals at call time
  (`__init__.py:73-75`, `:243`, `:336`), so
  `monkeypatch.setattr(einit, "DISCOVERY_MIN_BUDGET", 10_000)` exercises the
  real wiring — the comparison, the message and the exception — with no
  global clock side effects. T3 instead shrinks `DISCOVERY_MAX_BUDGET` to
  0.2 s and lets the **real** `asyncio.timeout` inside `_run_with_timeout`
  fire against a slow stub.
- Honest seam: the reuse branch (`DOMAIN in hass.data`) is what every test
  exercises; the first-entry branch gets one dedicated test (T8) with
  `einit.UDPServer` replaced by a Wire-backed fake so no port-3610 bind
  happens.

### D2 — `tests/test_discovery_flow.py`

- `test_discovery_guard.py`'s `discovery_env` pattern, extended: real
  `ECHONETAPIClient` over Wire, `discover()` stubbed **with the host-state
  side effect mirrored** (`api._state.setdefault(host, {"instances": {},
  "available": True})` — without it the busy-wait at `config_flow.py:120`
  hits a `KeyError` on the plain-dict `_state`), state seeded per test.
- **`_detected_hosts` autouse snapshot/restore** — the module global is
  mutated by production code (`list(...).pop(0)` at `:383`, `.pop(...)` at
  `:425`) and would leak across tests otherwise (003's `_host_semaphores`
  precedent, `test_connector_polling.py:71-79`).
- **E3 patches `asyncio.sleep` to an instant no-op** for the duration of the
  one test: the busy-wait is a fixed 1000 × 0.01 s loop (`:118-119`) and the
  test body issues no other awaits. Restored by monkeypatch teardown.
- ConfigFlow tests instantiate the real `ConfigFlow` and assign `hass` /
  `flow_id`; `async_show_form` / `async_create_entry` are instance-level
  capture stubs (013's `_run_step` pattern). `init_discover` is stubbed on
  the instance in E8 — the real one binds UDP port 3610 (`:347-348`).

## 4. D1 test specifications (`tests/test_setup_budgets.py`)

### T0 — helper pins (cheap, no wiring)

- `_remaining_setup_budget`: with `SETUP_BUDGET` monkeypatched to `10.0`,
  `_remaining_setup_budget(monotonic())` ≈ 10 and
  `_remaining_setup_budget(monotonic() - 25)` ≈ −15 (`abs=1`).
- `_run_with_timeout`: a coroutine returning `42` within `5 s` yields `42`;
  a coroutine sleeping `5 s` under a `0.05 s` timeout raises `TimeoutError`.

### T1 — discovery-budget exhaustion raises the right `ConfigEntryNotReady`

`DISCOVERY_MIN_BUDGET` → `10_000` (remaining ≈ 90 < 10_000): setup raises
`ConfigEntryNotReady` whose message contains "Not enough setup time left for
ECHONET Lite discovery on {host}" (`:244-246`), and the stubbed
`enumerate_instances` is **never called** (the guard precedes discovery).

### T2 — `ErrorConnect` from discovery becomes `ConfigEntryNotReady`

Stub raises `ErrorConnect("cannot_connect")` → message
"Connection error while connecting to {host}: cannot_connect" (`:255-258`),
chained (`__cause__` is the `ErrorConnect`).

### T3 — discovery timeout through the real `_run_with_timeout`

`DISCOVERY_MAX_BUDGET` → `0.2`; stub sleeps `2.0` → the real
`asyncio.timeout` (`:78-81`) fires → `ConfigEntryNotReady`
"ECHONET Lite discovery timed out for {host}" (`:259-262`).

### T4 — instance-budget exhaustion (pref-disabled entry)

`pref_disable_new_entities=True` skips discovery (`:227`);
`INSTANCE_MIN_BUDGET` → `10_000` → Pass 1's first retry check (`:335-339`)
raises "Not enough setup time left to initialize ECHONET Lite instances for
{host}", and a fetch spy confirms `async_setup_data_fetch` was never called.

### T5 — per-instance fetch retries exhaust at 3 attempts

Class-level stub of `ECHONETConnector.async_setup_data_fetch` raising
`DeviceTimeoutError`; `INSTANCE_RETRY_DELAY` → `0.0` for speed. Three
attempts (`:334`, `:384`) then `ConfigEntryNotReady` "Initial update timed
out for {host}" (`:385-387`); spy count == 3.

### T6 — `KeyError` during Pass 1 is the IP-change message

Fetch stub raises `KeyError` → `ConfigEntryNotReady` "IP address change was
detected during setup of {host}" (`:393-396`).

### T7 — Pass 2 performs no network I/O and registers schedulers

Successful **two-instance** setup with a spy wrapping
`ECHONETConnector.async_set_updated_data` (the HA
`DataUpdateCoordinator` method) recording `len(wire.frames)` at call time.
The discovered instances are copies of the stored ones with a
`host_product_code="HW-NEW"` marker, so the discovery write-back is
observable — PR #304's review round showed the reviewer's mutations
(a) fold `async_set_updated_data` into Pass 1 and (b) drop `data=` from
the write-back both survive a single-instance unchanged-echo setup:

- `entry.data["instances"]` equals the **discovered** list — the
  write-back (`:266-280`) persisted it (mutation (b) red);
- spy called exactly once **per instance** (two calls, two coordinators);
- every recorded frame count equals the count after setup completes —
  all Pass 1 frames precede the first Pass 2 call and no frame is sent
  during Pass 2 (`:414-439`; mutation (a) red);
- `hass.data[DOMAIN][entry_id]` holds `{"instance": ..., "echonetlite": ...}`
  per coordinator in discovery order (`:437-439`);
- the stub manager recorded `PLATFORMS` forwarding (`:457`).

### T8 — first entry builds and registers the shared API server

`einit.UDPServer` monkeypatched with a fake whose instances delegate
`subscribe`/`send` to the fixture Wire (so the real `ECHONETAPIClient`
wrapping it serves Pass 1 polls) and record `run()` args. Entry with
`pref_disable_new_entities=True` (discovery not needed). Assert:

- `run("0.0.0.0", 3610, loop=hass.loop)` was called (`:217`);
- `hass.data[DOMAIN]["api"]` is a real `ECHONETAPIClient` (`:218-225`);
- setup completes `True` (Pass 1 served by the Wire behind the fake).

This pins the never-close-the-shared-server contract documented at
`config_flow.py:83-96` from the setup side.

## 5. D2 test specifications (`tests/test_discovery_flow.py`)

### E1 — happy path pins the full instance-dict contract

One 1-0x35-1 object; Wire serves STATMAP `[0x80]`, SETMAP `[0x80]`, GETMAP
`[0x80, 0xA0]`. The returned list is exactly one dict pinning every key
(`:253-268`): `host`, `name=None`, EOCs, `ntfmap=[0x80]` (decoded from the
Wire STATMAP reply via the receiver), `getmap`, `setmap`, `uid`,
`uidi="synthetic-uid-1-53-1"` (`f"{uid}-{eojgc}-{eojcc}-{eojci}"`, `:232`),
`manufacturer`, `host_product_code=None`.

### E2 — manufacturer/product-code normalisation

State `manufacturer=123456` (int) → `"Unknown(123456)"` plus the
"Unable to resolve the manufacturer name" warning (`:183-190`);
`product_code="  HW-A04  "` → stripped to `"HW-A04"` (`:181-182`; the
`str.strip(x)` style finding stays deferred per 005 rev 2, but the
behaviour is pinned).

### E3 — discovery busy-wait exhaustion → `ErrorConnect("cannot_connect")`

Seeded state without `"discovered"`; `asyncio.sleep` instant (harness
contract). The 1000-iteration wait (`:118-122`) exhausts and `:123-125`
raises `ErrorConnect("cannot_connect")`.

### E4 — `getAllPropertyMaps` retry loop strikes out at 3

`wire.drop_batches = [[0x9D, 0x9E, 0x9F]]` (drops are genuine timeouts —
trap #1 does not apply), `_message_timeout = 3` → each attempt ≈ 0.3 s.
Three `False` returns (`:214-221`) then
`ErrorConnect("cannot_get_property_maps")`; exactly 3 frames on the Wire
(the map GETs, and only those — `discover` is stubbed).

### E5 — an already-configured host raises `ErrorConnect("already_configured")`

`hass.data[DOMAIN]["existing-entry"] = [{"instance": {"host": HOST}}]` →
the reuse check (`:71-78`) raises before any I/O.

### E6 — IP change rewrites the entry, reloads it, raises `ErrorIpChanged`

Stub manager with `async_entries`/`async_update_entry`/`async_reload`.
Entry data: host OLD, three instances — A (uid mismatch, **before** the
match), B (uid match), C (uid mismatch, **after** it). Seed
`_state[OLD]` (to prove the pop) and `_state[NEW]` (`"discovered"`, uid
matching B). `enumerate_instances(hass, NEW, newhost=True)`:

- raises `ErrorIpChanged` (`:177`);
- updated data: `data["host"] == NEW`; A keeps OLD, **B and C both get NEW**
  — the `old_host or ...` short-circuit (`:143-145`) rewrites every instance
  after the first uid match (finding F2; pinned as shipped behaviour);
- `async_reload(entry_id)` called (`:170-175`);
- OLD popped from `_state`, NEW kept fresh (`:157-159`).

### E6b — reload failure is logged, `ErrorIpChanged` still raised

Stub `async_reload` raises → the `except Exception` (`:172-175`) logs
"Failed to reload ECHONETLite config entry after IP change" and the flow
still ends in `ErrorIpChanged`.

### E7 — `async_discover_newhost` dedup and swallowing

`config_flow.enumerate_instances` stubbed with a counter:

- (a) instances returned → `_detected_hosts[host]` set;
- (b) second call for the same host → stub not called again (`:288`, `:318-319`);
- (c) `ErrorConnect` → swallowed, nothing recorded (`:297-302`);
- (d) generic `RuntimeError` → swallowed with the `[IP-CHANGE]` exception
  log (`:308-312`);
- (e) empty list → not recorded (`:313-317`).

### E8 — `ConfigFlow.async_step_user` step matrix

Letters match the test names (`test_e8a`…`test_e8e`; PR #304 review
round aligned the order — (b)/(e) and (c)/(d) were swapped):

- (a) `user_input=None`, no detected hosts → form `step_id="user"`, schema
  defaults `host`/`title` = `WORD_OF_AUTO_DISCOVERY` (`:388-390`, `:395-401`).
- (b) `host=WORD_OF_AUTO_DISCOVERY`, no detected hosts → stubbed
  `init_discover` called once, still empty → `errors={"base": "not_found"}`,
  `step_id="user_man"`, empty-string defaults (`:391-394`).
- (c) `host=WORD_OF_AUTO_DISCOVERY` with detected hosts seeded →
  `init_discover` **not** called (`:376-381` guard), form
  `step_id="user_man"`, defaults `host="10.0.0.5"`,
  `title="Detected DPC"` (manufacturer + product code, `:382-386`); the
  `pop(0)` mutation (`:383`) is contained by the snapshot fixture.
- (d) concrete host → `enumerate_instances` stub returns instances →
  `async_create_entry` captured with `title`, `data={"host": ...,
  "instances": [...]}`, `options={"other_mode": "as_off"}` (`:402-412`,
  `:423-430`); a pre-seeded `_detected_hosts[host]` is popped by
  `async_step_finish` (`:424-425`) — E9 folded in here.
- (e) `ErrorConnect` from enumeration → form `step_id="user"`,
  `errors={"base": "<message>"}` (`:407-408`, `:414-416`).

## 6. Findings (report-only — no production change in this proposal)

Per the 003/008/013 convention, observations found while writing the pins
are recorded here and in the PR description, not fixed:

- **F1 — the WTY2001 special-case branch is unreachable.**
  `config_flow.py:234-251` special-cases `host_product_code == "WTY2001"`
  with `eojcc == 0x91` (Panasonic WTY2001 wireless adapter, issue #117), but
  `0x91 ∉ EOJX_CLASS[1]` in pychonet 2.8.3 (verified: group 1's classes run
  0x30-0x5A), so the 004 F2 guard (`:204-212`) skips any 1-0x91 object as an
  unknown EOC **before** the branch can run. The branch is dead behind the
  guard. Record-only; the PR #304 review recommends a dedicated
  follow-up rather than treating it as dead code to delete — the branch
  was added for a real device (issue #117), so whether the adapter's
  objects live under a different EOC or the guard should exempt it is a
  question for a future proposal (a tracked issue), not silent removal.
- **F2 — IP-change host rewrite semantics are broader than "the matched
  instance".** `:143-145` — `if old_host or instance.get("uid") == uid:` —
  once *any* instance matches the discovered uid, every *subsequent*
  instance of the entry gets the new host regardless of its own uid, while
  instances *before* the match keep the old host. E6 pins the shipped
  behaviour; whether per-instance uid matching was intended is unknown.
  The PR #304 review ranks this **low**: an entry covers one host, so
  its instances should normally share the node uid and the broad rewrite
  then does no harm.
- **F3 — `enumerate_instances`' `try/finally` has an empty `finally`**
  (`:108`, `:283-284`). The comment documents intent (never close the
  shared server), but the construct is dead weight — a plain body would
  read the same. Cosmetic; record-only.
- Reference (already recorded, not re-listed): the misplaced docstring at
  `config_flow.py:372` and `str.strip(x)` at `:182` stay deferred per 005
  rev 2; E2 pins the strip *behaviour* only.

## 7. Design decisions

1. **Both harness depths, per area.** D1 drives the real
   `async_setup_entry` (005's "heavy" option) because 004 F1's harness
   proves it offline and cheap; the helper-only pins (T0) are added because
   they are nearly free. D2 keeps 004 F2's real-pychonet-through-Wire
   harness instead of 005's option (b).
2. **No fake clock.** Budget exhaustion is forced via module constants
   (T1/T4/T5) and a shrunk real `asyncio.timeout` (T3) — 003's recorded
   rejection of `time.monotonic` patching applies to the setup path too.
3. **Stub side effects are mirrored, not skipped.** The `discover` stub
   recreates `echonetMessage`'s host-state creation; the fake `UDPServer`
   delegates to the Wire. Every seam is declared in the test docstrings
   (004 "honest seams" precedent).
4. **Module-global isolation.** `_detected_hosts` (D2) and any
   `_host_semaphores` touched by real `startup()` runs (D1) are snapshotted
   and restored — 003 precedent.
5. **Pin current behaviour, including surprises**, with the finding flagged
   in the test docstring (002/008/013 precedent): E6 pins F2's rewrite
   semantics; F1 is recorded, *not* pinned (unreachable code cannot be
   pinned honestly).
6. **One PR for spec + implementation** (maintainer's call, 2026-12-17):
   acceptable here because the diff is provably tests-only —
   `git diff --stat` against master touches only `docs/` and `tests/`.

## 8. Non-goals

- No production change; F1-F3 are findings for a future fix proposal.
- No D5 climate tests (005's last area), and no `async_add_devices`
  migration (kept separate per 005 rev 2).
- No `init_discover` coverage itself — it binds UDP port 3610 (`:347-348`);
  E8 stubs it at the call site.
- No WTY2001 branch coverage (F1 — unreachable behind the 004 F2 guard).
- No legacy-config merge coverage (`__init__.py:266-276`, pre-3.6.0 entries
  without `uidi`) — deferred; noted here so the gap is deliberate.
- No platform-forwarding internals (the stub records the call; HA's
  forwarding machinery is out of scope).

## 9. Validation checklist

Executed 2026-12-17 on top of `a014cb2` (baseline master `0d0f718`); counts
drift, so re-run the commands rather than trusting the numbers.

- [x] `.venv/bin/python -m pytest tests/test_setup_budgets.py tests/test_discovery_flow.py -v`
      green from the repo root — 27 passed (10 D1: T0a/T0b + T1–T8;
      17 D2 incl. parametrised E7c), ~2 s.
- [x] Mutation demos (008/013 precedent), each reverted with `git diff`
      clean afterwards:
      (a) flip the instance-budget comparison at `__init__.py:336`
      (`<` → `>`) → T4 red (`test_t4_instance_budget_exhaustion` FAILED);
      (b) drop the `old_host or` short-circuit at `config_flow.py:143` →
      E6 red (instance C keeps the old host; `test_e6_ip_change_rewrites_entry_and_reloads`
      FAILED — hosts came back `[old, new, old]` instead of `[old, new, new]`).
      Review-round additions (the reviewer ran them against the original
      single-instance T7 and both **survived**; the strengthened
      two-instance T7 catches them, verified red and reverted):
      (c) fold `async_set_updated_data(echonetlite.data)` into Pass 1
      (next to `coordinators.append` at `:406`) → T7 red (a Pass-1 call
      sees a partial frame count);
      (d) drop `data={"host": host, "instances": instances}` from the
      write-back `async_update_entry` call (`:278-280`) → T7 red
      (`entry.data["instances"]` still holds the stored, undiscovered list).
- [x] Full suite (`.venv/bin/python -m pytest tests -q`) still green —
      409 passed, 1 skipped (hardware-gated `live`).
- [x] `.venv/bin/black --check tests/ custom_components/` clean (both new
      files needed one reformat pass before the gate).
- [x] `flake8 custom_components tests --count --select=E9,F63,F7,F82` and
      `python -m compileall -q custom_components tests` clean.
- [x] `git diff --stat` vs master touches only `docs/` and `tests/`
      (no production file) — the precondition for the combined
      spec+implementation PR.

Implementation note found while writing T7: `DataUpdateCoordinator.async_set_updated_data`
is a synchronous `@callback` (HA 2026.12, `update_coordinator.py:685-686`), which is
why Pass 2 calls it un-awaited at `__init__.py:429` — correct as shipped, but any
test spy on it must be sync too (an async spy silently never runs).