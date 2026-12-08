from copy import deepcopy
from decimal import Decimal
import json
from pathlib import Path

import pytest

from tax_reform_impact_simulator.fabric_delta import ingestion_rows
from tax_reform_impact_simulator.normalization import ingest_fiscal_batch
from tax_reform_impact_simulator.rtc_rules import fiscal_amount, price_base
from tax_reform_impact_simulator.simulation import simulate
from tax_reform_impact_simulator.simulation_delta import DETAIL, RUNS, publish_simulation
from tax_reform_impact_simulator.simulation_input import load_batch


DATA = Path(__file__).resolve().parents[1] / "examples" / "data"
COMPANY = "99999999000191"
SUPPORT = "35503082299999999000191000000000100226011234567894"
SIMPLES = "35503082244444444000191000000000200226011234567892"
BASE_BATCH = "01de49908f6eaa92ce2683c0cde6a9d981493a74729c9b3f618961ff9c5baecc"
D = Decimal
ORACLE = json.loads((Path(__file__).parent / "fixtures/rtc_oracle.json").read_text(encoding="utf-8"), parse_float=D)


class Frame:
    def __init__(self, rows):
        self.rows = rows

    def where(self, condition):
        clauses = [clause.split(" = ") for clause in condition.split(" AND ")]
        return Frame([row for row in self.rows if all(row[name] == value.strip("'") for name, value in clauses)])

    def collect(self):
        return [SparkRow(row) for row in self.rows]


class SparkRow(dict):
    def asDict(self):
        return dict(self)


class Tables(dict):
    def table(self, name):
        return Frame(self[name])


@pytest.fixture
def published():
    parsed = ingest_fiscal_batch(
        (DATA / "efd_contribuicoes_reference.txt").read_bytes(),
        {path.name: path.read_bytes() for path in (DATA / "nfse_nacional").glob("*.xml")},
        company_cnpj=COMPANY, competence="2026-01",
    )
    assert parsed.batch_id == BASE_BATCH
    tables = Tables(ingestion_rows(parsed))
    tables["bronze.ingestion_batches"] = [
        {"batch_id": BASE_BATCH, "company_cnpj": COMPANY, "competence": "2026-01",
         "result_sha256": "a" * 64, "status": "COMPLETED"}
    ]
    return tables


@pytest.fixture
def config():
    return json.loads((DATA / "scenarios_v1.json").read_text(encoding="utf-8"))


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
