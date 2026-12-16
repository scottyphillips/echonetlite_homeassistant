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
| [001](001-test-foundation.md) | Test foundation: shared fixtures and runner | Proposed | 2026-12-16 | Prerequisite for 002/003. Step-0 baseline done: suite green (160/160) with frame-bootstrap conftest + `requirements-dev.txt`; fixture extraction and `pytest.ini` still Proposed. |
| [002](002-pure-function-tests.md) | Pure-function test batch | Proposed | 2026-12-16 | Five independently approvable items; no Home Assistant instance needed. |
| [003](003-connector-polling-tests.md) | Connector polling test suite | Proposed | 2026-12-16 | Batch timeouts, MPC backoff, STATMAP reconciliation, push merging. Depends on 001. |
| [004](004-review-findings-regressions-and-fixes.md) | Review findings: regressions and fixes | Proposed | 2026-12-16 | Two defects found in the December 2026 review, each with a test that fails first. |
| [005](005-setup-config-flow-platform-coverage.md) | Setup, config flow and platform coverage (direction-level) | Proposed | 2026-12-16 | Direction-level only — each area needs a scoping decision before it becomes a spec. |
| [006](006-number-platform-hardening-and-regressions.md) | Number platform hardening and regressions | Implemented | 2026-12-16 | Merged via PR #286 (`4eb9f49`). F1 shared label-dict predicate (shape A, defect) + rev-2 guards in connectors.py/switch.py; F2/F3 regression guards; F4 deferred. |

## Process

1. Proposals are drafted as self-contained documents (no repo access assumed) so they can be
   shared with reviewers verbatim.
2. On implementation, update the status here and note the commit.
3. This folder is reference material only. HACS packages `custom_components/echonetlite/` and
   the repository root assets; `docs/` is never installed into a running Home Assistant.