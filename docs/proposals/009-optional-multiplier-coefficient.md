# Proposal 009: Optional multiplier opcode means coefficient 1, not invalidation

> **Status:** Proposed — directed by the PR #294 review ("F1 deserves its own fix
> proposal next … confirm that against the spec, then fix it test-first"); the
> test-first implementation rides in this PR and lands only on review approval.
> **Created:** 2026-12-17 · **Source:** [008](008-sensor-value-pipeline-tests.md) §4 finding F1
> **Baseline:** `fix/008-sensor-value-pipeline-tests` @ `8370019` (stacked — see §5)
> **Related:** [008](008-sensor-value-pipeline-tests.md) — the F1 pin this PR updates;
> [007](007-connector-polling-findings.md) — the findings→fix precedent.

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
   rev.4 (English, 2025-09-26)** — low voltage smart electric energy meter class
   (0x88), section (4) *Coefficient* (EPC=0xD3):
   > "This property indicates the coefficient for converting measured cumulative
   > amount of electric energy and historical data of measured cumulative amount
   > of electric energy to actual usage amounts using a 6-digit decimal notation.
   > **If this property is not implemented, the coefficient shall be treated as 1.**"

   The worked example in the same section states "Coefficient (EPC=0xD3): No
   implementing of property (=1)" and computes 123456 × 0.01 kWh = 1234.56 kWh
   from the unit property alone.
   Source: `…/General/Standard/Release/Release_R/Appendix_Release_R_rev4_E.pdf`
   (echonet.jp spec download page → APPENDIX English).
2. **"Interface Specifications for Application Communication between Smart
   Electric Energy Meters and HEMS Controllers", Ver 1.10 (2023-11-28)** —
   table legend "◎: mandatory, ○: optional, －: not supported, ●: installation
   prohibited"; 0xD3 Coefficient is **○ (optional)** while 0xE0/0xE1 are ◎.
   §3.1.4 lists "0xD3: Coefficient [optional property]", and the Get sequence
   notes that requesting an unmounted optional property is answered with
   Get_SNA (no data).
   Source: `…/General/Standard/AIF/lvsm/lvsm_aif_ver1.10_e.pdf`.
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
- Red-before-green: the updated pin was run against the unpatched
  `MultiplierProcessor` and shown failing (`assert None == 5`, both params)
  before the fix landed, per the standing test-first convention.

## 5. Stacking

The branch is based on `fix/008-sensor-value-pipeline-tests` because the pin
being updated lives in that PR's new test file. The PR targets that branch; on
merge of #294 this branch rebases onto master. (Branching from master would
duplicate or contradict the pin.)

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
- [ ] Green after the fix; full suite green.
- [ ] black / flake8 hard gate / compileall clean.
- [ ] Production diff limited to the MultiplierProcessor loop + comment.