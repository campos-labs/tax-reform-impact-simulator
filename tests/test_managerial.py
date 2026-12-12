from decimal import Decimal
from pathlib import Path

import pytest

from tax_reform_impact_simulator.analytical_tax import tax_indicators
from tax_reform_impact_simulator.managerial import management_rows, parse_management
from tax_reform_impact_simulator.simulation import canonical_json, simulate


DATA = Path(__file__).resolve().parents[1] / "examples" / "data" / "management"
BRIDGE = (DATA / "bridge.csv").read_bytes()
CASH = (DATA / "cash.csv").read_bytes()
D = Decimal


def _calculate(result, *, year=2033, share=0, bridge=BRIDGE, cash=CASH):
    def selected(row):
        return row["scenario_year"] == year and row["simple_share"] == share

    summary, = filter(selected, result.summary)
    detail = list(filter(selected, result.detail))
    trace = list(filter(selected, result.trace))
    indicators = tax_indicators(summary, detail, trace)
    groups, components = management_rows(summary | indicators, detail, parse_management(bridge, cash))
    assert len(groups) == len({row["bridge_group"] for row in groups}) == 6
    assert len(components) == len({row["cash_component"] for row in components}) == 7
    return ({row["bridge_group"]: row for row in groups}, {row["cash_component"]: row for row in components})


def test_synthetic_case_2033(fiscal_simulation):
    groups, cash = _calculate(fiscal_simulation)
    assert groups["REVENUE"]["rtc_debit_info"] == 36897
    assert groups["REVENUE"]["projected_net"] == 131775
    costs = groups["COSTS"]
    assert (costs["projected_credit"], costs["credit_change"], costs["net_change"]) == (15204, 12204, -2700)
    result = groups["RESULT"]
    assert result["baseline_result"] == 150000 - 18000 - 57000 - 20000 == 55000
    assert result["projected_result"] == 131775 - 54300 - 20000 == 57475
    assert result["result_change"] == 2475
    assert result["result_change"] / result["result_change_base"] == D("0.045")
    assert result["projected_net"] is None
    cbs = cash["cbs"]
    assert cbs["debit"] == D("11859.75")
    assert cbs["opening_credit"] == 200
    assert cbs["available_credit"] == 4887 - 500
    assert cbs["used_credit"] == 4587
    assert cbs["payment_need"] == D("7272.75")
    assert cbs["closing_credit"] == 0
    assert cbs["deferred_credit"] == 500
    assert cash["TOTAL"]["total_payment_need"] == 21693 - 200 + 500
    assert cash["TOTAL"]["payment_need"] is None
    assert not any(r["bridge_reason"] for r in groups.values())
    assert not any(r["cash_reason"] for r in cash.values())


def test_gross_increase_and_net_decrease():
    # Compra isolada. O crédito econômico sob hipótese não comprova apropriação.
    key = {"scenario_year": 2033, "simple_share": D(0), "simulation_run_id": "synthetic"}
    summary = key | {"rtc_net_potential": D(0), "rtc_net": None, "legacy_pis_projected": D(0),
                     "legacy_cofins_projected": D(0)}
    detail = []
    for component in ("cbs", "ibs_state", "ibs_municipal"):
        common = key | {"component": component, "operation_status": "ACTIVE"}
        detail.extend([common | {"direction": "PURCHASE", "credit_potential": D(9)},
                       common | {"direction": "REVENUE", "debit": D(9)}])
    bridge = BRIDGE.replace(b"60000,69504,3000", b"120,127,0")
    groups, _ = management_rows(summary, detail, parse_management(bridge, None))
    costs, = [r for r in groups if r["bridge_group"] == "COSTS"]
    assert (costs["baseline_gross"], costs["projected_gross"], costs["gross_change"]) == (120, 127, 7)
    assert (costs["baseline_credit"], costs["projected_credit"], costs["credit_change"]) == (0, 27, 27)
    assert (costs["baseline_net"], costs["projected_net"], costs["net_change"]) == (120, 100, -20)


def test_net_does_not_reapply_fiscal_adjustments(fiscal_simulation):
    net = BRIDGE.replace(b"GROSS,150000,168672", b"NET,150000,131775")
    net = net.replace(b"GROSS,60000,69504,3000,POTENTIAL", b"NET,57000,54300,,")
    groups, _ = _calculate(fiscal_simulation, bridge=net)
    assert groups["REVENUE"]["rtc_debit_info"] == 36897
    assert groups["COSTS"]["projected_credit"] is None
    assert groups["RESULT"]["projected_result"] == 57475


