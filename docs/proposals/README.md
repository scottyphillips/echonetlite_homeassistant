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
| [002](002-pure-function-tests.md) | Pure-function test batch | Proposed | 2026-12-16 | Five independently approvable items; no Home Assistant instance needed. |
| [003](003-connector-polling-tests.md) | Connector polling test suite | Proposed | 2026-12-16 | Batch timeouts, MPC backoff, STATMAP reconciliation, push merging. Depends on 001. T1/T2 batch-selection constraint (NAK on map/identity EPCs is not counted as failure) applies. Lands after 004. |
| [004](004-review-findings-regressions-and-fixes.md) | Review findings: regressions and fixes | Proposed | 2026-12-16 | Rev. 3 (2026-12-16): F2 redesigned around `enumerate_instances` (pychonet's encoder rejects an unknown EOC before any frame is sent; discovery re-runs every setup, so a firmware update can break a working install) — **F2 implemented first**; F1 latent hardening with `hosts_touched`. **Awaiting review — not approved, no code; lands as a PR, before 003.** |
| [005](005-setup-config-flow-platform-coverage.md) | Setup, config flow and platform coverage (direction-level) | Proposed | 2026-12-16 | Direction-level only — each area needs a scoping decision before it becomes a spec. |
| [006](006-number-platform-hardening-and-regressions.md) | Number platform hardening and regressions | Implemented | 2026-12-16 | Merged via PR #286 (`4eb9f49`). F1 shared label-dict predicate (shape A, defect) + rev-2 guards in connectors.py/switch.py; F2/F3 regression guards; F4 deferred. |

## Process

1. Proposals are drafted as self-contained documents (no repo access assumed) so they can be
   shared with reviewers verbatim.
2. On implementation, update the status here and note the commit.
3. This folder is reference material only. HACS packages `custom_components/echonetlite/` and
   the repository root assets; `docs/` is never installed into a running Home Assistant.