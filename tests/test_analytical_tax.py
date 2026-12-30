from dataclasses import replace
from decimal import Decimal as D
import json

import pytest

from tax_reform_impact_simulator.analytical_tax import tax_indicators
from tax_reform_impact_simulator.analytics import digest
from tax_reform_impact_simulator.simulation import simulate


SIMPLES = "35503082244444444000191000000000200226011234567892"
REGULAR = "35503082233333333000191000000000200126011234567899"
SUPPORT = "35503082299999999000191000000000100226011234567894"


def _case(simulation, year=2033, share="0"):
    def subset(rows):
        return [r.copy() for r in rows if (r["scenario_year"], r["simple_share"]) == (year, D(share))]

    summary, = subset(simulation.summary)
    return summary, subset(simulation.detail), subset(simulation.trace)


def test_historical_identity(monkeypatch, request):
    monkeypatch.setattr("tax_reform_impact_simulator.normalization.PARSER_VERSION", "0.2.0.dev2")
    fiscal_simulation = request.getfixturevalue("fiscal_simulation")
    identity = {k: fiscal_simulation.run[k] for k in (
        "batch_id", "batch_fingerprint", "version", "contract_version", "catalog_sha256", "assumptions_json"
    )}
    previous = digest(identity | {"version": "0.3.0.dev2"})
    assert previous == "0d588c13615ee74c14f7a5b7c43e6d9fd2be4589aaa273c8111ed3218b367dd5"
    assert previous != fiscal_simulation.run_id == digest(identity)


def test_potential_per_scenario_and_distinct_document_denominators(fiscal_simulation):
    # Componentes em centavos. O débito do ano-teste inclui o arredondamento por nota.
    for year, debit, known, net in (
        (2026, "1317.74", ("343", "343", "343"), "974.74"),
        (2029, "14363.47", ("5918.70", "4828.70", "3738.70"), "8444.77"),
        (2033, "36897", ("15204", "12404", "9604"), "21693"),
    ):
        for share, credit in zip(("0", "0.5", "1"), known, strict=True):
            summary, rows, trace = _case(fiscal_simulation, year, share)
            result = tax_indicators(summary, rows[::-1], trace)
            complete = year == 2026 or share == "0"
            assert summary["rtc_net"] is None and "rtc_net" not in result
            assert summary["rtc_credit_potential_known"] == D(credit)
            assert result == {
                "active_revenue": D("150000"),
                "active_purchases": D("60000"),
                "rtc_revenue_base": D("131775"),
                "rtc_debit": D(debit),
                "rtc_net_potential": D(net) if complete else None,
                "potential_coverage_status": "DETERMINED" if complete else "PARTIAL",
                "potential_coverage_reasons": "[]" if complete else '["INCOMPLETE_CREDIT","SIMPLES_CREDIT_UNKNOWN"]',
            }


def test_appropriable_and_potential_are_independent(fiscal_batch, fiscal_config):
    fiscal_config["scenarios"][0].update(test_relief=False, operations={REGULAR: {
        "appropriation": {"cbs": "100", "ibs_state": "10", "ibs_municipal": "0"},
        "appropriation_source": "Comprovação sintética de janeiro.",
    }})
    for assumed, expected in ((True, D("974.74")), (False, None)):
        fiscal_config["scenarios"][0]["regular_credit_assumed"] = assumed
        case = _case(simulate(fiscal_batch, fiscal_config), 2026)
        result = tax_indicators(*case)
        assert case[0]["rtc_net"] == D("1207.74")
        assert result["rtc_net_potential"] == expected
        if not assumed:
            assert result["potential_coverage_reasons"] == '["INCOMPLETE_CREDIT"]'


