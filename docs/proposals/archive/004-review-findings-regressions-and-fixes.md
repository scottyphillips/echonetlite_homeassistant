# Proposal 004: Review findings — regressions and fixes

> **Status:** Implemented (rev. 5 — merged via PR #288, `1a49a3a`, 2026-12-17. Rev. 5: Claude's review
> found one F1 regression — `hosts_touched` was only filled in Pass 1, so a
> setup that *failed* in discovery leaked the host (master's closure read the
> already-assigned `host`). Addendum + guarding test applied; everything else
> cleared to merge. Rev. 4: approved with two changes (all-unsupported host,
> corrected recovery claim). Rev. 3 recorded the second review brief, rev. 2
> the first.)
> **Implementation order: F2 first, then F1, test-first, on a branch, PR left
> open — merged only after approval.** F2 precedes F1 because it is the finding
> that can hurt users.
> **Created:** 2026-12-16 · **Source:** December 2026 cross-project codebase review
> **Baseline:** master `0543571` (after the PR #287 merge) — full suite there:
> **196 collected, 195 passed, 1 skipped**. Every claim below was re-run against
> this baseline on 2026-12-16 (rev. 1 cited `1a31324`; `__init__.py`,
> `base_entity.py` and `config_flow.py` are unchanged between the two — line
> references re-verified).
> **Related:** Fixes follow the test-first order of [001](001-test-foundation.md) fixtures.
> PR #281 items are noted below as blocked-on-merge.

Two findings, both verified against the rev. 2 baseline with the evidence inline.
Neither has a fix applied yet — this proposal specifies them.

---

## F1 — `unload_config_entry` unregisters only the last discovered host

**Severity: latent hardening** (reclassified 2026-12-16). The config flow creates
exactly one host per entry, so the multi-host teardown bug is unreachable through
the UI — verified against `0543571`:

- the config-flow schema has a single required `"host"` field
  (`config_flow.py:53`);
- setup writes the entry back as one host for all instances —
  `data={"host": host, "instances": instances}` (`__init__.py:268-270`);
- the IP-change path rewrites every instance of the entry to the new single host
  and sets `data["host"] = host` (`config_flow.py:143, 159-160`).

A multi-host entry therefore requires hand-crafted or migrated entry data. The fix
is small and structurally correct, so it stays in scope — but it is hardening, not
a live regression.

### Problem (`custom_components/echonetlite/__init__.py`)

`async_setup_entry` registers the teardown closure at `:191-196`:

```python
def unload_config_entry():
    if server is not None and host is not None:
        _LOGGER.debug("ECHONETLite: unloading host %s from server state", host)
        server.unregister_host(host)

entry.async_on_unload(unload_config_entry)
```

`host` here is a **free variable of the enclosing `async_setup_entry` scope**, not a
local. It starts as `None` (`:184`), is set once from the entry data (`:221-225`), and
then the Pass 1 loop **reassigns the same outer name on every instance** —
`host = instance["host"]` at `:289` — without ever restoring it. At teardown the
closure unregisters exactly one host: whatever `host` holds at that moment, i.e. the
*last* Pass 1 instance's host (or the pre-loop value if setup failed before the loop).

Consequences:

- Single-host entry (today's normal case): all instances share one host, so
  unregistering that one host is accidentally correct.
- **Entry with two or more instances on different hosts** — a shape the code itself
  anticipates by grouping instances per host for the setup summary (`:431-435`): the
  earlier hosts keep their pychonet `_state` entries and `_update_callbacks` /
  `_receive_callbacks` keys forever (`ECHONETAPIClient.unregister_host`, pychonet
  `pychonet/echonetapiclient.py:751-766`, is the only cleanup path). Stale UDP push
  callbacks then fire into dead coordinators, and a later re-setup of the same host
  inherits the stale state.

### Exact fix

Track every host the entry touched and unregister all of them. Two small edits:

```python
# :184 — alongside `host = None`
hosts_touched: set[str] = set()

# :191-194 — teardown iterates the set instead of the free variable
def unload_config_entry():
    if server is None:
        return
    for h in sorted(hosts_touched):
        server.unregister_host(h)
```

and in the Pass 1 loop, stop reassigning the outer `host`:

```python
# :289 — was: host = instance["host"]
inst_host = instance["host"]
hosts_touched.add(inst_host)
```

Then update the loop-body references to `host` at `:300, 314, 325, 335, 351, 367, 373,
382, 391` to `inst_host`. The Pass 2 block already uses `instance["host"]` directly
(`:414, 422, 433`) and needs no change; the `:221-225` assignment stays (it feeds
`register_multicast` and the pre-loop error messages). Single-host behaviour is
unchanged — a one-element set, same unregister call — while multi-host entries now
clean up completely.

**Rev. 5 addendum (PR #288 review, Claude):** the design above as originally
specified regresses failed setups — `hosts_touched` is only filled in Pass 1,
so a setup that fails *before* it (discovery offline/timeout, or F2's new
"no supported devices" `ErrorConnect`) leaves the host in pychonet's state
forever, while master's closure read the already-assigned `host` and
unregistered even on failure. Verified empirically: failed discovery + unload
callbacks → master leaves no host, PR #288 as submitted leaves the host,
PR #288 + addendum leaves no host. Third edit:

```python
# inside the pref guard, before register_multicast(host)
hosts_touched.add(host)
```

It also covers the pre-loop budget raise, and stays inert when the pref guard
skips discovery (Pass 1 then fills the set from stored data).

### Guarding tests (both fail before the fix)

`tests/test_unload_closure.py` — drive `async_setup_entry` with a monkeypatched
`enumerate_instances` (Wire loopback per host, or a stubbed `ECHONETAPIClient`):

1. **Two hosts, default prefs.** Enumeration returns two instances on two different
   hosts; assert `server._state` and `_update_callbacks` contain both hosts during
   setup. Trigger the entry unload (HA runs the `async_on_unload` callback registered
   at `:196`) and assert **both** hosts are gone from `_state`, `_update_callbacks`
   and `_receive_callbacks`. Before the fix, the first host remains — the test fails.

2. **`pref_disable_new_entities=True`.** The pref guard (`__init__.py:220`) skips
   discovery and the `:221-225` host assignment, but the Pass 1 loop (`:284-289`)
   runs **outside** that guard and still reassigns the outer `host` per instance —
   verified at `0543571`. The test seeds `entry.data["instances"]` with two
   instances on two hosts, sets the pref, and asserts: `enumerate_instances` was
   never called, Pass 1 still ran, and after unload **both** hosts are unregistered.
   Before the fix only the last host is unregistered — the test fails.

3. **Failed discovery (rev. 5).** Stub `enumerate_instances` to raise
   `ErrorConnect`, seed partial `_state`, expect `ConfigEntryNotReady` from
   setup, run the unload callbacks, and assert the host is gone from `_state`.
   Without the rev. 5 addendum the host is left behind — the test fails.

## F2 — Unknown device classes abort enumeration for the whole host

### Problem (`custom_components/echonetlite/config_flow.py:190-201`)

Rev. 1 targeted `base_entity.py:41` (the direct `EOJX_CLASS[gc][cc]` index in
`device_info`). That was the wrong layer — **verified 2026-12-16 at `0543571`**:
pychonet's encoder rejects an unknown EOC *before any frame is sent*, so
`getAllPropertyMaps` raises and the entity layer is never reached:

- unknown group (`0xFF/0xFF`) → `ValueError: Value 0xff not a valid SEO Group code`
- unknown class (`0x01/0xFF`) → `ValueError: Value 0xff missing from SEO Class
  table. Check current ECHONETlite specs for any update.`

(both raised from `buildEchonetMsg`, `pychonet/lib/functions.py:116-125`, inside
`echonetMessage`; reproduced against the installed pychonet with a no-op server).

`enumerate_instances` calls `server.getAllPropertyMaps(host, eojgc, eojcc, instance)`
in a `while ... is False` retry loop (`config_flow.py:196-201`) for **every**
instance discovered at the host. The `ValueError` escapes the loop and the
function, so a single unknown-class object fails the entire enumeration —
**every device at that address is blocked from setup**. That blast radius is why
this outranks the new-test work.

**Re-discovery makes this worse than a one-time setup failure** (verified at
`0543571`, second review pass): discovery runs on *every* config-entry setup by
default — the `if not entry.pref_disable_new_entities:` guard (`__init__.py:220`)
wraps the `enumerate_instances` call (`:240-243`) — and the setup error handling
catches only `ErrorConnect`, `TimeoutError`/`asyncio.TimeoutError` and
`asyncio.CancelledError` (`:245-254`). The encoder's `ValueError` is **not
caught**, so it propagates out of `async_setup_entry` and the entry fails to
load. Consequence: a device firmware update that adds one object with an EOC
pychonet doesn't know breaks a *previously working* install at the next HA
start or reload. There is a recovery path, though — the rev. 3 wording
("cannot recover without editing entry data by hand") **overstated it**
(Claude's review, 2026-12-16; verified in code the same day): turning off
"Enable newly added entities" sets `pref_disable_new_entities`, the `:220`
guard then skips discovery entirely, and Pass 1 iterates the *stored*
`entry.data["instances"]` (`:278, 284`) — so the entry loads from stored data
without ever touching the unknown object. The fix below still matters: it
removes the failure and the manual workaround both.
The `base_entity.py:41` change is **dropped**:
with enumeration guarding upstream, `device_info` is no longer reachable with an
unknown EOC through the normal flow, so the property needs no change.

### Exact fix (guard before the call)

In the `enumerate_instances` instance loop, skip objects whose EOC pychonet
cannot encode, logging a warning that carries the codes:

```python
if eojgc not in EOJX_GROUP or eojcc not in EOJX_CLASS.get(eojgc, {}):
    _LOGGER.warning(
        f"{host} - Skipping instance {eojgc}-{eojcc}-{instance}: "
        "EOC not in pychonet's ECHONET Lite tables"
    )
    skipped.append((eojgc, eojcc, instance))
    continue
```

**All-unsupported host** (Claude's review, 2026-12-16): if the loop finishes
with `instance_list` empty and something was skipped, raising a bare empty
list would let the config flow create an entry with no devices and no
explanation. Instead, after the loop:

```python
if not instance_list and skipped:
    codes = ", ".join(f"{gc}-{cc}-{ci}" for gc, cc, ci in skipped)
    raise ErrorConnect(
        f"no_supported_devices: every discovered instance at {host} has an "
        f"EOC unknown to pychonet ({codes})"
    )
```

`ErrorConnect` already slots into every caller: setup catches it at
`__init__.py:245-248` (`ConfigEntryNotReady` with the message), the config
flow shows it at `config_flow.py:376-377` (`errors["base"]`), and the IP-change
path logs it (`:266-271`).

Import `EOJX_GROUP`/`EOJX_CLASS` from `pychonet.lib.eojx`. Table shapes verified
at `0543571`: 8 groups; `0x01` known with `0x35` inside it; `0xFF` unknown in
both tables. One trap worth writing down: `EOJX_GROUP[gc]` maps to the group
**name string**, so class membership must be checked against `EOJX_CLASS[gc]` —
`eojcc in EOJX_GROUP[gc]` raises `TypeError: 'in <string>' requires string as
left operand` for an int (hit while verifying this proposal).

`base_entity.py` stays untouched.

### Guarding tests (fail before the fix)

One supported and one unsupported object **at the same host**:

- Unsupported = unknown class (`0x01/0xFF`) in one case and unknown group
  (`0xFF/0xFF`) in another — both rejection paths (class table vs group table)
  covered.
- Supported = a known object (e.g. `0x01/0x35`). Assert `enumerate_instances`
  returns exactly the supported instance, and that a warning naming the skipped
  codes is logged.
- Before the fix the `ValueError` escapes and the supported instance is lost
  too — the tests fail on the assert (or error).
- **All-unsupported host** (rev. 4): a host whose discovered instances are
  *all* unknown raises `ErrorConnect` whose message says no supported devices
  and names the skipped EOCs — no silent empty entry. Before the fix the
  `ValueError` escapes instead, so the test fails.

Deferred (optional, non-blocking per the PR #288 review): the config flow
shows the "no supported devices" text as a raw string with decimal EOC
codes; a translation key and hex codes would be friendlier — a later change.

## Blocked-on-merge: PR #281 test gaps

PR #281 (Rinnai gas meter usage spikes) adds `RinnaiGasSensor`/`RinnaiGasReading`. Its
Recorder backfill path (`_async_get_recorded_liters`, the only externally-coupled
branch) and the 5 m³ reset boundary (5000 accepted / 5001 skipped) have no tests yet.
These become part of this proposal's scope **only if and when that PR merges** — tracked
here so the gap is not forgotten. (Still unmerged as of 2026-12-16 — verified
`OPEN` via `gh pr view 281`.)

## Validation checklist

Status at rev. 5 — every box re-run on 2026-12-16 on branch `fix/004-unknown-eoc-guard`
(PR #288):

- [x] F1 test 1 (two hosts, default prefs) failed before the fix (first host
      remains after unload), passes after.
- [x] F1 test 2 (`pref_disable_new_entities=True`) failed before the fix, passes
      after; asserts discovery was skipped, Pass 1 ran, and both hosts unregistered.
- [x] F1 test 3 (rev. 5, failed-discovery leak) failed without the addendum
      (`HOST_A` left in `_state` after a failed discovery), passes with it.
- [x] F2 tests (unknown class `0x01/0xFF`, unknown group `0xFF/0xFF`; supported
      object survives at the same host; warning names the skipped codes) failed
      before the fix (encoder `ValueError: 0xff ...`), pass after. The empty-host
      preservation test passes before and after by design.
- [x] `base_entity.py` untouched (verify by diff).
- [x] Full suite green from the repo root: 202 passed / 1 skipped (baseline at
      `0543571`: 196 collected / 195 passed / 1 skipped; +7 new tests). Sharp
      file untouched (160 passed standalone).
- [x] `black --check .` and flake8 gate (`E9,F63,F7,F82`) clean.