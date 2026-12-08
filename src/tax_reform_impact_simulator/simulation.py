"""Simulação determinística de um lote fiscal publicado."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext
from hashlib import sha256
from importlib.metadata import version
from importlib.resources import files
import json

from .rtc_rules import COMPONENTS, ZERO, Rule, fiscal_amount, money, price_base, resolve_rule
from .simulation_input import FiscalBatch, FiscalOperation, amount


MOTOR_VERSION = version("tax-reform-impact-simulator")
CONTRACT_VERSION = 1
LEGACY = ("pis", "cofins", "iss")
SUPPORTED_OPERATIONS = {"100501", "100301"}


def canonical_json(data) -> str:
    def encode(item):
        if isinstance(item, Decimal):
            return format(item, "f")
        if isinstance(item, date):
            return item.isoformat()
        raise TypeError(f"Valor não serializável: {type(item).__name__}")

    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=encode)


@dataclass(frozen=True)
class Simulation:
    run: dict
    detail: tuple[dict, ...]
    summary: tuple[dict, ...]
    trace: tuple[dict, ...]

    @property
    def run_id(self) -> str:
        return self.run["simulation_run_id"]


def _number(value, *, maximum: Decimal):
    result = amount(value)
    if result is None or result < ZERO or result > maximum:
        raise ValueError(f"Valor fora da faixa de 0 a {maximum}.")
    return result


def _assumptions(config):
    """Valida o contrato antes de criar a identidade ou escrever tabelas."""
    if config.get("version") != 1 or not config.get("source"):
        raise ValueError("Informe versão 1 e a origem das premissas.")
    shares = tuple(sorted({_number(v, maximum=Decimal(1)) for v in config["simple_shares"]}))
    if not shares or any(share.as_tuple().exponent < -6 for share in shares):
        raise ValueError("Informe hipóteses para as compras elegíveis com até seis casas decimais.")
    scenarios = {}
    for item in config["scenarios"]:
        day = date.fromisoformat(item["date"])
        policy = item["price_policy"]
        if day.year not in {2026, 2029, 2033}:
            raise ValueError("A versão inicial suporta cenários em 2026, 2029 e 2033.")
        if policy not in {"DOCUMENT_2026", "NET_PRICE", "GROSS_LESS_LEGACY"} or (policy == "DOCUMENT_2026" and day.year != 2026):
            raise ValueError("Política de base incompatível com o cenário.")
        rates = {key: _number(item["rates"][key], maximum=Decimal(100)) for key in COMPONENTS}
        if any(rate.as_tuple().exponent < -6 for rate in rates.values()):
            raise ValueError("Informe as alíquotas com até seis casas decimais.")
        if day.year == 2026 and rates != {"cbs": Decimal(".9"), "ibs_state": Decimal(".1"), "ibs_municipal": ZERO}:
            raise ValueError("Alíquotas do cenário 2026 devem representar o ano-teste regular.")
        if not item.get("rate_source") or day.year in scenarios:
            raise ValueError("Cada ano deve ter um cenário único e origem para as alíquotas.")
        if item.get("regular_credit_assumed") is not None and not isinstance(item["regular_credit_assumed"], bool):
            raise ValueError("A hipótese de crédito regular deve ser booleana.")
        iss_factor = _number(item["legacy_iss_factor"], maximum=Decimal(1))
        if (day.year == 2026 and iss_factor != 1) or (day.year == 2033 and iss_factor != 0):
            raise ValueError("Fator de ISS incompatível com o período.")
        relief = item.get("test_relief")
        if relief is not None and (not isinstance(relief, bool) or day.year != 2026):
            raise ValueError("A hipótese de dispensa é exclusiva do ano-teste.")
        operations = {}
        for key, values in item.get("operations", {}).items():
            operations[key] = dict(values)
            if {"cindop", "locality"} & values.keys() and not values.get("source"):
                raise ValueError("A complementação de classificação ou município exige origem.")
            for field in ("net_price", "discount", "iss", "pis", "cofins"):
                if field in values:
                    operations[key][field] = _number(values[field], maximum=Decimal("9999999999999999999999.99"))
            if values.get("simple_credit") and not values.get("simple_credit_source"):
                raise ValueError("Indique a origem para a hipótese de crédito do Simples.")
            if values.get("appropriation") and (day.year != 2026 or not values.get("appropriation_source")):
                raise ValueError("A apropriação observada exige evidência e competência de 2026.")
        treatments = item.get("suppliers", {})
        for treatment in treatments.values():
            if set(treatment["components"]) != set(COMPONENTS) or not treatment.get("source"):
                raise ValueError("A hipótese de fornecedor precisa identificar a fonte e os três componentes.")
            if not isinstance(treatment.get("eligible"), bool):
                raise ValueError("Informe a elegibilidade do fornecedor.")
            if any(mode not in {"REGULAR", "SIMPLES", "UNKNOWN"} for mode in treatment["components"].values()):
                raise ValueError("Recolhimento inválido para o fornecedor.")
        scenarios[day.year] = dict(item, date=day, rates=rates, operations=operations, legacy_iss_factor=iss_factor)
    if not scenarios:
        raise ValueError("Informe ao menos um cenário.")
    return tuple(scenarios[k] for k in sorted(scenarios)), shares


def _catalog():
    payload = files(__package__).joinpath("data/rtc_rules_v1.json").read_bytes()
    data = json.loads(payload)
    digest = sha256(payload).hexdigest()
    rules = tuple(Rule(
        **(row | {
            "valid_from": date.fromisoformat(row["valid_from"]),
            "valid_to": date.fromisoformat(row["valid_to"]) if row["valid_to"] else None,
            "reductions": tuple(Decimal(value) for value in row["reductions"]),
        }),
        source=data["references"][-1],
    ) for row in data["rules"])
    return data["version"], digest, rules


def _basis(op, scenario, supplement):
    year, policy = scenario["date"].year, scenario["price_policy"]
    price = supplement.get("net_price") if policy == "NET_PRICE" else op.service_value
    if price is None:
        return None
    if policy == "GROSS_LESS_LEGACY":
        # Tributos de uma competência anterior não são valores observados no ano projetado.
        iss = supplement.get("iss", op.iss if year == 2026 else None)
    else:
        iss = None
    return price_base(
        policy=policy, year=year, service_value=price, discount=supplement.get("discount", op.discount),
        iss=iss, pis=supplement.get("pis", op.pis), cofins=supplement.get("cofins", op.cofins),
        document_base=op.rtc_base,
    )


def _credit(op, scenario, component, index, base, rule, share, assumptions):
    treatment = scenario["suppliers"].get(op.supplier_id) if "suppliers" in scenario else None
    if op.simple_option == "1":
        mode, fraction_regular = "REGULAR", Decimal(1)
    elif op.simple_option == "3" and scenario["date"].year == 2026:
        return "EXCLUDED_2026", ZERO, None, None, "SIMPLES_OUTSIDE_TEST"
    elif op.simple_option == "3" and treatment:
        mode = treatment["components"][component]
        fraction_regular = Decimal(1) if mode == "REGULAR" else ZERO
        if mode == "SIMPLES" and treatment["eligible"]:
            fraction_regular = 1 - share
    else:
        return "UNKNOWN", None, None, None, "SUPPLIER_TREATMENT_UNKNOWN"
    if mode == "UNKNOWN":
        return mode, None, None, None, "SUPPLIER_TREATMENT_UNKNOWN"
    potential_regular = ZERO
    if fraction_regular:
        if scenario.get("regular_credit_assumed") is not True:
            return mode, fraction_regular, None, None, "REGULAR_CREDIT_ASSUMPTION_MISSING"
        potential_regular = fiscal_amount(base * fraction_regular, scenario["rates"][component], rule.reductions[index])[2]
    # O restante do grupo elegível depende de evidência específica do Simples.
    simple_credit = assumptions.get("simple_credit", {}).get(component)
    if fraction_regular < 1 and simple_credit is None:
        return "MIXED" if fraction_regular else mode, fraction_regular, potential_regular, None, "SIMPLES_CREDIT_UNKNOWN"
    potential = potential_regular
    if fraction_regular < 1:
        potential += money(_number(simple_credit, maximum=base) * (1 - fraction_regular))
    effective_mode = "REGULAR" if fraction_regular == 1 else "MIXED" if fraction_regular else mode
    return effective_mode, fraction_regular, potential_regular, potential, "APPROPRIATION_UNPROVEN"


def _operation_details(op: FiscalOperation, scenario: dict, share: Decimal, rules, context: dict, competence: str):
    supplement = scenario["operations"].get(op.nfse_key, {})
    if any(getattr(op, field) and supplement.get(field, getattr(op, field)) != getattr(op, field)
           for field in ("cindop", "locality")):
        raise ValueError("O complemento diverge de uma classificação ou localidade declarada.")
    cancelled = op.status == "CANCELLED"
    rule, reason = resolve_rule(
        rules, on=scenario["date"], service_code=op.service_code, nbs=op.nbs,
        cindop=supplement.get("cindop", op.cindop), cst=op.cst, cclasstrib=op.cclasstrib,
    )
    if not cancelled and rule and (
        rule.cindop not in SUPPORTED_OPERATIONS or supplement.get("locality", op.locality) != "3550308"
    ):
        rule, reason = None, "LOCALITY_OR_OPERATION_UNSUPPORTED"
    base = None if cancelled or not rule else _basis(op, scenario, supplement)
    if base is None and not cancelled:
        reason = reason or "BASE_INSUFFICIENT"
    common = context | {
        "nfse_key": op.nfse_key, "direction": op.direction, "operation_status": op.status,
        "service_value": op.service_value, "base": None, "nominal_rate": None, "effective_rate": None,
        "debit": None, "regular_credit_potential": None, "credit_potential": None, "credit_appropriable": None,
        "withholding_mode": None, "regular_fraction": None, "regular_base": None, "simple_base": None,
        "supplier_option": op.simple_option, "legacy_document_projected": None,
    }
    values = []
    for i, component in enumerate(COMPONENTS):
        row = common | {"component": component, "observed_value": op.observed_rtc[i],
                        "nominal_rate": scenario["rates"][component], "reason": reason,
                        "value_origin": "SIMULATION_ASSUMPTION" if scenario["date"].year != 2026 else "TEST_YEAR"}
        if cancelled:
            row["reason"] = "CANCELLED"
        elif base is not None:
            rounded_base, rate, value = fiscal_amount(base, scenario["rates"][component], rule.reductions[i])
            row.update(base=rounded_base, effective_rate=rate)
            if op.direction == "REVENUE":
                row.update(debit=value, withholding_mode="REGULAR")
            else:
                mode, fraction, regular, potential, coverage = _credit(op, scenario, component, i, base, rule, share, supplement)
                row.update(withholding_mode=mode, regular_fraction=fraction, regular_credit_potential=regular,
                           credit_potential=potential, reason=coverage)
                if fraction is not None and mode in {"REGULAR", "SIMPLES", "MIXED"}:
                    regular_base = money(rounded_base * fraction)
                    row.update(regular_base=regular_base, simple_base=rounded_base - regular_base)
                proof = supplement.get("appropriation", {}).get(component)
                if proof is not None:
                    if mode != "REGULAR" or scenario["date"].isoformat()[:7] != competence or op.observed_rtc[i] is None:
                        raise ValueError("Apropriação fora da competência ou sem valor documental.")
                    row.update(credit_appropriable=money(_number(proof, maximum=op.observed_rtc[i])), reason=None)
        values.append(row)

    year = scenario["date"].year
    for component, original in zip(LEGACY, (op.pis, op.cofins, op.iss), strict=True):
        factor = scenario["legacy_iss_factor"] if component == "iss" else Decimal(year == 2026)
        supplied = scenario["price_policy"] == "GROSS_LESS_LEGACY" and bool(factor)
        if supplied and component == "iss" and year == 2029:
            # A composição do preço e a projeção usam o mesmo ISS explícito.
            projected = None if component not in supplement else money(supplement[component])
        else:
            value = supplement.get(component, original) if supplied else original
            projected = None if factor and value is None else money(value * factor) if factor else ZERO
        values.append(common | {
            "component": component, "observed_value": original,
            "legacy_document_projected": None if cancelled else projected,
            "reason": "CANCELLED" if cancelled else ("LEGACY_VALUE_MISSING" if projected is None else None),
            "value_origin": "DOCUMENT" if year == 2026 and not (supplied and component in supplement)
            else "SIMULATION_ASSUMPTION",
        })
    trace = context | {
        "nfse_key": op.nfse_key, "source_sha256": op.source_sha256, "efd_record_id": op.efd_record_id,
        "event_source_sha256": op.event_source_sha256, "service_code": op.service_code, "nbs": op.nbs,
        "cindop": rule.cindop if rule else op.cindop,
        "classification": rule.cclasstrib if rule else op.cclasstrib, "rule_source": rule.source if rule else None,
        "assumptions_json": canonical_json({
            "operation": supplement, "supplier": scenario.get("suppliers", {}).get(op.supplier_id),
            "price_policy": scenario["price_policy"], "rate_source": scenario["rate_source"],
            "source": scenario.get("source"),
        }),
    }
    return values, trace


def _known(rows, field):
    values = [row[field] for row in rows if row[field] is not None]
    return sum(values, ZERO) if values else None


def _summary(batch, scenario, context, rows):
    active = [row for row in rows if row["operation_status"] == "ACTIVE"]
    issues = set(batch.issues) - {"SERIE_DPS_XSD_20260209"}
    coverage_warnings = issues | {
        row["reason"] for row in active if row["reason"]
    }
    if not active:
        coverage_warnings.add("NO_ACTIVE_OPERATIONS")
    legacy_2026 = (batch.legacy_pis, batch.legacy_cofins) if scenario["date"].year == 2026 else (ZERO, ZERO)
    iss_factor = scenario["legacy_iss_factor"]
    if scenario["price_policy"] == "GROSS_LESS_LEGACY" and iss_factor:
        projected = [row["legacy_document_projected"] for row in active
                     if row["component"] == "iss" and row["direction"] == "REVENUE"]
        iss = sum(projected, ZERO) if projected and None not in projected else None
    else:
        iss = ZERO if not iss_factor else None if batch.legacy_iss is None else money(batch.legacy_iss * iss_factor)
    if None in (*legacy_2026, iss):
        coverage_warnings.add("LEGACY_BASELINE_INCOMPLETE")
    if scenario["date"].year == 2026 and scenario.get("test_relief") is None:
        coverage_warnings.add("TEST_RELIEF_UNCONFIRMED")
    unsafe_totals = bool(coverage_warnings)
    parts = [row for row in active if row["component"] in COMPONENTS]
    potential = [
        row["credit_potential"] if row["credit_potential"] is not None else row["regular_credit_potential"]
        for row in parts if row["direction"] == "PURCHASE"
    ]
    known_potential = [value for value in potential if value is not None]
    known_debit = _known(parts, "debit")
    known_credit = _known(parts, "credit_appropriable")
    return context | {
        "active_operations": len({row["nfse_key"] for row in active}),
        "cancelled_operations": len({row["nfse_key"] for row in rows if row["operation_status"] == "CANCELLED"}),
        "coverage_status": "PARTIAL" if unsafe_totals else "DETERMINED",
        "coverage_reasons_json": canonical_json(sorted(coverage_warnings)),
        "legacy_pis_observed": batch.legacy_pis, "legacy_cofins_observed": batch.legacy_cofins,
        "legacy_iss_observed": batch.legacy_iss, "legacy_pis_projected": legacy_2026[0],
        "legacy_cofins_projected": legacy_2026[1], "legacy_iss_projected": iss,
        "rtc_debit_known": known_debit,
        "rtc_credit_potential_known": sum(known_potential, ZERO) if known_potential else None,
        "rtc_credit_appropriable_known": known_credit,
        "rtc_net": None if unsafe_totals or known_debit is None else known_debit - (known_credit or ZERO),
        "test_relief_assumed": scenario.get("test_relief"),
    }


def simulate(batch: FiscalBatch, config: Mapping) -> Simulation:
    if batch.efd_regime not in {"1", "2", "3"}:
        raise ValueError("Regime 0110 ausente ou fora do recorte da simulação.")
    if any(op.direction not in {"REVENUE", "PURCHASE"} or op.status not in {"ACTIVE", "CANCELLED"} for op in batch.operations):
        raise ValueError("A Silver contém direção ou situação fora do contrato.")
    if any(op.direction == "REVENUE" and op.status == "ACTIVE" and op.simple_option != "1" for op in batch.operations):
        raise ValueError("O recorte exige empresa analisada no regime regular.")
    scenarios, shares = _assumptions(config)
    if any(scenario["price_policy"] == "DOCUMENT_2026" and scenario["date"].isoformat()[:7] != batch.competence
           for scenario in scenarios):
        raise ValueError("A base documental de 2026 deve pertencer à competência simulada.")
    catalog, catalog_hash, rules = _catalog()
    assumptions = canonical_json({"scenarios": scenarios, "shares": shares, "source": config["source"]})
    identity = {
        "batch_id": batch.batch_id, "batch_fingerprint": batch.batch_fingerprint, "version": MOTOR_VERSION,
        "contract_version": CONTRACT_VERSION, "catalog_sha256": catalog_hash, "assumptions_json": assumptions,
    }
    run_id = sha256(canonical_json(identity).encode()).hexdigest()
    run = identity | {"simulation_run_id": run_id, "company_cnpj": batch.company_cnpj,
                      "competence": batch.competence, "efd_regime": batch.efd_regime, "catalog_version": catalog}
    details, summaries, traces = [], [], []
    with localcontext() as context:
        context.prec = 48
        for scenario in scenarios:
            for share in shares:
                key = {"simulation_run_id": run_id, "scenario_year": scenario["date"].year, "simple_share": share}
                case_rows = []
                for op in sorted(batch.operations, key=lambda operation: operation.nfse_key):
                    detail, trace = _operation_details(op, scenario, share, rules, key, batch.competence)
                    case_rows.extend(detail)
                    traces.append(trace)
                details.extend(case_rows)
                summaries.append(_summary(batch, scenario, key, case_rows))
    return Simulation(run, tuple(details), tuple(summaries), tuple(traces))
