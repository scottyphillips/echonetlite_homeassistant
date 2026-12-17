# Proposals

Design proposals and change specifications for the echonetlite Home Assistant integration,
documented for review before implementation. No code changes land from this folder without an
approved proposal.

Proposal IDs are stable and never reused. Status values:

| Status | Meaning |
|---|---|
| `Proposed` | Drafted, awaiting review |
| `Approved` | Review complete, implementation queued |
| `Implemented` | Merged — link the commit here |
| `Rejected` | Not proceeding — record the rationale here |

## Index

| ID | Title | Status | Created | Notes |
|---|---|---|---|---|
| [001](001-test-foundation.md) | Test foundation: shared fixtures and runner | Implemented | 2026-12-16 | Implemented via PR #287 (rev. 3, `0543571`): shared fixtures + repaired `make_connector`; 6 connector-factory tests drive the real `ECHONETConnector` end to end. Full suite 195 passed / 1 skipped. |
| [002](002-pure-function-tests.md) | Pure-function test batch | Implemented | 2026-12-16 | Five independently approvable items; no Home Assistant instance needed. Rev 2: external review incorporated — P1 dead-branch direction corrected (the `if unknown == None:` body is dead, `else: name = unknown` always runs) + two pins added (known code ignores `unknown`; sensor/binary_sensor pass the device class as `unknown`); P2 note — all nine NumberDeviceClass variants equal their SensorDeviceClass counterparts, so no separate branches; P5 reduced to the gaps in `tests/test_epc_function_guards.py` (three `DICT_30_*` tables, single-entry dict, `{}`/`[]`) instead of a new file; stale line refs refreshed (`_chunk_batches` at connectors.py:1062-1080, poll guard at :796-802). Approved via review of rev 2 (PR #292, `25242f6`). Implemented via PR #293 (merge `0bd85a1`), tests-only in the order P4 → P3 → P1 → P2 → P5 — no production change was needed; suite 281 passed / 1 skipped. Post-approval review mutation-finding closed before merge: P4 gained an integer-suffix pin with literal expected strings (`d096440`) — the real call sites pass an int EPC code, and a hex-rendering mutation of int suffixes would orphan entities. |
| [003](003-connector-polling-tests.md) | Connector polling test suite | Implemented | 2026-12-16 | Merged via PR #289 (`a591e7d`): 29 tests (T1-T8), tests-only per review note — no production changes. Batch timeouts, MPC backoff, STATMAP reconciliation, push merging. Depends on 001. T1/T2 batch-selection constraint (NAK on map/identity EPCs is not counted as failure) applies. Lands after 004. T5's "capacity 2 → floored at 3" clause does not hold under the shipped `max()` formula at the default batch size — logged as PR finding F3. |
| [004](004-review-findings-regressions-and-fixes.md) | Review findings: regressions and fixes | Implemented | 2026-12-16 | Merged via PR #288 (`1a49a3a`): unknown-EOC discovery guard (F2) + unload teardown hardening (F1). Rev. 5: PR #288 review found one F1 regression (failed discovery leaked the host — `hosts_touched` now filled before `register_multicast`, + guarding test); cleared to merge otherwise. |
| [005](005-setup-config-flow-platform-coverage.md) | Setup, config flow and platform coverage (direction-level) | Proposed | 2026-12-16 | Direction-level only — each area needs a scoping decision before it becomes a spec. Rev 2 (2026-12-17): review scoping recorded — one area at a time, order D4 → D3 → D1 → D2 → D5; D4 spec'd as 008; D3 stays tests-only (style fixes deferred); D5's `async_add_devices` migration kept separate and after tests. |
| [006](006-number-platform-hardening-and-regressions.md) | Number platform hardening and regressions | Implemented | 2026-12-16 | Merged via PR #286 (`4eb9f49`). F1 shared label-dict predicate (shape A, defect) + rev-2 guards in connectors.py/switch.py; F2/F3 regression guards; F4 deferred. |
| [007](007-connector-polling-findings.md) | Connector polling findings: dead `best_effort`, unreachable branches, MPC shrink, verification-timeout escape | Implemented | 2026-12-17 | Merged via PR #291 (`57829f1`): F1-F4 implemented in a single PR on one branch, overriding the per-item landing order (commits: F4 guards → F4 fix → F3 tests → F3 fix → F1 → F2; see the proposal's Landing order). Suite 237 passed / 1 skipped. From the PR #289 review (findings F1-F3, deliberately report-only in the tests-only PR) + F4 (verification escapes: timeout and max-OPC) from the PR #290 review. Rev. 2. F1/F2 doc/dead-code cleanups (no behaviour change); F3 (MPC shrink formula, persistence trade-off recorded) and F4 — both runtime, test-first. Upward batch-size recovery would be a separate proposal. |
| [008](008-sensor-value-pipeline-tests.md) | Sensor value pipeline processor tests (005 D4) | Implemented | 2026-12-17 | Merged via PR #294 (`778cf38`): 54 tests (S1-S4 processor pins; S5 drives the real `get_attr_native_value` unbound on a P4-pattern stub, mutation-verified), tests-only at merge — no production changes. Findings: F1 optional multiplier invalidates like required — fix directed as 009 / PR #295; F2 `IconProcessor` mutation never reaches `_attr_icon` — review confirmed, separate fix later; F3 255-char guard unreachable for temp/humidity/power — low priority. |
| [010](010-deprecated-climate-members.md) | Drop deprecated climate temperature members (issue #284) | Implemented | 2026-12-17 | Merged via PR #296 (`f7630f2`): implementations moved into the `native_*` properties, deprecated `current_temperature`/`target_temperature` overrides deleted, `_normalize_settemp` reads `native_target_temperature` (fixes the dead `.5`-rounding branch and the deprecated/never-set attr read), `hacs.json` min HA → 2026.11.0 (tag-verified: `native_current_temperature` count 0 at 2026.10.x, 12 at 2026.11.0). 9 offline tests (G1 guard red pre-fix, G2 boundary, B1–B3 unbound stubs); suite 344 passed / 1 skipped post-merge; field-verified GET-only against the maintainer's physical 0x01/0x30 HVAC (PR comment). Background: HA 2026.12 deprecates these members (removal 2027.11); master's `004fa1c` was the partial, backwards fix this completes. |
| [011](011-rinnai-gas-sensor-followups.md) | Rinnai gas sensor follow-ups (PR #281 review) | Proposed | 2026-12-17 | F1 hard-coded `/1_000` divisor vs the `CONF_MULTIPLIER` attribute (divergence risk; derive one from the other), F2 recorder-backfill catch too narrow — a non-`SQLAlchemyError` loses the gas entity outright (test-first guard; broaden to `Exception`), F3 `test_rinnai_gas.py` departs from the shared-fixture convention (record the exception; do not migrate). F4 (reset-heuristic ambiguity) is record-only, no action. Source: review of PR #281, merged `53aa1e7` at the maintainer's direction without a prior proposal — deviation recorded in the doc. |

## Process

1. Proposals are drafted as self-contained documents (no repo access assumed) so they can be
   shared with reviewers verbatim.
2. On implementation, update the status here and note the commit.
3. This folder is reference material only. HACS packages `custom_components/echonetlite/` and
   the repository root assets; `docs/` is never installed into a running Home Assistant.