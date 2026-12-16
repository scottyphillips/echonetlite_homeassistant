# 007 — Connector polling findings: dead `best_effort`, unreachable branches, MPC shrink formula

> **Status:** Proposed (rev. 1) — four independently approvable items (the 002 pattern). F1 and F2 are documentation/dead-code cleanups with no behaviour change; **F3 and F4 are runtime defects** and land test-first. Rev. 1 (2026-12-17) incorporates the PR #290 review: F4 added (`poll_pychonet_specific` timeout escape); F2 point 2 softened and point 4 corrected (the merge retains prior values — "serving cached data" is accurate for the poll/reconcile paths); F3's equivalence argument deleted (false for capacity ≥ bs), the config-entry persistence trade-off recorded, severity softened; F1's scope extended to the hyphenated "best-effort" docstrings.
> **Created:** 2026-12-17
> **Source:** F1-F3 from the review of PR #289 (proposal 003's tests-only suite, merged `a591e7d`) — reported 2026-12-17 and deliberately kept out of the tests-only PR; F4 found while reviewing this draft. Rolled up here so each item can be approved and landed on its own.
> **Baseline:** master `55af803` — production code is identical to `1a49a3a` (003 added tests only), so every line reference below is unchanged from review time. Suite: 231 passed / 1 skipped. pychonet 2.8.2 in the Python 3.14 venv (pins: `requirements-dev.txt`, `manifest.json`).
> **Related:** [003](003-connector-polling-tests.md) (the suite these findings came from), [002](002-pure-function-tests.md) (independently-approvable items), [004](004-review-findings-regressions-and-fixes.md) (findings-proposal structure).

Four items from the #289 review of `connectors.py`'s polling paths, plus F4 found in review of this draft. Each section gives severity, the verified problem with line references and a reproduce command, options with a recommendation, and the test impact. All line references were re-verified at the baseline commit.

## F1 — `poll_pychonet`'s `best_effort` parameter is dead, and the comment justifying it is wrong

**Severity:** dead code + misleading docs. No runtime effect.

### Problem (connectors.py:733, 741, 363, 640, 645-646, 832, 353, 863-866; hyphenated: 342-347, 609, 750)

The parameter `best_effort: bool = False` (:733) is documented as "If True, skip genuine device timeouts rather than raising" (:741), and both call sites pass `True` — setup (:362-364) and the STATMAP reconcile (:638-642). No decision path ever reads it:

```
$ grep -n best_effort custom_components/echonetlite/connectors.py
353:            "Setup data fetch (best_effort) for %s-%s-%s-%s",
363:            no_request=False, best_effort=True, include_ntf=True
640:                best_effort=True,
645:            # best_effort=True already absorbs genuine per-batch device
733:        best_effort: bool = False,
741:            best_effort: If True, skip genuine device timeouts rather than raising
832:                # Track timed out batches regardless of best_effort.
```

Every hit is a definition, a docstring entry, a call-site argument, or a comment — a read occurs nowhere. The all-batches-failure raise (:863-866) is unconditional:

```python
if not update_data and len(timed_out_batches) == len(batches):
    raise DeviceTimeoutError(
        f"Device at {self._host} failed to respond to any EPCs"
    )
```

What actually absorbs the reconcile failure is the surrounding `except Exception` (:644-657) — the comment at :645-646 attributes that absorption to `best_effort=True`, which is wrong. The setup path (:362-364) has no absorption: an all-NAK setup host raises through to entity setup, which is the correct behaviour (setup should fail loudly) — but the dead parameter and its docstring suggest the opposite.

A grep for `best_effort` misses three hyphenated docstring sites that say the same thing:

