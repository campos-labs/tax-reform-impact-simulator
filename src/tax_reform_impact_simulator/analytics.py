"""Análise de uma execução fiscal já publicada. Nenhuma etapa reinterpreta os documentos."""

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
import json
import re

from .analytical_tax import tax_indicators
from .managerial import management_rows
from .simulation import canonical_json
from .transition import periods


ANALYTICAL_VERSION = 2
MAX_CURRENCY = Decimal("922337203685477.58")


def digest(data):
    return sha256(canonical_json(data).encode()).hexdigest()


def millionths(number):
    if number is None:
        return None
    if not isinstance(number, Decimal) or not number.is_finite() or not 0 <= number <= 100:
        raise ValueError("Taxa fora da faixa analítica.")
    if number != number.quantize(Decimal("0.000001")):
        raise ValueError("A taxa excede seis casas decimais.")
    return int(number * 1_000_000)


def scenario_key(run_id, year, share):
    if not isinstance(year, int) or not 1000 <= year <= 9999:
        raise ValueError("Ano inválido.")
    if not re.fullmatch(r"[0-9a-f]{64}", run_id or "") or share is None or millionths(share) > 1_000_000:
        raise ValueError("Identificador ou fração inválida.")
    return sha256(f"{run_id}|{year}|{millionths(share)}".encode()).hexdigest()


def check_currency(rows):
    """Limita valores e totais em cada grão, inclusive somas com cancelamento de sinais."""
    totals = defaultdict(int)
    for row in rows:
        for name, amount in row.items():
            if isinstance(amount, float):
                raise ValueError("Valores analíticos exigem precisão decimal.")
            if isinstance(amount, Decimal):
                if not amount.is_finite() or abs(amount) > MAX_CURRENCY or amount != amount.quantize(Decimal("0.01")):
                    raise ValueError(f"Valor fora do intervalo monetário em {name}.")
                totals[name, amount < 0] += int(amount * 100)
                if abs(totals[name, amount < 0]) > int(MAX_CURRENCY * 100):
                    raise ValueError(f"Agregado fora do intervalo monetário em {name}.")


@dataclass(frozen=True)
class Projection:
    run_id: str
    version_id: str
    fiscal_hash: str
    scenarios: list[dict]
    documents: list[dict]
    management: list[dict]


def _split(rows, run_id, expected):
    groups = defaultdict(list)
    for row in rows:
        key = row.get("scenario_year"), row.get("simple_share")
        if row.get("simulation_run_id") != run_id or key not in expected:
            raise ValueError("Linha fiscal fora da execução ou cenário.")
        groups[key].append(row)
    if groups.keys() != expected:
        raise ValueError("Cenário ausente na Gold fiscal.")
    return groups


def _components(rows, sources):
    """Valores do documento e da base aparecem apenas uma vez, na linha âncora CBS."""
    trace = {item["nfse_key"]: item for item in sources}
    for row in rows:
        source = trace[row["nfse_key"]]
        record = {k: v for k, v in row.items() if k not in {
            "simple_share", "nominal_rate", "effective_rate", "regular_fraction", "base", "service_value",
        }}
        record.update({k: source[k] for k in (
            "source_sha256", "event_source_sha256", "efd_record_id", "nbs", "service_code",
            "classification", "rule_source", "cindop",
        )})
        anchor = row["component"] == "cbs" and row["operation_status"] == "ACTIVE"
        record.update(document_value=row["service_value"] if anchor else None,
                      document_base=row["base"] if anchor else None, component_base=row["base"],
                      nominal_rate_scaled=millionths(row["nominal_rate"]),
                      effective_rate_scaled=millionths(row["effective_rate"]),
                      regular_ppm=millionths(row["regular_fraction"]))
        yield record


def project(run, summary, detail, trace, management):
    run_id = run["simulation_run_id"]
    if run.get("status") != "COMPLETED" or not run.get("result_sha256"):
        raise ValueError("Simulação sem manifesto de conclusão.")
    config = json.loads(run["assumptions_json"])
    dates = periods(config)
    expected = {(int(s["date"][:4]), Decimal(v)) for s in config["scenarios"] for v in config["shares"]}
    if not expected or len(expected) != len(config["scenarios"]) * len(config["shares"]):
        raise ValueError("Matriz de cenários vazia ou repetida.")
    if any((r["scenario_year"], r["simple_share"]) not in expected for rows in management.values() for r in rows):
        raise ValueError("Complemento para cenário não publicado.")
    summaries, parts, traces = (_split(group, run_id, expected) for group in (summary, detail, trace))
    if len(summary) != len(expected):
        raise ValueError("Resumo de cenário duplicado.")

    version_id = digest({"simulation_run_id": run_id, "result_sha256": run["result_sha256"],
                         "version": ANALYTICAL_VERSION, "inputs": management})
    scenarios, documents, metrics = [], [], []
    for year, share in sorted(expected):
        case = year, share
        row, = summaries[case]
        if year == 2027:
            row = row | dates[year]
        key = scenario_key(run_id, year, share)
        context = {"simulation_run_id": run_id, "scenario_key": key, "scenario_year": year,
                   "share_ppm": millionths(share)}
        enriched = row | tax_indicators(row, parts[case], traces[case])
        scenario = {k: v for k, v in enriched.items() if k != "simple_share"}
        if year != 2027:
            scenario.update(scenario_date=None, tax_phase=None)
        scenario.update({k: run[k] for k in ("company_cnpj", "competence", "batch_id", "catalog_sha256", "version")})
        scenario.update(context, fiscal_sha256=run["result_sha256"])
        components = [r | context for r in _components(parts[case], traces[case])]
        bridge, cash = management_rows(enriched, parts[case], management)
        check_currency([scenario])
        check_currency(components)
        check_currency(bridge)
        check_currency(cash)
        scenarios.append(scenario)
        documents.extend(components)
        for group in (bridge, cash):
            for metric in group:
                metrics.append(context | metric | {
                    "analytical_version_id": version_id, "analytical_version": ANALYTICAL_VERSION,
                    "version_scenario_key": digest([version_id, key]),
                })
    return Projection(run_id, version_id, run["result_sha256"], scenarios, documents, metrics)
