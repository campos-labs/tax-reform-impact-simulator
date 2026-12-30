"""Vigência da projeção. A competência do lote permanece independente."""

from datetime import date


def phase(day: date) -> str:
    if day.year == 2027:
        return "TEST_2027" if day < date(2027, 3, 1) else "REGULAR_2027"
    phases = {2026: "BASE_2026", 2029: "TRANSITION_2029", 2033: "FULL_2033"}
    if day.year not in phases:
        raise ValueError("Ano fora da matriz fiscal.")
    return phases[day.year]


def is_test_2027(summary: dict) -> bool:
    if summary["scenario_year"] != 2027:
        return False
    value = summary.get("scenario_date")
    if not isinstance(value, str) or not value.startswith("2027-"):
        raise ValueError("Data da projeção de 2027 ausente ou incompatível.")
    return phase(date.fromisoformat(value)) == "TEST_2027"


def periods(config):
    """Uma data por ano em cada execução, sem reinterpretar as execuções anteriores."""
    result = {}
    for scenario in config["scenarios"]:
        value = scenario["date"]
        day = date.fromisoformat(value) if isinstance(value, str) else value
        if day.year in result:
            raise ValueError("Matriz repetida. Simule datas do mesmo ano em execuções separadas.")
        result[day.year] = {"scenario_date": day.isoformat(), "tax_phase": phase(day)}
    return result
