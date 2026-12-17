# Proposal 001: Test foundation — shared fixtures and runner

> **Status:** Implemented (2026-12-16, rev. 3 — approved after two review rounds; implemented on branch `fix/001-connector-factory`: `tests/helpers.py`, shared conftest fixtures, `pytest.ini`, `tests/test_helpers.py`, `tests/test_make_connector.py`. Rev. 2's "Implemented" claim was premature — review (Claude, 2026-12-16) found four defects in `make_connector`, all fixed here with tests that fail before the fix and pass after. Full suite at rev. 3: **196 collected, 195 passed, 1 skipped** — see §5 for the corrected figure and the rev. 2 miscount)
> **Created:** 2026-12-16 · **Source:** December 2026 codebase review session
> **Related:** [002](002-pure-function-tests.md), [003](003-connector-polling-tests.md) depend on this foundation.

---

## 1. Background

The integration has five test files (188 tests at rev. 1: Sharp contracts, Mitsubishi
MAC-568IF-E decoder readback, EPC-function guards, number platform, opt-in live HVAC),
but only one — `tests/test_sharp_fps42y.py` (160 tests, ~20 test functions, heavily
parametrised) — exercises the connector and entity machinery. Its quality is the
benchmark for everything proposed here:

- A `Wire` class (`tests/test_sharp_fps42y.py:50-116`) loops packets through pychonet's
  real encoder/decoder (`decodeEchonetMsg`) and synthesises device responses **without
  opening a socket** — including NACK and mismatch flags. (Timeouts are *not*
  simulated on the Wire: the existing tests mock `getMessage`/`setMessage` with
  `side_effect=TimeoutError` — lines 227, 299, 348. §3.1 adds a real drop hook so the
  Wire itself can produce timeouts through the actual stack.)
- A `device` fixture (`:119-156`) builds a real `ECHONETConnector` over a fake
  `hass.data[DOMAIN]["api"]` and a `SimpleNamespace` config entry.
- Tests drive the real Home Assistant entity machinery (`EntityPlatform`, entity registry,
  `restore_state` dump/load) where behaviour matters.

The other four files are decoder-level readback/regression tests that need none of this
scaffolding — which is precisely why the shared version must be generic: the next
connector-level suites (003, 005) target devices beyond the Sharp air cleaner.

CI is deliberately static-only (flake8 gate + `compileall`, see `.github/workflows/
python-app.yml` header): the tests need the real `homeassistant` package and are run
locally before pushing. That dependency is **structural, not optional**:
`ECHONETConnector` extends `DataUpdateCoordinator` (`connectors.py:15`),
`EchonetEntity` extends `CoordinatorEntity` (`base_entity.py:5`), and every
`custom_components.echonetlite` module imports `homeassistant` at top level — so every
test that touches the component (including 002's "pure function" batch, whose modules
import `homeassistant.config_entries` and friends at `__init__.py:11-26`) needs the
package installed. Proposal 001 *records* this existing de-facto dependency; it does
not introduce it.

## 2. Problems

### P1 — Fixture knowledge is trapped in one file, and it is device-specific

The connector/entity-level test files (003, 005) need the same scaffolding the Sharp
file built inline: a loopback Wire, a fake `hass.data`, a connector factory. Without
extraction, each new file re-implements it and the implementations drift. But the
Sharp version is also **hard-wired to one device**: its response table covers exactly
`0x80, 0x8C, 0xA0, 0xF1–0xF3` and any other EPC raises `KeyError` (lines 87-101), and
its write path asserts Sharp's 27-byte payload and three write masks (lines 74-82).
A naive move therefore breaks the first time a non-Sharp connector is built, so the
extraction must factor out the device-specific parts (§3.1). The Sharp `device`
fixture's `make()` closure is already ~80% of what the connector tests need.

### P2 — No one-command runner recipe

Running the tests requires: a venv, `homeassistant`, `pytest`, `pytest-asyncio`, and the
manifest-pinned `pychonet` version. The recipe exists only as a comment in the workflow
header. There is no `requirements-dev.txt`, so dependency versions are undocumented and
the pychonet pin must be transcribed by hand (drift risk against
`custom_components/echonetlite/manifest.json`).

### P3 — Test discovery depends on an undocumented invocation detail

There is no `pytest.ini`/`pyproject.toml`/`conftest.py` at the repo root. Imports of
`custom_components.echonetlite` only work when pytest is invoked as `python -m pytest`
**from the repo root** (CWD on `sys.path`). A bare `pytest` from elsewhere fails with
`ModuleNotFoundError` and no hint why.

## 3. Proposed change

### 3.1 `tests/helpers.py` — extract the Wire loopback, generalise over devices

Move the `Wire` class out of `test_sharp_fps42y.py` into `tests/helpers.py` (one design
decision: a plain module, not a fixture — it is imported, not injected), but **not
unchanged**: as it stands the class only works for the Sharp purifier (see P1). The
response table and write masks become a per-device profile, with Sharp as the first
one:

```python
# helpers.py
class DeviceProfile:
    """One device family's wire personality: model name, per-EPC GET
    response builders, and the set of write masks its SET commands use."""
    ...

SHARP_AIR_CLEANER = DeviceProfile(...)   # today's hard-coded behaviour, table-driven

class Wire:
    def __init__(self, profile=SHARP_AIR_CLEANER):
        ...
        self.nak_batches = []   # NEW: per-request batch NAKs (see below)
        self.drop_batches = []  # NEW: EPC lists for which no reply is sent at all
```

Profile selection lives **solely on the `wire` fixture** — a 003 test builds a non-Sharp
connector with `@pytest.mark.parametrize("wire", [profile], indirect=True)` plus matching
`make_connector(eojgc=..., eojcc=..., ...)` overrides. Rev. 2 gave `make_connector` a
`profile=` kwarg; review found it was silently ignored (the kwarg just flowed into the
instance-data dict while the Wire stayed Sharp — no test exercised it). Rev. 3 rejects
unknown kwargs with a `TypeError` that names the `wire`-fixture route, so the trap is
structurally gone and there is exactly one path to a Wire.

Two hooks 003 needs beyond today's flags (both default empty, so Sharp behaviour is
byte-identical):

