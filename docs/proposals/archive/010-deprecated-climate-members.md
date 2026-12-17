# Proposal 010: Drop deprecated climate temperature members (issue #284)

> **Status:** Implemented — merged via PR #296, `f7630f2`, 2026-12-17.
> Compatibility fix requested in issue #284; the implementation (code +
> tests + `hacs.json` bump) rode in the same PR.
> **Created:** 2026-12-17 · **Source:** issue
> [#284](https://github.com/scottyphillips/echonetlite_homeassistant/issues/284)
> (HA 2026.12 deprecation warnings), core PRs
> [home-assistant/core#184835](https://github.com/home-assistant/core/pull/184835)
> (shared deprecation shim) and
> [#185984](https://github.com/home-assistant/core/pull/185984) (core
> integrations now raise; custom integrations keep warning until removal).
> **Baseline:** master `9375cee`
> **Related:** `004fa1c` "Update property names" — the partial, backwards
> fix already on master that this proposal completes.

---

## 1. Background

Home Assistant 2026.12 renamed three climate entity members to `native_*`
forms and deprecates the old ones (removal **2027.11**). The issue reporter's
HA logs three warnings from this integration:

```
... EchonetClimate provides the deprecated current_temperature, ... use native_current_temperature instead ...
... EchonetClimate provides the deprecated target_temperature, ... use native_target_temperature instead ...
... writes the deprecated EchonetClimate._attr_temperature_unit, use _attr_native_temperature_unit instead at climate.py, line 106 ...
```

The reporter ran the HACS `4.0.9` tarball, which predates master's `004fa1c`
(`git merge-base --is-ancestor 004fa1c 4.0.9` → false). That commit is a
**partial fix in the wrong direction**:

- `_attr_temperature_unit` → `_attr_native_temperature_unit` — correct, done.
- `native_current_temperature` / `native_target_temperature` were added as
  properties that **delegate to** the still-present deprecated `current_temperature`
  / `target_temperature` property **overrides** (`climate.py:159-183` on
  `9375cee`). Declaring the deprecated members is exactly what HA's
  `ClimateEntity.__init_subclass__` → `migrate_deprecated_entity_members`
  detects, so the warnings persist on 2026.12 and the entity breaks in
  2027.11.

## 2. What HA actually deprecated (verified, not guessed)

The shim declares exactly **10 aliases per platform, all temperature-related**
(verified in the installed HA 2026.12.2 in `.venv` —
`homeassistant/components/climate/entity.py`):

| Deprecated | Native replacement |
|---|---|
| `current_temperature` / `_attr_current_temperature` | `native_current_temperature` / `_attr_native_current_temperature` |
| `target_temperature` / `_attr_target_temperature` | `native_target_temperature` / `_attr_native_target_temperature` |
| `temperature_unit` / `_attr_temperature_unit` | `native_temperature_unit` / `_attr_native_temperature_unit` |
| `target_temperature_high/low` (+`_attr_` forms) | `native_target_temperature_high/low` |

Everything else `EchonetClimate` overrides keeps its name and needs **no**
change: `target_humidity`, `min_temp`, `max_temp`, `fan_mode`, `hvac_mode`,
`hvac_action`, `preset_mode`, `swing_mode`, `swing_horizontal_mode`,
`target_temperature_step` all appear in `CACHED_PROPERTIES_WITH_ATTR_`
without a `native_` prefix (and `_attr_target_humidity` etc. remain real
storage in the base class).

## 3. Deprecated usages remaining on master `9375cee`

All in `custom_components/echonetlite/climate.py` (grep-verified):

1. **`:163-170`** — `current_temperature` property override (EPC 0xBB decode
   with `0x7F`/`0x80`/`0x7E` sentinel filtering).
2. **`:176-183`** — `target_temperature` property override (EPC 0xB3 decode
   with `-3`/`0xFD` sentinel filtering).
3. **`:580`** — `prev = self._attr_target_temperature` in `_normalize_settemp`:
   reads the deprecated **attr** alias. Two bugs in one line: the read warns
   today and raises in 2027.11, and the attr storage is never assigned by this
   integration (values come from coordinator data via the property), so `prev`
   is always `None` on shimmed HA — the `.5`-rounding branch is dead — while
   on pre-shim HA the attribute does not exist at all and the read raises
   `AttributeError`.

## 4. Spec

1. Move the EPC-decode implementations **into** `native_current_temperature`
   and `native_target_temperature`; **delete** the deprecated `current_temperature`
   / `target_temperature` property overrides. Docstrings/comments move with
   the code.
2. `climate.py:580`: `prev = self._attr_target_temperature` →
   `prev = self.native_target_temperature` — the property reads the real
   current setpoint from coordinator data, which is what the `.5`-rounding
   heuristic ("up when increasing, down when decreasing") always intended,
   and which exists on every HA version (pre-shim included).
3. `hacs.json`: `"homeassistant": "2024.1.0"` → **`"2026.11.0"`**. The
   `native_*` members do not exist before that release; on older HA the
   entity would silently report `None` temperatures (the base falls back to
   the never-set `_attr_current_temperature` storage). Verified against
   `home-assistant/core` tags — count of `native_current_temperature` in
   `components/climate/` (`entity.py` from 2026.11, `__init__.py` before):

   ```bash
   gh api 'repos/home-assistant/core/contents/homeassistant/components/climate/entity.py?ref=2026.11.0' --jq '.content' | base64 -d | grep -c native_current_temperature   # 12
   gh api 'repos/home-assistant/core/contents/homeassistant/components/climate/__init__.py?ref=2026.10.0' --jq '.content' | base64 -d | grep -c native_current_temperature # 0
   gh api 'repos/home-assistant/core/contents/homeassistant/components/climate/__init__.py?ref=2026.10.4' --jq '.content' | base64 -d | grep -c native_current_temperature # 0
   ```

   The project is in maintenance mode (README); users on HA < 2026.11 are
   already outside what master's `004fa1c` effectively supports.

## 5. Test plan (offline, test-first)

New file `tests/test_climate_deprecated_members.py` — no device, no Wire, no
`hass` instance; class-level introspection plus unbound-stub calls (the 008
S5 pattern). The guard test is written, run and shown **failing** before the
fix.

- **G1 (guard, red pre-fix):** `EchonetClimate` declares no deprecated
  members — `"current_temperature" not in EchonetClimate.__dict__` and
  `"target_temperature" not in EchonetClimate.__dict__`. On 2026.12 a
  declaration like this is what produces the reporter's warnings.
- **G2:** the `native_*` properties are `EchonetClimate`'s own definitions
  (not inherited), and the class still overrides the non-deprecated members
  (`target_humidity`, `min_temp`, `max_temp`) — pins the boundary of §2 so a
  future "rename everything" sweep doesn't over-reach.
- **B1/B2 (behaviour, unbound stub):** sentinel filtering survives the move —
  `native_current_temperature.fget` returns `None` for `0x7F`/`0x80`/`0x7E`
  and passes normal values through; `native_target_temperature.fget` returns
  `None` for `-3`/`0xFD` likewise.
- **B3 (`_normalize_settemp`):** a stub whose `_attr_target_temperature`
  access raises proves the deprecated attr is never read; the `.5` path is
  directionally correct against a real setpoint from coordinator data
  (22 → 22.5 → 23 increasing; 23 → 22.5 → 22 decreasing), and non-`.5`
  fractions round to nearest.

## 6. Field verification (maintainer)

The maintainer owns the physical device class `0x01/0x30` HVAC that
`tests/test_live_hvac.py` targets. After install on HA 2026.12: the three
deprecation warnings are absent from the log, and the climate entity still
reports room temperature (0xBB) and setpoint (0xB3) with unit conversion.

## 7. Landing

One PR on `fix/284-deprecated-climate-members` (base: master): proposal →
red guard test → fix + `hacs.json` → green suite + gates (`black --check`,
flake8 hard gate, `compileall`). Merged only after review approval; on merge,
the index row status flips to `Implemented` with the merge commit.