"""Indicadores de um cenário publicado, sem recalcular a tributação."""

from collections import defaultdict
from decimal import Decimal, localcontext
import json
from operator import itemgetter

from .rtc_rules import COMPONENTS, ZERO, fiscal_amount, money
from .simulation import LEGACY, PERSONAL_USE, SIMPLES_OUTSIDE_TEST, canonical_json
from .simulation_delta import MONEY
from .transition import is_test_2027


TAX_SCHEMA = (
    f"active_revenue {MONEY}, active_purchases {MONEY}, rtc_revenue_base {MONEY}, "
    f"rtc_debit {MONEY}, rtc_net_potential {MONEY}, "
    "potential_coverage_status STRING, potential_coverage_reasons STRING"
)
_CASE = itemgetter("simulation_run_id", "scenario_year", "simple_share")
_OPERATION = itemgetter("operation_status", "direction", "service_value", "supplier_option")
_CREDITS = ("regular_credit_potential", "credit_potential", "credit_appropriable")
_VALUES = ("base", "debit", *_CREDITS, "regular_base", "simple_base")


def _check_money(row, fields):
    for field in fields:
        value = row[field]
        if value is not None and (
            not isinstance(value, Decimal)
            or not value.is_finite()
            or value.copy_abs() >= Decimal("1e22")
            or value != money(value)
            or (field not in {"rtc_net", "rtc_net_potential"} and value < ZERO)
        ):
            raise ValueError(f"Valor monetário inválido em {field}.")


def _check_credit(row, assumptions):
    mode, reason = row["withholding_mode"], row["reason"]
    regular, potential, proof = (row[k] for k in _CREDITS)
    if row["debit"] is not None or mode not in {"REGULAR", "SIMPLES", "MIXED", "UNKNOWN"}:
        raise ValueError("Débito ou tratamento incompatível com compra.")
    if mode == "UNKNOWN":
        if any(row[k] is not None for k in _CREDITS):
            raise ValueError("Crédito sem tratamento de fornecedor.")
        return
    if None in (row["regular_base"], row["simple_base"]) or row["regular_base"] + row["simple_base"] != row["base"]:
        raise ValueError("Parcelas da compra divergem da base RTC.")
    if potential is not None and (
        reason not in (None, "APPROPRIATION_UNPROVEN") or regular is None
        or potential < regular or (mode == "REGULAR" and potential != regular)
    ):
        raise ValueError("Crédito potencial incompatível com a parcela regular ou a cobertura.")
    if mode in {"MIXED", "SIMPLES"} and potential is not None and (
        row["supplier_option"] != "3" or not assumptions.get("simple_credit_source")
        or row["component"] not in assumptions.get("simple_credit", {})
    ):
        raise ValueError("Parcela do Simples sem hipótese explícita por componente.")
    if proof is not None and (
        row["scenario_year"] != 2026 or row["supplier_option"] != "1" or row["observed_value"] is None
        or proof > row["observed_value"] or not assumptions.get("appropriation_source")
        or row["component"] not in assumptions.get("appropriation", {})
        or proof != Decimal(assumptions["appropriation"][row["component"]])
    ):
        raise ValueError("Apropriação sem evidência no componente.")


