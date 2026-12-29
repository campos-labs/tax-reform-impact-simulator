"""Ponte econômica e caixa estimado de uma competência, sem alterar fatos fiscais."""

import csv
from datetime import date
from decimal import Decimal, localcontext
from io import StringIO
import re

from .rtc_rules import COMPONENTS, ZERO
from .simulation import LEGACY, MAX_OPERATION_VALUE
from .transition import is_test_2027


GROUPS = ("REVENUE", "DEDUCTIONS", "COSTS", "PAYROLL", "EXPENSES")
BRIDGE_HEADER = "scenario_year,simple_share,bridge_group,composition,baseline,projected,baseline_credit,credit_basis,source"
CASH_HEADER = "scenario_year,simple_share,component,opening_credit,deferred_credit,credit_basis,iss_payable,source"
ART348 = ("rtc_paid", "offset_amount", "offset_in_efd")
BRIDGE_TEXT = ("bridge_group", "bridge_source", "composition", "bridge_credit_basis", "bridge_reason")
BRIDGE_MONEY = (
    "baseline_gross", "projected_gross", "gross_change", "baseline_credit", "projected_credit",
    "credit_change", "rtc_debit_info", "baseline_net", "projected_net", "net_change",
    "baseline_result", "projected_result", "result_change", "result_change_base",
)
CASH_TEXT = ("cash_component", "cash_source", "cash_credit_basis", "cash_basis", "cash_reason")
CASH_MONEY = (
    "debit", "opening_credit", "available_credit", "deferred_credit", "used_credit",
    "payment_need", "closing_credit", "total_payment_need",
)


def _schema(labels, amounts):
    return ", ".join([f"{name} STRING" for name in labels] + [f"{name} DECIMAL(24,2)" for name in amounts])


BRIDGE_SCHEMA = _schema(BRIDGE_TEXT, BRIDGE_MONEY)
CASH_SCHEMA = _schema(CASH_TEXT, CASH_MONEY)


def _number(value, *, share=False):
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value):
        raise ValueError("Informe um decimal não negativo com ponto.")
    number = Decimal(value)
    scale = Decimal("0.000001" if share else "0.01")
    if number > (1 if share else MAX_OPERATION_VALUE) or number.quantize(scale) != number:
        raise ValueError("Valor fora da faixa ou da precisão permitida.")
    return number.quantize(scale)


def _validate_bridge(row):
    group = row["bridge_group"]
    if group not in GROUPS or row["composition"] not in {"GROSS", "NET"}:
        raise ValueError("Grupo ou composição inválida.")
    if row["composition"] == "GROSS" and group not in {"REVENUE", "COSTS"}:
        raise ValueError("Deduções, folha e despesas devem excluir os efeitos já tratados.")
    if group != "COSTS" or row["composition"] == "NET":
        if row["baseline_credit"] is not None or row["credit_basis"]:
            raise ValueError("Crédito separado exige custos brutos.")
    elif None not in (row["baseline"], row["baseline_credit"]) and row["baseline_credit"] > row["baseline"]:
        raise ValueError("Crédito legado superior ao custo bruto.")


def _validate_cash(row):
    if row["scenario_year"] != 2026 and any(row.get(k) is not None for k in ART348):
        raise ValueError("O ajuste do art. 348 exige cenário de 2026.")
    if row["component"] in ("pis", "cofins"):
        if row.get("offset_amount") is None or row.get("offset_in_efd") is None:
            raise ValueError("Informe a compensação total e a parcela já refletida na EFD.")
        if row["offset_in_efd"] > row["offset_amount"]:
            raise ValueError("A parcela refletida na EFD excede a compensação.")
        if any(row.get(k) is not None for k in (
            "opening_credit", "deferred_credit", "credit_basis", "iss_payable", "rtc_paid",
        )):
            raise ValueError("PIS e Cofins aceitam apenas a compensação do art. 348.")
        return
    if row.get("offset_amount") is not None or row.get("offset_in_efd") is not None:
        raise ValueError("Informe a compensação em PIS ou Cofins.")
    if row["component"] == "iss" and row["scenario_year"] != 2033:
        if any(row.get(k) is not None for k in ("opening_credit", "deferred_credit", "credit_basis", "rtc_paid")):
            raise ValueError("ISS requer apenas a estimativa a recolher.")
    elif row["component"] not in COMPONENTS or row["iss_payable"] is not None:
        raise ValueError("Componente ou ajuste de caixa incompatível com o cenário.")
    elif is_test_2027(row):
        raise ValueError("Até fevereiro de 2027 informe somente ISS no caixa.")


