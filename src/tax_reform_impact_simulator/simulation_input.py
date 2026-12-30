"""Leitura dos contratos Bronze e Silver de um lote concluído."""

from dataclasses import dataclass
from decimal import Decimal
import json
import re

from .fabric_delta import ingestion_rows


def amount(value) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, (float, bool)):
        raise ValueError("Valores fiscais exigem Decimal, texto ou inteiro.")
    decimal = Decimal(value)
    if not decimal.is_finite():
        raise ValueError("Valor fiscal não finito.")
    return decimal


@dataclass(frozen=True)
class FiscalOperation:
    nfse_key: str
    direction: str
    status: str
    service_value: Decimal
    source_sha256: str
    efd_record_id: str | None
    event_source_sha256: str | None
    service_code: str | None
    nbs: str | None
    cindop: str | None
    cst: str | None
    cclasstrib: str | None
    locality: str | None
    supplier_id: str | None
    simple_option: str | None
    iss: Decimal | None
    pis: Decimal | None
    cofins: Decimal | None
    rtc_base: Decimal | None
    discount: Decimal | None
    observed_rtc: tuple[Decimal | None, Decimal | None, Decimal | None]
    ind_final: str | None = None


@dataclass(frozen=True)
class FiscalBatch:
    batch_id: str
    company_cnpj: str
    competence: str
    batch_fingerprint: str
    efd_regime: str | None
    legacy_pis: Decimal | None
    legacy_cofins: Decimal | None
    legacy_iss: Decimal | None
    issues: tuple[str, ...]
    operations: tuple[FiscalOperation, ...]


def _operation(operation, note) -> FiscalOperation:
    if note["source_sha256"] != operation["nfse_source_sha256"]:
        raise ValueError("O documento diverge da proveniência da operação.")
    declared = json.loads(note["declared_json"])
    observed = json.loads(note["observed_json"], parse_float=Decimal)
    regimes = json.loads(note["regimes_json"])
    rtc = json.loads(note["rtc_json"])
    dps = "infNFSe/DPS/infDPS"
    # A NT 009 moveu CST e cClassTrib para o pai de gIBSCBS.
    groups = dps + "/IBSCBS/valores/trib"
    if groups + "/CST" not in rtc:
        groups += "/gIBSCBS"
    return FiscalOperation(
        operation["nfse_key"], operation["direction"], operation["status"],
        amount(operation["service_value"]), operation["nfse_source_sha256"], operation["efd_record_id"],
        operation["event_source_sha256"],
        declared.get(dps + "/serv/cServ/cTribNac"), declared.get(dps + "/serv/cServ/cNBS"),
        rtc.get(dps + "/IBSCBS/cIndOp"), rtc.get(groups + "/CST"), rtc.get(groups + "/cClassTrib"),
        rtc.get("infNFSe/IBSCBS/cLocalidadeIncid"), note["provider_cnpj"] or note["provider_cpf"],
        regimes.get(dps + "/prest/regTrib/opSimpNac"),
        amount(observed.get("iss_value")), amount(observed.get("pis_value")), amount(observed.get("cofins_value")),
        amount(observed.get("rtc_base")), amount(declared.get(dps + "/valores/vDescCondIncond/vDescIncond")),
        tuple(amount(observed.get(k)) for k in ("cbs_value", "ibs_state_value", "ibs_municipal_value")),
        ind_final=rtc.get(dps + "/IBSCBS/indFinal"),
    )


def _operations(documents, operations, document_count):
    by_key = {note["nfse_key"]: note for note in documents}
    if len(by_key) != len(documents) or len({op["nfse_key"] for op in operations}) != len(operations):
        raise ValueError("A Silver contém chaves de NFS-e duplicadas.")
    if len(operations) != document_count or any(op["nfse_key"] not in by_key for op in operations):
        raise ValueError("A cobertura ou os vínculos do lote divergem da Silver.")
    return tuple(_operation(op, by_key[op["nfse_key"]]) for op in sorted(operations, key=lambda op: op["nfse_key"]))


def preview_inputs(lot):
    """Usa a mesma projeção fiscal que a leitura da Silver, ainda em memória."""
    rows = ingestion_rows(lot)
    regimes = [record for record in rows["bronze.efd_lines"] if record["register"] == "0110"]
    regime = json.loads(regimes[0]["raw_values_json"])[1] if len(regimes) == 1 else None
    return regime, _operations(rows["silver.nfse_documents"], rows["silver.service_operations"],
                               lot.coverage.document_count)


def load_batch(spark, batch_id: str) -> FiscalBatch:
    """Lê uma competência publicada, sem reler arquivos fiscais."""
    if not re.fullmatch(r"[a-f0-9]{64}", batch_id):
        raise ValueError("Informe um batch_id SHA-256 válido.")

    def rows(name, predicate=""):
        return [
            row.asDict() for row in spark.table(name).where(f"batch_id = '{batch_id}'" + predicate).collect()
        ]

    manifests = rows("bronze.ingestion_batches", " AND status = 'COMPLETED'")
    if len(manifests) != 1:
        raise ValueError("O lote precisa ter um único manifesto COMPLETED.")
    manifest = manifests[0]
    coverage, = rows("bronze.ingestion_coverage")
    diagnostics = rows("bronze.ingestion_issues")
    if any(issue["blocking"] for issue in diagnostics):
        raise ValueError("O lote publicado contém diagnóstico bloqueante.")
    regimes = rows("bronze.efd_lines", " AND register = '0110'")
    regime = json.loads(regimes[0]["raw_values_json"])[1] if len(regimes) == 1 else None

    return FiscalBatch(
        batch_id, manifest["company_cnpj"], manifest["competence"], manifest["result_sha256"], regime,
        coverage["observed_pis_payable"], coverage["observed_cofins_payable"], coverage["observed_iss_revenue"],
        tuple(sorted({issue["code"] for issue in diagnostics})),
        _operations(rows("silver.nfse_documents"), rows("silver.service_operations"), coverage["document_count"]),
    )
