# Proposal 009: Optional multiplier opcode means coefficient 1, not invalidation

> **Status:** Proposed — directed by the PR #294 review ("F1 deserves its own fix
> proposal next … confirm that against the spec, then fix it test-first"); the
> test-first implementation rides in this PR and lands only on review approval.
> **Created:** 2026-12-17 · **Source:** [008](archive/008-sensor-value-pipeline-tests.md) §4 finding F1
> **Baseline:** master `9375cee` (rebased after PR #294 merged as `778cf38` — see §5)
> **Related:** [008](archive/008-sensor-value-pipeline-tests.md) — the F1 pin this PR updates;
> [007](archive/007-connector-polling-findings.md) — the findings→fix precedent.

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
nulling contradicts the spec.

## 3. The fix

`sensor.py` `MultiplierProcessor.process` — split the invalidation path so only
the required opcode invalidates:

```python
for key in [CONF_MULTIPLIER_OPCODE, CONF_MULTIPLIER_OPTIONAL_OPCODE]:
    if key in attrs:
        multiplier_opcode = attrs[key]
        m_val = context.coordinator.data.get(multiplier_opcode)
        if m_val is not None:
            res *= m_val
        elif key == CONF_MULTIPLIER_OPCODE:
            # If a required multiplier is missing, we invalidate the value
            context.current_value = None
            return context
        # An optional multiplier that is absent is treated as a coefficient
        # of 1 (APPENDIX Release R rev.4, Coefficient EPC=0xD3: "If this
        # property is not implemented, the coefficient shall be treated as 1").
```

Semantics after the fix:

| opcode key | data value | behaviour |
|---|---|---|
| required | present, numeric | multiply |
| required | absent / None | reading → None (unchanged) |
| optional | present, numeric | multiply |
| optional | absent / None | **× 1 (pass through)** — was: reading → None |

`CONF_MULTIPLIER_OPTIONAL_OPCODE` appears only here and in the 0x88 table
entries — no other call sites.

## 4. Test changes (test-first)

In `tests/test_sensor_value_pipeline.py` (008's file — the pin lives there):

- `test_multiplier_optional_opcode_missing_also_invalidates` →
  `test_multiplier_optional_opcode_missing_is_treated_as_one`, parametrised over
  `data={}` / `{0xD3: None}`: the reading passes through unchanged (5 → 5).
  The docstring cites the spec and notes 008 §5.2 anticipated this pin being
  consciously updated by a fix.
- `test_multiplier_optional_opcode_present_scales`,
  `test_multiplier_required_opcode_missing_or_none_invalidates`,
  `test_multiplier_direct_and_opcode_compose` and
  `test_multiplier_required_missing_short_circuits_before_optional` are
  unchanged — required-opcode semantics do not move.
- New guard (PR #295 review ask):
  `test_multiplier_shipping_pair_required_missing_stays_none`, parametrised
  over `{}`, `{0xD3: 3}`, `{0xD3: None}`, `{0xE1: None, 0xD3: 3}` — with the
  shipping 0x88 pair (required 0xE1 + optional 0xD3), a missing/None 0xE1
  returns None however 0xD3 looks, so the optional ×1 fallback can never be
  read as licence to report energy at the wrong scale. Passes pre- and
  post-fix by design: it guards the fix's required-side semantics.
- Red-before-green: the updated pin was run against the unpatched
  `MultiplierProcessor` and shown failing (`assert None == 5`, both params)
  before the fix landed, per the standing test-first convention.

## 5. Stacking and rebase

The branch started stacked on `fix/008-sensor-value-pipeline-tests` because
the pin being updated lives in that PR's new test file. PR #294 merged
(`778cf38`); this branch was rebased onto master (`9375cee`, the 008 status-row
flip) and PR #295 retargeted at master. The README rows were re-resolved during
the rebase (flipped 008 row + 009 row).

## 6. Out of scope (recorded, not actioned)

- **0xE1 unit-vs-multiplier question (unverified observation):** the E0/E3 pair
  also uses `CONF_MULTIPLIER_OPCODE: 0xE1`, but per the spec 0xE1 is the *unit*
  enum (0x02 = 0.01 kWh), and no unit-enum→scale decode was found in the
  integration. If coordinator data holds the raw enum, E0/E3 readings would be
  scaled by 2 rather than 0.01. Not investigated here (needs device/Wire
  evidence); flagged for a future look — possibly its own proposal.
- F2 (icon wiring) and F3 (length-guard scope) from 008: the review deemed F2
  confirmed (separate fix later) and F3 low priority; neither is touched here.

## 7. Validation checklist

- [ ] Updated pin red against unpatched sensor.py (output in the PR).
- [ ] Guard test green (passes pre- and post-fix by design).
- [ ] Green after the fix; full suite green.
- [ ] black / flake8 hard gate / compileall clean.
- [ ] Production diff limited to the MultiplierProcessor loop + comment.