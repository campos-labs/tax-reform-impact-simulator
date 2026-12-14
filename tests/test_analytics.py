from decimal import Decimal as D
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tax_reform_impact_simulator.analytics import check_currency, millionths, project, scenario_key
from tax_reform_impact_simulator.managerial import parse_management
from tax_reform_impact_simulator.simulation import simulate
from tax_reform_impact_simulator.simulation_delta import publish_simulation


DATA = Path(__file__).resolve().parents[1] / "examples/data/management"
BRIDGE = (DATA / "bridge.csv").read_bytes()
CASH = (DATA / "cash.csv").read_bytes()
LIMIT = D("922337203685477.58")


def _published(simulation):
    store = SimpleNamespace(completed_run=lambda key: None, replace_run=lambda *args: None)
    receipt = publish_simulation(simulation, store)
    run = simulation.run | {"status": "COMPLETED", "result_sha256": receipt.result_sha256}
    return run, list(simulation.summary), list(simulation.detail), list(simulation.trace)


def test_projection_fiscal_grain_denominators_and_trace(fiscal_simulation):
    facts = _published(fiscal_simulation)
    projection = project(*facts, parse_management(None, None))
    assert projection.run_id == fiscal_simulation.run_id
    assert projection.fiscal_hash == facts[0]["result_sha256"]
    assert len(projection.scenarios) == len({s["scenario_key"] for s in projection.scenarios}) == 9
    assert len(projection.documents) == len({
        (r["scenario_key"], r["nfse_key"], r["component"]) for r in projection.documents
    }) == 270
    assert all("analytical_version_id" not in r for r in projection.scenarios + projection.documents)
    assert all("simple_share" not in r for r in projection.scenarios + projection.documents)
    for scenario in projection.scenarios:
        rows = [r for r in projection.documents if r["scenario_key"] == scenario["scenario_key"]]
        assert len(rows) == 30
        anchors = [r for r in rows if r["document_value"] is not None]
        assert len(anchors) == 4
        assert all(r["component"] == "cbs" and r["operation_status"] == "ACTIVE" for r in anchors)
        assert all(r["document_base"] is None for r in rows if r not in anchors)
        revenues = [r for r in anchors if r["direction"] == "REVENUE"]
        assert sum(r["document_base"] for r in revenues) == scenario["rtc_revenue_base"] == D("131775")
        assert sum(r["document_value"] for r in revenues) == scenario["active_revenue"] == D("150000")
        assert sum(r["document_value"] for r in anchors if r["direction"] == "PURCHASE") == D("60000")
        assert scenario["rtc_net"] is None
        if scenario["scenario_year"] == 2033:
            assert scenario["rtc_net_potential"] == (None if scenario["share_ppm"] else D("21693"))
        for row in revenues:
            assert row["source_sha256"] and row["rule_source"] and row["efd_record_id"]
            assert row["classification"] == "000001"
            assert row["service_code"] in {"010501", "010701"}


def test_changes_to_cash_only_preserve_fiscal_rows_and_change_version_keys(fiscal_simulation):
    facts = _published(fiscal_simulation)
    first = project(*facts, parse_management(BRIDGE, CASH))
    equivalent = project(*facts, parse_management(BRIDGE, CASH.replace(b"200,500", b"200.0,500.00")))
    assert first == equivalent
    immediate = project(*facts, parse_management(BRIDGE, CASH.replace(b"200,500", b"200,0")))
    assert first.version_id != immediate.version_id
    assert first.documents == immediate.documents and first.scenarios == immediate.scenarios
    keys = {r["version_scenario_key"] for r in first.management}
    assert len(keys) == 9 and keys.isdisjoint(r["version_scenario_key"] for r in immediate.management)
    for projection, expected in ((first, "21993"), (immediate, "21493")):
        assert all(r["analytical_version_id"] == projection.version_id for r in projection.management)
        rows = [r for r in projection.management if (r["scenario_year"], r["share_ppm"]) == (2033, 0)]
        total, = [r for r in rows if r.get("cash_component") == "TOTAL"]
        result, = [r for r in rows if r.get("bridge_group") == "RESULT"]
        assert total["total_payment_need"] == D(expected)
        assert result["result_change"] == D("2475") and result["result_change_base"] == D("55000")


def test_selected_backend_sensitivity_preserves_six_places(fiscal_batch, fiscal_config):
    fiscal_config["simple_shares"] = ["0.123456"]
    fiscal_config["scenarios"][2]["rates"]["cbs"] = "9.012345"
    simulation = simulate(fiscal_batch, fiscal_config)
    projection = project(*_published(simulation), parse_management(None, None))
    assert len(projection.scenarios) == 3
    assert {r["share_ppm"] for r in projection.scenarios} == {123456}
    row, = [r for r in projection.documents if r["scenario_year"] == 2033
            and r["component"] == "cbs" and r["withholding_mode"] == "MIXED"]
    assert row["regular_ppm"] == 876544 and row["nominal_rate_scaled"] == 9012345
    assert row["effective_rate_scaled"] == 9012300
    assert row["component_base"] == row["document_base"] == D("20000")
    assert row["credit_potential"] is None
    assert millionths(None) is None and millionths(D("100")) == 100_000_000


