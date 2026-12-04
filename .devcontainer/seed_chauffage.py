"""Seed ha-chauffage's storage for the devcontainer, on its first start only.

Builds the data with ha-chauffage's own schema helpers (so it follows the
installed version), then writes `config/.storage/chauffage`:

- one schedule per HomeShift day mode and thermostat mode, as the
  ha-chauffage schedules step of HomeShift's options expects them
  (Maison hiver, Maison été, Travail hiver, …);
- weeks for the three simulated climates (homeshift_sim): the Salon heat
  pump heats in winter and cools in summer, its vanes set per slot; the
  Bureau and Chambre heaters heat in winter and stay off in summer.

Usage (from the repository root, PYTHONPATH holding config/):
    python3 .devcontainer/seed_chauffage.py config/.storage/chauffage
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from custom_components.chauffage.store import STORAGE_MINOR_VERSION, STORAGE_VERSION
from custom_components.chauffage.storage.schema import default_data, new_thermostat

DAY_MODES = ("Maison", "Travail", "Télétravail", "Absence")

HEAT = {"hvac_mode": "heat"}
COOL = {"hvac_mode": "cool"}
OFF_DAY = [["00:00", None, {"hvac_mode": "off"}]]


def heater_day(mode: str) -> list[list]:
    """A heater's winter day, by day mode."""
    if mode == "Absence":
        return [["00:00", "frost"]]
    if mode == "Travail":
        return [["00:00", "eco"], ["06:30", "comfort"], ["08:00", "eco"], ["18:00", "comfort"], ["22:30", "eco"]]
    return [["00:00", "eco"], ["07:00", "comfort"], ["22:30", "eco"]]


def heat_pump_winter(mode: str) -> list[list]:
    """The Salon heat pump's winter day: it heats, the vanes left in a comfort slot."""
    if mode == "Absence":
        return [["00:00", "frost", HEAT]]
    return [
        ["00:00", "eco", HEAT],
        ["07:00", "comfort", HEAT | {"swing_horizontal_mode": "Maximum Left"}],
        ["22:30", "eco", HEAT | {"swing_horizontal_mode": "Middle"}],
    ]


def heat_pump_summer(mode: str) -> list[list]:
    """The Salon heat pump's summer day: it cools in the afternoon, off otherwise."""
    if mode == "Absence":
        return OFF_DAY
    start = "17:00" if mode == "Travail" else "13:00"
    return [
        ["00:00", None, {"hvac_mode": "off"}],
        [start, "comfort", COOL | {"swing_horizontal_mode": "Middle"}],
        ["22:00", None, {"hvac_mode": "off"}],
    ]


def main(target: Path) -> None:
    if target.exists():
        print(f"   ℹ️  {target} exists: ha-chauffage keeps its data")
        return
    names = [f"{mode} {season}" for mode in DAY_MODES for season in ("hiver", "été")]
    data = default_data(names, "fr")
    ids = {schedule["name"]: schedule["id"] for schedule in data["schedules"]}
    weeks: dict[str, dict] = {"climate.salon": {}, "climate.bureau": {}, "climate.chambre": {}}
    for mode in DAY_MODES:
        winter, summer = ids[f"{mode} hiver"], ids[f"{mode} été"]
        weeks["climate.salon"][winter] = [heat_pump_winter(mode)] * 7
        weeks["climate.salon"][summer] = [heat_pump_summer(mode)] * 7
        for heater in ("climate.bureau", "climate.chambre"):
            weeks[heater][winter] = [heater_day(mode)] * 7
            weeks[heater][summer] = [OFF_DAY] * 7
    data["thermostats"] = {entity_id: new_thermostat(entity_weeks) for entity_id, entity_weeks in weeks.items()}
    data["active_schedule"] = ids["Travail hiver"]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(
            {"version": STORAGE_VERSION, "minor_version": STORAGE_MINOR_VERSION, "key": "chauffage", "data": data},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"   ✅ ha-chauffage seeded: {', '.join(names)}")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