def _parse(payload, header, validate):
    if payload is None:
        return []
    base = header.split(",")
    reader = csv.reader(StringIO(payload.decode("utf-8-sig"), newline=""), strict=True)
    records = {}
    try:
        columns = next(reader, None)
        allowed = [base, [*base, "scenario_date"]]
        if header == CASH_HEADER:
            allowed += [[*cols, *ART348] for cols in allowed]
        if columns not in allowed:
            raise ValueError(f"Cabeçalho esperado: {header}. Confira as extensões de data e caixa.")
        for fields in reader:
            if len(fields) != len(columns):
                raise ValueError("Quantidade incorreta de colunas.")
            row = dict(zip(columns, (value.strip() for value in fields), strict=True))
            if row["scenario_year"] not in {"2026", "2027", "2029", "2033"} or not row["source"]:
                raise ValueError("Informe ano suportado e origem.")
            row["scenario_year"] = int(row["scenario_year"])
            day = row.pop("scenario_date", "")
            if row["scenario_year"] == 2027:
                if not re.fullmatch(r"2027-[0-9]{2}-[0-9]{2}", day):
                    raise ValueError("Informe scenario_date no formato 2027-MM-DD.")
                row["scenario_date"] = date.fromisoformat(day).isoformat()
            elif day:
                raise ValueError("Preencha scenario_date apenas nas linhas de 2027.")
            row["simple_share"] = _number(row["simple_share"], share=True)
            if row["credit_basis"] not in {"", "POTENTIAL", "APPROPRIABLE"}:
                raise ValueError("Base de crédito inválida.")
            row["credit_basis"] = row["credit_basis"] or None
            for field in ("baseline", "projected", "baseline_credit", "opening_credit", "deferred_credit",
                          "iss_payable", *ART348):
                if field in row:
                    if not row[field] and field in ART348:
                        del row[field]
                    else:
                        row[field] = _number(row[field]) if row[field] else None
            validate(row)
            key = row["scenario_year"], row["simple_share"], row[columns[2]]
            if key in records:
                raise ValueError("Grupo ou componente duplicado no cenário.")
            records[key] = row
    except (csv.Error, ValueError) as exc:
        raise ValueError(f"CSV gerencial, linha {reader.line_num}: {exc}") from exc
    return [records[key] for key in sorted(records)]


def parse_management(bridge: bytes | None, cash: bytes | None) -> dict:
    """Normaliza números e ordem para a identidade analítica. Ausência preserva lacunas."""
    return {
        "bridge": _parse(bridge, BRIDGE_HEADER, _validate_bridge),
        "cash": _parse(cash, CASH_HEADER, _validate_cash),
    }


def _total(values):
    values = list(values)
    return None if not values or None in values else sum(values, ZERO)


def _debit(summary, rows):
    if "rtc_debit" in summary and summary["rtc_debit"] is None:
        return None
    return _total(r["debit"] for r in rows if r["direction"] == "REVENUE")


def _credit(summary, rows, basis, *, by_component=False):
    # No caixa um componente comprovado independe das lacunas dos demais.
    # O débito integral continua exigindo cobertura do lote.
    scoped = by_component and summary.get("rtc_debit") is not None
    if basis == "POTENTIAL" and (scoped or summary["rtc_net_potential"] is not None):
        field = "credit_potential"
    elif basis == "APPROPRIABLE" and (scoped or summary["rtc_net"] is not None):
        field = "credit_appropriable"
    else:
        return None
    purchases = [row[field] for row in rows if row["direction"] == "PURCHASE"]
    return ZERO if rows and not purchases else _total(purchases)


