# Proposal 004: Review findings — regressions and fixes

> **Status:** Proposed — two defects with minimal fixes; each ships a test that fails
> before the fix and passes after.
> **Created:** 2026-12-16 · **Source:** December 2026 cross-project codebase review
> **Related:** Fixes follow the test-first order of [001](001-test-foundation.md) fixtures.
> PR #281 items are noted below as blocked-on-merge.

Both findings were located by static review; both are verified against the current
master (`1a31324`). Neither has a fix applied yet — this proposal specifies them.

---

## F1 — `unload_config_entry` unregisters only the last discovered host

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

### Guarding test (fails before the fix)

`tests/test_unload_closure.py` — drive `async_setup_entry` with a monkeypatched
`enumerate_instances` returning two instances on two different hosts (Wire loopback per
host, or a stubbed `ECHONETAPIClient`), assert `server._state` and `_update_callbacks`
contain both hosts during setup. Then trigger the entry unload (HA runs the
`async_on_unload` callback registered at `:196`) and assert **both** hosts are gone from
`_state`, `_update_callbacks` and `_receive_callbacks`. Before the fix, the first host
remains — the test fails; after, it passes.

## F2 — `EOJX_CLASS[gc][cc]` KeyError on unknown device classes

### Problem (`custom_components/echonetlite/base_entity.py:19-42`)

The `device_info` property resolves the device model with a direct double index
(`:41`, function-level import at `:22`):

```python
"model": EOJX_CLASS[self.coordinator._eojgc][self.coordinator._eojcc],
```

`EOJX_CLASS` is pychonet's fixed ECHONET Lite class table
(`pychonet/pychonet/lib/eojx.py:19-231`, a nested `{group: {class: name}}` dict). A
device reporting an EOC outside the table (device classes added in later spec
revisions, vendor extensions) raises a bare `KeyError` when HA queries `device_info`:
the entity platform catches per-entity errors, so the failure surfaces as a missing
entity plus a traceback that never says *which* EOC was unknown. Contrast
`get_name_by_epc_code` (`__init__.py:107-116`), which already degrades gracefully with
a report-me warning and a `"(code)"` fallback. pychonet's own encoder touches the same
table but its class-miss path raises a descriptive `ValueError` ("missing from SEO
Class table. Check current ECHONETlite specs for any update.",
`pychonet/pychonet/lib/functions.py:124-130`).

### Exact fix (one expression)

```python
"model": EOJX_CLASS.get(self.coordinator._eojgc, {}).get(
    self.coordinator._eojcc,
    f"Unknown ({self.coordinator._eojgc:#04x}-"
    f"{self.coordinator._eojcc:#04x})",
),
```

Unknown EOCs then yield a visible-but-tolerated device model, matching the EPC
fallback convention. The model string itself carries the unknown codes, so no extra
logging is needed (a property is an awkward place for side effects anyway).

### Guarding test

- Known EOC (e.g. gc=0x01, cc=0x30) → model equals `EOJX_CLASS[0x01][0x30]` verbatim
  (regression guard).
- Unknown EOC (e.g. gc=0xFF, cc=0xFF) → entity constructs, model is exactly
  `"Unknown (0xff-0xff)"`, no exception.

## Blocked-on-merge: PR #281 test gaps

PR #281 (Rinnai gas meter usage spikes) adds `RinnaiGasSensor`/`RinnaiGasReading`. Its
Recorder backfill path (`_async_get_recorded_liters`, the only externally-coupled
branch) and the 5 m³ reset boundary (5000 accepted / 5001 skipped) have no tests yet.
These become part of this proposal's scope **only if and when that PR merges** — tracked
here so the gap is not forgotten.

## Validation checklist

- [ ] F1 test fails on master before the fix, passes after.
- [ ] F2 tests fail (KeyError) before the fix, pass after.
- [ ] Full suite green from the repo root; Sharp file untouched.
- [ ] `black --check .` and flake8 gate (`E9,F63,F7,F82`) clean.