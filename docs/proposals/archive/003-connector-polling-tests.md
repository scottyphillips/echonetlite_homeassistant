# Proposal 003: Connector polling test suite

> **Status:** Implemented (rev. 1 — merged via PR #289, `a591e7d`, 2026-12-17; approved after two review rounds; runtime budget relaxed to ~15 s in rev. 1)
> **Created:** 2026-12-16 · **Source:** December 2026 codebase review session
> **Related:** [001](001-test-foundation.md) provides the fixtures and the Wire batch-NAK
> hook this suite needs.

---

## 1. Background

`ECHONETConnector` (`connectors.py`, 1200 lines) is the polling heart of the integration:
batched GETs, push-notification merging, MPC backoff, availability gating and STATMAP
reconciliation. It is the highest-risk untested surface — every entity's state flows
through it, and its failure modes (spurious `UpdateFailed`, stale cache, permanent
timeout loops) are exactly what users report. The existing Sharp suite exercises only its quirk-loading
and SET paths.

All tests land in `tests/test_connector_polling.py`, using proposal 001's `make_connector`
fixture and a Wire extended with batch-level NACKs.

## 2. Test specifications

### T1 — Partial batch timeout serves the rest (`poll_pychonet`, `connectors.py:782-858`)

Three batches; Wire NAKs only the middle one.

- Returns a dict containing the other batches' EPCs.
- Does **not** raise `DeviceTimeoutError` (only an all-batches failure raises, `:855-858`).
- The timed-out batch is logged as skipped (`:829-833`).
- **Batch selection constraint (found 2026-12-16 while implementing 001 rev. 3):** the
  NAKed batch must contain only *data* EPCs. pychonet's receiver never counts failures
  for the map EPCs (`ENL_SETMAP`/`GETMAP`/`STATMAP` = 0x9E/0x9F/0x9D) or the identity
  EPCs (`ENL_UID`/`MANUFACTURER`/`PRODUCT_CODE` = 0x83/0x8A/0x8C)
  (`echonetapiclient.py:149-164`), so a NAK on a mixed batch can land under the OPC
  count and be treated as success, serving cached values (verified: NAK on
  `[0x8C, 0xF1]` → failure=1 of 2 → `is_success=True`). For the Sharp profile,
  `[0xF2, 0xF3]` works; see `tests/test_make_connector.py`.

### T2 — All batches fail → `DeviceTimeoutError`

Wire NAKs everything. Assert the raise, and that the comparison at `:855` uses the
*actually polled* batch list — i.e. repeat with `include_ntf=True` and with
`batches_override` so the prune/override paths are covered by the same assertion.

**Same data-EPC constraint as T1 (verified by Claude, 2026-12-16):** every batch in
the all-NAK run must contain only data EPCs. Rejecting everything with batches
`[0x80]`, `[0x8C]`, `[0xF2]` returned an **empty result without raising** — 0x8C
(`ENL_PRODUCT_CODE`) never counts a failure, so that batch "succeeds" and no batch
lands in `timed_out_batches`. A T2 written with 0x8C (or any map/identity EPC) in a
batch would fail.

### T3 — Queue-busy (`None`) is a cache-serve, not an error (`:811-819`)

Stub the polled `update()` to return `None` for one batch (simulating pychonet's
`_waiting` busy path). Wire cannot do this: the busy gate is client-side —
`echonetMessage` returns `None` when `api._waiting[host] > 0`, *before* anything is
sent (`pychonet/echonetapiclient.py:336-348`) — so the loopback never sees the
request. The batch is skipped silently; other data still returned; no raise.

### T4 — Singleton EPC retry and keying (`:864-908`)

The attempt-1 timeout is produced by 001's Wire `drop_batches` hook; set
`api.configure(message_timeout=3)` before any drop so each dropped request costs
~0.3 s instead of pychonet's default ~20 s (measured 2026-12-16) — see decision 2.

- Singleton times out on attempt 1, succeeds on attempt 2 → value stored under its EPC
  key (the explicit `update_data[epc] = singleton_data` at `:908` — single-EPC `update()`
  returns a bare value, not a dict; a regression here loses the reading entirely).
- Singleton fails both attempts → warning logged, cached data served, no raise.
- Singleton not in `_update_flags_full_list` → skipped (`:865-866`).

### T5 — MPC batch-size backoff (`_async_update_data`, `:501-536`)

Mechanism (verified): the device never rejects an oversized batch — it silently
**truncates** it, returning fewer EPCs than requested. pychonet counts response
properties per TID and raises `EchonetMaxOpcError(res_opc_count)` when the returned
count falls short of the request, with `args[0]` carrying the device's *demonstrated
capacity* (`pychonet/echonetapiclient.py:427-435`). The connector comment "Device
rejected batch size" (`:502`) is loose wording for this.

Test setup: stub the poll to raise `EchonetMaxOpcError(capacity)` — at unit level
identical to what pychonet raises after detecting truncation. (An end-to-end variant
where Wire returns truncated responses and pychonet infers the capacity belongs in
pychonet's own suite, not here.)

- Capacity below current batch → new size = `max(capacity, MIN_UPDATE_BATCH_SIZE,
  current - 1)` (`:507-509`). Pin each clamp term: capacity 2 → floored at 3
  (`MIN_UPDATE_BATCH_SIZE`); capacity far below → one below current at most.
- New size persists via `config_entries.async_update_entry` (`CONF_BATCH_SIZE_MAX`,
  `:516-524`).
- Rebuild + retry succeeds → data returned, semaphore still held (single acquire,
  `:526-531`).
- Computed target still ≥ current batch size → `UpdateFailed` ("rejected batch even at
  minimum size", `:511-514`) — shrinking is pointless when the demonstrated capacity
  is not below what we are already sending.
- The retry itself fails → `UpdateFailed(f"Retry failed after MPC adjustment: …")`
  (`:532-536`).

### T6 — Activity-based availability (`:538-568`)

- `DeviceTimeoutError` + `api.last_activity(host)` within `ACTIVITY_TIMEOUT` (300 s) →
  cached `self.data` served, debug log.
- Silence beyond the threshold (or `last_activity` never) → `UpdateFailed("Offline: …")`
  with the elapsed/never string (`:559-567`).

### T7 — STATMAP pruning and reconciliation (`_make_batch_request_flags` `:1030-1110`,
`_maybe_reconcile_statmap` `:590-655`)

- ntfmap EPCs excluded from `_update_flag_batches`, present in `_statmap_flag_batches`.
- Sharp air-cleaner exception: `0xF3` re-included in normal polling (`:1060-1063`).
- `CONF_FORCE_POLLING=True` disables the prune entirely.
- Reconcile fires only after `STATMAP_RECONCILE_INTERVAL` (300 s) — monkeypatch
  `time.monotonic`; a reconcile whose poll fails never fails the host cycle and the
  clock still advances (`finally` at `:650-653`).

### T8 — Push-notification merge safety (`async_update_callback`, `:657-720`)

- INF for an ntfmap EPC updates only that EPC in `coordinator.data`; listeners notified.
- `None` values are dropped — good cached data is never overwritten (`:706-708`).
- Empty `ntfmap` → no-op (`:671-673`).
- Scalar raw (single EPC) vs dict raw (multi EPC) both handled (`:698-704`).

## 3. Design decisions

1. **Wire extension** (from 001): `nak_batches` intersects per-request EPC lists and
   NAKs the whole frame — a simplification, not a protocol constraint (mixed GET_SNA
   replies are legal and accepted by pychonet, verified 2026-12-16), but whole-frame
   maps 1:1 to batches. Reuses the existing nack path's `SETC_SND`/`GET_SNA`
   response; the global `nack` flag stays for T2-style total failure. Where a test
   needs a genuine *timeout* rather than a rejection (T4), it uses 001's
   `drop_batches` hook with a lowered `message_timeout` (decision 2) — a NAK is not
   silence.
2. **Time control**: T6/T7 monkeypatch `time.monotonic` rather than sleeping. The
   suite budget is **under ~15 s**, and the connector's own inter-batch backoff
   sleeps are expected and stay: `poll_pychonet` sleeps 1.0 s after a batch that
   timed out and 0.1 s otherwise (`connectors.py:801`), so an all-rejected run
   costs seconds per batch (measured 2026-12-16: 2.3 s for three) and T2 repeats
   that across several paths. Do not patch `asyncio.sleep` to force a tighter
   number — pychonet uses it in its own reply-wait loop. Any test that drops
   requests via Wire `drop_batches` must first `api.configure(message_timeout=3)`:
   pychonet waits `message_timeout` 0.1 s ticks per dropped request, and the
   default (`MESSAGE_TIMEOUT = 200`) burns ~20 s — measured 2026-12-16 at 20.0 s
   default vs 0.3 s with timeout 3.
3. **No real `ECHONETAPIClient`** where a stub suffices: T6 only needs `last_activity`;
   T5 needs `async_update_entry` on a `SimpleNamespace` config entry (as the Sharp
   fixture already does).

## 4. Non-goals

- No change to `connectors.py` — this proposal only adds tests. (Defects found while
  writing them become findings for [004](004-review-findings-regressions-and-fixes.md)-style
  proposals, not silent fixes.)
- No coverage of `async_setup_entry`/config flow — that is [005](../005-setup-config-flow-platform-coverage.md).

## 5. Validation checklist

- [ ] `python -m pytest tests/test_connector_polling.py -v` green from the repo root.
- [ ] Suite runtime under ~15 s — the connector's own backoff sleeps
      (`connectors.py:801`) are expected; only pychonet's per-request waits are
      kept short (decision 2).
- [ ] Full suite (`python -m pytest tests -v`) still green; Sharp file untouched.
- [ ] `black --check .` clean.