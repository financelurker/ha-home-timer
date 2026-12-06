"""Checks of what the panel saves: an area's options and quick timers, a station.

Pure functions: they take what the panel sends and return the cleaned data to
store, or errors by field (``{"presets.2.name": "preset_exists"}``); the panel shows
each error next to its field. Unknown keys are dropped.
"""

from __future__ import annotations

from typing import Any

from homeassistant.util.ulid import ulid_now

from ..const import (
    CONF_AUTO_DISMISS_MINUTES,
    CONF_REMINDER_MINUTES,
    CONF_REPORT_MISSED,
    CONF_RING_UNTIL_ACK,
    DEFAULT_OPTIONS,
)
from ..power import MAX_STEPS, RULE_DEFAULTS, RULE_FIELDS, RULE_OFF, RULE_TYPES
from ..stations import (
    CONF_ICON,
    CONF_MODE,
    CONF_POWER,
    CONF_PRESETS,
    CONF_WASHDATA,
    KIND_START_PRESET,
    KIND_UNTIL_OFF,
    KINDS,
    MODE_MANUAL,
    MODE_POWER,
    MODE_WASHDATA,
    MODES,
    ON_DONE,
    ON_DONE_RING,
    POWER_DEFAULTS,
)

MAX_PRESET_SECONDS = 24 * 3600 - 1
NAME_LENGTH = 60
NOTE_LENGTH = 200

# (min, max) of each number
OPTION_RANGES: dict[str, tuple[float, float]] = {CONF_REMINDER_MINUTES: (0, 60), CONF_AUTO_DISMISS_MINUTES: (0, 240)}
POWER_RANGES: dict[str, tuple[float, float]] = {
    "on_above": (0, 5000),
    "off_after": (1, 3600),
    "warn_after": (1, 1440),
    "tolerance": (5, 900),
}

Errors = dict[str, str]


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _in_range(value: Any, lo: float, hi: float) -> float | None:
    number = _number(value)
    return number if number is not None and lo <= number <= hi else None


def _text(value: Any, limit: int) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


def check_presets(raw: Any, prefix: str = "presets") -> tuple[list[dict[str, Any]], Errors]:
    """Presets in their order: a name (unique), a duration in seconds, a note; ids kept or new."""
    errors: Errors = {}
    presets: list[dict[str, Any]] = []
    seen: set[str] = set()
    ids: set[str] = set()
    for i, item in enumerate(raw if isinstance(raw, list) else []):
        item = item if isinstance(item, dict) else {}
        name = _text(item.get("name"), NAME_LENGTH)
        if not name:
            errors[f"{prefix}.{i}.name"] = "name_required"
        elif name.casefold() in seen:
            errors[f"{prefix}.{i}.name"] = "preset_exists"
        seen.add(name.casefold())
        duration = _in_range(item.get("duration"), 1, MAX_PRESET_SECONDS)
        if duration is None:
            errors[f"{prefix}.{i}.duration"] = "invalid_duration"
        raw_id = item.get("id")
        preset_id = raw_id if isinstance(raw_id, str) and raw_id.strip() and raw_id not in ids else ulid_now()
        ids.add(preset_id)
        preset: dict[str, Any] = {"id": preset_id, "name": name, "duration": round(duration or 0)}
        if note := _text(item.get("note"), NOTE_LENGTH):
            preset["note"] = note
        presets.append(preset)
    return presets, errors


def check_options(raw: Any) -> tuple[dict[str, Any], Errors]:
    """An area's options: how its timers behave when they run out."""
    raw = raw if isinstance(raw, dict) else {}
    errors: Errors = {}
    options: dict[str, Any] = {}
    for key in (CONF_RING_UNTIL_ACK, CONF_REPORT_MISSED):
        value = raw.get(key, DEFAULT_OPTIONS[key])
        if not isinstance(value, bool):
            errors[key] = "invalid"
        options[key] = bool(value)
    for key, (lo, hi) in OPTION_RANGES.items():
        value = _in_range(raw.get(key, DEFAULT_OPTIONS[key]), lo, hi)
        if value is None:
            errors[key] = "out_of_range"
        options[key] = int(value or 0)
    return options, errors


