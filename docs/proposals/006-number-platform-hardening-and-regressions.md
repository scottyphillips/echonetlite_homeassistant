# Proposal 006: Number platform hardening and regressions

> **Status:** Implemented — merged via PR #286 (`4eb9f49`, 2026-12-16).
> Originally Approved in maintainer chat 2026-12-16 (fix shape A, shared pure
> predicate); F4 deferred (not approved).
> **Revised:** 2026-12-16 rev 2 — scope extended after external review: F1
> instances found in `connectors.py` and `switch.py`; severity raised (see F1).
> The original approval covered shape A for F1 in number/select; the rev-2
> extension was applied from the review findings shared by the maintainer.
> **Created:** 2026-12-16 · **Source:** review of PR #285 (merged as `c5fb2a7`)
> **Related:** follow-up to the #279 fixes; pure-function test direction per
> [002](002-pure-function-tests.md), test-first order per
> [004](004-review-findings-regressions-and-fixes.md).

PR #285 fixed both defects reported in #279 (number entities raising
`AttributeError` on `_update_data` at add time, and `int("Level 1")` on
0x026B EPC 0xE8). The review verified both fixes against pychonet 2.8.2 and
`const.py`, and found the remaining items below. All findings were located by
static review plus offline probes against the installed pychonet; none require
hardware.

---

## F1 — Single-element `EPC_FUNCTIONS` lists can break platform setup (defect)

### Problem (`custom_components/echonetlite/number.py`, `select.py`)

The label-dict guard merged with #285 (`number.py:40-49`) and the pre-existing
`_by_epc_func` expression (`select.py:53-57`) both index `[1]` after only a
`type(...) == list` check:

```python
if (
    type(epc_function_data) == list
    and type(epc_function_data[1]) == dict
    and len(epc_function_data[1]) > 2
):
```

Some pychonet 2.8.2 device classes define **single-element** lists in
`EPC_FUNCTIONS` — verified offline:

- `ElectricVehicleCharger[0xC5] = [_unsigned_long]` (plus 0xC8, 0xCA, 0xCE,
  0xCF, 0xD0, 0xD2, 0xD3, 0xD8, 0xE2, 0xE4, 0xE6, 0xE7, 0xEB, 0xED)
- `MicromotionSensor[0xB2] = [_int]` (plus 0xBC, 0xBD)

### Instances (rev 2 — all verified in code)

- `number.py` / `select.py` setup loops — the guard #285 introduced and the
  pre-existing `select.py` expression; triggered by a device's runtime
  `setmap` (device-supplied via `ENL_SETMAP`).
- `connectors.py` `regist_as_inputs()` and `regist_as_binary_sensor()` —
  called by `sensor.py` and `binary_sensor.py` for **every readable EPC**
  (`_update_flags_full_list`), not only settable ones.
- `switch.py` setup loop and `EchonetSwitch.__init__` — the loop triggers on
  setmap; `__init__` is reachable via the `TYPE_SWITCH` const path with any
  list entry (it indexed `[1].keys()` with no length or dict check at all).

For the setmap-driven loops the trigger needs such an EPC in the device's
setmap. But the sensor/binary_sensor path iterates readable EPCs, so an EV
charger or micromotion sensor merely *reporting* 0xC5/0xB2 would raise
`IndexError` and take down platform setup. Rev 2 therefore raises the
severity from "hardening" to **potentially an active bug** — a static-review
finding; not hardware-verified.

### Fix (shape A — shared pure predicate)

Add a dependency-free module `custom_components/echonetlite/epc_utils.py`:

```python
def is_label_decoded_epc(epc_function_data) -> bool:
    return (
        isinstance(epc_function_data, list)
        and len(epc_function_data) > 1
        and isinstance(epc_function_data[1], dict)
        and len(epc_function_data[1]) > 2
    )
```

- `number.py`: replace the inline guard with a call to the helper.
- `select.py`: replace the `_by_epc_func` expression with the helper (same
  semantics, deduplicated).
- `isinstance` replaces `type() ==` — identical behaviour for real lists,
  and the `len(...) > 1` term closes the `IndexError` hole.
- Keeping the helper in its own module (not `__init__.py`) avoids dragging the
  config_flow/connectors import chain into pure-function tests.