def test_simples_requires_all_components_even_with_known_regular_share(fiscal_batch, fiscal_config):
    credit = {"cbs": "150", "ibs_state": "0"}
    fiscal_config["scenarios"][2]["operations"][SIMPLES].update(
        simple_credit=credit, simple_credit_source="Hipótese sintética por componente."
    )
    partial = tax_indicators(*_case(simulate(fiscal_batch, fiscal_config), 2033, ".5"))
    assert partial["rtc_net_potential"] is None
    credit["ibs_municipal"] = "0"
    case = _case(simulate(fiscal_batch, fiscal_config), 2033, ".5")
    complete = tax_indicators(*case)
    assert complete["rtc_net_potential"] == D("36897") - D("9604") - D("2800") - D("75")
    source = next(r for r in case[2] if r["nfse_key"] == SIMPLES)
    source["assumptions_json"] = '{"operation":{}}'
    with pytest.raises(ValueError, match="Simples sem hipótese"):
        tax_indicators(*case)


def test_credit_balance_and_explicit_zero_revenue_base(fiscal_batch, fiscal_config):
    operations = fiscal_config["scenarios"][2]["operations"]
    for op in fiscal_batch.operations:
        if op.direction == "REVENUE" and op.status == "ACTIVE":
            operations[op.nfse_key]["net_price"] = "0"
    result = tax_indicators(*_case(simulate(fiscal_batch, fiscal_config)))
    assert result["rtc_revenue_base"] == result["rtc_debit"] == D(0)
    assert result["active_revenue"] == D("150000")
    assert result["rtc_net_potential"] == D("-15204")


def test_missing_revenue_price_and_ambiguous_purchase_block_only_applicable_totals(fiscal_batch, fiscal_config):
    assumptions = fiscal_config["scenarios"][2]["operations"]
    del assumptions[SIMPLES]["cindop"]
    result = tax_indicators(*_case(simulate(fiscal_batch, fiscal_config)))
    assert result["rtc_debit"] == D("36897")
    assert result["rtc_net_potential"] is None
    assert result["potential_coverage_reasons"] == '["CLASSIFICATION_AMBIGUOUS","INCOMPLETE_CREDIT"]'
    del assumptions[SUPPORT]["net_price"]
    case = _case(simulate(fiscal_batch, fiscal_config))
    result = tax_indicators(*case)
    assert result["active_revenue"] == D("150000")
    assert result["rtc_revenue_base"] is result["rtc_debit"] is result["rtc_net_potential"] is None
    assert json.loads(result["potential_coverage_reasons"]) == [
        "BASE_INSUFFICIENT", "CLASSIFICATION_AMBIGUOUS", "INCOMPLETE_CREDIT", "INCOMPLETE_DEBIT",
    ]
    next(r for r in case[1] if r["nfse_key"] == SUPPORT and r["component"] == "cbs")["debit"] = D(0)
    with pytest.raises(ValueError, match="sem base"):
        tax_indicators(*case)


def test_outside_scope_is_conservative_but_missing_legacy_does_not_hide_rtc(fiscal_batch, fiscal_config):
    batch = replace(fiscal_batch, legacy_pis=None)
    assert tax_indicators(*_case(simulate(batch, fiscal_config), 2026))["rtc_net_potential"] == D("974.74")
    batch = replace(batch, issues=batch.issues + ("EFD_MOVEMENT_OUTSIDE_SCOPE",))
    result = tax_indicators(*_case(simulate(batch, fiscal_config), 2026))
    assert result["potential_coverage_reasons"] == '["EFD_MOVEMENT_OUTSIDE_SCOPE"]'
    assert result["rtc_debit"] is result["rtc_net_potential"] is None


def test_balanced_transfer_between_components_is_not_a_valid_total(fiscal_simulation):
    summary, rows, trace = _case(fiscal_simulation, 2033)
    support = {row["component"]: row for row in rows if row["nfse_key"] == SUPPORT}
    support["cbs"]["debit"] -= D("10")
    support["ibs_state"]["debit"] += D("10")
    with pytest.raises(ValueError, match="Débito divergente"):
        tax_indicators(summary, rows, trace)


