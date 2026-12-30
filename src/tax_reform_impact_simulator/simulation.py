"""Simulação determinística de um lote fiscal publicado."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation, localcontext
from hashlib import sha256
from importlib.resources import files
import json

from .rtc_rules import COMPONENTS, ZERO, Rule, fiscal_amount, money, price_base, resolve_rule
from .simulation_input import FiscalBatch, FiscalOperation, amount
from .transition import phase


# Versão da última implementação que alterou o cálculo e a identidade fiscal.
MOTOR_VERSION = "0.7.0.dev2"
CONTRACT_VERSION = 1
LEGACY = ("pis", "cofins", "iss")
SUPPORTED_OPERATIONS = {"100501", "100301"}
MAX_OPERATION_VALUE = Decimal("9999999999999999999999.99")
SIMPLES_OUTSIDE_TEST = "SIMPLES_OUTSIDE_TEST"
PERSONAL_USE = "PERSONAL_USE_REVIEW_REQUIRED"
RATES_2027 = {"cbs": Decimal("10.4"), "ibs_state": Decimal(".05"), "ibs_municipal": Decimal(".05")}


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


def _component_amounts(values, field):
    supplied = values[field]
    if not isinstance(supplied, Mapping) or supplied.keys() - set(COMPONENTS):
        raise ValueError(f"{field} deve ser um mapeamento com componentes CBS, IBS estadual e IBS municipal.")
    try:
        amounts = {component: _number(value, maximum=MAX_OPERATION_VALUE) for component, value in supplied.items()}
    except (InvalidOperation, TypeError, ValueError) as error:
        raise ValueError(f"Valor inválido em {field}.") from error
    if any(amount != money(amount) for amount in amounts.values()):
        raise ValueError(f"{field} deve informar valores em centavos.")
    return amounts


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
        period = phase(day)
        if policy not in {"DOCUMENT_2026", "NET_PRICE", "GROSS_LESS_LEGACY"} or (policy == "DOCUMENT_2026" and day.year != 2026):
            raise ValueError("Política de base incompatível com o cenário.")
        rates = {key: _number(item["rates"][key], maximum=Decimal(100)) for key in COMPONENTS}
        if any(rate.as_tuple().exponent < -6 for rate in rates.values()):
            raise ValueError("Informe as alíquotas com até seis casas decimais.")
        if day.year == 2026 and rates != {"cbs": Decimal(".9"), "ibs_state": Decimal(".1"), "ibs_municipal": ZERO}:
            raise ValueError("Alíquotas do cenário 2026 devem representar o ano-teste regular.")
        if day.year == 2027 and rates != RATES_2027:
            raise ValueError("Informe as alíquotas padrão de 2027 já ajustadas para a transição.")
        if not item.get("rate_source") or day.year in scenarios:
            raise ValueError("Cada ano deve ter um cenário único e origem para as alíquotas.")
        if item.get("regular_credit_assumed") is not None and not isinstance(item["regular_credit_assumed"], bool):
            raise ValueError("A hipótese de crédito regular deve ser booleana.")
        iss_factor = _number(item["legacy_iss_factor"], maximum=Decimal(1))
        if (day.year in {2026, 2027} and iss_factor != 1) or (day.year == 2033 and iss_factor != 0):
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
                    operations[key][field] = _number(values[field], maximum=MAX_OPERATION_VALUE)
            for field in ("simple_credit", "appropriation"):
                if field in values:
                    operations[key][field] = _component_amounts(values, field)
            if period == "TEST_2027" and operations[key].get("simple_credit"):
                raise ValueError("O destaque de teste de 2027 não admite crédito do Simples.")
            if operations[key].get("simple_credit") and not values.get("simple_credit_source"):
                raise ValueError("Indique a origem para a hipótese de crédito do Simples.")
            if operations[key].get("appropriation") and (day.year != 2026 or not values.get("appropriation_source")):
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
        document_base=op.rtc_base, on=scenario["date"],
    )


def _regular_fraction(op, treatment, component, share):
    if op.simple_option == "1":
        return "REGULAR", Decimal(1)
    if op.simple_option == "3" and treatment:
        mode = treatment["components"][component]
        if mode == "REGULAR":
            return mode, Decimal(1)
        if mode == "SIMPLES":
            return mode, 1 - share if treatment["eligible"] else ZERO
    return "UNKNOWN", None


def _test_highlight(op, treatment, component, share, base, reason, rule, index):
    """Jan/fev de 2027. O destaque documental só compõe a trilha de origem."""
    if op.service_code == "010501":
        return {"status": "NOT_REQUIRED_UNTIL_MARCH"}
    _, fraction = _regular_fraction(op, treatment, component, share)
    if fraction is None:
        return {"status": "SUPPLIER_TREATMENT_UNKNOWN"}
    if not fraction:
        return {"status": SIMPLES_OUTSIDE_TEST}
    if base is None:
        return {"status": reason}
    published, rate, value = fiscal_amount(money(base) * fraction, RATES_2027[component], rule.reductions[index])
    return {"status": "TEST_ONLY_2027", "base": published, "effective_rate": rate, "amount": value}


def _credit(op, scenario, component, index, base, rule, share, assumptions, treatment):
    mode, fraction_regular = _regular_fraction(op, treatment, component, share)
    if mode == "UNKNOWN":
        return mode, None, None, None, None, "SUPPLIER_TREATMENT_UNKNOWN"
    regular_base = money(base * fraction_regular)
    effective_mode = "REGULAR" if fraction_regular == 1 else "MIXED" if fraction_regular else mode
    if op.ind_final == "1":
        return effective_mode, fraction_regular, regular_base, None, None, PERSONAL_USE
    potential_regular = ZERO
    if fraction_regular:
        if scenario.get("regular_credit_assumed") is not True:
            return effective_mode, fraction_regular, regular_base, None, None, "REGULAR_CREDIT_ASSUMPTION_MISSING"
        potential_regular = fiscal_amount(regular_base, scenario["rates"][component], rule.reductions[index])[2]
    # O restante do grupo elegível depende de evidência específica do Simples.
    simple_credit = assumptions.get("simple_credit", {}).get(component)
    if fraction_regular < 1 and simple_credit is None:
        return effective_mode, fraction_regular, regular_base, potential_regular, None, "SIMPLES_CREDIT_UNKNOWN"
    potential = potential_regular
    if fraction_regular < 1:
        potential += money(simple_credit * (1 - fraction_regular))
    return effective_mode, fraction_regular, regular_base, potential_regular, potential, "APPROPRIATION_UNPROVEN"


def _operation_details(op: FiscalOperation, scenario: dict, share: Decimal, rules, context: dict, competence: str):
    supplement = scenario["operations"].get(op.nfse_key, {})
    treatment = scenario.get("suppliers", {}).get(op.supplier_id)
    if any(getattr(op, field) and supplement.get(field, getattr(op, field)) != getattr(op, field)
           for field in ("cindop", "locality")):
        raise ValueError("O complemento diverge de uma classificação ou localidade declarada.")
    cancelled = op.status == "CANCELLED"
    period = phase(scenario["date"])
    excluded = op.direction == "PURCHASE" and op.simple_option == "3" and scenario["date"].year == 2026
    rule, reason = resolve_rule(
        rules, on=scenario["date"], service_code=op.service_code, nbs=op.nbs,
        cindop=supplement.get("cindop", op.cindop), cst=op.cst, cclasstrib=op.cclasstrib,
    )
    if not cancelled and rule and (
        rule.cindop not in SUPPORTED_OPERATIONS or supplement.get("locality", op.locality) != "3550308"
    ):
        rule, reason = None, "LOCALITY_OR_OPERATION_UNSUPPORTED"
    base = None if cancelled or excluded or not rule else _basis(op, scenario, supplement)
    if base is None and not (cancelled or excluded):
        reason = reason or "BASE_INSUFFICIENT"
    simple_credit = supplement.get("simple_credit", {})
    appropriation = supplement.get("appropriation", {})
    if op.direction == "PURCHASE" and op.ind_final == "1" and (simple_credit or appropriation):
        raise ValueError("Crédito informado em aquisição com indFinal=1. Revise o uso ou consumo pessoal.")
    if (simple_credit or appropriation) and (base is None or op.direction != "PURCHASE"):
        raise ValueError("Crédito informado para operação sem cálculo de compra aplicável.")
    if simple_credit and (op.simple_option != "3" or not treatment or
                          any(treatment["components"][component] != "SIMPLES" for component in simple_credit)):
        raise ValueError("Crédito do Simples informado para componente fora desse recolhimento.")
    if simple_credit and any(value > money(base) for value in simple_credit.values()):
        raise ValueError("Crédito do Simples superior à base publicada.")
    for component, proof in appropriation.items():
        observed = op.observed_rtc[COMPONENTS.index(component)]
        if op.simple_option != "1" or scenario["date"].isoformat()[:7] != competence or observed is None:
            raise ValueError("Apropriação fora da competência, do regime regular ou sem valor documental.")
        if proof > observed:
            raise ValueError("Apropriação superior ao valor documental.")
    common = context | {
        "nfse_key": op.nfse_key, "direction": op.direction, "operation_status": op.status,
        "service_value": op.service_value, "base": None, "nominal_rate": None, "effective_rate": None,
        "debit": None, "regular_credit_potential": None, "credit_potential": None, "credit_appropriable": None,
        "withholding_mode": None, "regular_fraction": None, "regular_base": None, "simple_base": None,
        "supplier_option": op.simple_option, "legacy_document_projected": None,
    }
    values = []
    projection = {"indFinal": op.ind_final}
    if scenario["date"].year == 2027:
        projection.update(scenario_date=scenario["date"], tax_phase=period)
    for i, component in enumerate(COMPONENTS):
        row = common | {"component": component, "observed_value": op.observed_rtc[i],
                        "nominal_rate": scenario["rates"][component], "reason": reason,
                        "value_origin": "SIMULATION_ASSUMPTION" if scenario["date"].year != 2026 else "TEST_YEAR"}
        if cancelled:
            row["reason"] = "CANCELLED"
        elif period == "TEST_2027":
            projection.setdefault("test_highlights", {})[component] = _test_highlight(
                op, treatment, component, share, base, reason, rule, i,
            )
            row.update(value_origin="TEST_ONLY_2027", withholding_mode="TEST_ONLY_2027", reason=None)
            if op.direction == "REVENUE":
                row["debit"] = ZERO
            else:
                row.update(credit_potential=ZERO, credit_appropriable=ZERO)
        elif excluded:
            row.update(nominal_rate=None, withholding_mode="EXCLUDED_2026", regular_fraction=ZERO,
                       credit_potential=ZERO, credit_appropriable=ZERO, reason=SIMPLES_OUTSIDE_TEST)
        elif base is not None:
            rounded_base, rate, value = fiscal_amount(base, scenario["rates"][component], rule.reductions[i])
            row.update(base=rounded_base, effective_rate=rate)
            if op.direction == "REVENUE":
                row.update(debit=value, withholding_mode="REGULAR")
            else:
                mode, fraction, regular_base, regular, potential, coverage = _credit(
                    op, scenario, component, i, rounded_base, rule, share, supplement, treatment,
                )
                row.update(withholding_mode=mode, regular_fraction=fraction, regular_credit_potential=regular,
                           credit_potential=potential, reason=coverage)
                if regular_base is not None:
                    row.update(regular_base=regular_base, simple_base=rounded_base - regular_base)
                if component in appropriation:
                    row.update(credit_appropriable=appropriation[component], reason=None)
        values.append(row)

    year = scenario["date"].year
    for component, original in zip(LEGACY, (op.pis, op.cofins, op.iss), strict=True):
        factor = scenario["legacy_iss_factor"] if component == "iss" else Decimal(period in {"BASE_2026", "TEST_2027"})
        gross = scenario["price_policy"] == "GROSS_LESS_LEGACY"
        supplied = gross and (bool(factor) or (component == "iss" and year == 2029))
        if gross and component == "iss" and year in (2027, 2029):
            # A composição do preço e a projeção usam o mesmo ISS explícito.
            projected = None if component not in supplement else money(supplement[component])
        else:
            value = supplement.get(component, original) if supplied else original
            projected = None if factor and value is None else money(value * factor) if factor else ZERO
        values.append(common | {
            "component": component, "observed_value": original,
            "legacy_document_projected": None if cancelled else projected,
            "reason": "CANCELLED" if cancelled else (
                "LEGACY_VALUE_MISSING" if projected is None and op.direction == "REVENUE" else None
            ),
            "value_origin": "DOCUMENT" if year == 2026 and not (supplied and component in supplement)
            else "SIMULATION_ASSUMPTION",
        })
    trace = context | {
        "nfse_key": op.nfse_key, "source_sha256": op.source_sha256, "efd_record_id": op.efd_record_id,
        "event_source_sha256": op.event_source_sha256, "service_code": op.service_code, "nbs": op.nbs,
        "cindop": rule.cindop if rule else op.cindop,
        "classification": rule.cclasstrib if rule else op.cclasstrib, "rule_source": rule.source if rule else None,
        "assumptions_json": canonical_json({
            **projection,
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
    parts = [row for row in active if row["component"] in COMPONENTS]
    coverage_warnings = issues | {row["reason"] for row in parts if row["reason"] not in (None, SIMPLES_OUTSIDE_TEST)}
    if not active:
        coverage_warnings.add("NO_ACTIVE_OPERATIONS")
    keeps_legacy = phase(scenario["date"]) in {"BASE_2026", "TEST_2027"}
    legacy = (batch.legacy_pis, batch.legacy_cofins) if keeps_legacy else (ZERO, ZERO)
    projected = [row["legacy_document_projected"] for row in active
                 if row["component"] == "iss" and row["direction"] == "REVENUE"]
    iss = None if None in projected else sum(projected, ZERO)
    if None in (*legacy, iss):
        coverage_warnings.add("LEGACY_BASELINE_INCOMPLETE")
    if scenario["date"].year == 2026 and scenario.get("test_relief") is None:
        coverage_warnings.add("TEST_RELIEF_UNCONFIRMED")
    unsafe_totals = bool(coverage_warnings)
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
        "legacy_iss_observed": batch.legacy_iss, "legacy_pis_projected": legacy[0],
        "legacy_cofins_projected": legacy[1], "legacy_iss_projected": iss,
        "rtc_debit_known": known_debit,
        "rtc_credit_potential_known": sum(known_potential, ZERO) if known_potential else None,
        "rtc_credit_appropriable_known": known_credit,
        "rtc_net": None if unsafe_totals or known_debit is None else known_debit - (known_credit or ZERO),
        "test_relief_assumed": scenario.get("test_relief"),
    }


@dataclass(frozen=True)
class SimulationPlan:
    run: dict
    scenarios: tuple[dict, ...]
    shares: tuple[Decimal, ...]
    rules: tuple[Rule, ...]


def validate_assumptions(config: Mapping, competence: str, known_notes: set[str]):
    scenarios, shares = _assumptions(config)
    if any(scenario["date"].year == 2027 for scenario in scenarios) and not competence.startswith("2026-"):
        raise ValueError("A projeção de 2027 exige uma competência-base de 2026.")
    if any(scenario["operations"].keys() - known_notes for scenario in scenarios):
        raise ValueError("Premissa de operação para NFS-e fora do lote.")
    if any(scenario["price_policy"] == "DOCUMENT_2026" and scenario["date"].isoformat()[:7] != competence
           for scenario in scenarios):
        raise ValueError("A base documental de 2026 deve pertencer à competência simulada.")
    return scenarios, shares


def _simulation_scope(efd_regime, operations, competence, config):
    if efd_regime not in {"1", "2", "3"}:
        raise ValueError("Regime 0110 ausente ou fora do recorte da simulação.")
    if any(op.direction not in {"REVENUE", "PURCHASE"} or op.status not in {"ACTIVE", "CANCELLED"} for op in operations):
        raise ValueError("A Silver contém direção ou situação fora do contrato.")
    if any(op.direction == "REVENUE" and op.status == "ACTIVE" and op.simple_option != "1" for op in operations):
        raise ValueError("O recorte exige empresa analisada no regime regular.")
    return validate_assumptions(config, competence, {op.nfse_key for op in operations})


def validate_simulation_preview(efd_regime, operations, competence, config):
    scenarios, shares = _simulation_scope(efd_regime, operations, competence, config)
    _, _, rules = _catalog()
    with localcontext() as context:
        context.prec = 48
        for scenario in scenarios:
            for op in operations:
                try:
                    # As rejeições por documento e cenário independem da fração de compras elegíveis.
                    _operation_details(op, scenario, shares[0], rules, {}, competence)
                except ValueError as error:
                    raise ValueError(f"NFS-e {op.nfse_key}, cenário {scenario['date'].year}: {error}") from error
    return dict(config, scenarios=scenarios, simple_shares=shares)


def prepare_simulation(batch: FiscalBatch, config: Mapping) -> SimulationPlan:
    scenarios, shares = _simulation_scope(batch.efd_regime, batch.operations, batch.competence, config)
    catalog, catalog_hash, rules = _catalog()
    assumptions = canonical_json({"scenarios": scenarios, "shares": shares, "source": config["source"]})
    identity = {
        "batch_id": batch.batch_id, "batch_fingerprint": batch.batch_fingerprint, "version": MOTOR_VERSION,
        "contract_version": CONTRACT_VERSION, "catalog_sha256": catalog_hash, "assumptions_json": assumptions,
    }
    run_id = sha256(canonical_json(identity).encode()).hexdigest()
    run = identity | {"simulation_run_id": run_id, "company_cnpj": batch.company_cnpj,
                      "competence": batch.competence, "efd_regime": batch.efd_regime, "catalog_version": catalog}
    return SimulationPlan(run, scenarios, shares, rules)


def simulate(batch: FiscalBatch, config: Mapping) -> Simulation:
    return calculate_simulation(batch, prepare_simulation(batch, config))


def calculate_simulation(batch: FiscalBatch, plan: SimulationPlan) -> Simulation:
    if (plan.run["batch_id"], plan.run["batch_fingerprint"]) != (batch.batch_id, batch.batch_fingerprint):
        raise ValueError("O plano pertence a outro lote fiscal.")
    details, summaries, traces = [], [], []
    with localcontext() as context:
        context.prec = 48
        for scenario in plan.scenarios:
            for share in plan.shares:
                key = {"simulation_run_id": plan.run["simulation_run_id"], "scenario_year": scenario["date"].year,
                       "simple_share": share}
                case_rows = []
                for op in sorted(batch.operations, key=lambda operation: operation.nfse_key):
                    detail, trace = _operation_details(op, scenario, share, plan.rules, key, batch.competence)
                    case_rows.extend(detail)
                    traces.append(trace)
                details.extend(case_rows)
                summaries.append(_summary(batch, scenario, key, case_rows))
    return Simulation(plan.run, tuple(details), tuple(summaries), tuple(traces))
