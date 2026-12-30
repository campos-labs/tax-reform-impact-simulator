from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
import json
from pathlib import Path

import pytest

from tax_reform_impact_simulator.rtc_rules import fiscal_amount, price_base
from tax_reform_impact_simulator.simulation import simulate
from tax_reform_impact_simulator.simulation_delta import DETAIL, RUNS, publish_simulation
from tax_reform_impact_simulator.simulation_input import load_batch


DATA = Path(__file__).resolve().parents[1] / "examples" / "data"
SUPPORT = "35503082299999999000191000000000100226011234567894"
SIMPLES = "35503082244444444000191000000000200226011234567892"
CONSULTING = "35503082233333333000191000000000200126011234567899"
BASE_BATCH = "713d774596d1f7d5c31b9484ab818f8521be2b202c9a97e2bbb6d62532645f51"
D = Decimal
ORACLE = json.loads((Path(__file__).parent / "fixtures/rtc_oracle.json").read_text(encoding="utf-8"), parse_float=D)


@pytest.fixture
def config(fiscal_config):
    return fiscal_config


def test_load_only_completed(published):
    published["bronze.ingestion_batches"][0]["status"] = "REJECTED"
    with pytest.raises(ValueError, match="COMPLETED"):
        load_batch(published, BASE_BATCH)


def test_read_simulated_cases_and_preserve_cancellation(published, config):
    batch = load_batch(published, BASE_BATCH)
    assert batch.efd_regime == "1"
    assert batch.legacy_pis + batch.legacy_cofins == D("10175")
    assert batch.legacy_iss == D("4350")
    result = simulate(batch, config)
    assert len(result.summary) == 9
    assert len(result.trace) == 45
    assert len(result.detail) == 270
    assert all(row["rtc_net"] is None for row in result.summary)
    cancelled = [row for row in result.detail if row["operation_status"] == "CANCELLED"]
    assert len(cancelled) == 54
    assert all(row["debit"] is None and row["reason"] == "CANCELLED" for row in cancelled)
    cbs = next(row for row in result.detail if row["nfse_key"] == SUPPORT and row["scenario_year"] == 2026
               and row["component"] == "cbs")
    assert (cbs["base"], cbs["observed_value"], cbs["debit"]) == (D("43925"), D("395.33"), D("395.32"))


def test_eligible_simples_splits_value_and_preserves_unknown_credit(published, config):
    result = simulate(load_batch(published, BASE_BATCH), config)
    support = {
        row["simple_share"]: row for row in result.detail if row["nfse_key"] == SIMPLES
        and row["component"] == "cbs" and row["scenario_year"] == 2029
    }
    assert support[D(".5")]["regular_base"] == D("10000")
    assert support[D(".5")]["simple_base"] == D("10000")
    assert support[D(".5")]["regular_credit_potential"] == D("900")
    assert support[D(".5")]["credit_potential"] is None
    assert support[D("0")]["credit_potential"] == D("1800")
    assert support[D("0")]["credit_appropriable"] is None
    assert support[D("1")]["withholding_mode"] == "SIMPLES"


def test_fractional_net_price_credit_reconciles_with_published_base(published, config):
    config["scenarios"][1]["operations"][SIMPLES]["net_price"] = "101.0149"
    result = simulate(load_batch(published, BASE_BATCH), config)
    row = next(row for row in result.detail if row["nfse_key"] == SIMPLES and row["component"] == "cbs"
               and row["scenario_year"] == 2029 and row["simple_share"] == D(".5"))
    assert (row["base"], row["regular_base"], row["simple_base"]) == (D("101.01"), D("50.50"), D("50.51"))
    assert row["regular_credit_potential"] == D("4.54")


@pytest.mark.parametrize(("second_iss", "expected"), [(D(".05"), D(".08")), (None, None)])
def test_summary_iss_reconciles_with_rounded_revenue_detail(published, config, second_iss, expected):
    batch = load_batch(published, BASE_BATCH)
    batch = replace(batch, legacy_iss=D(".10"), operations=tuple(
        replace(op, iss=D(".05") if op.nfse_key == SUPPORT else second_iss)
        if op.direction == "REVENUE" and op.status == "ACTIVE" else op for op in batch.operations
    ))
    result = simulate(batch, config)
    summary = next(row for row in result.summary if row["scenario_year"] == 2029)
    assert summary["legacy_iss_projected"] == expected
    assert ("LEGACY_BASELINE_INCOMPLETE" in json.loads(summary["coverage_reasons_json"])) == (expected is None)


