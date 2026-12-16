# Proposal 002: Pure-function test batch

> **Status:** Proposed — five independently approvable items; zero production code changes.
> **Created:** 2026-12-16 · **Source:** December 2026 codebase review session
> **Related:** [001](001-test-foundation.md) (fixtures help but are not required for most items here).

All items land in one new file, `tests/test_pure_functions.py`. None requires a running
Home Assistant or network; P4 uses a minimal stub because `EchonetEntity` methods only
touch `self.coordinator` attributes.

---

## P1 — `get_name_by_epc_code()` (`custom_components/echonetlite/__init__.py:92-117`)

### Rationale

Every sensor/binary-sensor entity name flows through this function, and its `unknown`
parameter has a latent dead branch: line 104-105 rewrites `unknown = f"({code})"` when it
is `None`, so the `if unknown == None:` check at line 113 can never be true and the
`else: name = unknown` branch is dead code. Behaviour today is nonetheless coherent —
a non-`None` `unknown` argument is used verbatim, otherwise the `"(code)"` fallback plus
a warning. Tests should pin the current behaviour (a cleanup of the dead branch can be
a separate, later decision).

### Test cases

- Known EPC present in `EPC_CODE` → returns the table name, no warning.
- Super-class code present in `EPC_SUPER` → returns `EPC_SUPER[code]`.
- Unknown code, `unknown=None` → returns `f"({code})"` and logs a warning containing the
  `[jgc-jcc-code]` report-me string.
- Unknown code, `unknown="Custom"` → returns `"Custom"`, no crash.
- `given_name` set (any string, including `""`? — decision: `given_name != None` wins,
  so `""` is returned verbatim; pin it) → returned immediately.

## P2 — `get_unit_by_device_class()` (`__init__.py:133-176`)

### Rationale

A flat if/elif chain mapping device classes to units; a typo'd branch silently yields
`None` and dimensionless entities. Cheap to parametrise exhaustively.

### Test cases

Parametrise over: TEMPERATURE→°C, ENERGY→Wh, POWER→W, CURRENT→A, VOLTAGE→V,
HUMIDITY/BATTERY→%, GAS→m³, WATER→m³, and an unrecognised class→`None`. Both
`SensorDeviceClass` and `NumberDeviceClass` variants for the shared classes.

## P3 — `_chunk_batches()` (`connectors.py:1010-1028`, static method)

### Rationale

The docstring carries a real invariant: an empty flat list must yield `[]`, never `[[]]`
— a zero-EPC batch is a request the device can never answer, producing a permanent
pointless timeout loop (`poll_pychonet` even has a defensive skip at `:783-788` for
exactly this). The chunking arithmetic (`while start_index + batch_size_max < length`)
is easy to break silently.

### Test cases

- `[]` → `[]` (the invariant above).
- Length exact multiple of batch size → no empty trailing batch.
- Length not a multiple → trailing remainder batch of the right size.
- `batch_size_max=1` → one batch per element.
- `batch_size_max > len` → single batch.

## P4 — `_build_unique_id()` / `_build_final_unique_id()` (`base_entity.py:44-90`)

### Rationale

Unique IDs are the contract with the HA entity registry: users' automations, dashboards
and history hang off them. The dual path (`uidi` modern vs `uid` legacy chain) and the
suffix joining are load-bearing and currently untested. A regression here silently
orphans entities on upgrade.

### Test cases

Stub: `SimpleNamespace(coordinator=SimpleNamespace(_uidi=..., _uid=..., _eojgc=1,
_eojcc=0x30, _eojci=1))`, call `EchonetEntity._build_unique_id(stub, suffix)` unbound.

- `uidi` set, no suffix → `uidi` verbatim.
- `uidi` set, suffix → `f"{uidi}-{suffix}"`.
- `uidi` falsy, no suffix → `_uid` verbatim (legacy).
- `uidi` falsy, suffix → `f"{uid}-{gc}-{cc}-{ci}-{suffix}"`.
- `_build_final_unique_id`: no extra suffixes → base unchanged; `["a", 2]` → joins with
  dashes and stringifies (`f"{base}-a-2"`).

## P5 — `regist_as_inputs()` / `regist_as_binary_sensor()` (`connectors.py:80-125`)

### Rationale

These two dispatchers decide which platform each EPC becomes (switch/select/time vs
binary sensor vs plain sensor). They pattern-match on pychonet's `EPC_FUNCTIONS` shapes
(`[func, dict]`, `_hh_mm` callable, the `DICT_*` tables) — a shape change in pychonet
would silently reroute entities.

### Test cases

- `regist_as_inputs`: `[func, {…multi-entry dict…}]` → True; single-entry dict → False;
  `_hh_mm` bare or wrapped → True; `None`/`{}`/`[]` → False.
- `regist_as_binary_sensor`: `[func, DICT_41_ON_OFF]` (and the other three `DICT_*`
  tables) → True; other dict → False; `None` → False.

## Validation checklist

- [ ] All cases pass with `python -m pytest tests/test_pure_functions.py -v` from the repo root.
- [ ] No production file is modified by this proposal.
- [ ] `black --check .` clean.