def _bridge_group(group, entry, summary, active):
    row = dict.fromkeys(BRIDGE_TEXT + BRIDGE_MONEY)
    row["bridge_group"] = group
    if entry is None:
        return row | {"bridge_reason": "GROUP_MISSING"}
    row.update(bridge_source=entry["source"], composition=entry["composition"], bridge_credit_basis=entry["credit_basis"])
    baseline, projected = entry["baseline"], entry["projected"]
    if group == "REVENUE":
        row["rtc_debit_info"] = _debit(summary, active)
    if entry["composition"] == "GROSS":
        row.update(baseline_gross=baseline, projected_gross=projected)
        if None not in (baseline, projected):
            row["gross_change"] = projected - baseline
        if is_test_2027(summary) or (summary["scenario_year"] == 2026 and summary["test_relief_assumed"] is not False):
            # A dispensa de caixa não define o tratamento econômico. Exigir totais líquidos revisados.
            return row | {"bridge_reason": "TEST_YEAR_NET_REQUIRED"}
        if group == "REVENUE":
            adjustment = row["rtc_debit_info"]
        else:
            previous = entry["baseline_credit"]
            adjustment = _credit(summary, active, entry["credit_basis"])
            row.update(baseline_credit=previous, projected_credit=adjustment)
            if None not in (previous, adjustment):
                row["credit_change"] = adjustment - previous
            baseline = None if None in (baseline, previous) else baseline - previous
        if adjustment is not None and projected is not None and adjustment > projected:
            raise ValueError(f"Ajuste superior ao bruto projetado de {group}.")
        projected = None if None in (projected, adjustment) else projected - adjustment
    row.update(baseline_net=baseline, projected_net=projected)
    if None in (baseline, projected):
        row["bridge_reason"] = "AMOUNT_OR_ADJUSTMENT_MISSING"
    else:
        row["net_change"] = projected - baseline
    return row


def _bridge(entries, summary, active):
    rows = [_bridge_group(group, entries.get(group), summary, active) for group in GROUPS]
    result = dict.fromkeys(BRIDGE_TEXT + BRIDGE_MONEY)
    result["bridge_group"] = "RESULT"
    for side in ("baseline", "projected"):
        amounts = [row[f"{side}_net"] for row in rows]
        if None not in amounts:
            result[f"{side}_result"] = amounts[0] - sum(amounts[1:], ZERO)
    if None in (result["baseline_result"], result["projected_result"]):
        result["bridge_reason"] = "BRIDGE_INCOMPLETE"
    else:
        result["result_change"] = result["projected_result"] - result["baseline_result"]
        if result["baseline_result"] > ZERO:
            result["result_change_base"] = result["baseline_result"]
    return [*rows, result]


def _legacy_cash(row, entry, summary):
    component = row["cash_component"]
    if component != "iss":
        # A EFD já informa a recolher, sem reconstituir débitos e créditos brutos.
        basis = "EFD_NET" if summary["scenario_year"] == 2026 else "OUTSIDE_PERIOD"
        row.update(cash_basis="EFD_PROXY" if is_test_2027(summary) else basis,
                   payment_need=summary[f"legacy_{component}_projected"])
    elif summary["scenario_year"] == 2033:
        row.update(cash_basis="OUTSIDE_PERIOD", payment_need=ZERO)
    else:
        row.update(cash_basis="ISS_ESTIMATE", cash_source=entry.get("source"), payment_need=entry.get("iss_payable"))
    if row["payment_need"] is None:
        row["cash_reason"] = "PAYABLE_MISSING"
    return row


def _rtc_cash(row, entry, summary, active):
    if is_test_2027(summary):
        return row | {"cash_basis": "TEST_2027", "payment_need": ZERO}
    rows = [r for r in active if r["component"] == row["cash_component"]]
    debit = _debit(summary, rows)
    if summary["scenario_year"] == 2026 and summary["test_relief_assumed"] is not False:
        # Destaque de teste não constitui um saldo disponível para o próximo mês.
        row.update(cash_source=entry.get("source"), debit=debit)
        if summary["test_relief_assumed"] is None:
            return row | {"cash_basis": "RTC", "cash_reason": "TEST_RELIEF_UNCONFIRMED"}
        return row | {"cash_basis": "TEST_RELIEF", "payment_need": ZERO}
    opening, deferred = entry.get("opening_credit"), entry.get("deferred_credit")
    basis = entry.get("credit_basis")
    credit = _credit(summary, rows, basis, by_component=True)
    row.update(cash_basis="RTC", cash_source=entry.get("source"), cash_credit_basis=basis,
               debit=debit, opening_credit=opening, deferred_credit=deferred)
    if None not in (credit, deferred):
        if deferred > credit:
            raise ValueError(f"Crédito postergado superior ao crédito de {row['cash_component']}.")
        row["available_credit"] = credit - deferred
    if opening is None:
        row["cash_reason"] = "OPENING_MISSING"
    elif deferred is None:
        row["cash_reason"] = "DEFERRAL_MISSING"
    elif debit is None or row["available_credit"] is None:
        row["cash_reason"] = "FISCAL_COVERAGE_OR_BASIS_MISSING"
    else:
        pool = opening + row["available_credit"]
        used = min(pool, debit)
        row.update(used_credit=used, payment_need=debit - used, closing_credit=pool - used)
    return row


