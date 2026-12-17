# 012 — pychonet 2.8.3 uplift

> **Status:** Implemented — merged via PR #299, `108082c`, 2026-12-17
> **Created:** 2026-12-17
> **Baseline:** master `8a7653f` — suite 358 passed / 1 skipped at pychonet 2.8.2 (`.venv/bin/python -m pytest tests -q`, 101.47 s). pychonet 2.8.3 (tag `0e8424d`, released 2026-12-17; local mirror `/home/scotty/Projects/echonet_pychonet/pychonet`) installed into the same Python 3.14 venv **before any code change**: suite 358 passed / 1 skipped (101.48 s). HA 2026.12.2 throughout.
> **Related:** [007](007-connector-polling-findings.md) (the `update()` return-value contract, re-verified here), [006](006-number-platform-hardening-and-regressions.md) and [002](002-pure-function-tests.md) (single-element `EPC_FUNCTIONS` guards — premises change, guards stay), [001](001-test-foundation.md) (Wire fidelity, trap 6).

## Scope

Uplift the integration's pychonet pin from 2.8.2 to 2.8.3 and refresh every
current-state claim that names the library version. **No behavioural code
change is required**: the full offline suite is green against 2.8.3 with the
production tree untouched (both baselines above). The test-first convention
applies as follows — the guarding test *is* the existing 358-test suite run
against the new version; it was run and recorded **before** any edit, and no
new failing guard applies because no fix is needed.

Out of scope (follow-ups, see the end): adopting 2.8.3's new device classes,
the 0xA7 class rename, and any Release-R-rev.4 table consumption beyond what
the existing polling/entity paths already do generically.

## What changed in pychonet 2.8.2 → 2.8.3 (relevance assessed)

72 files, +2933/−1258 (`git diff --stat 2.8.2 2.8.3 -- pychonet/` in the
pychonet mirror). Release notes:
<https://github.com/scottyphillips/pychonet/releases> (2.8.3, `0e8424d`).