- **`nak_batches`** — a request whose EPC list intersects an entry is NAK'd **as a
  whole frame** (`SETC_SND`/`GET_SNA`, reusing the existing nack path, lines 104-108).
  This is a deliberate simplification, not a protocol constraint: a GET_SNA reply may
  legally mix values and empty results for different EPCs, and pychonet accepts a
  mixed reply (verified 2026-12-16 — a 2-EPC GET answered with a value for one EPC
  and an empty result for the other succeeds and decodes the non-empty one). Whole-
  frame NAKs are chosen because they map 1:1 to 003's batches, so the helper never
  needs mixed-reply construction. The hook is still new matching logic: the existing
  `nack` flag is all-or-nothing and its GET response blanks every value in the frame
  (line 101), so "reject only the matching request" cannot be a pure reuse of that
  path. The global `nack` flag stays for 003's T2-style total failure.
  Caveat found while testing (2026-12-16, `tests/test_make_connector.py`): pychonet's
  receiver never counts failures for the map EPCs (`ENL_SETMAP`/`GETMAP`/`STATMAP` =
  0x9E/0x9F/0x9D) or the identity EPCs (`ENL_UID`/`MANUFACTURER`/`PRODUCT_CODE` =
  0x83/0x8A/0x8C) (`echonetapiclient.py:149-164`), so a whole-frame NAK on a batch
  *mixing* those with data EPCs can land under the OPC count and be treated as
  **success**, serving cached values (verified: a NAK on `[0x8C, 0xF1]` — the
  product-code EPC never counts — leaves failure=1 of 2 → `is_success=True`). A
  `nak_batches` entry only produces a true batch failure when every EPC in the
  matching batch is a data EPC. 003's T1 and T2 must pick their batches
  accordingly.
- **`drop_batches`** — matching requests get **no reply at all**. This is the only way
  the loopback can produce a genuine pychonet timeout; a NAK is a rejection and
  behaves differently downstream. Until now timeouts were only simulated by mocking
  `getMessage`/`setMessage` (lines 227, 299, 348), which bypasses the Wire entirely.
  Consumer caveat: pychonet waits `message_timeout` 0.1 s ticks per dropped request —
  the default `MESSAGE_TIMEOUT = 200` burns ~20 s (measured 2026-12-16: 20.0 s at the
  default, 0.3 s with `api.configure(message_timeout=3)`) — so any test using this
  hook must lower the timeout to stay inside its runtime budget.

`test_sharp_fps42y.py` imports `Wire`/`SHARP_AIR_CLEANER` from there; its assertions
stay untouched.

### 3.2 `tests/conftest.py` — shared fixtures

`HomeAssistant.__init__` requires a running event loop (`core.py:471` —
`asyncio.get_running_loop()`), so every hass-producing fixture must be an **async**
`pytest_asyncio` fixture:

```python
@pytest.fixture
def wire():                      # helpers.Wire, Sharp profile by default

@pytest_asyncio.fixture
async def fake_hass(tmp_path):   # HomeAssistant(str(tmp_path)) + await hass.async_stop() teardown

@pytest.fixture
def fake_api(wire):              # ECHONETAPIClient(wire), logger silenced, _state seeded

@pytest.fixture
def make_connector(fake_hass, fake_api):
    """Factory: make_connector(number=1, **overrides) -> ECHONETConnector,
    mirroring the Sharp device fixture's make() closure
    (test_sharp_fps42y.py:135-153). Publishes fake_api under
    hass.data[DOMAIN]["api"] (connectors.py:237 reads it in __init__ — rev. 2
    omitted this and every call raised KeyError), seeds the fake api's state
    under the *effective* eojgc/eojcc/eojci (rev. 2 seeded under `number`
    only, so an eojci= override produced a connector whose instance had no
    seeded state), and raises TypeError on unknown kwargs (kills the
    silent `profile=` trap; see §3.1). Profile selection is on the `wire`
    fixture, not here."""
```

The autouse frame fixture already in `conftest.py` must be reworked to consume the
same shared `fake_hass` instance instead of constructing its own `HomeAssistant` —
as it stands, every test runs against two HA instances and the frame fixture's is
never stopped.

The Sharp file keeps its own parametrised `device` fixture (it binds model-specific
defaults); it may adopt `helpers.Wire` and the common pieces, but its existing tests must
pass byte-identically in behaviour. To keep the one-HA-instance-per-test property true
suite-wide, its own `HomeAssistant(...)` construction (`test_sharp_fps42y.py:126`) is
replaced by the shared `fake_hass` fixture rather than exempted from the §5 checklist.

**Step-0 finding (2026-12-16):** `tests/conftest.py` already exists with one
requirement this proposal did not anticipate — an autouse fixture calling
`homeassistant.helpers.frame.async_setup(hass)` per test. Without it, every test
that reaches HA's deprecated-API reporting (e.g. `fan.py`'s `async_add_devices`)
dies with `RuntimeError: Frame helper not set up` (`frame.py:185`): bare
`HomeAssistant(tmp_path)` construction skips the bootstrap that normally sets the
helper up. Measured: 92 failed / 68 passed without it; **160/160 passed with it**.
The fixture set above grows from there.

### 3.3 `requirements-dev.txt`

```
homeassistant
pytest
pytest-asyncio
pychonet==2.8.2
```

The pychonet pin mirrors `manifest.json`. A comment in the file records the derivation
command so a manifest bump has an obvious follow-up:

```
python -c "import json; print([r for r in json.load(open('custom_components/echonetlite/manifest.json'))['requirements'] if r.startswith('pychonet')][0])"
```

**Status (2026-12-16):** landed ahead of the rest of this proposal, as part of the
step-0 test-environment setup (user-directed). Correction at rev. 1: only `pychonet`
is actually pinned in the file; `homeassistant`, `pytest` and `pytest-asyncio` are
unpinned, with the green baseline versions recorded in a comment instead
(homeassistant 2026.12.2, pytest 9.2.0, pytest-asyncio 1.5.0, Python 3.14.10).
Decision point for the implementation: pin those three to the recorded versions as
well, or leave them floating with the comment as the record. The remainder of
001 stays Proposed.

**Considered alternatives (rejected):**

- `pytest-homeassistant-custom-component` (the ecosystem-standard HA custom-component
  harness): installs the same real `homeassistant` package underneath, so the footprint
  does not shrink; its opinionated fixtures would also conflict with the existing
  wire-exact approach (real pychonet encoder/decoder, real `EntityPlatform`).
- Restructuring production code to move pure helpers into an HA-free module: would drop
  the package dependency for 002-style tests, but is a far larger change than the tests
  themselves and pollutes the shipped component for testing convenience.

### 3.4 `pytest.ini` (or `[tool.pytest.ini_options]` in a new minimal `pyproject.toml`)

```ini
[pytest]
testpaths = tests
pythonpath = .
asyncio_mode = strict
asyncio_default_fixture_loop_scope = function
```