@pytest.mark.parametrize("group", [b"REVENUE", b"DEDUCTIONS", b"COSTS", b"PAYROLL", b"EXPENSES"])
def test_missing_group_blocks_result(fiscal_simulation, group):
    partial = b"\n".join(line for line in BRIDGE.splitlines() if group not in line)
    groups, _ = _calculate(fiscal_simulation, bridge=partial)
    assert groups[group.decode()]["bridge_reason"] == "GROUP_MISSING"
    assert groups["RESULT"]["projected_result"] is None
    assert groups["RESULT"]["result_change"] is None
    assert groups["RESULT"]["result_change_base"] is None


@pytest.mark.parametrize("revenue,baseline", [(b"95000", 0), (b"94000", -1000)])
def test_nonpositive_result_keeps_only_monetary_change(fiscal_simulation, revenue, baseline):
    groups, _ = _calculate(fiscal_simulation, bridge=BRIDGE.replace(b"150000", revenue))
    result = groups["RESULT"]
    assert result["baseline_result"] == baseline
    assert result["result_change"] == 57475 - baseline
    assert result["result_change_base"] is None


def test_case_scope_and_incomplete_credit(fiscal_simulation):
    groups, cash = _calculate(fiscal_simulation, share=D(".5"))
    assert groups["REVENUE"]["bridge_reason"] == "GROUP_MISSING"
    assert cash["cbs"]["cash_reason"] == "OPENING_MISSING"
    for share, basis in ((D(".5"), b"POTENTIAL"), (D(0), b"APPROPRIABLE")):
        def scoped(payload):
            return payload.replace(b"2033,0,", f"2033,{share},".encode()).replace(b"POTENTIAL", basis)
        groups, cash = _calculate(fiscal_simulation, share=share, bridge=scoped(BRIDGE), cash=scoped(CASH))
        assert groups["COSTS"]["projected_credit"] is None
        assert groups["RESULT"]["baseline_result"] == 55000
        assert groups["RESULT"]["projected_result"] is None
        assert cash["TOTAL"]["total_payment_need"] is None


def test_proven_cbs_does_not_depend_on_ibs(fiscal_batch, fiscal_config):
    purchase = next(op for op in fiscal_batch.operations
                    if op.direction == "PURCHASE" and op.simple_option == "1")
    fiscal_config["scenarios"][0].update(test_relief=False, operations={purchase.nfse_key: {
        "appropriation": {"cbs": "100"}, "appropriation_source": "Liquidação sintética",
    }})
    simulation = simulate(fiscal_batch, fiscal_config)
    cash = CASH.replace(b"2033", b"2026").replace(b"200,500", b"0,0").replace(b"POTENTIAL", b"APPROPRIABLE")
    _, rows = _calculate(simulation, year=2026, cash=cash, bridge=None)
    assert rows["cbs"]["available_credit"] == 100
    assert rows["cbs"]["payment_need"] == rows["cbs"]["debit"] - 100
    assert rows["ibs_state"]["payment_need"] is None
    assert rows["TOTAL"]["total_payment_need"] is None
    with pytest.raises(ValueError, match="postergado"):
        _calculate(simulation, year=2026, cash=cash.replace(b"cbs,0,0", b"cbs,0,101"), bridge=None)


def test_immediate_deferred_and_surplus_are_separate(fiscal_simulation):
    _, immediate = _calculate(fiscal_simulation, cash=CASH.replace(b"200,500", b"200,0"))
    _, deferred = _calculate(fiscal_simulation)
    assert deferred["TOTAL"]["total_payment_need"] - immediate["TOTAL"]["total_payment_need"] == 500
    _, surplus = _calculate(fiscal_simulation, cash=CASH.replace(b"200,500", b"8000,500"))
    assert surplus["cbs"]["closing_credit"] == D("527.25")
    assert surplus["cbs"]["deferred_credit"] == 500
    assert surplus["cbs"]["payment_need"] == 0
    assert surplus["TOTAL"]["total_payment_need"] == D("7747.50") + D("6972.75")


@pytest.mark.parametrize("value,reason", [(b",500", "OPENING_MISSING"), (b"200,", "DEFERRAL_MISSING")])
def test_cash_missing_inputs(fiscal_simulation, value, reason):
    _, cash = _calculate(fiscal_simulation, cash=CASH.replace(b"200,500", value))
    assert cash["cbs"]["cash_reason"] == reason
    assert cash["cbs"]["closing_credit"] is None
    assert cash["TOTAL"]["total_payment_need"] is None