def test_fiscal_sensitivity_retains_rounding_of_each_materialized_case(fiscal_batch, fiscal_config):
    fiscal_config["simple_shares"] = ["0", ".25", ".50", ".75", "1"]
    key, = [op.nfse_key for op in fiscal_batch.operations if op.simple_option == "3"]
    fiscal_config["scenarios"][2]["operations"][key].update(
        net_price="101.0149", simple_credit={"cbs": ".01", "ibs_state": "0", "ibs_municipal": "0"},
        simple_credit_source="Hipótese sintética para validar o arredondamento.",
    )
    projection = project(*_published(simulate(fiscal_batch, fiscal_config)), parse_management(None, None))
    amounts = {r["share_ppm"]: r["rtc_net_potential"] for r in projection.scenarios if r["scenario_year"] == 2033}
    assert amounts == {
        0: D("27264.72"), 250000: D("27271.78"), 500000: D("27278.87"),
        750000: D("27285.93"), 1000000: D("27292.99"),
    }
    midpoint = ((amounts[0] + amounts[1000000]) / 2).quantize(D(".01"))
    assert amounts[500000] - midpoint == D(".01")


def test_key_uses_execution_year_and_exact_fraction():
    run = "a" * 64
    key = sha256(f"{run}|2033|500000".encode()).hexdigest()
    assert scenario_key(run, 2033, D("0.5")) == scenario_key(run, 2033, D("0.500000")) == key
    assert len({key, scenario_key("b" * 64, 2033, D(".5")), scenario_key(run, 2026, D(".5")),
                scenario_key(run, 2033, D(".500001"))}) == 4
    for args in ((None, 2033, D(0)), (run, None, D(0)), (run, "2033", D(0)), (run, 33, D(0)),
                 (run, 2033, None), (run, 2033, D("1.000001"))):
        with pytest.raises(ValueError):
            scenario_key(*args)


@pytest.mark.parametrize("value", [
    D("-0.01"), D("100.01"), D("NaN"), D("0.0000001"), D("0.500000000000000000000000000001"), 0.5,
])
def test_fraction_must_be_exact(value):
    with pytest.raises(ValueError):
        millionths(value)


def test_currency_distinguishes_signs_and_columns_and_rejects_overflow():
    check_currency([{"a": LIMIT, "b": None}, {"a": -LIMIT, "b": LIMIT}])
    for invalid in (LIMIT + D(".01"), -LIMIT - D(".01"), D(".001"), D("NaN"), 0.01):
        with pytest.raises(ValueError):
            check_currency([{"a": invalid}])
    for cent in (D(".01"), D("-.01")):
        with pytest.raises(ValueError, match="Agregado"):
            check_currency([{"a": LIMIT}, {"a": -LIMIT}, {"a": cent}])


def test_projection_rejects_aggregate_overflow_even_if_each_cash_value_fits(fiscal_simulation):
    cash = CASH.replace(b"200,500", b"500000000000000,500").replace(
        b"ibs_state,0,0", b"ibs_state,500000000000000,0"
    )
    with pytest.raises(ValueError, match="Agregado"):
        project(*_published(fiscal_simulation), parse_management(None, cash))


@pytest.mark.parametrize("case", [
    "missing_manifest", "missing_result", "unexpected_run", "missing_key", "missing_scenario",
    "duplicate_summary", "missing_trace", "duplicate_assumption", "unpublished_input",
])
def test_unpublished_inconsistent_or_incomplete_data_cannot_be_projected(fiscal_simulation, case):
    run, summary, detail, trace = _published(fiscal_simulation)
    management = parse_management(BRIDGE, CASH)
    if case == "missing_manifest":
        run.pop("status")
    elif case == "missing_result":
        run.pop("result_sha256")
    elif case == "unexpected_run":
        detail[0]["simulation_run_id"] = "b" * 64
    elif case == "missing_key":
        del trace[0]["simple_share"]
    elif case == "missing_scenario":
        summary.pop()
    elif case == "duplicate_summary":
        summary.append(summary[0])
    elif case == "missing_trace":
        trace.pop()
    elif case == "duplicate_assumption":
        config = json.loads(run["assumptions_json"])
        config["shares"].append("0.500000")
        run["assumptions_json"] = json.dumps(config)
    else:
        management["bridge"][0]["simple_share"] = D(".001")
    with pytest.raises(ValueError):
        project(run, summary, detail, trace, management)
