"""Print learning suggestions from an overrides CSV written by replay.py --overrides (or the live log)."""

from __future__ import annotations

import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components" / "light_controller"))
from engine.learn import parse_time, suggest  # noqa: E402


def main() -> None:
    rows = list(csv.DictReader(open(sys.argv[1])))
    recs = [{**r, "time": parse_time(r["time"]), "sim_on": r["sim_on"] in ("1", "True", "on")} for r in rows]
    for s in suggest(recs):
        print(f"[{s.confidence:4.0%}] {s.text}")


if __name__ == "__main__":
    main()
