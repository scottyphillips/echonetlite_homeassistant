# Proposal 009: Optional multiplier opcode means coefficient 1, not invalidation

> **Status:** Proposed — directed by the PR #294 review ("F1 deserves its own fix
> proposal next … confirm that against the spec, then fix it test-first"); the
> test-first implementation rides in this PR and lands only on review approval.
> **Created:** 2026-12-17 · **Source:** [008](archive/008-sensor-value-pipeline-tests.md) §4 finding F1
> **Baseline:** master `9375cee` (rebased after PR #294 merged as `778cf38` — see §5)
> **Related:** [008](archive/008-sensor-value-pipeline-tests.md) — the F1 pin this PR updates;
> [007](archive/007-connector-polling-findings.md) — the findings→fix precedent.
> **Rev 2:** PR #295 review round 3 (2026-12-17) — the ×1 fallback narrowed to
> the *not implemented* case only (§3–4): an optional multiplier the device
> implements but has not delivered invalidates like a required one. §6's 0xE1
> concern resolved — pychonet decodes the scale factor, not the raw enum.

---

## 1. The defect (F1 from 008)

`MultiplierProcessor` (`sensor.py:127-155`) loops over
`[CONF_MULTIPLIER_OPCODE, CONF_MULTIPLIER_OPTIONAL_OPCODE]` and treats both keys
identically: a missing — or `None` — value nulls the reading
(`context.current_value = None; return`). The inline comment says "required
multiplier"; the config key's name says *optional*.

Shipping use (`const.py:1062-1100`, low voltage smart electric energy meter 0x88):
E0/E3 (cumulative energy, kWh) pair `CONF_MULTIPLIER_OPCODE: 0xE1` with
`CONF_MULTIPLIER_OPTIONAL_OPCODE: 0xD3`. A meter that does not implement 0xD3
currently gets **no E0/E3 reading at all** — user-facing, not a curiosity.

## 2. Spec confirmation (requested by the review)

Checked against the ECHONET Consortium documents (fetched 2026-12-17):

1. **APPENDIX "Detailed Requirements for ECHONET Device objects", Release R
   rev.4 (English, dated September 26, 2025)** — Chapter 3, *Low voltage smart
   electric energy meter* class (0x88) detailed description, **section "(4)
   Coefficient", printed page label 3-360 (PDF page 415)**, verbatim:
   > "This property indicates the coefficient for converting measured cumulative
   > amount of electric energy and historical data of measured cumulative amount
   > of electric energy to actual usage amounts using a 6-digit decimal notation.
   > **If this property is not implemented, the coefficient shall be treated as 1.**"

   Search note: the PDF wraps the sentence mid-phrase — "…the coefficient shall /
   be treated as 1." spans two raw-text lines (22470–22471 of the
   `pdftotext -layout` dump), so grepping for "shall be treated as 1" misses it.
   Reproduce:
   `pdftotext -layout Appendix_Release_R_rev4_E.pdf - | grep -n -A4 '(4) Coefficient'`

   Same page, worked example under section (3): "Coefficient (EPC=0xD3): No
   implementing of property (=1)" / "Unit of cumulative electric energy
   (EPC=0xE1): 0x02 (0.01kWh)" → 123456 × 0.01 kWh = 1234.56 kWh. The same
   sentence also appears for other meter classes elsewhere in Chapter 3
   (electric-power-coefficient and voltage-ratio sections, raw lines
   25443/25480/25490) — standard Consortium wording for unimplemented
   coefficient properties.
   Source URL: `https://echonet.jp/wp/wp-content/uploads/pdf/General/Standard/Release/Release_R/Appendix_Release_R_rev4_E.pdf`
   (echonet.jp spec download page → APPENDIX English).