def _reconcile_2026(entries, rows, relief):
    """Confere o recolhimento informado antes de abater a parcela ausente na EFD."""
    federal = ("pis", "cofins")
    paid = {key: entries.get(key, {}).get("rtc_paid") for key in COMPONENTS}
    if relief is not False:
        if any(key in entries for key in federal) or any(value is not None for value in paid.values()):
            raise ValueError("Recolhimento e compensação exigem cenário de 2026 sem dispensa.")
        return
    for key, value in paid.items():
        due = rows[key]["payment_need"]
        if value is not None and (due is None or value > due):
            raise ValueError(f"Recolhimento de {key} sem necessidade conciliável ou superior a ela.")
    # A ausência de evidência mantém os componentes antes do ajuste e bloqueia o líquido.
    if not all(key in entries for key in federal) or None in paid.values():
        if not any(key in entries for key in federal) and all(rows[k]["payment_need"] == ZERO for k in COMPONENTS):
            return
        return "ART348_UNCONFIRMED"
    if sum(entries[k]["offset_amount"] for k in federal) > sum(paid.values()):
        raise ValueError("Compensação superior ao recolhimento RTC comprovado.")
    for key in federal:
        entry, row = entries[key], rows[key]
        adjustment = entry["offset_amount"] - entry["offset_in_efd"]
        if row["payment_need"] is None or adjustment > row["payment_need"]:
            raise ValueError(f"Compensação adicional sem saldo suficiente de {key} na EFD.")
        row.update(cash_source=entry["source"], payment_need=row["payment_need"] - adjustment,
                   cash_basis="ART348_ADJUSTED" if adjustment else "ART348_EFD_NET")


def _cash(entries, summary, active):
    rows = {}
    for component in LEGACY + COMPONENTS:
        row = dict.fromkeys(CASH_TEXT + CASH_MONEY)
        row["cash_component"] = component
        entry = entries.get(component, {})
        if component in LEGACY:
            rows[component] = _legacy_cash(row, entry, summary)
        else:
            rows[component] = _rtc_cash(row, entry, summary, active)
    total = dict.fromkeys(CASH_TEXT + CASH_MONEY)
    total["cash_component"] = "TOTAL"
    if summary["scenario_year"] == 2026:
        total["cash_reason"] = _reconcile_2026(entries, rows, summary["test_relief_assumed"])
    if not total["cash_reason"]:
        total["total_payment_need"] = _total(r["payment_need"] for r in rows.values())
    if total["total_payment_need"] is None and not total["cash_reason"]:
        total["cash_reason"] = "PAYMENT_NEED_INCOMPLETE"
    return [*rows.values(), total]


def management_rows(summary: dict, detail: list[dict], management: dict) -> tuple[list[dict], list[dict]]:
    """Calcula um cenário e confere a data dos dois complementos antes de usá-los."""
    def selected(row):
        return (row["scenario_year"], row["simple_share"]) == (summary["scenario_year"], summary["simple_share"])

    bridge = {r["bridge_group"]: r for r in management["bridge"] if selected(r)}
    cash = {r["component"]: r for r in management["cash"] if selected(r)}
    if summary["scenario_year"] == 2027 and any(
        row["scenario_date"] != summary.get("scenario_date") for row in (*bridge.values(), *cash.values())
    ):
        raise ValueError("Data do complemento gerencial divergente da data projetada.")
    active = [r for r in detail if selected(r) and r["simulation_run_id"] == summary["simulation_run_id"]
              and r["operation_status"] == "ACTIVE" and r["component"] in COMPONENTS]
    with localcontext() as ctx:
        ctx.prec = 48
        groups, components = _bridge(bridge, summary, active), _cash(cash, summary, active)
        for row in (*groups, *components):
            for name, value in row.items():
                if isinstance(value, Decimal) and abs(value) > MAX_OPERATION_VALUE:
                    raise ValueError(f"Resultado gerencial fora da faixa monetária em {name}.")
        return groups, components
