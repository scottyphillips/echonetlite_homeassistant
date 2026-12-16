# PR: fix(tests): repair `make_connector` and prove the 001 test foundation through the real connector

**Branch:** `fix/001-connector-factory` (1 commit: `11b83ff`, on top of `0d5c775`)
**Scope:** 5 files, +210/−24 — `tests/test_make_connector.py` (new), `tests/conftest.py`,
`tests/helpers.py`, proposals 001 and 003.
**Compare:** https://github.com/scottyphillips/echonetlite_homeassistant/compare/master...fix/001-connector-factory

---

## What this is

Fixes the four defects your review (2026-12-16) found in the proposal 001
implementation (`0d5c775`, rev. 2). All four were real; none was caught by the
rev. 2 suite because **no test ever drove the real connector** — the new
tests exercise `ECHONETConnector.startup()` and `poll_pychonet()` end to end.

| # | Defect (your review) | Fix |
|---|---|---|
| 1 | `make_connector` raised `KeyError: 'echonetlite'` on every call — never set `fake_hass.data[DOMAIN]["api"]` (`connectors.py:237`) | Factory now publishes `fake_api` under `hass.data[DOMAIN]["api"]`, importing `DOMAIN` from `const` |
| 2 | `profile=` silently ignored — kwarg flowed into instance data, Wire stayed Sharp | Removed; see decision point A below |
| 3 | `eojci=` override raised/was wrong — fake state seeded under `number`, not the effective eojci | State seeded under effective eojgc/eojcc/eojci; `uid`/`uidi` follow the effective eojci |
| 4 | Tests exercised Wire + pychonet directly, never the connector | New `tests/test_make_connector.py`: 6 tests, all through the real connector |

## Red-then-green evidence (real runs, not asserted)

Red, before the conftest fix — all six failed with the predicted KeyError:

```
tests/test_make_connector.py::test_make_connector_sharp_default_starts_and_polls FAILED
tests/test_make_connector.py::test_make_connector_non_sharp_profile_starts_and_polls[wire0] FAILED
tests/test_make_connector.py::test_make_connector_eojci_override_is_the_seeded_instance FAILED
tests/test_make_connector.py::test_make_connector_rejects_unknown_kwargs FAILED
tests/test_make_connector.py::test_poll_pychonet_serves_the_rest_when_one_batch_is_nakd FAILED
tests/test_make_connector.py::test_poll_pychonet_times_out_dropped_batch_quickly FAILED
E  KeyError: 'echonetlite'   custom_components/echonetlite/connectors.py:237
```

Green, after the fix (and after black reformat — re-verified):

```
tests/test_make_connector.py:  6 passed
full suite:                    196 collected, 195 passed, 1 skipped in 87.49s
Sharp standalone:              160 passed
black --check tests/ custom_components/:  clean (32 files)
flake8 hard gate (E9,F63,F7,F82, per .github/workflows/python-app.yml:41):  0 findings
flake8 advisory (--max-line-length=127) on changed files:  0 findings
```

Coverage of the new file: Sharp default startup+poll; non-Sharp
`HumanDetectionProfile` (0x00/0x07) startup+poll via indirect `wire`
parametrisation; `eojci=2` override; `TypeError` on unknown kwargs (incl.
`profile=`); `nak_batches` and `drop_batches` through `poll_pychonet`
(drop with `message_timeout=3`, ~1.5 s not ~20 s).

## New empirical finding — a 003 T1 constraint

My first NAK test failed, and debugging it turned up something the proposals
didn't know: **pychonet's receiver never counts failures for map EPCs
(0x9E/0x9F/0xF0/0xF1) or UID/manufacturer/product-code EPCs**
(`echonetapiclient.py:149-164`). Consequence, verified:

- NAK on `[0x8C, 0xF1]` → failure=1 of 2 → `is_success=True` → batch is
  treated as **success** and served from cache — not skipped.
- A whole-frame `nak_batches` entry only produces a true batch failure when
  **every EPC in the batch is a data EPC** (for Sharp: `[0xF2, 0xF3]`).

This is real-world behaviour (a physical device answering GET_SNA for a
STATMAP EPC would be swallowed the same way), so the Wire stays faithful —
it just sends empty EDTs. Documented in `helpers.py`, 001 §3.1, and — most
importantly — **003 T1**, which now carries the batch-selection constraint so
the 003 implementer can't trip on it.

## Decision points for your review

**A. `profile=` resolution (plan item 5).** Kept profile selection **solely on
the `wire` fixture** (`@pytest.mark.parametrize("wire", [profile], indirect=True)`
+ matching `make_connector(eojgc=..., eojcc=..., ...)` overrides). Rationale:
single injection point; a `profile=` kwarg on the factory would mean two
sources of truth for "which Wire am I talking to" and duplicate fixture logic.
The trap is now structurally dead: `make_connector` whitelists its override
keys and raises `TypeError` on anything unknown, with a message that names the
`wire`-fixture route. Proposal §3.1/§3.2 aligned. If you'd rather have
`profile=` work on the factory, it's a small change, but I'd want a reason.

**B. One stated deviation from the agreed fix plan.** The plan said "status
back to **Approved**" for proposal 001. I kept **Implemented (rev. 3)**
instead, because this branch contains both the original implementation and
its fix — on merge, "Implemented" with corrected figures is the accurate
state, and reverting to Approved would just require an immediate
re-approval of the same content. The rev. 2 miscount is corrected in the
document itself (§5): real rev. 2 figure was **189 passed / 1 skipped
(190 total)**, not "190 passed / 1 skipped"; cause recorded (box ticked from
partial runs, no green full-suite run after the last test fix). History in
`0d5c775`'s message stays as-is. Flagging it because it deviates from the
plan you approved — one-line edit if you disagree.

**C. The rev. 2 commit message figure.** Per the standing rule, the bad
"190 passed" figure stays in `0d5c775`'s history; the correction lives here
and in 001 §5. Please reflect that in the merge/PR record.

## How to review

```bash
git fetch origin fix/001-connector-factory
git checkout fix/001-connector-factory
.venv/bin/python -m pytest tests/test_make_connector.py -v   # 6 passed
.venv/bin/python -m pytest                                   # 195 passed, 1 skipped (~90 s)
.venv/bin/python -m pytest tests/test_sharp_fps42y.py        # 160 passed (~86 s)
```

The full-suite runtime is dominated by the Sharp file's real-`asyncio.timeout`
paths (10 s/15 s/45 s), as established in 001 §5 — ~1.5 min is expected, not a
regression.

## Standing after this

- 003 stays on hold pending your re-review of 001 (rev. 3); T1 constraint is
  now written into 003 so implementation can start clean.
- Awaiting your proposal 004 review before anything else moves.