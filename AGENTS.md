# AGENTS.md — orientation for AI coding agents

ECHONET Lite integration for Home Assistant (`custom_components/echonetlite/`),
built on `pychonet` (pinned 2.8.3 in `manifest.json`). All testing is offline:
a fake Wire UDP server in `tests/helpers.py` speaks real ECHONET Lite frames,
so tests exercise the real pychonet stack — no HA instance, no devices.

## Repo map

- `custom_components/echonetlite/` — the shipped integration (HACS installs this;
  `docs/` is never shipped). Key files: `__init__.py` (setup/unload),
  `config_flow.py` (UI + IP-change + `enumerate_instances`), `connectors.py`
  (connector factory + polling), `base_entity.py`.
- `tests/` — offline suite. `helpers.py`: `Wire` loopback server and the base
  `DeviceProfile` (`SHARP_AIR_CLEANER` 0x01/0x35 reproduces the original
  hard-coded behaviour); a minimal non-Sharp profile (`HumanDetectionProfile`
  0x00/0x07) is defined in `test_make_connector.py`. `conftest.py`: shared
  fixtures — `wire` (indirect profile selection), `fake_hass`, `fake_api`,
  `make_connector`.
- `docs/proposals/` — design docs. **`docs/proposals/README.md` is the index:
  status, ordering and rationale live there and in each proposal header — read
  it before starting work. Proposal IDs are stable and never reused.**
- `pytest.ini` — `testpaths=tests`, `pythonpath=.`, `asyncio_mode=strict`.
- `requirements-dev.txt` — dev/test deps; the pychonet pin mirrors
  `manifest.json`.

## Commands (from repo root)

```bash
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest tests -v          # full suite (~100 s); CI test job
.venv/bin/python -m pytest tests/test_sharp_fps42y.py -v   # Sharp standalone
.venv/bin/black --check tests/ custom_components/          # formatting gate
flake8 . --count --select=E9,F63,F7,F82 --show-source --statistics  # CI hard gate
python -m compileall -q custom_components tests            # CI compile check
```

CI (`.github/workflows/python-app.yml`) runs two jobs: `build` is static-only
(the flake8 hard gate above plus `compileall`), and `test` installs
`requirements-dev.txt` and runs the offline suite (`python -m pytest tests -q`)
against the fake Wire server — no HA instance, no devices, and the hardware-
gated `live` tests skip themselves when `ECHONETLIVE_HOST` is unset. Do not
claim a gate is green without pasting its real output. Locally, bare
`flake8 .` also scans `.venv/` (the repo carries no exclude config) — run it
as `flake8 custom_components tests --count --select=E9,F63,F7,F82` instead.

## Standing conventions

- **Proposal-first**: no code lands without an approved proposal
  (`docs/proposals/README.md` has the status table). Proposals that touch
  no production code (docs or tests only) may ship the spec and a draft
  implementation in one PR; review approves both together. Production
  changes still need an approved proposal first. Implement test-first:
  the guarding test is written, run and shown **failing** before the fix.
- Branches: `fix/<topic>` (or `feat/…`); implementations open as PRs with
  `gh pr create` (gh is installed and authenticated) and are **merged only
  after review approval — never straight to master**. **PR descriptions carry
  the review notes — never add PR-note files to the repo.**
- On merge: update the proposal status row in `docs/proposals/README.md`.
- Every claim in a proposal/PR/test-docstring must be reproducible by the
  command shown; counts drift, so state the baseline commit.

## Known traps (verified against pychonet 2.8.3 — re-verify after version bumps)

1. **pychonet never counts failures for map EPCs (0x9D/0x9E/0x9F) or identity
   EPCs (0x83/0x8A/0x8C)** — a NAK on a batch containing one is treated as
   *success*, served from cache (`echonetapiclient.py` receiver). A Wire
   `nak_batches` entry only truly fails a batch when **every EPC in it is a
   data EPC** (Sharp: `[0xF2, 0xF3]`). Don't "fix" this in Wire — it mirrors
   real device behaviour; select batches accordingly. Since 2.8.3 a reply is
   only credited to a pending request when its host/EOJ/ESV match
   (`response_esvs`); Wire echoes TID/SEOJ/ESV, so loopback correlation
   holds (proposal 012).
2. **pychonet's encoder rejects an unknown EOC before any frame is sent**
   (`buildEchonetMsg`, `pychonet/lib/functions.py`): unknown group or class
   raises `ValueError` from `getAllPropertyMaps`. Guard with
   `EOJX_GROUP`/`EOJX_CLASS` before calling (see 004 F2).
3. **`EOJX_GROUP[gc]` is the group *name string*** — check class membership
   via `EOJX_CLASS[gc]`; `eojcc in EOJX_GROUP[gc]` raises `TypeError` for an int.
4. **`ENL_STATMAP` is 0x9D**, not 0xF1 (0xF1 is a Sharp class data EPC).
   Constants: `pychonet.lib.const`.
5. **`asyncio_mode=strict`** — follow the existing marker/fixture pattern in
   `conftest.py`; bare `@pytest.mark.asyncio` on fixtures won't work.
6. **Wire fidelity**: the fake server must reproduce real pychonet semantics
   (batching, empty-EDT answers, timeouts). Changes to Wire that make tests
   pass by diverging from pychonet are regressions, not fixes.

## Current work order

Volatile state is *not* duplicated here — check `docs/proposals/README.md`
(the index carries status, ordering and rationale) and `git log --oneline -5`.
Rules that used to live here (e.g. "004 lands before 003", merged via PRs
#288/#289) are deleted once spent — the index is the single source of truth.