def _check_component(row, source, assumptions, test_only):
    if row["operation_status"] == "CANCELLED" or row["component"] in LEGACY:
        if any(row[k] is not None for k in _VALUES):
            raise ValueError("Valor RTC em cancelamento ou componente legado.")
        if row["operation_status"] == "CANCELLED" and (
            row["reason"] != "CANCELLED" or row["legacy_document_projected"] is not None
            or not source["event_source_sha256"]
        ):
            raise ValueError("Cancelamento sem evidência ou com projeção.")
        return

    purchase = row["direction"] == "PURCHASE"
    excluded = purchase and row["supplier_option"] == "3" and row["scenario_year"] == 2026
    mode, reason = row["withholding_mode"], row["reason"]
    if test_only:
        expected = {"credit_potential": ZERO, "credit_appropriable": ZERO} if purchase else {"debit": ZERO}
        if (mode != "TEST_ONLY_2027" or row["value_origin"] != mode or reason is not None
                or any(row[k] != expected.get(k) for k in (*_VALUES, "effective_rate", "regular_fraction"))):
            raise ValueError("Destaque de teste não gera débito, base tributável ou crédito em 2027.")
        return
    if mode == "TEST_ONLY_2027" or row["value_origin"] == "TEST_ONLY_2027":
        raise ValueError("Destaque de teste fora da vigência de 2027.")
    if excluded or reason == SIMPLES_OUTSIDE_TEST or mode == "EXCLUDED_2026":
        if not (
            excluded and reason == SIMPLES_OUTSIDE_TEST and mode == "EXCLUDED_2026"
            and row["credit_potential"] == row["credit_appropriable"] == row["regular_fraction"] == ZERO
            and all(row[k] is None for k in ("debit", "base", "regular_credit_potential", "regular_base", "simple_base"))
        ):
            raise ValueError("Exclusão do Simples sem fundamento no ano-teste.")
        return

    if row["base"] is None:
        if not reason or any(row[k] is not None for k in _VALUES):
            raise ValueError("Operação sem base com valores RTC ou sem motivo.")
        return
    if not all(source[k] for k in ("service_code", "nbs", "cindop", "classification", "rule_source")):
        raise ValueError("Base RTC sem rastreabilidade da classificação.")
    # Uma troca de valores entre CBS e IBS pode preservar o total e alterar o caixa.
    rate = row["effective_rate"]
    if not isinstance(rate, Decimal) or not rate.is_finite():
        raise ValueError("Alíquota efetiva indisponível para conciliação.")
    if not purchase and row["debit"] != fiscal_amount(row["base"], rate)[2]:
        raise ValueError("Débito divergente da base e alíquota publicadas.")
    if purchase and row["regular_credit_potential"] is not None and (
        row["regular_base"] is None or row["regular_credit_potential"] != fiscal_amount(row["regular_base"], rate)[2]
    ):
        raise ValueError("Crédito divergente da base regular e alíquota publicadas.")
    if purchase:
        _check_credit(row, assumptions)
    elif any(row[k] is not None for k in _CREDITS) or mode != "REGULAR" or reason:
        raise ValueError("Tratamento incompatível com receita tributada.")


def _operations(summary, detail, trace):
    """Uma trilha e exatamente seis componentes por documento, inclusive cancelado."""
    case = _CASE(summary)
    run, year, share = case
    if (
        not run or year not in (2026, 2027, 2029, 2033) or not isinstance(share, Decimal)
        or not share.is_finite() or not ZERO <= share <= 1 or share.as_tuple().exponent < -6
    ):
        raise ValueError("Chave de cenário inválida.")
    test_only = is_test_2027(summary)
    sources = {r["nfse_key"]: r for r in trace}
    if len(sources) != len(trace) or any(
        not key or not r["source_sha256"] or _CASE(r) != case for key, r in sources.items()
    ):
        raise ValueError("Trilha duplicada, sem origem ou de outro cenário.")
    groups = defaultdict(dict)
    for row in detail:
        key, component = row["nfse_key"], row["component"]
        if key not in sources or _CASE(row) != case or component in groups[key]:
            raise ValueError("Componente duplicado, sem trilha ou de outro cenário.")
        _check_money(row, ("service_value", "observed_value", "legacy_document_projected", *_VALUES))
        groups[key][component] = row
    if groups.keys() != sources.keys():
        raise ValueError("Trilha sem detalhe fiscal.")
    active = []
    for key, rows in groups.items():
        if rows.keys() != set(COMPONENTS + LEGACY):
            raise ValueError("Conjunto de componentes fiscais incompleto ou inesperado.")
        op = rows["cbs"]
        status, direction, value, _ = _OPERATION(op)
        if (
            status not in {"ACTIVE", "CANCELLED"} or direction not in {"REVENUE", "PURCHASE"}
            or value is None or any(_OPERATION(r) != _OPERATION(op) for r in rows.values())
            or any(rows[k]["base"] != op["base"] for k in COMPONENTS)
        ):
            raise ValueError("Atributos ou bases divergentes na mesma operação.")
        origin = json.loads(sources[key]["assumptions_json"])
        if year == 2027 and (origin.get("scenario_date") != summary["scenario_date"]
                             or origin.get("tax_phase") != summary["tax_phase"]):
            raise ValueError("Vigência da trilha diverge da projeção de 2027.")
        assumptions = origin["operation"]
        for row in rows.values():
            if (direction == "PURCHASE" and status == "ACTIVE" and row["component"] in COMPONENTS
                    and not test_only and row["withholding_mode"] != "EXCLUDED_2026"):
                personal = origin.get("indFinal") == "1"
                if personal and any(row[k] is not None for k in _CREDITS):
                    raise ValueError("Crédito incompatível com indFinal=1.")
                if (row["base"] is not None and row["withholding_mode"] != "UNKNOWN"
                        and personal != (row["reason"] == PERSONAL_USE)):
                    raise ValueError("Motivo de elegibilidade diverge de indFinal.")
            _check_component(row, sources[key], assumptions, test_only)
        if status == "ACTIVE":
            active.append(op)
    if (len(active), len(groups) - len(active)) != (summary["active_operations"], summary["cancelled_operations"]):
        raise ValueError("Contagem de operações diverge do resumo.")
    return active