- **:342-347** — `async_setup_data_fetch`: "Fetch initial data during setup using best-effort mode. Unlike _async_update_data, this method skips batches that time out rather than raising DeviceTimeoutError." The second claim is false for a total timeout: the raise at :863-866 is unconditional and setup has no absorption, so an all-timed-out setup host fails (partial batch timeouts *are* skipped — the claim conflates the two). This contradicts F1's own analysis above.
- **:750** — the `batches_override` docstring: the reconcile poll "must go through the same timeout/best-effort handling as a normal poll" — referencing handling the dead parameter never provided (the real handling: per-batch skip, total-failure raise, reconcile's `except Exception`).
- **:609** — `_maybe_reconcile_statmap`: "A timeout here is treated as best-effort" — checked: behaviourally accurate (the absorption is real, via the `except Exception` at :644-657); no change needed beyond optionally dropping the "best-effort" framing.

### Options

- **A (recommended) — remove the parameter; fix the surrounding docs.** Drop :733 and the docstring entry :741, remove `best_effort=True` from both call sites, and correct :645-646 (the absorption is the `except Exception`), :832 (timed-out batches are tracked; `DeviceTimeoutError` fires only if every batch failed), the stale log string :353, and the hyphenated docstring sites above (:342-347 rewritten to describe the real behaviour — partial timeouts skip, a total timeout raises; :750's "best-effort handling" corrected; :609 optional tightening). Behaviour-neutral: no decision path read the parameter.
- **B — honour the documented semantics.** Make `best_effort=True` actually skip the raise. Rejected: it would make an all-NAK *setup* succeed with empty data instead of raising — a real behaviour change, against setup's fail-loud intent, with no demand for it.
- **C — keep the parameter, fix only the docstring.** Leaves the dead API surface and two stale comments in place. Rejected.

### Test impact

None required (behaviour-neutral). Existing pins pass unchanged: T2's all-batches raise (tests/test_connector_polling.py:209-232) and T7's reconcile absorption (:587-605). When it lands: update the `test_t7_reconcile_failure_never_fails_the_host_cycle` docstring note (:593-595, which references the dead parameter) and the module docstring's findings list (:35). Optional new pin: setup raises `DeviceTimeoutError` on an all-NAK host — the setup call site shares :863-866, but no test pins that path directly today.

## F2 — Batch loop: `is False` unreachable, `is None` misattributed and single-EPC-only, docstring contract conflates the shapes

**Severity:** docs/wording + one dead branch. The `is None` branch is *not* fully dead — see reachability.

### Problem

Verified against the installed pychonet 2.8.2 (`.venv/lib/python3.14/site-packages/pychonet/`). `echonetMessage` returns True (success) / False (genuine timeout) / None (queue busy) — `echonetapiclient.py:291`, busy gate :336-348, timeout :367/:417. `update()` converts a False response into a raised `TimeoutError` (`EchonetInstance.py:282-284`), so:

1. **`is False` (connectors.py:829-844; singleton :906-910) is unreachable.** The batch loop catches `TimeoutError` at :805-817 — the comment at :806-808 even says "Treat the same as a False return" — and the singleton retry loop at :883-898. `update()` never returns False; the dead batch branch even carries a dead `no_request` guard (:830-831).
2. **`is None` (batch :819-827; singleton :900-905) is reachable only for single-EPC batches whose EPC yields no value.** A multi-EPC batch always returns a dict: every attribute gets an entry (decoded/hex from the state cache, `EchonetInstance.py:216-281`; `None` for EPCs not in state, :222 and :286-288), so the `None` returns (:289-292) cannot fire for them. A single-EPC batch returns the bare value (:289-290) — `None` when the state entry is missing (:222), when the EPC has no lookup-table entry (the second pass appends `None`, :286-288), or when the decoder itself returns `None`. The STATMAP reconcile polls `[[0x80]]` (single-EPC), so the branch is production-reachable — but only in those no-value cases.
3. **The cause attribution is wrong.** Bare `None` means the EPC yielded no value (point 2's causes) — queue-busy is neither necessary nor sufficient (a *successful* response for an uncached EPC also yields `None`; busy + cached EPC yields a decoded dict). The comment (:820-821), the log (:823) and the docstring (:759, "None — pychonet _waiting queue was busy") all say "queue busy". The singleton `is None` branch additionally conflates two shapes: a retry-exhausted timeout leaves `singleton_data = None` (:878; assigned only on success, :881) and falls into the same "queue busy" log — double-logged after the :893-898 warning.
4. **"Serving cached data" is accurate for the poll/reconcile paths — and overstates only at setup.** An EPC omitted from `update_data` keeps its previous value through the merge (`merged = {**(self.data or {}), **new_data}`, :502-506 — the comment there says exactly this — and reconcile's `merged.update(recon_data)`, :507/:643). There is nothing to fall back on only where `self.data` is cold: the setup path. So the log wording stands; only its cause half is wrong (point 3).
5. **The contract docstring (:757-766) conflates shapes.** "False — request was sent but device did not respond" describes a return `update()` never produces; "None (queue busy) is treated as a cache-serve" is wrong on both cause (point 3) and effect (point 4).

Reproduce the pychonet side: `sed -n '273,295p' .venv/lib/python3.14/site-packages/pychonet/EchonetInstance.py` (the False→TimeoutError conversion and the bare-value/None returns); the connector side: `sed -n '803,844p' custom_components/echonetlite/connectors.py`.

### Options

- **A (recommended) — fix the docs; keep the branches with reachability comments.** Rewrite the :757-766 contract note to describe what `update()` actually does in 2.8.2 (raises `TimeoutError` on a genuine timeout — caught at :805/:883; dict for multi-EPC, bare value for single-EPC; bare `None` for a single EPC that yields no value — point 2's three causes). Correct the :820-821 comment and the cause half of the :823/:902 log wording — keep "serving cached data" (point 4: accurate for the poll/reconcile paths) — and split the singleton branch's retry-exhausted vs no-value cases. Keep `is False` as defensive dead code with a comment.
- **B — also remove the truly dead `is False` branches.** Asymmetric: the `is None` branch must stay (single-EPC reachability), so the loop keeps one shape branch and loses another — churn without a behaviour win. Only worth it if a reviewer prefers minimal dead code.
- **C — restructure the loops around the `TimeoutError` signal only.** Largest change, no production benefit today. Rejected.

### Test impact

T3 (`test_t3_queue_busy_none_is_cache_serve`, :240-265) asserts the busy-log wording (:265, `"queue busy for EPCs [242, 243]"`) — a wording fix updates that assertion in the same change. T3's stubbed `None` for a 2-EPC batch is a shape neither Wire nor production can produce (multi-EPC never returns `None`); its docstring already says so and pins the connector-side contract as a unit-level stub (proposal 003 decision 3). Optional strengthening while it lands: a single-EPC `None` case — the production-reachable shape (e.g. reconcile's `[[0x80]]` against a cold cache).

### Related observation (out of scope)

A multi-EPC busy/cold batch returns a dict containing `None` values for uncached EPCs (:222), which the merge (`{**(self.data or {}), **new_data}`, :506) writes over cached values. No demonstrated harm path today (uncached EPCs are normally absent from `self.data` too), and it is not one of the findings above — recorded here only so a future review can pick it up deliberately.

## F3 — MPC shrink can pick a batch size above the demonstrated capacity

**Severity:** convergence defect — a runtime issue, not a permanent fault: the old formula does converge, one step per failed cycle, but every intermediate size above the demonstrated capacity fails along the way (e.g. capacity 5 at the default size: five failed cycles from 10 down to 5). Below the MIN floor (capacity < 3) both formulas end in a persistent `UpdateFailed` at bs=3 — identical end state; the new formula reaches it in one step instead of eight. Changes production behaviour → test-first.

### Problem (connectors.py:515-517)

```python
batch_data_len = max(
    ex.args[0], MIN_UPDATE_BATCH_SIZE, batch_size_max - 1
)
```

`ex.args[0]` is the capacity the device just demonstrated (from `EchonetMaxOpcError`). The `batch_size_max - 1` term ("shrink at most one below current") dominates whenever the current batch size is much larger than the capacity: with the default `batch_size_max = 10` (:47, :512-514) and capacity 2, the next size is `max(2, 3, 9) = 9` — a batch size the device has never demonstrated it can handle, reached one step per failed cycle. Reproduce:

```
$ .venv/bin/python -c "print(max(2, 3, 10 - 1))"   # capacity 2 at the default size → 9
```

Proposal 003's T5 clause ("capacity 2 → floored at 3") is false at the default batch size under this formula — the 003 suite pins the shipped behaviour instead (`test_t5_mpc_capacity_far_below_lands_one_below_current`, tests/test_connector_polling.py:378-386), and the review logged the mismatch as this finding.

### The fix shape

The reviewer's suggestion — `max(capacity, MIN_UPDATE_BATCH_SIZE)`, keeping the `>= batch_size_max` refuse check (:519-522) — jumps straight to the (floored) capacity in one step. The "never more than one below current" variant, `max(MIN_UPDATE_BATCH_SIZE, min(capacity, batch_size_max - 1))`, was considered and rejected: its `min(capacity, bs - 1)` cap means capacity ≥ bs computes bs - 1, which passes the refuse check and silently shrinks — e.g. bs=10/capacity 12: the recommended formula gives 12 → refused (matching `test_t5_mpc_capacity_not_below_current_rejects`), the variant gives 9 → accepted. The recommended formula preserves the refuse semantics.

### Exact fix

```python
batch_data_len = max(ex.args[0], MIN_UPDATE_BATCH_SIZE)
```

The refuse check is unchanged. Edge cases: capacity 0 or 1 → MIN floor 3 (if the device then rejects 3, the next cycle's refuse check fires: 3 >= 3 → `UpdateFailed`); capacity >= bs → `UpdateFailed` (unchanged); bs=4/capacity 2 → 3 and bs=3/capacity 2 → refuse — both unchanged, because the floor binds, not the dropped term.

### Trade-off (recorded, not a blocker)

The new batch size is persisted to the config entry (:524-530). Jumping straight to capacity means one odd short response (capacity 0 or 1) pins the device at the MIN floor of 3 until someone changes the option; the old formula steps down more cautiously. The fix is still recommended — every intermediate size above the demonstrated capacity fails anyway, so the cautious path only stretches the failure run — but the persistence trade-off should be a conscious choice when F3 is approved.

### Test impact (test-first: guards updated/added before the formula change)

- `test_t5_mpc_capacity_far_below_lands_one_below_current` (:378-386) — its premise *is* the `bs - 1` term; rename (e.g. `..._lands_at_min_floor`) and expectation 9 → 3 (capacity 1, bs 10: `max(1, 3) = 3`). Shown failing against the old formula before the fix lands.
- `test_t5_mpc_retry_succeeds_under_single_semaphore_acquire` (:404-438): expectation :437, 9 → 5 (capacity 5).
- `test_t5_mpc_retry_failure_raises_update_failed` (:442-449): expectation :449, 9 → 5 (capacity 5).
- New guard: "jumps straight to capacity" — bs 10, capacity 4 → 4 in one cycle (old formula: 9).
- New edge (optional): capacity 0 → floor 3.
- Unchanged (docstring wording only, when it lands): `test_t5_mpc_capacity_two_shrinks_to_three_at_batch_size_four` (:336-354, bs=4/capacity 2 → 3 under both formulas), `test_t5_mpc_min_floor_refuses_to_shrink` (:358-374, bs=3/capacity 2 → refuse), `test_t5_mpc_capacity_not_below_current_rejects` (:389-400, capacity >= bs → refuse).

Landing F3 makes proposal 003's original T5 clause true at the default batch size.

## F4 — `poll_pychonet_specific`: no `TimeoutError` catch lets a verification timeout escape the background task

**Severity:** runtime defect (error-handling escape). Found while reviewing this proposal — not one of the #289 findings. → test-first.

### Problem (connectors.py:920-946, 948-963)

`poll_pychonet_specific` calls `update()` bare (:931) and then handles response shapes at :933-944:

```python
batch_data = await self._instance.update(epcs)

if batch_data is False:
    # We don't necessarily want to raise UpdateFailed here and mark
    # the whole device unavailable just because a targeted sniff failed.
    _LOGGER.warning("Targeted poll failed for EPCs %s", epcs)
    return {}
```

Two defects, same root cause as F2 point 1 — `update()` raises `TimeoutError` on a genuine timeout (`EchonetInstance.py:282-284`) and never returns False:

1. The `is False` branch (:933-937) is unreachable, so the intended "Targeted poll failed" warning (:936) and its graceful `return {}` never happen.
2. Nothing catches `TimeoutError` (:931), so it propagates through `poll_pychonet_specific` into `verify()` — the post-set verification task scheduled by `async_set_and_verify` (:956-963, `hass.async_create_task`; the only caller is :958) — and escapes there as an unhandled task exception. A device that doesn't answer the verification poll produces no "Targeted poll failed" log, and the graceful no-op (`return {}` → `if confirmed:` falsy, :959) never runs.

### Exact fix

Catch `TimeoutError` around the `update()` call (:931) and route it to the handling the dead branch intended — warning + `return {}`, which `verify()` already tolerates via `if confirmed:`. The dead `is False` branch can stay as defensive code with a comment (F2 option A's stance) or go.

### Test impact (test-first)

New guard: stub `update()` to raise `TimeoutError` → assert the "Targeted poll failed" warning fires, the verification task completes without raising, and `self.data`/listeners are untouched. A unit-level stub is enough to pin the catch; a Wire variant (device NAKs the verification poll) is optional.

## Landing order

The items are independent (the 002 pattern); each lands on its own `fix/007-…` branch with a PR. Recommended order if all are approved: **F3 and F4 first** (the two runtime defects, test-first per the repo convention — either order between them), then F1 and F2 (docs-only; different regions of `connectors.py`, may land together or separately). F1/F2 need no new tests (behaviour-neutral; F2's wording fix updates T3's assertion in the same change); F3/F4 need their guards written and shown failing before the production change.