def test_unknown_supplier_treatment_only_blocks_net(fiscal_batch, fiscal_config):
    del fiscal_config["scenarios"][2]["suppliers"]
    result = tax_indicators(*_case(simulate(fiscal_batch, fiscal_config)))
    assert result["rtc_debit"] == D("36897")
    assert result["rtc_net_potential"] is None
    assert result["potential_coverage_reasons"] == '["INCOMPLETE_CREDIT","SUPPLIER_TREATMENT_UNKNOWN"]'


def test_no_active_revenue_or_purchases(fiscal_batch, fiscal_config):
    fiscal_config["scenarios"] = fiscal_config["scenarios"][:1]
    for direction, net in (("REVENUE", D("1317.74")), ("PURCHASE", None), (None, None)):
        ops = tuple(o for o in fiscal_batch.operations if o.direction == direction or o.status == "CANCELLED")
        batch = replace(fiscal_batch, operations=ops)
        result = tax_indicators(*_case(simulate(batch, fiscal_config), 2026))
        assert result["rtc_net_potential"] == net
        if not direction:
            assert result["potential_coverage_reasons"] == '["NO_ACTIVE_OPERATIONS"]'


@pytest.mark.parametrize("failure", [
    "duplicate", "missing", "trace_duplicate", "trace_missing", "missing_field", "orphan_trace",
])
def test_reject_incomplete_and_duplicate_data(fiscal_simulation, failure):
    summary, rows, trace = _case(fiscal_simulation, 2026)
    if failure == "duplicate":
        rows.append(rows[0])
    elif failure == "missing":
        rows.pop()
    elif failure == "trace_duplicate":
        trace.append(trace[0])
    elif failure == "trace_missing":
        trace.pop()
    elif failure == "missing_field":
        del rows[0]["credit_potential"]
    else:
        rows = [r for r in rows if r["nfse_key"] != SUPPORT]
    with pytest.raises(ValueError):
        tax_indicators(summary, rows, trace)


@pytest.mark.parametrize(("target", "field", "invalid"), [
    ("summary", "simple_share", D("1.01")),
    ("summary", "active_operations", 5),
    ("summary", "legacy_iss_projected", D("4351")),
    ("summary", "rtc_net", D(0)),
    ("summary", "coverage_reasons_json", "[]"),
    ("summary", "coverage_reasons_json", "{}"),
    ("source", "source_sha256", None),
    ("source", "classification", None),
    ("revenue", "simple_share", D(".5")),
    ("revenue", "direction", "PURCHASE"),
    ("revenue", "service_value", D("50001")),
    ("revenue", "base", D("43926")),
    ("revenue", "debit", D("395.321")),
    ("revenue", "debit", D("395.33")),
    ("revenue", "credit_potential", D(0)),
    ("purchase", "debit", D(0)),
    ("purchase", "credit_potential", 308.7),
    ("purchase", "regular_credit_potential", D("308.71")),
    ("purchase", "credit_appropriable", D("100")),
    ("purchase", "withholding_mode", "UNKNOWN"),
    ("purchase", "simple_base", D(".01")),
    ("cancelled", "debit", D(1)),
    ("cancelled", "reason", None),
    ("excluded", "reason", None),
])
def test_reject_inconsistent_data_instead_of_publishing(fiscal_simulation, target, field, invalid):
    summary, rows, trace = _case(fiscal_simulation, 2026)
    cbs = {r["nfse_key"]: r for r in rows if r["component"] == "cbs"}
    records = {
        "summary": summary,
        "source": next(r for r in trace if r["nfse_key"] == SUPPORT),
        "revenue": cbs[SUPPORT],
        "purchase": cbs[REGULAR],
        "excluded": cbs[SIMPLES],
        "cancelled": next(r for r in rows if r["operation_status"] == "CANCELLED"),
    }
    records[target][field] = invalid
    with pytest.raises(ValueError):
        tax_indicators(summary, rows, trace)