def _known(values):
    known = [v for v in values if v is not None]
    return sum(known, ZERO) if known else None


def _reconcile(summary, parts, detail):
    """A parcela regular isolada serve apenas à conferência do total conhecido."""
    reasons = json.loads(summary["coverage_reasons_json"])
    if not isinstance(reasons, list) or not all(isinstance(r, str) and r for r in reasons):
        raise ValueError("Motivos de cobertura fiscal inválidos.")
    warnings = set(reasons)
    expected = {r["reason"] for r in parts if r["reason"] not in (None, SIMPLES_OUTSIDE_TEST)}
    if not parts:
        expected.add("NO_ACTIVE_OPERATIONS")
    if summary["scenario_year"] == 2026 and summary["test_relief_assumed"] is None:
        expected.add("TEST_RELIEF_UNCONFIRMED")
    iss = [
        r["legacy_document_projected"] for r in detail
        if r["component"] == "iss" and r["operation_status"] == "ACTIVE" and r["direction"] == "REVENUE"
    ]
    projected_iss = None if None in iss else sum(iss, ZERO)
    if None in (summary["legacy_pis_projected"], summary["legacy_cofins_projected"], projected_iss):
        expected.add("LEGACY_BASELINE_INCOMPLETE")
    if (
        not expected <= warnings or reasons != sorted(warnings)
        or summary["coverage_status"] != ("PARTIAL" if warnings else "DETERMINED")
    ):
        raise ValueError("Cobertura fiscal divergente do detalhe.")
    debit = _known(r["debit"] for r in parts)
    credit = _known(r["credit_appropriable"] for r in parts)
    potential = _known(
        r["credit_potential"] if r["credit_potential"] is not None else r["regular_credit_potential"]
        for r in parts if r["direction"] == "PURCHASE"
    )
    legacy = summary["scenario_year"] == 2026 or is_test_2027(summary)
    totals = {
        "legacy_pis_projected": summary["legacy_pis_observed"] if legacy else ZERO,
        "legacy_cofins_projected": summary["legacy_cofins_observed"] if legacy else ZERO,
        "legacy_iss_projected": projected_iss,
        "rtc_debit_known": debit,
        "rtc_credit_appropriable_known": credit,
        "rtc_credit_potential_known": potential,
        "rtc_net": None if warnings or debit is None else debit - (credit or ZERO),
    }
    _check_money(summary, totals)
    for field, value in totals.items():
        if summary[field] != value:
            raise ValueError(f"Resumo fiscal divergente do detalhe em {field}.")
    # Diagnósticos remanescentes pertencem ao lote e afetam também o potencial.
    return warnings - expected


def _gaps(parts, direction, field, reason):
    missing = [r for r in parts if r["direction"] == direction and r[field] is None]
    if not missing:
        return set()
    return {reason} | {r["reason"] for r in missing if r["reason"]}


def tax_indicators(summary: dict, detail: list[dict], trace: list[dict]) -> dict:
    """Concilia um único cenário. Cargas usam receita documental ou base RTC positiva."""
    try:
        with localcontext(prec=48):
            active = _operations(summary, detail, trace)
            parts = [r for r in detail if r["operation_status"] == "ACTIVE" and r["component"] in COMPONENTS]
            issues = _reconcile(summary, parts, detail)
            revenue = [op for op in active if op["direction"] == "REVENUE"]
            purchases = [op for op in active if op["direction"] == "PURCHASE"]
            if not revenue:
                issues.add("NO_ACTIVE_REVENUE" if active else "NO_ACTIVE_OPERATIONS")
            issues.update(_gaps(parts, "REVENUE", "debit", "INCOMPLETE_DEBIT"))
            debit = None if issues else summary["rtc_debit_known"]
            base = None if issues or is_test_2027(summary) else sum((op["base"] for op in revenue), ZERO)
            issues.update(_gaps(parts, "PURCHASE", "credit_potential", "INCOMPLETE_CREDIT"))
            net = None
            if not issues:
                credit = sum((r["credit_potential"] for r in parts if r["direction"] == "PURCHASE"), ZERO)
                net = debit - credit
            values = {
                "active_revenue": sum((op["service_value"] for op in revenue), ZERO),
                "active_purchases": sum((op["service_value"] for op in purchases), ZERO),
                "rtc_revenue_base": base,
                "rtc_debit": debit,
                "rtc_net_potential": net,
            }
            _check_money(values, values)
            return values | {
                "potential_coverage_status": "PARTIAL" if issues else "DETERMINED",
                "potential_coverage_reasons": canonical_json(sorted(issues)),
            }
    except KeyError as error:
        raise ValueError(f"Campo fiscal ausente: {error.args[0]}.") from error