1. **TID/response correlation** (`echonetapiclient.py`, PR #97). A received
   datagram is only credited to a pending request when its host, EOJ and ESV
   match the request's (`response_esvs` map); a non-matching reply is treated
   as a push (`echonetapiclient.py:106-112`). Failure/OPC counts are now a
   per-message `failure_count` published **only to the same live request**
   (`:129`, `:186/:189/:201`, publish gate `:262-265`); timed-out TIDs stay
   reserved and the `finally` block releases them; TID wrap skips in-use TIDs
   up to `MAX_TID_VALUE = 0xFFFF` (`lib/functions.py:10`). The public
   `echonetMessage` contract (True/False/None) is unchanged.
2. **`call_epc_function` dispatch fix** (`EchonetInstance.py:21-40`). 2.8.2's
   `if list(epc_function) == 3:` compared a list to an int (always False):
   one-element `[func]` entries raised `IndexError` and three-element entries
   silently dropped the fallback argument. 2.8.3 uses
   `epc_function[0](edt, *epc_function[1:])` (`:40`). The integration's own
   guards (006 F1) remain necessary — `connectors.py`/`switch.py` index `[1]`
   themselves, independently of pychonet's dispatch.
3. **Release R rev.4 / MRA 1.4.0 property tables** (PR #99): `lib/epc.py`
   +241 lines, ~50 device classes updated, new `lib/epc_mra.py` and vendored
   `mraData/` docs. Eight new device classes are registered in `Factory`
   (`__init__.py`): MailingSensor 0x000F, VisitorSensor 0x0008, FireSensor
   0x0019, RiceCooker 0x03BB, FrequencyRegulation 0x02A7, ElectricHeater
   0x0142, FanHeater 0x0143, ElectricStorageHeater 0x0155. `Factory` also
   remaps FirstAidSensor 0x0003 → 0x0004 (`__init__.py:85`); 0x0003 already
   resolved to EmergencyButton in 2.8.2 (dict-literal duplicate, later key
   won), so no behaviour change for 0x0003 devices.
4. **UDPServer robustness** (PR #95, `lib/udpserver.py`): `_sock_send`
   (`:144`) retries only EAGAIN/EINTR — any other `OSError` now sets the
   future's exception and drops the packet instead of re-arming a writer
   (fixes a 100% CPU spin on permanent errors); `close()` (`:78`) unregisters
   reader/writer before closing the socket. No API change; the integration
   uses `UDPServer` only in `config_flow.py`/`__init__.py` construction.
5. **`_yyyy_mm_dd` semantic change** (`lib/epc_functions.py:175-181`): the
   "basic year unit" decode is now 4 bytes (2-byte year + month + day) and
   returns `None` on a length mismatch, replacing the 8-byte (4+2+2) decode;
   EPC 0x98 is newly wired into `EPC_SUPER_FUNCTIONS`. New siblings
   `_hh_mm_ss` (`:168`) and `_date_time` (`:183`). The integration decodes
   0x97 via `_hh_mm` (`time.py`, `connectors.py`) — unchanged — and has no
   0x98 consumer today.
6. **MicromotionSensor 0xB2**: `[_int]` (2.8.2, `MicromotionSensor.py:29`) →
   bare `_int` (2.8.3, `:30`). ElectricVehicleCharger 0xC5 `[_unsigned_long]`
   remains a single-element list (2.8.3, `ElectricVehicleCharger.py:16`), so
   the 006/002 guard premises still hold for at least one real class.
7. **Cosmetic/no-impact**: `lib/const.py` and `lib/functions.py` changes are
   formatting/noqa only (the unknown-EOC `ValueError` path and every `ENL_*`
   constant are byte-identical); `lib/eojx.py:167` renames 0xA7 "Frequency
   control" → "Frequency regulation" (display string only);
   `EchonetInstance.update` guards `self._api._logger` with `getattr`
   (test doubles without a logger now work); `getSetProperties`/
   `getGetProperties` use `.get(ENL_SETMAP/ENL_GETMAP, [])`
   (`:425`, `:435`) instead of direct indexing (strictly more defensive).
   `requires-python` is now >=3.11 (the venv is 3.14).

## Known-traps re-verification (AGENTS.md)

AGENTS.md's trap section says "verified against pychonet 2.8.2 — re-verify
after version bumps". Re-verified against the 2.8.3 tree:

| Trap | Verdict at 2.8.3 | Evidence |
|---|---|---|
| 1 — failures never counted for map EPCs (0x9D/9E/9F) or identity EPCs (0x83/8A/8C) | **Holds**, with a new nuance | `failure_count` increments only inside the data-EPC branch (`echonetapiclient.py:186/:189/:201`); map EPCs (`:165`) and identity EPCs (`:169-176`) `continue` without counting. New: a reply is only credited when host/EOJ/ESV match a pending request (`:106-112`); Wire echoes TID/SEOJ/ESV (`tests/helpers.py:145-151`), so loopback correlation holds unchanged. |
| 2 — encoder rejects an unknown EOC before any frame is sent | **Holds** | `buildEchonetMsg`'s `ValueError` paths are unchanged (the `functions.py` diff is formatting only). |
| 3 — `EOJX_GROUP[gc]` is the group name string | **Holds** | `eojx.py` diff is the 0xA7 rename only. |
| 4 — `ENL_STATMAP` is 0x9D | **Holds** | `lib/const.py:348-350` identical to 2.8.2 (diff is one noqa line). |
| 5 — `asyncio_mode=strict` | n/a | pytest config, unaffected by the library bump. |
| 6 — Wire fidelity | **No Wire change needed** | Wire drives the real encoder/decoder and its TID/EOJ/ESV echo satisfies 2.8.3's correlation; the suite is green with `tests/helpers.py` untouched. |

## Compatibility inventory (verified against the 2.8.3 tree)

- **Imports**: every name the integration and tests import exists in 2.8.3 —
  `ECHONETAPIClient`, `Factory`, `EchonetMaxOpcError`, `lib.const` (`ENL_*`,
  `GET`/`GET_SNA`/`GETRES`/`SETC`/`SETRES`/`SETC_SND`, `VERSION`),
  `lib.epc` (`EPC_CODE`, `EPC_SUPER`), `lib.functions`
  (`buildEchonetMsg`, `decodeEchonetMsg`), `lib.epc_functions` (`_swap_dict`,
  `_hh_mm`, `_009X`, `EPC_SUPER_FUNCTIONS`, `DICT_*`, `DATA_STATE_*`),
  `lib.udpserver.UDPServer`, `lib.eojx` (`EOJX_CLASS`, `EOJX_GROUP`),
  `CeilingFan` (`ENL_FAN_*`, `ENL_BUZZER`), `HomeAirCleaner.FAN_SPEED`
  (file unchanged), `HomeAirConditioner` constants (diff: blank lines only),
  `GeneralLighting`, `ElectricBlind` (unchanged), `GasMeter`,
  `EchonetInstance` (`ENL_STATUS`/`ENL_ON`/`ENL_OFF`).
- **`update()` contract** (connectors.py:759-771, proposal 007 F2):
  re-verified — `update()` still raises `TimeoutError` on a False response
  (`EchonetInstance.py:291-293`), returns the bare decoded value for a
  single-EPC batch (`:298-299`) and a dict for multi-EPC (`:302`). The
  "defensive: unreachable" comments stay correct; only the version citation
  moves.
- **Private state**: the integration never touches `_message_list` /
  `_opc_counts` / `_failure_list` / `_last_activity` directly (grep-verified),
  so the receiver rework is invisible to it. Tests patch the public
  `api.last_activity` property (`:782`), which still reads `_last_activity`
  (set per packet at `:83`).
- **hacs.json**: carries no pychonet pin (HA minimum only) — unchanged.

## Changes

1. `custom_components/echonetlite/manifest.json`: `pychonet==2.8.2` →
   `pychonet==2.8.3`; integration `version` 4.0.9 → 4.0.10 (precedent:
   `68cd4a0` "Update to version 4.0.9" — HACS needs the version move to offer
   the update).
2. `requirements-dev.txt`: pin → `pychonet==2.8.3`; append a dated
   verification line (the file's existing 2026-12-16 line stays as history).
3. `custom_components/echonetlite/connectors.py`: four version citations
   refreshed (:759 note, :841/:933/:974 defensive comments) — text only.
4. Test docstrings refreshed to 2.8.3 line refs and premises:
   `test_connector_polling.py` (:12-27 header refs → `EchonetInstance.py:291-293`
   / `:298-299`, `echonetapiclient.py:422-441`; :146 → `:83`; :255 version
   claim), `test_epc_function_guards.py` (:7-10 — MicromotionSensor premise
   changed, pychonet-side dispatch fixed, integration guards stay),
   `test_number_platform.py` (:7-9 — same premise note),
   `test_discovery_guard.py` (:32 — `_009X` ref :177-183 → :210-216; the
   `const.py:348-350` ref is unchanged). Historical baselines inside merged
   proposals (001/006/007/011) are left untouched per the baseline-commit
   convention.
5. `AGENTS.md`: intro pin, Known-traps header → 2.8.3; trap 1 gains the
   TID-correlation nuance.
6. `docs/proposals/README.md`: index row for 012.

No production behaviour changes; no Wire changes; no new tests (the suite is
the guard, per Scope).

## Verification

Run from the repo root; all output pasted in the PR.

```
# baseline at 2.8.2 (before install): 358 passed, 1 skipped in 101.47s
# 2.8.3 installed, tree untouched:   358 passed, 1 skipped in 101.48s
.venv/bin/python -m pytest tests -q
.venv/bin/black --check tests/ custom_components/
flake8 . --count --select=E9,F63,F7,F82 --show-source --statistics
python -m compileall -q custom_components tests
# post-change suite (after doc/comment edits): expect 358 passed / 1 skipped
```

## Follow-ups (out of scope, record-only)

- **New device classes** (MailingSensor, VisitorSensor, FireSensor,
  RiceCooker, FrequencyRegulation, ElectricHeater, FanHeater,
  ElectricStorageHeater): `Factory` now builds them, but entity/quirk
  support is a separate decision — candidate future proposal.
- **0xA7 rename** ("Frequency regulation"): display-only via `EOJX_CLASS`;
  no integration code keys on the old string.
- **`_yyyy_mm_dd` (0x98)**: no consumer today; if a future profile decodes
  it, note the 4-byte shape.