@pytest.mark.parametrize("relief,expected", [(None, None), (False, D("1207.74")), (True, D(0))])
def test_2026_relief_and_legacy(fiscal_batch, fiscal_config, relief, expected):
    supplier, = [op for op in fiscal_batch.operations if op.direction == "PURCHASE" and op.simple_option == "1"]
    fiscal_config["scenarios"][0].update(test_relief=relief, operations={supplier.nfse_key: {
        "appropriation": {"cbs": "100", "ibs_state": "10", "ibs_municipal": "0"},
        "appropriation_source": "Comprovação sintética",
    }})
    simulation = simulate(fiscal_batch, fiscal_config)
    config = CASH.replace(b"2033", b"2026").replace(b"200,500", b"0,0").replace(b"POTENTIAL", b"APPROPRIABLE")
    _, rows = _calculate(simulation, year=2026, bridge=None, cash=config)
    assert rows["pis"]["payment_need"] + rows["cofins"]["payment_need"] == 10175
    assert rows["pis"]["debit"] is None and rows["cofins"]["used_credit"] is None
    assert rows["iss"]["payment_need"] is None
    assert rows["TOTAL"]["total_payment_need"] is None
    with_iss = config.rstrip() + b"\n2026,0,iss,,,,4100,Estimativa\n"
    _, rows = _calculate(simulation, year=2026, bridge=None, cash=with_iss)
    assert rows["iss"]["payment_need"] == 4100 != fiscal_batch.legacy_iss
    if expected is None:
        assert rows["cbs"]["cash_reason"] == "TEST_RELIEF_UNCONFIRMED"
        assert rows["TOTAL"]["total_payment_need"] is None
    else:
        assert rows["TOTAL"]["total_payment_need"] == 10175 + 4100 + expected


def test_normalization_and_absence():
    assert parse_management(None, None) == {"bridge": [], "cash": []}
    reordered = b"\r\n".join([CASH.splitlines()[0], *reversed(CASH.splitlines()[1:])])
    assert canonical_json(parse_management(BRIDGE, CASH)) == canonical_json(parse_management(
        BRIDGE.replace(b"2033,0,", b"2033,0.00,"), reordered.replace(b"200,500", b"200.0,500.00")
    ))


@pytest.mark.parametrize("old,new", [
    (b"COSTS,GROSS", b"COSTS,NET"), (b"DEDUCTIONS,NET", b"DEDUCTIONS,GROSS"),
    (b"PAYROLL", b"EXPENSES"), (b"2033,0,", b"2033,0.0000001,"),
    (b"3000,", b"3000.001,"), (b"3000,", b"NaN,"), (b"3000,", b"60001,"),
    (b"3000,", b"1e2,"), (b"3000,", b"-1,"), (b"3000,", b"10000000000000000000000,"),
    (b"source", b"invalid"), (b"2033,0,", b"2033,0,,"),
])
def test_invalid_bridge(old, new):
    with pytest.raises(ValueError):
        parse_management(BRIDGE.replace(old, new), None)


@pytest.mark.parametrize("old,new", [
    (b"ibs_state", b"cbs"), (b"cbs", b"pis"), (b"cbs", b"iss"), (b"POTENTIAL", b"UNKNOWN"),
    (b"POTENTIAL,,", b"POTENTIAL,5,"),
])
def test_invalid_cash(old, new):
    with pytest.raises(ValueError):
        parse_management(None, CASH.replace(old, new))


def test_adjustments_bounded_by_source(fiscal_simulation):
    with pytest.raises(ValueError, match="postergado"):
        _calculate(fiscal_simulation, cash=CASH.replace(b"200,500", b"200,4887.01"))
    with pytest.raises(ValueError, match="bruto"):
        _calculate(fiscal_simulation, bridge=BRIDGE.replace(b"69504", b"15203.99"))


def test_overflow_of_result_even_with_valid_individual_amounts(fiscal_simulation):
    expenses = BRIDGE.replace(b"7500,7500", b"9999999999999999999999.99,7500")
    expenses = expenses.replace(b"12500,12500", b"150000,12500")
    with pytest.raises(ValueError, match="faixa monetária"):
        _calculate(fiscal_simulation, bridge=expenses)


def test_test_year_does_not_infer_appropriation_from_relief(fiscal_batch, fiscal_config):
    fiscal_config["scenarios"][0]["test_relief"] = True
    simulation = simulate(fiscal_batch, fiscal_config)
    groups, rows = _calculate(simulation, year=2026, bridge=BRIDGE.replace(b"2033", b"2026"), cash=None)
    assert rows["cbs"]["payment_need"] == 0
    assert rows["cbs"]["closing_credit"] is None
    assert rows["cbs"]["cash_reason"] == "OPENING_MISSING"
    assert groups["COSTS"]["bridge_reason"] == "TEST_YEAR_NET_REQUIRED"
    assert groups["RESULT"]["projected_result"] is None