def check_rule(raw: Any, prefix: str = "power.done") -> tuple[dict[str, Any], Errors]:
    """One done rule (or step). Errors are keyed ``<prefix>.<field>``."""
    raw = raw if isinstance(raw, dict) else {}
    rule_type = raw.get("type", RULE_OFF)
    if rule_type not in RULE_TYPES:
        return {"type": RULE_OFF}, {f"{prefix}.type": "invalid"}
    errors: Errors = {}
    rule: dict[str, Any] = {"type": rule_type}
    for key, lo, hi, _step, _unit in RULE_FIELDS[rule_type]:
        value = _in_range(raw.get(key, RULE_DEFAULTS[rule_type].get(key)), lo, hi)
        if value is None:
            errors[f"{prefix}.{key}"] = "out_of_range"
        rule[key] = value if value is not None else RULE_DEFAULTS[rule_type].get(key)
    return rule, errors


def check_done(raw: Any) -> tuple[dict[str, Any], Errors]:
    """The done rule, or steps: ``{"steps": [rule, …]}`` (errors ``power.done.steps.<i>.<field>``).

    One step is stored as the plain rule.
    """
    steps = raw.get("steps") if isinstance(raw, dict) else None
    if not isinstance(steps, list):
        return check_rule(raw)
    if not steps or len(steps) > MAX_STEPS:
        return {"type": RULE_OFF}, {"power.done.steps": "invalid"}
    out: list[dict[str, Any]] = []
    errors: Errors = {}
    for i, step in enumerate(steps):
        rule, errs = check_rule(step, f"power.done.steps.{i}")
        if rule["type"] == RULE_OFF and len(steps) > 1:  # "it switches off" ends the run: no step of a sequence
            errs[f"power.done.steps.{i}.type"] = "invalid"
        out.append(rule)
        errors.update(errs)
    if len(out) == 1:
        return out[0], {k.replace("power.done.steps.0.", "power.done."): v for k, v in errors.items()}
    return {"steps": out}, errors


def check_station(
    raw: Any, other_names: list[str], sensor_exists: Any = None, washdata_device: Any = None
) -> tuple[str, dict[str, Any], Errors]:
    """A station: (title, subentry data, errors).

    ``other_names``: the names of the area's other stations (names are unique per
    area). ``sensor_exists(entity_id)``: whether a power sensor is known.
    ``washdata_device(device_id)``: whether WashData watches that device.
    """
    raw = raw if isinstance(raw, dict) else {}
    errors: Errors = {}
    name = _text(raw.get("name"), NAME_LENGTH)
    if not name:
        errors["name"] = "name_required"
    elif name.casefold() in {n.casefold() for n in other_names}:
        errors["name"] = "station_exists"
    presets, preset_errors = check_presets(raw.get(CONF_PRESETS))
    errors.update(preset_errors)
    mode = raw.get(CONF_MODE, MODE_MANUAL)
    if mode not in MODES:
        errors[CONF_MODE] = "invalid"
        mode = MODE_MANUAL
    data: dict[str, Any] = {CONF_ICON: _text(raw.get(CONF_ICON), 100) or None, CONF_PRESETS: presets, CONF_MODE: mode}

    power_raw = raw.get(CONF_POWER) if isinstance(raw.get(CONF_POWER), dict) else {}
    if mode == MODE_POWER or power_raw:
        power, power_errors = _check_power(power_raw, presets, sensor_exists)
        data[CONF_POWER] = power
        if mode == MODE_POWER:  # a manual station keeps its power settings (invalid values reset), unchecked
            errors.update(power_errors)
    washdata_raw = raw.get(CONF_WASHDATA) if isinstance(raw.get(CONF_WASHDATA), dict) else {}
    if mode == MODE_WASHDATA or washdata_raw.get("device"):
        washdata, washdata_errors = _check_washdata(washdata_raw, washdata_device)
        data[CONF_WASHDATA] = washdata
        if mode == MODE_WASHDATA:
            errors.update(washdata_errors)
    return name, data, errors


