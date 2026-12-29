"""Per-terminal hardware settings: what is connected, calibration, thresholds.

The terminal gets the result via /config. Defaults depend on the machine type, the
dashboard stores only what differs from them.
"""

import math

BASE = {
    "has_scale": False,            # HX711 load cell (filament scale)
    "has_relay": False,            # relay switches the power, current sensor sees the usage
    "scale_factor": -370.0231,     # raw units per gram
    "scale_tare": 40030,           # raw value of the empty scale
    "current_offset_mv": 1480,     # sensor output without current
    "current_threshold_mv": 200,   # deviation from the offset that counts as "running"
    "end_delay_s": 5,              # no current for this long: relay off, usage ends
}

BY_TYPE = {
    "3dprinter": {"has_scale": True},
    "plotter": {"has_relay": True},
    # A laser may pause between cuts, the power must not go off right away
    "laser": {"has_relay": True, "end_delay_s": 60},
}

LIMITS = {
    "scale_factor": (-100000, 100000),
    "scale_tare": (-8388608, 8388607),
    "current_offset_mv": (0, 3300),
    "current_threshold_mv": (1, 3300),
    "end_delay_s": (1, 3600),
}


def defaults(machine_type):
    return {**BASE, **BY_TYPE.get(machine_type, {})}


def effective(settings, machine_type):
    return {**defaults(machine_type), **(settings or {})}


def validate(data):
    """Return cleaned settings, raise ValueError with a readable message otherwise."""
    if not isinstance(data, dict):
        raise ValueError("settings must be an object")
    clean = {}
    for key, value in data.items():
        if key not in BASE:
            raise ValueError(f"unknown setting: {key}")
        if value is None:
            continue  # use the default
        if isinstance(BASE[key], bool):
            if not isinstance(value, bool):
                raise ValueError(f"{key} must be true or false")
        else:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f"{key} must be a number")
            low, high = LIMITS[key]
            if not low <= value <= high:
                raise ValueError(f"{key} must be between {low} and {high}")
            if key == "scale_factor":
                if value == 0:
                    raise ValueError("scale_factor must not be 0")
            else:
                value = round(value)
        clean[key] = value
    return clean
