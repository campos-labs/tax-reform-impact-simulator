"""Regras do recorte RTC e precisão monetária por componente."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_EVEN, localcontext

from .transition import phase


COMPONENTS = ("cbs", "ibs_state", "ibs_municipal")
ZERO = Decimal(0)
CENT = Decimal("0.01")
RATE_SCALE = Decimal("0.0001")


@dataclass(frozen=True)
class Rule:
    service_code: str
    nbs: str
    cindop: str
    cst: str
    cclasstrib: str
    valid_from: date
    valid_to: date | None
    reductions: tuple[Decimal, Decimal, Decimal]
    source: str


def resolve_rule(rules, *, on, service_code, nbs, cindop, cst, cclasstrib):
    if not service_code or not nbs:
        return None, "CLASSIFICATION_MISSING"
    candidates = [
        rule for rule in rules
        if rule.service_code == service_code and rule.nbs == nbs
        and rule.valid_from <= on and (rule.valid_to is None or on <= rule.valid_to)
        and (cindop is None or rule.cindop == cindop)
        and (cst is None or rule.cst == cst)
        and (cclasstrib is None or rule.cclasstrib == cclasstrib)
    ]
    if len(candidates) == 1:
        return candidates[0], None
    return None, "CLASSIFICATION_AMBIGUOUS" if candidates else "CLASSIFICATION_UNSUPPORTED"


def money(value: Decimal) -> Decimal:
    with localcontext() as context:
        context.prec = 48
        return value.quantize(CENT, rounding=ROUND_HALF_EVEN)


def fiscal_amount(base: Decimal, nominal_rate: Decimal, reduction: Decimal = ZERO):
    """Publica base e alíquota efetiva antes da multiplicação (ADR003 da referência)."""
    if not base.is_finite() or base < ZERO or base >= Decimal("1e22"):
        raise ValueError("Base fora do domínio monetário.")
    if not nominal_rate.is_finite() or not reduction.is_finite():
        raise ValueError("Alíquota ou redução não finita.")
    if not ZERO <= nominal_rate <= 100 or not ZERO <= reduction <= 100:
        raise ValueError("Alíquota e redução devem estar entre 0 e 100 pontos percentuais.")
    with localcontext() as context:
        context.prec = 48
        published_base = money(base)
        effective = (nominal_rate * (1 - reduction / 100)).quantize(RATE_SCALE, rounding=ROUND_HALF_EVEN)
        return published_base, effective, money(published_base * effective / 100)


def price_base(*, policy, year, service_value, discount, iss, pis, cofins, document_base, on: date | None = None):
    """Composição com valores explícitos. Ausências que afetam a base são propagadas."""
    if (on is not None and on.year != year) or (year == 2027 and on is None):
        raise ValueError("Informe a data da projeção compatível com o ano de cálculo.")
    if policy == "NET_PRICE":
        return service_value
    if policy == "DOCUMENT_2026":
        if year != 2026:
            raise ValueError("O uso da base documental está restrito ao ano-teste.")
        return document_base
    if policy != "GROSS_LESS_LEGACY":
        raise ValueError("Política de formação da base desconhecida.")
    reductions = [discount]
    if year <= 2032:
        reductions.append(iss)
    if year <= 2026 or (year == 2027 and phase(on) == "TEST_2027"):
        reductions.extend((pis, cofins))
    if None in reductions:
        return None
    with localcontext() as context:
        context.prec = 48
        base = service_value - sum(reductions, ZERO)
    return base if base >= ZERO else None
