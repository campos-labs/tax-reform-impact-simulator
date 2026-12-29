"""Vigência projetada sobre documentos-base de 2026, sem depender da calculadora na CI."""

from dataclasses import replace
from datetime import date
from decimal import Decimal as D
import json
from pathlib import Path

import pytest

from tax_reform_impact_simulator.rtc_rules import COMPONENTS, price_base
from tax_reform_impact_simulator.simulation import simulate


DATA = Path(__file__).resolve().parents[1] / "examples" / "data"


def _config(month):
    return json.loads((DATA / f"scenarios_2027_{month}.json").read_text(encoding="utf-8"))


def _highlights(result, code, direction, share=0):
    notes = {t["nfse_key"] for t in result.trace if t["service_code"] == code}
    key, = [r["nfse_key"] for r in result.detail if r["direction"] == direction
            and r["simple_share"] == share and r["operation_status"] == "ACTIVE" and r["component"] == "cbs"
            and r["nfse_key"] in notes]
    trace, = [t for t in result.trace if t["nfse_key"] == key and t["simple_share"] == share]
    return json.loads(trace["assumptions_json"])["test_highlights"]


# Saídas do regime regular 1.7.3 offline. Requisição reproduzível em docs/TRANSICAO.md.
@pytest.mark.parametrize("day,nbs,base,cbs,state,municipal", [
    ("2027-02-28", "115013000", "10000.00", "1040.00", "5.00", "5.00"),
    ("2027-02-28", "115013000", "43925.00", "4568.20", "21.96", "21.96"),
    ("2027-02-28", "114011100", "34300.00", "3567.20", "17.15", "17.15"),
    ("2027-03-01", "115013000", "10000.00", "1040.00", "5.00", "5.00"),
    ("2027-03-01", "115013000", "43925.00", "4568.20", "21.96", "21.96"),
    ("2027-03-01", "111032200", "87850.00", "9136.40", "43.92", "43.92"),
    ("2027-03-01", "114011100", "34300.00", "3567.20", "17.15", "17.15"),
])
def test_regular_calculator_transition(fiscal_batch, day, nbs, base, cbs, state, municipal):
    op, = [op for op in fiscal_batch.operations if op.nbs == nbs and op.status == "ACTIVE" and op.simple_option == "1"]
    config = _config("feb" if day == "2027-02-28" else "mar")
    config["scenarios"][0]["operations"][op.nfse_key]["net_price"] = base
    result = simulate(fiscal_batch, config)
    expected = {"cbs": D(cbs), "ibs_state": D(state), "ibs_municipal": D(municipal)}
    rows = [r for r in result.detail if r["nfse_key"] == op.nfse_key and r["simple_share"] == 0
            and r["component"] in COMPONENTS]
    if day == "2027-02-28":
        highlights = _highlights(result, op.service_code, op.direction)
        assert {k: D(h["amount"]) for k, h in highlights.items()} == expected
        assert all(not r["debit"] and not r["credit_potential"] for r in rows)
    else:
        field = "debit" if op.direction == "REVENUE" else "regular_credit_potential"
        assert {r["component"]: r[field] for r in rows} == expected


def test_projection_identity_and_legacy(fiscal_batch):
    before = simulate(fiscal_batch, _config("feb"))
    after = simulate(fiscal_batch, _config("mar"))
    assert before.run_id != after.run_id == simulate(fiscal_batch, _config("mar")).run_id
    assert before.run["batch_id"] == after.run["batch_id"] == fiscal_batch.batch_id
    assert before.run["competence"] == after.run["competence"] == "2026-01"
    feb, mar = _config("feb"), _config("mar")
    feb["scenarios"][0]["date"] = "2027-03-01"
    assert feb == mar
    for result, day, phase, legacy in (
        (before, "2027-02-28", "TEST_2027", 10175),
        (after, "2027-03-01", "REGULAR_2027", 0),
    ):
        assert len(result.summary) == 3
        for row in result.summary:
            assert row["legacy_pis_projected"] + row["legacy_cofins_projected"] == legacy
            assert row["legacy_iss_projected"] == 4350
        for row in result.trace:
            projection = json.loads(row["assumptions_json"])
            assert (projection["scenario_date"], projection["tax_phase"]) == (day, phase)
    duplicate = _config("feb")
    duplicate["scenarios"].extend(mar["scenarios"])
    with pytest.raises(ValueError, match="cenário único"):
        simulate(fiscal_batch, duplicate)