def _check_washdata(raw: dict[str, Any], washdata_device: Any) -> tuple[dict[str, Any], Errors]:
    errors: Errors = {}
    device = raw.get("device") if isinstance(raw.get("device"), str) else ""
    if not device:
        errors["washdata.device"] = "washdata_device_required"
    elif washdata_device is not None and not washdata_device(device):
        errors["washdata.device"] = "unknown_washdata_device"
    on_done = raw.get("on_done", ON_DONE_RING)
    if on_done not in ON_DONE:
        errors["washdata.on_done"] = "invalid"
        on_done = ON_DONE_RING
    return {"device": device, "on_done": on_done}, errors


def _check_power(raw: dict[str, Any], presets: list[dict[str, Any]], sensor_exists: Any) -> tuple[dict[str, Any], Errors]:
    errors: Errors = {}
    sensor = raw.get("sensor") if isinstance(raw.get("sensor"), str) else ""
    if not sensor.startswith("sensor."):
        errors["power.sensor"] = "sensor_required"
    elif sensor_exists is not None and not sensor_exists(sensor):
        errors["power.sensor"] = "unknown_sensor"
    power: dict[str, Any] = {"sensor": sensor}
    for key, (lo, hi) in POWER_RANGES.items():
        value = _in_range(raw.get(key, POWER_DEFAULTS[key]), lo, hi)
        if value is None:
            errors[f"power.{key}"] = "out_of_range"
        power[key] = value if value is not None else POWER_DEFAULTS[key]
    kind = raw.get("kind", KIND_UNTIL_OFF)
    if kind not in KINDS:
        errors["power.kind"] = "invalid"
        kind = KIND_UNTIL_OFF
    power["kind"] = kind
    preset = raw.get("preset")
    if kind == KIND_START_PRESET:
        ids = {p["id"] for p in presets}
        if not preset or preset not in ids:
            errors["power.preset"] = "preset_required"
    power["preset"] = preset if isinstance(preset, str) and preset else None
    power["cancel_on_off"] = bool(raw.get("cancel_on_off", POWER_DEFAULTS["cancel_on_off"]))
    power["done"], rule_errors = check_done(raw.get("done"))
    errors.update(rule_errors)
    return power, errors


def draft_power(raw: Any, saved: dict[str, Any]) -> dict[str, Any]:
    """Power settings as being edited, for the preview: each value that cannot be used
    (a field being typed, out of range) falls back to the saved one – never an error."""
    raw = raw if isinstance(raw, dict) else {}
    power = {**POWER_DEFAULTS, **saved}
    for key, (lo, hi) in POWER_RANGES.items():
        value = _in_range(raw.get(key), lo, hi)
        if value is not None:
            power[key] = value
    if raw.get("kind") in KINDS:
        power["kind"] = raw["kind"]
    if "preset" in raw:
        power["preset"] = raw["preset"] if isinstance(raw["preset"], str) else None
    if isinstance(raw.get("cancel_on_off"), bool):
        power["cancel_on_off"] = raw["cancel_on_off"]
    power["done"] = _draft_done(raw.get("done"), power.get("done"))
    return power


def _draft_rule(raw: Any, before: Any) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    before = before if isinstance(before, dict) else {}
    rule_type = raw.get("type") if raw.get("type") in RULE_TYPES else before.get("type", RULE_OFF)
    if before.get("type") != rule_type:
        before = {}
    rule: dict[str, Any] = {"type": rule_type}
    for key, lo, hi, _step, _unit in RULE_FIELDS.get(rule_type, []):
        value = _in_range(raw.get(key), lo, hi)
        if value is None:
            value = _in_range(before.get(key), lo, hi)
        rule[key] = value if value is not None else RULE_DEFAULTS[rule_type].get(key)
    return rule


def _draft_done(raw: Any, saved: Any) -> dict[str, Any]:
    """The done rule or steps as being edited; each value that cannot be used falls back."""
    saved_steps = saved.get("steps") if isinstance(saved, dict) and isinstance(saved.get("steps"), list) else [saved]
    steps = raw.get("steps") if isinstance(raw, dict) and isinstance(raw.get("steps"), list) else None
    if steps is None:
        return _draft_rule(raw, saved_steps[0] if saved_steps else None)
    steps = steps[:MAX_STEPS] or [{}]
    return {"steps": [_draft_rule(step, saved_steps[i] if i < len(saved_steps) else None) for i, step in enumerate(steps)]}