`pythonpath = .` (pytest ≥ 7) is what actually fixes the P3 footgun: `testpaths`
only selects which files to collect, while importing `custom_components.echonetlite`
needs the repo root on `sys.path`. Verified 2026-12-16 with the proposed ini in
place: bare `pytest` from a **subdirectory** of the repo (e.g. `tests/`) collects
the full suite (188 tests) — pytest locates the ini by walking up from the CWD and
resolves `pythonpath` relative to the rootdir; a run from an unrelated CWD
(`/tmp`) finds neither the ini nor the tests and collects none; a run from a foreign
CWD *with an explicit target path* still collects everything, because rootdir (and
therefore the ini) is inferred from the target. Without `pythonpath`, the subdirectory
run fails at import. `asyncio_mode = strict` matches the explicit
`@pytest.mark.asyncio` markers the suite already uses, and
`asyncio_default_fixture_loop_scope = function` silences the pytest-asyncio 1.5.0
`PytestDeprecationWarning` observed in the step-0 run. **Decision point:** adding
`pytest.ini` is the smaller change; a `pyproject.toml` also gives the repo a home
for future tool config. Recommendation: `pytest.ini` for now.

## 4. Non-goals

- No CI change — static-only remains the maintainer's decision.
- No rewrite or re-parameterisation of the existing Sharp tests.
- No new runtime or test dependencies beyond what the Sharp suite already needs.
- No sockets, no network: everything stays in the Wire loopback.

## 5. Validation checklist

- [x] **Step 0 (baseline) — completed 2026-12-16:** venv created per §3.3
      (Python 3.14.10; `homeassistant` 2026.12.2 resolves cleanly on 3.14 — no
      3.13 fallback needed), existing Sharp suite run from the repo root.
      Without the frame-bootstrap conftest (§3.2 finding): 92 failed / 68 passed.
      With it: **160 passed** in 86 s — the suite exercises real `asyncio.timeout`
      paths (10 s/15 s/45 s), so a green run takes ~1.5 min, not seconds.
      Baseline is green and reproducible via `requirements-dev.txt`.
- [x] `python -m pytest` from the repo root: full suite green — **rev. 3: 196
      collected, 195 passed, 1 skipped in 87.49 s** (rev. 2 baseline of 190 plus the
      six `tests/test_make_connector.py` tests). **Correction to the rev. 2 claim:**
      rev. 2's commit message said "190 passed / 1 skipped"; the real rev. 2 figure was
      **189 passed / 1 skipped (190 total)** — the miscount came from ticking the box
      on partial runs without one green full-suite run after the last test fix. The
      history stays; this is the corrected record. Sharp file passes its 160 unchanged
      after the extraction (verified standalone: `pytest tests/test_sharp_fps42y.py`
      → `160 passed`).
- [x] `tests/test_make_connector.py` (rev. 3): every connector path through the **real**
      `ECHONETConnector` — Sharp default startup+poll; non-Sharp `HumanDetectionProfile`
      (0x00/0x07) startup+poll via indirect `wire` parametrisation; `eojci=` override;
      `TypeError` on unknown kwargs (incl. `profile=`); `nak_batches` and `drop_batches`
      through `poll_pychonet` (drop with `message_timeout=3`). Verified red-then-green:
      all six failed with `KeyError: 'echonetlite'` (connectors.py:237) before the
      conftest fix, pass after (`6 passed`). One test needed a redesign en route: a NAK
      on `[0x8C, 0xF1]` is *not* a batch failure (identity-EPC caveat, §3.1), so the NAK
      batch is `[0xF2, 0xF3]` — pure data EPCs.
- [x] `tests/helpers.py`: default (Sharp-profile) Wire behaviour identical —
      proven by the Sharp suite passing all 160 tests untouched by the move.
- [x] Revised Wire demonstrably supports the 003 scenarios: `tests/test_helpers.py`
      covers per-request batch NAK (003 T1 shape: matching request rejected
      whole-frame, non-matching served) and a dropped batch raising a genuine
      timeout through the loopback with `message_timeout=3` (003 T4 shape).
- [x] `pytest.ini` with `pythonpath = .`: bare `pytest` from a **subdirectory**
      of the repo root (`tests/`) collects the full suite — verified.
- [x] One `fake_hass` per test suite-wide: the Sharp `device` fixture uses the
      shared fixture and the frame fixture reuses and stops it (verified by the
      green suite; no test constructs its own `HomeAssistant` any more).
- [x] `black --check` clean (`tests/` + `custom_components/`, 32 files at rev. 3);
      `flake8 . --count --select=E9,F63,F7,F82` hard gate clean (CI's gate per
      `.github/workflows/python-app.yml:41`), and the new/changed files are also clean
      under the advisory `--max-line-length=127` pass.
- [x] New files import cleanly with no HA instance side effects at collection
      time. Collection figure corrected (Claude review, 2026-12-16): the rev. 3
      claim of "~0.04 s" quoted pytest's internal collection timer (measured
      0.02-0.03 s here), which reads as if it were the whole run — a full
      `--collect-only` wall-clock run is ~0.7-0.9 s on this machine (Claude
      measured ~0.6 s), interpreter start and imports included.