@pytest.mark.parametrize("day", ["2027-01-01", "2027-02-28"])
def test_documentary_only_highlights(fiscal_batch, day):
    config = _config("feb")
    config["scenarios"][0]["date"] = day
    result = simulate(fiscal_batch, config)
    for row in result.summary:
        assert row["rtc_debit_known"] == row["rtc_credit_potential_known"] == 0
        assert row["rtc_credit_appropriable_known"] == row["rtc_net"] == 0
    for row in result.detail:
        if row["operation_status"] == "CANCELLED":
            assert row["reason"] == "CANCELLED" and row["debit"] is None
        elif row["component"] in COMPONENTS:
            assert row["value_origin"] == row["withholding_mode"] == "TEST_ONLY_2027"
            assert row["base"] is None and row["effective_rate"] is None
    assert _highlights(result, "010501", "REVENUE")["cbs"] == {"status": "NOT_REQUIRED_UNTIL_MARCH"}
    assert _highlights(result, "010701", "REVENUE")["cbs"]["amount"] == "4568.20"
    assert _highlights(result, "170101", "PURCHASE")["ibs_state"]["amount"] == "17.15"
    assert _highlights(result, "010701", "PURCHASE", 1)["cbs"] == {"status": "SIMPLES_OUTSIDE_TEST"}
    assert _highlights(result, "010701", "PURCHASE", D(".5"))["cbs"]["amount"] == "1040.00"


def test_regular_phase_and_insufficient_simples_credit(fiscal_batch):
    result = simulate(fiscal_batch, _config("mar"))
    full, mixed, simple = result.summary
    assert all(row["rtc_debit_known"] == D("13836.36") and row["rtc_net"] is None for row in result.summary)
    assert full["rtc_credit_potential_known"] == D("5701.50")
    assert mixed["rtc_credit_potential_known"] == D("4651.50")
    assert simple["rtc_credit_potential_known"] == D("3601.50")
    assert "SIMPLES_CREDIT_UNKNOWN" in mixed["coverage_reasons_json"]
    assert "SIMPLES_CREDIT_UNKNOWN" not in full["coverage_reasons_json"]


@pytest.mark.parametrize("day,expected", [
    ("2026-12-31", 43925), ("2027-01-01", 43925), ("2027-02-28", 43925), ("2027-03-01", 48550),
])
def test_gross_less_legacy_by_effective_date(day, expected):
    on = date.fromisoformat(day)
    args = dict(policy="GROSS_LESS_LEGACY", year=on.year, service_value=D(50000), discount=D(0),
                iss=D(1450), pis=D(825), cofins=D(3800), document_base=None)
    assert price_base(**args, on=on) == expected
    assert price_base(**(args | {"policy": "NET_PRICE", "service_value": D(43925)}), on=on) == 43925
    if on.year == 2027:
        with pytest.raises(ValueError, match="data"):
            price_base(**args)


def test_only_supported_projection_assumptions(fiscal_batch):
    config = _config("feb")
    scenario = config["scenarios"][0]
    with pytest.raises(ValueError, match="competência-base"):
        simulate(replace(fiscal_batch, competence="2027-01"), config)
    for key, value in [("rates", scenario["rates"] | {"cbs": "10.5"}), ("test_relief", True),
                       ("legacy_iss_factor", "0.9"), ("price_policy", "DOCUMENT_2026")]:
        with pytest.raises(ValueError):
            simulate(fiscal_batch, config | {"scenarios": [scenario | {key: value}]})
    supply = next(op for op in fiscal_batch.operations if op.simple_option == "3")
    scenario["operations"][supply.nfse_key].update(simple_credit={"cbs": "1"}, simple_credit_source="Hipótese")
    with pytest.raises(ValueError, match="destaque de teste"):
        simulate(fiscal_batch, config)