2. **"Interface Specifications for Application Communication between Smart
   Electric Energy Meters and HEMS Controllers", Ver 1.10 (2023-11-28)** —
   Table 2-4 legend "◎: mandatory, ○: optional, －: not supported, ●:
   installation prohibited" (printed label 2-2); 0xD3 Coefficient row **○
   (optional)** while 0xE0/0xE1 are ◎ (label 2-3). §3.1.4 "(1) Target
   properties (low-voltage smart electric energy meter objects)" lists
   "0xD3: Coefficient [optional property]" (label 3-3), and the Get sequence
   (label 3-4) notes: "If an unmounted optional property is requested, the
   relevant property is transmitted via Get_SNA[0x52]" — no data.
   Source URL: `https://echonet.jp/wp/wp-content/uploads/pdf/General/Standard/AIF/lvsm/lvsm_aif_ver1.10_e.pdf`.
3. Class naming cross-check: pychonet 2.8.2 `lib/eojx.py:147` —
   `0x88: "Low voltage smart electric energy meter"` (matches const.py's comment).

**Conclusion:** the review's reading is confirmed. Absent 0xD3 ⇒ coefficient 1
⇒ E0/E3 report as-is (the required 0xE1 multiplier still applies). The current
nulling contradicts the spec. Rev 2 caveat: this covers the property being
*not implemented* — an implemented-but-missing 0xD3 is a different case, see §3.

## 3. The fix

`sensor.py` `MultiplierProcessor.process` — split the invalidation path so the
required opcode always invalidates, and an absent *optional* opcode invalidates
only when the device does not implement it. Rev 2 (review round 3):
**"not implemented" and "not received" are not the same.** The spec's
coefficient-1 sentence covers a property the meter does not implement; a meter
that *does* implement 0xD3 (say, value 10) can also lack it from coordinator
data when its read failed on the first fetch. Falling back to ×1 there would
report energy 10× low and jump once 0xD3 arrives — a spike in Home Assistant's
long-term statistics. The coordinator already knows what the device
implements: `_getPropertyMap` (`connectors.py:209`, `instance["getmap"]`).

```python
for key in [CONF_MULTIPLIER_OPCODE, CONF_MULTIPLIER_OPTIONAL_OPCODE]:
    if key in attrs:
        multiplier_opcode = attrs[key]
        m_val = context.coordinator.data.get(multiplier_opcode)
        if m_val is not None:
            res *= m_val
        elif key == CONF_MULTIPLIER_OPCODE or (
            multiplier_opcode in context.coordinator._getPropertyMap
        ):
            # Required → always invalidate. Optional but implemented →
            # the read failed or was incomplete; invalidate rather than
            # report at the wrong scale (a late arrival would spike
            # long-term statistics).
            context.current_value = None
            return context
        # Optional and not in the get map → not implemented → coefficient 1
        # (APPENDIX Release R rev.4, Coefficient EPC=0xD3: "If this property
        # is not implemented, the coefficient shall be treated as 1").
```

Semantics after the fix:

| opcode key | data value | opcode in `_getPropertyMap` | behaviour |
|---|---|---|---|
| required | present, numeric | — | multiply |
| required | absent / None | — | reading → None (unchanged) |
| optional | present, numeric | — | multiply |
| optional | absent / None | yes | reading → None — implemented but not received (failed/incomplete read) |
| optional | absent / None | no | **× 1 (pass through)** — was: reading → None |

`CONF_MULTIPLIER_OPTIONAL_OPCODE` appears only here and in the 0x88 table
entries — no other call sites.

## 4. Test changes (test-first)

In `tests/test_sensor_value_pipeline.py` (008's file — the pin lives there):

- `test_multiplier_optional_opcode_missing_also_invalidates` →
  `test_multiplier_optional_opcode_missing_is_treated_as_one`, parametrised over
  `data={}` / `{0xD3: None}`: the reading passes through unchanged (5 → 5).
  The docstring cites the spec and notes 008 §5.2 anticipated this pin being
  consciously updated by a fix. Rev 2 keeps this case as the *not
  implemented* one — the stub's default empty get map.
- Rev 2: the `_context` helper and the S5 `_sensor_stub` give the stub
  coordinator a `_getPropertyMap` (default `[]`), mirroring the real
  `ECHONETConnector` shape (`connectors.py:209`).
- Rev 2 guard (review round 3):
  `test_multiplier_optional_opcode_in_get_map_missing_invalidates`,
  parametrised over `{}` / `{0xD3: None}` with `get_map=[0xD3]` — 0xD3 in the
  get map but absent from data → None. Red against the unpatched
  `MultiplierProcessor` (`assert 5 is None`, both params) before the fix.
- `test_multiplier_optional_opcode_present_scales`,
  `test_multiplier_required_opcode_missing_or_none_invalidates`,
  `test_multiplier_direct_and_opcode_compose` and
  `test_multiplier_required_missing_short_circuits_before_optional` are
  unchanged — required-opcode semantics do not move.
- New guard (PR #295 review round 2 ask):
  `test_multiplier_shipping_pair_required_missing_stays_none`, parametrised
  over `{}`, `{0xD3: 3}`, `{0xD3: None}`, `{0xE1: None, 0xD3: 3}` — with the
  shipping 0x88 pair (required 0xE1 + optional 0xD3), a missing/None 0xE1
  returns None however 0xD3 looks, so the optional ×1 fallback can never be
  read as licence to report energy at the wrong scale. Passes pre- and
  post-fix by design: it guards the fix's required-side semantics.
- Red-before-green: the updated pin was run against the unpatched
  `MultiplierProcessor` and shown failing (`assert None == 5`, both params)
  before the fix landed, per the standing test-first convention; the rev-2
  guard likewise failed pre-fix (`assert 5 is None`, both params,
  `sensor.py` verified unpatched via `git diff --quiet`).

## 5. Stacking and rebase

The branch started stacked on `fix/008-sensor-value-pipeline-tests` because
the pin being updated lives in that PR's new test file. PR #294 merged
(`778cf38`); this branch was rebased onto master (`9375cee`, the 008 status-row
flip) and PR #295 retargeted at master. The README rows were re-resolved during
the rebase (flipped 008 row + 009 row).

## 6. Out of scope (recorded, not actioned)

- **0xE1 unit-vs-multiplier question — RESOLVED (review round 3); no follow-up
  proposal needed.** The original observation: the E0/E3 pair also uses
  `CONF_MULTIPLIER_OPCODE: 0xE1`, and per the spec 0xE1 is the *unit* enum
  (0x02 = 0.01 kWh), raising the worry that coordinator data holds the raw
  enum and E0/E3 would be scaled by 2. It does not: pychonet decodes 0xE1
  through the enum table in `LowVoltageSmartElectricEnergyMeter.EPC_FUNCTIONS`,
  so coordinator data holds the *scale factor*, not the raw code. Reproduce
  (pychonet 2.8.3):
  `.venv/bin/python -c "from pychonet.LowVoltageSmartElectricEnergyMeter import LowVoltageSmartElectricEnergyMeter as M; print(M.EPC_FUNCTIONS[0xE1][1][0x02])"` → `0.01`.
  E0/E3 are multiplied by 0.01, never by 2 — the shipped pair is correct as-is.
- F2 (icon wiring) and F3 (length-guard scope) from 008: the review deemed F2
  confirmed (separate fix later) and F3 low priority; neither is touched here.

## 7. Validation checklist

- [ ] Updated pin red against unpatched sensor.py (output in the PR).
- [ ] Rev-2 guard red pre-fix (`assert 5 is None`, both params), green after.
- [ ] Guard test green (passes pre- and post-fix by design).
- [ ] Green after the fix; full suite green (365 passed / 1 skipped at rev 2).
- [ ] black / flake8 hard gate / compileall clean.
- [ ] Production diff limited to the MultiplierProcessor loop + comment.