def _with_appropriation(published, config):
    batch = load_batch(published, BASE_BATCH)
    scenario = config["scenarios"][0]
    scenario.update(test_relief=False, operations={CONSULTING: {
        "appropriation": {"cbs": "100.00", "ibs_state": "10.00", "ibs_municipal": "0.00"},
        "appropriation_source": "Comprovação sintética de crédito na competência.",
    }})
    return batch, scenario


def test_appropriation_yields_determined_balance_with_simples_excluded(published, config):
    batch, _ = _with_appropriation(published, config)
    simples = next(op for op in batch.operations if op.nfse_key == SIMPLES)
    assert simples.rtc_base is None and simples.cindop is None
    result = simulate(batch, config)
    rows = [row for row in result.detail if row["nfse_key"] == SIMPLES and row["scenario_year"] == 2026]
    for row in rows:
        if row["component"] in {"cbs", "ibs_state", "ibs_municipal"}:
            assert row["withholding_mode"] == "EXCLUDED_2026"
            assert row["base"] is None and row["nominal_rate"] is None and row["credit_potential"] == D(0)
        else:
            assert row["observed_value"] is None and row["reason"] is None
    summary = next(row for row in result.summary if row["scenario_year"] == 2026)
    assert summary["coverage_status"] == "DETERMINED"
    assert summary["rtc_credit_appropriable_known"] == D("110.00")
    assert summary["rtc_net"] == D("1207.74")


@pytest.mark.parametrize("failure,expected", [
    ("source", "exige evidência"), ("period", "fora da competência"),
    ("amount", "superior ao valor documental"), ("no_document_value", "sem valor documental"),
    ("no_base", "sem cálculo de compra"), ("excluded", "sem cálculo de compra"),
])
def test_reject_unusable_appropriation(published, config, failure, expected):
    batch, scenario = _with_appropriation(published, config)
    operation = scenario["operations"][CONSULTING]
    if failure == "source":
        del operation["appropriation_source"]
    elif failure == "period":
        scenario.update(date="2026-02-12", price_policy="NET_PRICE")
        operation["net_price"] = "34300"
    elif failure == "amount":
        operation["appropriation"]["cbs"] = "999.99"
    elif failure == "excluded":
        scenario["operations"][SIMPLES] = scenario["operations"].pop(CONSULTING)
    elif failure == "no_document_value":
        batch = replace(batch, operations=tuple(replace(op, observed_rtc=(None, *op.observed_rtc[1:]))
                                                if op.nfse_key == CONSULTING else op for op in batch.operations))
    else:
        batch = replace(batch, operations=tuple(replace(op, rtc_base=None)
                                                if op.nfse_key == CONSULTING else op for op in batch.operations))
    with pytest.raises(ValueError, match=expected):
        simulate(batch, config)


@pytest.mark.parametrize("field", ["simple_credit", "appropriation"])
@pytest.mark.parametrize("value", [[], {"ibs": "10"}, {"cbs": "NaN"}, {"cbs": "-1"}, {"cbs": "0.001"}])
def test_reject_invalid_component_maps(published, config, field, value):
    batch, scenario = _with_appropriation(published, config)
    scenario["operations"][CONSULTING][field] = value
    with pytest.raises(ValueError, match=field):
        simulate(batch, config)


def test_personal_use_cannot_be_overridden_by_simples_credit(fiscal_batch, config):
    purchases = tuple(replace(op, ind_final="1") if op.nfse_key == SIMPLES else op
                      for op in fiscal_batch.operations)
    batch = replace(fiscal_batch, operations=purchases)
    rows = [r for r in simulate(batch, config).detail if r["nfse_key"] == SIMPLES and r["component"] == "cbs"]
    assert all(r["credit_potential"] == 0 if r["scenario_year"] == 2026
               else r["credit_potential"] is None for r in rows)
    config["scenarios"][1]["operations"][SIMPLES].update(
        simple_credit={"cbs": "150"}, simple_credit_source="Hipótese sintética.")
    with pytest.raises(ValueError, match="indFinal=1"):
        simulate(batch, config)


