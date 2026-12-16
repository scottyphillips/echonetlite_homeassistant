# Proposal 001: Test foundation — shared fixtures and runner

> **Status:** Proposed
> **Created:** 2026-12-16 · **Source:** December 2026 codebase review session
> **Related:** [002](002-pure-function-tests.md), [003](003-connector-polling-tests.md) depend on this foundation.

---

## 1. Background

The integration currently has exactly one test file: `tests/test_sharp_fps42y.py` (22 KB,
~20 test functions, heavily parametrised). Its quality is the benchmark for everything
proposed here:

- A `Wire` class (`tests/test_sharp_fps42y.py:50-116`) loops packets through pychonet's
  real encoder/decoder (`decodeEchonetMsg`) and synthesises device responses **without
  opening a socket** — including NACK, mismatch and timeout simulation flags.
- A `device` fixture (`:119-156`) builds a real `ECHONETConnector` over a fake
  `hass.data[DOMAIN]["api"]` and a `SimpleNamespace` config entry.
- Tests drive the real Home Assistant entity machinery (`EntityPlatform`, entity registry,
  `restore_state` dump/load) where behaviour matters.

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

### P1 — Fixture knowledge is trapped in one file

Every future test file (002, 003, 004) needs the same scaffolding: a loopback Wire, a fake
`hass.data`, a connector factory. Without extraction, each new file re-implements it and
the implementations drift. The Sharp `device` fixture's `make()` closure is already ~80%
of what the connector tests need.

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

### 3.1 `tests/helpers.py` — extract the Wire loopback

Move the `Wire` class out of `test_sharp_fps42y.py` into `tests/helpers.py` unchanged
(one design decision: a plain module, not a fixture — it is imported, not injected).
`test_sharp_fps42y.py` imports it from there; its assertions stay untouched. Extend it
(only additively) with the batch-level NAK hook proposal 003 needs:

```python
# helpers.py — additive only; default behaviour identical to today's Wire
class Wire:
    def __init__(self, model="FPS42Y"):
        ...
        self.nak_batches = []   # NEW: list of EPC lists to NAK per request
```

A request whose EPC list intersects an entry in `nak_batches` gets `SETC_SND`/`GET_SNA`
(the existing nack path, `test_sharp_fps42y.py:71,104-108`) for those EPCs only.

### 3.2 `tests/conftest.py` — shared fixtures

```python
@pytest.fixture
def wire():                      # helpers.Wire with default responses

@pytest.fixture
def fake_hass(tmp_path):         # HomeAssistant(str(tmp_path)) + async_stop teardown

@pytest.fixture
def fake_api(wire):              # ECHONETAPIClient(wire), logger silenced, _state seeded

@pytest.fixture
def make_connector(fake_hass, fake_api):
    """Factory: make_connector(eojgc=..., eojcc=..., eojci=..., **instance_overrides)
    -> ECHONETConnector, mirroring the Sharp device fixture's make() closure
    (test_sharp_fps42y.py:135-153)."""
```

The Sharp file keeps its own parametrised `device` fixture (it binds model-specific
defaults); it may adopt `helpers.Wire` and the common pieces, but its existing tests must
pass byte-identically in behaviour.

**Step-0 finding (2026-12-16):** `tests/conftest.py` already exists with one
requirement this proposal did not anticipate — an autouse fixture calling
`homeassistant.helpers.frame.async_setup(hass)` per test. Without it, every test
that reaches HA's deprecated-API reporting (e.g. `fan.py`'s `async_add_devices`)
dies with `RuntimeError: Frame helper not set up` (`frame.py:185`): bare
`HomeAssistant(tmp_path)` construction skips the bootstrap that normally sets the
helper up. Measured: 92 failed / 68 passed without it; **160/160 passed with it**.
The fixture set above grows from there. (Note: `HomeAssistant.__init__` requires a
running event loop — `core.py:471` — so the bootstrap fixture must be async.)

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
step-0 test-environment setup (user-directed). The file exists at the repo root and
the pins are the exact versions the green baseline run used (§5). The remainder of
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
asyncio_mode = strict
```

`testpaths` plus the existing `python -m pytest` invocation removes the P3 discovery
footgun; `strict` mode matches the explicit `@pytest.mark.asyncio` markers the suite
already uses. **Decision point:** adding `pytest.ini` is the smaller change; a
`pyproject.toml` also gives the repo a home for future tool config. Recommendation:
`pytest.ini` for now.

**Step-0 evidence (2026-12-16):** pytest-asyncio 1.5.0 emits
`PytestDeprecationWarning: The configuration option "asyncio_default_fixture_loop_scope"
is unset` on every run — the ini should also pin
`asyncio_default_fixture_loop_scope = function` alongside `asyncio_mode`/`testpaths`.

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
- [ ] `python -m pytest tests -v` from the repo root: Sharp suite passes unchanged
      (same count as before extraction).
- [ ] `tests/helpers.py` Wire default behaviour identical (diff the class body).
- [ ] `black --check .` clean.
- [ ] New files import cleanly with no HA instance side effects at collection time.