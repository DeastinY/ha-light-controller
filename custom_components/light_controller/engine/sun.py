"""Solar elevation (NOAA approximation, ~0.1 degree), for replays: the recorder does not keep sun.sun's elevation."""

from __future__ import annotations

import math
from datetime import UTC, datetime


def elevation(when: datetime, latitude: float, longitude: float) -> tuple[float, bool]:
    """Return (elevation in degrees, rising) for an aware datetime."""
    def el(t: datetime) -> float:
        t = t.astimezone(UTC)
        jd = t.timestamp() / 86400 + 2440587.5
        jc = (jd - 2451545) / 36525
        l0 = (280.46646 + jc * (36000.76983 + jc * 0.0003032)) % 360
        m = 357.52911 + jc * (35999.05029 - 0.0001537 * jc)
        e = 0.016708634 - jc * (0.000042037 + 0.0000001267 * jc)
        c = (math.sin(math.radians(m)) * (1.914602 - jc * (0.004817 + 0.000014 * jc))
             + math.sin(math.radians(2 * m)) * (0.019993 - 0.000101 * jc) + math.sin(math.radians(3 * m)) * 0.000289)
        lam = l0 + c - 0.00569 - 0.00478 * math.sin(math.radians(125.04 - 1934.136 * jc))
        eps0 = 23 + (26 + (21.448 - jc * (46.815 + jc * (0.00059 - jc * 0.001813))) / 60) / 60
        eps = eps0 + 0.00256 * math.cos(math.radians(125.04 - 1934.136 * jc))
        decl = math.degrees(math.asin(math.sin(math.radians(eps)) * math.sin(math.radians(lam))))
        y = math.tan(math.radians(eps / 2)) ** 2
        eqt = 4 * math.degrees(y * math.sin(2 * math.radians(l0)) - 2 * e * math.sin(math.radians(m))
                               + 4 * e * y * math.sin(math.radians(m)) * math.cos(2 * math.radians(l0))
                               - 0.5 * y * y * math.sin(4 * math.radians(l0)) - 1.25 * e * e * math.sin(2 * math.radians(m)))
        minutes = t.hour * 60 + t.minute + t.second / 60
        tst = (minutes + eqt + 4 * longitude) % 1440
        ha = tst / 4 - 180
        zen = math.degrees(math.acos(math.sin(math.radians(latitude)) * math.sin(math.radians(decl))
                                     + math.cos(math.radians(latitude)) * math.cos(math.radians(decl)) * math.cos(math.radians(ha))))
        return 90 - zen
    from datetime import timedelta
    now = el(when)
    return now, el(when + timedelta(minutes=5)) > now


def daylight_hours(day_start: datetime, latitude: float, longitude: float) -> float:
    """Hours the sun is above the horizon (-0.833 degrees) on the day that starts at day_start (aware, local midnight)."""
    from datetime import timedelta
    step = 5
    above = sum(1 for m in range(0, 1440, step)
                if elevation(day_start + timedelta(minutes=m), latitude, longitude)[0] > -0.833)
    return above * step / 60
