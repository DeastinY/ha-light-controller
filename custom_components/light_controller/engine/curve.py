"""Day curve: target colour temperature and brightness cap over the day.

Pure functions of local time and sun elevation. The defaults reproduce the template sensors the
controller replaces; every breakpoint can be changed through CurveSettings.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class CurveSettings:
    day_kelvin: int = 5000
    evening_kelvin: int = 2700
    night_kelvin: int = 2000
    morning_start: float = 7.0  # hour the morning rise starts
    morning_end: float = 8.0  # hour day_kelvin is reached
    afternoon_start: float = 13.0  # from here the sun elevation can pull kelvin down
    sun_full: float = 12.0  # sun elevation (deg) at which day_kelvin still holds
    sun_dusk: float = -6.0  # sun elevation at which evening_kelvin is reached
    evening_cap_start: float = 19.0  # cap starts falling from day to evening kelvin
    evening_cap_end: float = 21.0
    night_fall_start: float = 21.5  # evening kelvin falls to night kelvin
    night_fall_end: float = 23.5
    # brightness cap (percent)
    night_brightness: int = 25
    wind_down_start: float = 22.0
    wind_down_start_brightness: int = 80
    wind_down_end: float = 23.5
    early_end: float = 5.0  # night brightness until this hour
    # beamer cap (percent)
    beamer_day_brightness: int = 40
    beamer_fall_start: float = 18.0
    beamer_fall_end: float = 23.5
    beamer_night_brightness: int = 1
    beamer_night_end: float = 6.0


def hour_of(now: datetime) -> float:
    return now.hour + now.minute / 60 + now.second / 3600


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * min(max(t, 0.0), 1.0)


def kelvin(now: datetime, sun_elevation: float | None, s: CurveSettings = CurveSettings()) -> int:
    """Target colour temperature, rounded to 100 K."""
    h = hour_of(now)
    el = 90.0 if sun_elevation is None else sun_elevation
    if h < s.morning_start:
        k = s.night_kelvin
    elif h < s.morning_end:
        k = _lerp(s.night_kelvin, s.day_kelvin, (h - s.morning_start) / (s.morning_end - s.morning_start))
    elif h < s.afternoon_start:
        k = s.day_kelvin
    else:
        sun = _lerp(s.evening_kelvin, s.day_kelvin, (el - s.sun_dusk) / (s.sun_full - s.sun_dusk))
        if h < s.evening_cap_start:
            cap = s.day_kelvin
        elif h < s.evening_cap_end:
            cap = _lerp(s.day_kelvin, s.evening_kelvin, (h - s.evening_cap_start) / (s.evening_cap_end - s.evening_cap_start))
        elif h < s.night_fall_start:
            cap = s.evening_kelvin
        elif h < s.night_fall_end:
            cap = _lerp(s.evening_kelvin, s.night_kelvin, (h - s.night_fall_start) / (s.night_fall_end - s.night_fall_start))
        else:
            cap = s.night_kelvin
        k = min(sun, cap)
    return int(round(k / 100) * 100)


def brightness_cap(now: datetime, s: CurveSettings = CurveSettings()) -> int:
    """Highest brightness (percent) the wind-down allows, rounded to 5 %."""
    h = hour_of(now)
    if h < s.early_end:
        b = s.night_brightness
    elif h < s.wind_down_start:
        b = 100
    elif h < s.wind_down_end:
        b = _lerp(s.wind_down_start_brightness, s.night_brightness, (h - s.wind_down_start) / (s.wind_down_end - s.wind_down_start))
    else:
        b = s.night_brightness
    return int(round(b / 5) * 5)


def beamer_cap(now: datetime, s: CurveSettings = CurveSettings()) -> int:
    """Highest brightness (percent) while the beamer runs."""
    h = hour_of(now)
    if h < s.beamer_night_end:
        return s.beamer_night_brightness
    if h < s.beamer_fall_start:
        return s.beamer_day_brightness
    if h < s.beamer_fall_end:
        return max(s.beamer_night_brightness, int(round(_lerp(
            s.beamer_day_brightness, s.beamer_night_brightness,
            (h - s.beamer_fall_start) / (s.beamer_fall_end - s.beamer_fall_start)))))
    return s.beamer_night_brightness