def test_personal_use_keeps_cancellation_and_revenue_debits(fiscal_batch, config):
    original = simulate(fiscal_batch, config)
    operations = tuple(replace(op, ind_final="1") if op.direction == "REVENUE" else op
                       for op in fiscal_batch.operations)
    result = simulate(replace(fiscal_batch, operations=operations), config)
    assert result.summary == original.summary
    cancelled = [r for r in result.detail if r["operation_status"] == "CANCELLED"]
    assert cancelled and all(r["reason"] == "CANCELLED" and r["credit_potential"] is None for r in cancelled)


@pytest.mark.parametrize("condition", ["missing_price", "regular_treatment", "amount_above_base"])
def test_reject_unusable_simples_credit(published, config, condition):
    scenario = config["scenarios"][1]
    operation = scenario["operations"][SIMPLES]
    operation.update(simple_credit={"cbs": "150"}, simple_credit_source="Hipótese sintética.")
    if condition == "missing_price":
        del operation["net_price"]
    elif condition == "regular_treatment":
        scenario["suppliers"]["44444444000191"]["components"]["cbs"] = "REGULAR"
    else:
        operation["simple_credit"]["cbs"] = "20000.01"
    with pytest.raises(ValueError, match="sem cálculo de compra|fora desse recolhimento|superior à base publicada"):
        simulate(load_batch(published, BASE_BATCH), config)


def test_gross_policy_uses_scenario_iss_for_basis_and_projection(published, config):
    scenario = config["scenarios"][1]
    scenario["price_policy"] = "GROSS_LESS_LEGACY"
    for key, values in scenario["operations"].items():
        if key.startswith("35503082299999999000191"):
            values.update(iss="1000", discount="0")
    result = simulate(load_batch(published, BASE_BATCH), config)
    support = {row["component"]: row for row in result.detail if row["nfse_key"] == SUPPORT
               and row["scenario_year"] == 2029 and row["simple_share"] == D("0")}
    assert support["cbs"]["base"] == D("49000")
    assert support["iss"]["legacy_document_projected"] == D("1000")
    assert support["iss"]["observed_value"] == D("1450")
    summary = next(row for row in result.summary if row["scenario_year"] == 2029)
    assert summary["legacy_iss_projected"] == D("2000")


def test_reject_numeric_test_relief(published, config):
    config["scenarios"][0]["test_relief"] = 1
    with pytest.raises(ValueError, match="dispensa"):
        simulate(load_batch(published, BASE_BATCH), config)


def test_simples_calculator_document_value_is_not_appropriation(published, config):
    reference = ORACLE["simples"][0]["response"]
    quote = reference["tribCalc"]
    assert reference["estadoItem"] == "CALCULADO" and D(quote["vBC"]) == D("20000")
    config["scenarios"][1]["operations"][SIMPLES].update(
        simple_credit={"cbs": quote["vCBSSN"]}, simple_credit_source="RTC Simples 1.0.2, cenário sintético"
    )
    result = simulate(load_batch(published, BASE_BATCH), config)
    rows = {row["component"]: row for row in result.detail if row["nfse_key"] == SIMPLES
            and row["scenario_year"] == 2029 and row["simple_share"] == D(".5")}
    assert rows["cbs"]["credit_potential"] == D("975.00")
    assert rows["cbs"]["credit_appropriable"] is None
    assert rows["ibs_state"]["credit_potential"] is None
    assert rows["ibs_municipal"]["credit_potential"] is None


def test_missing_classification_and_outside_scope_appear_in_summary(published, config):
    del config["scenarios"][1]["operations"][SIMPLES]["cindop"]
    published["bronze.ingestion_issues"].append(
        {"batch_id": BASE_BATCH, "code": "EFD_MOVEMENT_OUTSIDE_SCOPE", "blocking": False}
    )
    result = simulate(load_batch(published, BASE_BATCH), config)
    scenario = next(row for row in result.summary if row["scenario_year"] == 2029)
    assert {"CLASSIFICATION_AMBIGUOUS", "EFD_MOVEMENT_OUTSIDE_SCOPE"} <= set(
        json.loads(scenario["coverage_reasons_json"])
    )
    assert scenario["rtc_net"] is None


