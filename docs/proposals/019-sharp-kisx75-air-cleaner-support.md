# Proposal 019: Sharp KI-SX75 air cleaner support

> **Status:** Proposed — awaiting review.
> **Created:** 2026-12-28
> **Baseline:** master `d816dce` (4.0.10)
> **Related:** #313 (KI-LS50 per-model Sharp modes), #314 (F3 change-mask guard)
> **Source:** physical SHARP KI-SX75 (`0x8C` = `KISX75`) via HW-A04 adapter; ECHONET Lite readback on 2026-12-28.

---

## 1. Problem

The `echonetlite` integration exposes only the generic air-cleaner fan presets for the SHARP KI-SX75. The appliance has nine Sharp-specific modes (おまかせ / 自動 / 静音 / 中 / 強 / おやすみ / 花粉 / 飛沫粒子 / 効果実感) and exposes them in vendor EPC `0xF3`. The generic `0xA0` value cannot distinguish the special modes: it stays `0x41` in sleep, pollen, droplet, おまかせ and 効果実感.

The KI-SX75 is also absent from the integration's verified Sharp model list, so the Sharp sensors and switches (temperature, humidity, PM2.5, plasmacluster, child lock) are not created.

## 2. Verified device facts

- Object model: EPC `0x8C` = `KISX75` (6 bytes plus NUL padding).
- GET map includes `0x8C`, `0xF1`, `0xF2`, `0xF3`; SET map includes `0xF3`.
- `F1` / `F2` / `F3` lengths: 40 / 40 / 27 bytes.
- `F3[4]` mode codes, verified by SET (`0x61`) then GET (`0x62`) readback for each value:

| Mode | `F3[4]` | Internal key |
|---|---:|---|
| おまかせ | `0x20` | `auto` |
| 自動 | `0x10` | `fan_auto` |
| 静音 | `0x14` | `low` |
| 中 | `0x15` | `medium` |
| 強 | `0x16` | `high` |
| おやすみ | `0x11` | `sleep` |
| 花粉 | `0x13` | `pollen` |
| 飛沫粒子 | `0x30` | `droplet` |
| 効果実感 | `0x40` | `anti_dust` |

- `0xA0` values: `0x41` auto, `0x31` low, `0x35` medium, `0x37` high. In sleep, pollen, droplet, おまかせ and 効果実感, `0xA0` remains `0x41`; the mode must be read from `F3[4]`.
- `F1`: temperature = signed `F1[3]` (21 °C in the capture), humidity = `F1[4]` (58 %), PM2.5 = `F1[27:29] & 0x03FF` (0). `F2[25]` = `0xFF` (plasmacluster on). `F3[18]` = `0xFF` / `0x00` child lock; `F3[26]` is not a usable LED field (see §4).
- LED: the common Sharp LED command (`F3[26]` = `0xF0`, mask `00004000`) is acknowledged but ignored. The HA switch returns `Sharp did not confirm the requested setting` and `F3[26]` remains `0x00`. KI-LS50 has the same behaviour in #313. No LED switch should be created for KI-SX75.
- Child lock: `F3[18]` = `0xFF` / `0x00` through mask `00400000` works; the HA switch on/off was confirmed.
- F3 change-mask frames: after a SET, the appliance sends/acknowledges `F3` with a nonzero first four bytes. `sharp_value()` rejects those as state, so the dashboard shows `unknown` until the next poll. Reproduced in HA history on KI-SX75; the same class of frame is captured in #314.

### Captured readbacks

```text
F1 (21 °C, 58 %, PM2.5 0):
6400a0153a030000026540000e3e3a3d013d0102d00015b3c80000000000e200e200000000000000

F2 (plasmacluster on):
0900000000000000000000000000000000000200ff00000000ff001001000000000000ff00ff0000

F3 (自動):
00000000100000000000000000ff00000000000000000000000000

F3 (おやすみ):
00000000110000000000000000ff00000000000000000000000000

F3 (飛沫粒子):
00000000300000000000000000ff00000000000000000000000000

F3 (静音 + child lock on):
00000000140000000000000000ff00000000ff0000000000000000
```

## 3. Proposed change

- Add `KISX75` to `SHARP_AIR_CLEANER_MODELS`.
- Add a KI-SX75 mode table with the nine modes above. Use the per-model mode structure from #313 if it lands first; otherwise include the minimal equivalent (`sharp_modes(model)` plus a model-specific mode table).
- Add `quirks/Sharp/KISX75/0135.py` with raw `F1`/`F2`/`F3` decoders and the `0xA0` mapping (`0x41` auto, `0x31` low, `0x35` medium, `0x37` high).
- Add Japanese/English labels for `droplet` (飛沫粒子) and the other Sharp modes.
- Add the `F3` change-mask guard from #314 (drop `F3` when its first four bytes are nonzero for `is_sharp_air_cleaner`) if #314 is not merged.
- Do not create the LED switch for KISX75; keep the child-lock switch.
- Create the Sharp sensors: temperature, humidity, PM2.5, plasmacluster.
- No changes for FPS42Y/FXS120V.

## 4. Test plan

- Add `tests/test_sharp_kisx75.py` (or extend `tests/test_sharp_fps42y.py`) with the captured `F1`/`F2`/`F3` bytes above.
- Tests:
  - `SHARP_AIR_CLEANER_MODELS` includes KISX75; the quirk file exists; `is_sharp_air_cleaner` is true for `0x8C` = `KISX75`.
  - `sharp_modes("KISX75")` returns the nine keys in the order above.
  - For each mode: `sharp_value` decodes the `F3[4]` code; `sharp_command` emits the exact 27-byte payload (`01010000` + code + zero padding).
  - The `F3` change-mask guard keeps the last verified mode when a masked `F3` frame arrives; a plain readback still updates.
  - The `switch` platform creates the child-lock switch but not the LED switch for KISX75.
  - `F1`/`F2` fields decode: temperature 21, humidity 58, PM2.5 0, plasmacluster true, child lock false.
  - Existing FPS42Y/FXS120V tests remain unchanged.
- Gates: `pytest`, `black --check`, `flake8 custom_components tests --count --select=E9,F63,F7,F82`, `python -m compileall -q custom_components tests`.

## 5. Compatibility / risks

- Only Sharp air cleaners whose `0x8C` is `KISX75` get the new table. FPS42Y/FXS120V keep the existing seven-mode table.
- The `F3` mask guard affects all Sharp air cleaners but is the same fix as #314; if #314 lands first, this proposal can rely on it.
- The LED switch is intentionally omitted; the child-lock switch is kept.
- No cloud/API dependency; all local ECHONET Lite.
- This proposal does not cover humidify/water-tank fields or other vendor bytes that were not verified.

## 6. Open questions

- Should the KI-SX75 table be added on top of #313 or independently? The per-model structure in #313 is the intended shape; this proposal can be rebased after #313.
- Should the public key be `droplet` or a more descriptive `mist` / `droplet_particle`? The Japanese label is 飛沫粒子; the local patch uses `droplet`.