Rev 2 additionally guards the four remaining instances inline with
`len(epc_function_data) > 1` before the `[1]` index (per the review's
suggested fix). The helper is deliberately **not** reused there: the
thresholds differ per site (`switch.py` needs exactly 2 entries for on/off;
`regist_as_binary_sensor` checks membership in the ON/OFF dicts;
`regist_as_inputs` must still index `[0]` for the `_hh_mm` check, so it does
not return early). `EchonetSwitch.__init__` additionally requires dict-ness
and >= 2 entries before deriving on/off values.

### Verified-safe adjacent sites (no change)

- `time.py` indexes only `[0]` — safe for single-element lists.
- `climate.py` hardcodes the AC EPCs 0xA1/0xA3, both `[_int, dict]` in
  pychonet 2.8.2.
- `select.py` `__init__`'s `EPC_FUNCTIONS[epc_code][1]` (TYPE_SELECT path) is
  a separate pre-existing concern — out of scope here.

### Test (fails first)

`tests/test_number_platform.py`:

- `test_is_label_decoded_epc` — parametrized pure cases incl. the
  single-element-list shape → `False`, no exception.
- `test_number_setup_tolerates_single_element_epc_function_list` — drives
  `number.async_setup_entry` with a stub connector whose `EPC_FUNCTIONS` is
  `{0xC5: [_identity]}` and `setmap` `{0xC5}`; pre-fix this raises
  `IndexError`, post-fix setup completes with zero entities.

Rev 2: the standalone `test_single_element_list_does_not_raise_index_error`
was dropped per review — it mostly proved Python raises on `[x][1]`, and the
parametrised case plus the setup test already cover the contract. New
`tests/test_epc_function_guards.py` covers the rev-2 scope: pure cases for
`regist_as_inputs`/`regist_as_binary_sensor` (single-element lists, positive
cases, the `[0]`/`_hh_mm` path), a sweep over the **real**
`ElectricVehicleCharger`/`MicromotionSensor` `EPC_FUNCTIONS` tables, and
stub tests for the `switch.py` setup loop and `EchonetSwitch.__init__`. All
fail pre-fix with `IndexError` (verified by stashing the guards).

Before the fix this file fails at collection (helper module absent) and the
setup test raises `IndexError`; after the fix all pass.

---

## F2 — Regression guard: 0x026B label-decoded EPC skip (#285 behaviour)

### Problem

PR #285's skip has no test. The behaviour must be locked in: for an electric
water heater (0x02/0x6B), `const.py` defines 9 `TYPE_NUMBER` EPCs
(0xB3, 0xD1, 0xD3, 0xE0, 0xE7, 0xE8, 0xEE, 0xD4, 0xD6), but pychonet decodes
0xE8 to an 8-entry label dict (`"Level 1"`..`"Level 8"`), which `select.py`
owns. The number platform must create exactly the other 8.

### Test

`test_number_setup_skips_label_decoded_epc_0xe8` — drives
`number.async_setup_entry` with a stub connector using the real
`ElectricWaterHeater.EPC_FUNCTIONS` and the real `const.ENL_OP_CODES[0x02][0x6B]`
block; asserts `0xE8 not in created codes` and `created == the other 8`.
Passes before and after F1's fix (guard against regression, per the 004
test-first pattern).

---

## F3 — Regression guard: `native_value` before the first poll (#285 behaviour)

### Problem

Issue #279 (1): the pre-#285 fallback read `coordinator._update_data`, which
does not exist since the 4.0.0 Data-Coordinator rewrite (verified: the
attribute is referenced nowhere but `number.py`), so every number entity
raised `AttributeError` at add time. #285 replaced the fallback with `None`.

### Test

`test_native_value_is_none_before_first_poll` — stub connector deliberately
has **no** `_update_data` attribute; asserts `native_value is None` with empty
`coordinator.data`. Plus value cases: plain read (0xB3 → 60) and the
`as_zero` offset (0xE8: 0x35 → 5). Passes before and after (regression lock).

---

## F4 — Deferred: dead fallback branches in `native_max_value` (not approved)

`number.py` `native_max_value` (~lines 112-123 post-merge) still contains
"Fallback to connector data" branches that re-read `self.coordinator.data` —
redundant duplicates left over from the same 4.0.0 rewrite that #285 fixed.
Cleanup deferred per maintainer decision 2026-12-16; track here so it is not
lost.

---

## Out of scope (recorded limitation)

Label dicts of **1-2 entries** are not select-style by the shared threshold,
so an EPC marked `TYPE_NUMBER` in `const.py` whose pychonet entry carries such
a dict would still crash on `int(label)`. No offender was found in the classes
inspectable offline; the threshold is shared with `select.py` and changing it
is a separate decision.