@pytest.mark.parametrize("case", [case for case in ORACLE["regular"] if case["endpoint"].endswith("/regime-geral")],
                         ids=lambda case: case["request"]["id"])
def test_regular_calculator_reference_per_component(case, published, config):
    expected = case["response"]["gIBSCBS"]
    item, = case["request"]["itens"]
    rates = item.get("aliquotasNominais", {"cbs": ".9", "ibsEstadual": ".1", "ibsMunicipal": "0"})
    assert case["status"] == 200
    batch = load_batch(published, BASE_BATCH)
    operation, = [op for op in batch.operations
                  if op.nbs == item["nbs"] and op.status == "ACTIVE" and op.simple_option == "1"]
    year = int(case["request"]["dhFatoGerador"][:4])
    results = {row["component"]: row for row in simulate(batch, config).detail
               if row["nfse_key"] == operation.nfse_key and row["scenario_year"] == year and row["simple_share"] == D(0)}
    for component, nominal, block, rate_key, value_key in (
        ("cbs", "cbs", "gCBS", "pCBS", "vCBS"), ("ibs_state", "ibsEstadual", "gIBSUF", "pIBSUF", "vIBSUF"),
        ("ibs_municipal", "ibsMunicipal", "gIBSMun", "pIBSMun", "vIBSMun"),
    ):
        official = (D(expected["vBC"]), D(expected[block][rate_key]), D(expected[block][value_key]))
        assert fiscal_amount(D(item["baseCalculo"]), D(rates[nominal])) == official
        result = results[component]
        tax = result["debit"] if operation.direction == "REVENUE" else result["regular_credit_potential"]
        assert (result["base"], result["effective_rate"], tax) == official


@pytest.mark.parametrize("case", [case for case in ORACLE["regular"] if case["endpoint"].endswith("/base-calculo-unificada-nfse")],
                         ids=lambda case: case["request"]["anoFatoGerador"])
def test_unified_nfse_reference_and_missing_values(case):
    received = case["request"]
    assert case["status"] == 200
    kwargs = dict(policy="GROSS_LESS_LEGACY", year=received["anoFatoGerador"],
                  service_value=D(received["vServ"]), discount=D(received["vDescIncond"]),
                  iss=D(received["vISSQN"]), pis=D(received["vPIS"]), cofins=D(received["vCOFINS"]), document_base=None)
    assert price_base(**kwargs) == D(case["response"]["baseRG"])
    assert price_base(**(kwargs | {"discount": None})) is None


class Gold:
    def __init__(self):
        self.tables = {}
        self.fail = None

    def completed_run(self, run_id):
        rows = self.tables.get((RUNS, run_id))
        return rows[0] if rows else None

    def replace_run(self, table, run_id, rows):
        if table == self.fail:
            raise RuntimeError("Falha controlada")
        self.tables[table, run_id] = rows


def test_publish_last_reuse_and_history(published, config):
    batch = load_batch(published, BASE_BATCH)
    store = Gold()
    first = simulate(batch, config)
    store.fail = RUNS
    with pytest.raises(RuntimeError, match="Falha controlada"):
        publish_simulation(first, store)
    assert store.completed_run(first.run_id) is None
    assert store.tables[DETAIL, first.run_id]
    store.fail = None
    receipt = publish_simulation(first, store)
    assert not receipt.reused
    assert publish_simulation(simulate(batch, config), store).reused
    changed = deepcopy(config)
    changed["scenarios"][1]["rates"]["cbs"] = "8.50"
    second = simulate(batch, changed)
    assert second.run_id != first.run_id
    assert publish_simulation(second, store).simulation_run_id == second.run_id
    assert store.completed_run(first.run_id)["result_sha256"] == receipt.result_sha256


def test_gold_integrity_failure_precedes_manifest(published, config):
    result = simulate(load_batch(published, BASE_BATCH), config)
    store = Gold()

    def check():
        assert store.tables[DETAIL, result.run_id]
        assert store.completed_run(result.run_id) is None
        raise ValueError("Divergência na conferência Gold")

    with pytest.raises(ValueError, match="Divergência"):
        publish_simulation(result, store, before_complete=check)
    assert store.completed_run(result.run_id) is None
    assert not publish_simulation(result, store, before_complete=lambda: None).reused
