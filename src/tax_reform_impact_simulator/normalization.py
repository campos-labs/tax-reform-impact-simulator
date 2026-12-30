"""Normalização e reconciliação de um lote fiscal por empresa e competência."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from hashlib import sha256
import json
import re

from .efd_contribuicoes import EfdData, EfdParseError, EfdRecord, efd_layout_hash, parse_efd
from .nfse_nacional import (
    NFSE_102_REVISION,
    NFSE_SCHEMA_REVISION,
    NfseDocument,
    NfseError,
    NfseEvent,
    nfse_schema_hash,
    parse_nfse,
)

INGESTION_CONTRACT_VERSION = 1
# Preserva a identidade dos lotes válidos 1.01. Lotes rejeitados usam o validador atual.
PARSER_VERSION = "0.7.0.dev3"
_CNPJ = re.compile(r"[0-9A-Z]{12}[0-9]{2}", re.ASCII)
_CNPJ_WEIGHTS = ((5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2), (6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2))


def normalize_cnpj(value: str) -> str:
    normalized = value.strip().upper().translate(str.maketrans("", "", "./-"))
    if not _CNPJ.fullmatch(normalized) or len(set(normalized)) == 1:
        raise ValueError("Formato de CNPJ inválido.")
    checked = normalized[:12]
    for weights in _CNPJ_WEIGHTS:
        remainder = sum((ord(char) - 48) * weight for char, weight in zip(checked, weights, strict=True)) % 11
        checked += str(11 - remainder if remainder >= 2 else 0)
    if normalized != checked:
        raise ValueError("Dígitos verificadores do CNPJ inválidos.")
    return normalized


@dataclass(frozen=True)
class SourceFile:
    name: str
    kind: str
    content: bytes
    sha256: str


@dataclass(frozen=True)
class IngestionIssue:
    code: str
    source: str
    detail: str
    blocking: bool


@dataclass(frozen=True)
class SourcedDocument:
    source_sha256: str
    document: NfseDocument


@dataclass(frozen=True)
class SourcedEvent:
    source_sha256: str
    event: NfseEvent


@dataclass(frozen=True)
class Operation:
    nfse_key: str
    number: str
    direction: str
    status: str
    value: Decimal
    nfse_source_sha256: str
    efd_record_id: str | None
    link_method: str | None
    event_source_sha256: str | None


@dataclass(frozen=True)
class Coverage:
    document_count: int
    exact_links: int
    alternate_links: int
    unlinked_documents: int
    unresolved_efd_documents: int
    active_revenue: Decimal
    active_purchases: Decimal
    cancelled_revenue: Decimal
    observed_pis_payable: Decimal | None
    observed_cofins_payable: Decimal | None
    observed_iss_revenue: Decimal | None
    active_document_value: Decimal
    linked_active_document_value: Decimal
    unmatched_efd_value: Decimal | None


@dataclass(frozen=True)
class IngestionResult:
    batch_id: str
    company_cnpj: str
    competence: str
    schema_revision: str
    schema_sha256: str
    efd_layout_sha256: str
    parser_version: str
    sources: tuple[SourceFile, ...]
    efd: EfdData | None
    documents: tuple[SourcedDocument, ...]
    events: tuple[SourcedEvent, ...]
    operations: tuple[Operation, ...]
    issues: tuple[IngestionIssue, ...]
    coverage: Coverage

    @property
    def publishable(self) -> bool:
        return not any(issue.blocking for issue in self.issues)


def _source(name: str, kind: str, content: bytes) -> SourceFile:
    return SourceFile(name, kind, content, sha256(content).hexdigest())


def _decimal_sum(values: Iterable[Decimal | None]) -> Decimal | None:
    total = Decimal(0)
    for value in values:
        if value is None:
            return None
        total += value
    return total


def _period(value: date) -> str:
    return value.isoformat()[:7]


def _operation_party(note: NfseDocument, direction: str) -> tuple[str | None, str | None]:
    if direction == "REVENUE":
        return note.taker_cnpj, note.taker_cpf
    return note.provider_cnpj, note.provider_cpf


def _efd_links(efd: EfdData | None, company: str, issues: list[IngestionIssue]):
    by_key: dict[str, list[EfdRecord]] = defaultdict(list)
    by_cancelled_number: dict[str, list[EfdRecord]] = defaultdict(list)
    if efd is None:
        return by_key, by_cancelled_number, {}, ()
    establishments = {r.record_id: r.values.get("CNPJ") for r in efd.by_register("A010")}
    parties: dict[str, list[EfdRecord]] = defaultdict(list)
    for record in efd.by_register("0150"):
        parties[record.values.get("COD_PART")].append(record)
    scoped = []
    for record in efd.by_register("A100"):
        if establishments.get(record.parent_record_id) != company:
            issues.append(IngestionIssue("EFD_ESTABLISHMENT_OUT_OF_SCOPE", record.record_id, "Estabelecimento do A100 fora do lote.", True))
            continue
        scoped.append(record)
        key = record.values.get("CHV_NFSE")
        if key:
            by_key[key].append(record)
        elif record.values.get("COD_SIT") == "02":
            by_cancelled_number[record.values.get("NUM_DOC")].append(record)
    for key, records in by_key.items():
        if len(records) > 1:
            issues.append(IngestionIssue("AMBIGUOUS_EFD_KEY", key, "Chave repetida em mais de um A100.", True))
    return by_key, by_cancelled_number, parties, tuple(scoped)


def _party_matches(record: EfdRecord, parties: Mapping[str, list[EfdRecord]], note: NfseDocument, direction: str) -> bool | None:
    """Distingue participante divergente de identidade indisponível."""
    candidates = parties.get(record.values.get("COD_PART"), [])
    if len(candidates) != 1:
        return None
    values = candidates[0].values
    cnpj, cpf = _operation_party(note, direction)
    if not (cnpj or cpf) or not (values.get("CNPJ") or values.get("CPF")):
        return None
    return bool((cnpj and values.get("CNPJ") == cnpj) or (cpf and values.get("CPF") == cpf))


def _payment(efd: EfdData | None, register: str, issues: list[IngestionIssue]) -> Decimal | None:
    if efd is None:
        return None
    records = efd.by_register(register)
    if len(records) != 1:
        issues.append(IngestionIssue("EFD_APURATION_UNAVAILABLE", register, "Apuração observada ausente ou não unívoca.", len(records) > 1))
        return None
    return records[0].values.get("VL_TOT_CONT_REC")


def ingest_fiscal_batch(
    efd_bytes: bytes,
    xml_files: Mapping[str, bytes],
    *,
    company_cnpj: str,
    competence: str,
    schema_revision: str | None = None,
    efd_filename: str = "efd-contribuicoes.txt",
) -> IngestionResult:
    """Interpreta fontes locais, com diagnóstico explícito de aceitação do lote."""
    company = normalize_cnpj(company_cnpj)
    if not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", competence) or competence.startswith("0000"):
        raise ValueError("A competência deve usar AAAA-MM.")
    if schema_revision is not None:
        nfse_schema_hash(schema_revision)
    efd_source = _source(efd_filename, "EFD_CONTRIBUICOES", efd_bytes)
    sources = [efd_source]
    issues: list[IngestionIssue] = []

    def report(code: str, source: str, message: str, *, blocking: bool = True) -> None:
        issues.append(IngestionIssue(code, source, message, blocking))

    try:
        efd = parse_efd(efd_bytes)
        header = efd.header
        if header.company_id != company or {_period(header.start_date), _period(header.end_date)} != {competence}:
            report("EFD_CONTEXT_MISMATCH", efd_source.sha256, "CNPJ ou período da EFD diverge do lote.")
        outside_blocks = efd.movement_blocks_outside_scope
        if outside_blocks:
            report("EFD_MOVEMENT_OUTSIDE_SCOPE", efd_source.sha256,
                   f"Blocos {', '.join(outside_blocks)} com dados preservados em Bronze. "
                   "A cobertura de operações considera o Bloco A.", blocking=False)
    except EfdParseError as exc:
        efd = None
        report("EFD_INVALID", efd_source.sha256, str(exc))

    documents: dict[str, SourcedDocument] = {}
    events: dict[str, SourcedEvent] = {}
    seen_hashes = set()
    seen_dps = set()
    layouts = set()
    for name, content in sorted(xml_files.items()):
        digest = sha256(content).hexdigest()
        if digest in seen_hashes:
            sources.append(SourceFile(name, "NFSE_XML", content, digest))
            report("DUPLICATE_XML", digest, "XML duplicado no lote.")
            continue
        seen_hashes.add(digest)
        try:
            parsed = parse_nfse(content, revision=schema_revision)
        except NfseError as exc:
            sources.append(SourceFile(name, "NFSE_XML", content, digest))
            report("NFSE_INVALID", digest, str(exc))
            continue
        layouts.add(parsed.fields.get("NFSe/@versao") or parsed.fields["evento/@versao"])
        if isinstance(parsed, NfseEvent):
            sources.append(SourceFile(name, "NFSE_EVENT", content, digest))
            if parsed.key in events:
                report("DUPLICATE_CANCELLATION", digest, "Mais de um cancelamento da mesma NFS-e.")
            else:
                events[parsed.key] = SourcedEvent(digest, parsed)
            continue
        sources.append(SourceFile(name, "NFSE_XML", content, digest))
        if parsed.key in documents:
            report("DUPLICATE_NFSE_KEY", digest, "Chave NFS-e repetida com conteúdo diferente.")
            continue
        dps_id = parsed.fields["infNFSe/DPS/infDPS/@Id"]
        if dps_id in seen_dps:
            report("DUPLICATE_DPS", digest, "Mais de uma chave de NFS-e para o mesmo identificador DPS.")
        seen_dps.add(dps_id)
        if parsed.xsd_adjustment:
            report(parsed.xsd_adjustment, digest, "Série da DPS conferida pela expressão delimitada da revisão 20260209.", blocking=False)
        documents[parsed.key] = SourcedDocument(digest, parsed)

    if not documents:
        report("NO_NFSE_DOCUMENTS", efd_source.sha256, "Lote sem NFS-e válidas.")
    environments = {entry.document.environment for entry in documents.values()}
    if len(environments) > 1:
        report("MIXED_NFSE_ENVIRONMENTS", "lote",
               f"O lote contém NFS-e de ambientes distintos ({', '.join(sorted(environments))}).")
    for key, event in events.items():
        if key not in documents:
            report("ORPHAN_EVENT", event.source_sha256, "Cancelamento sem documento correspondente no lote.")

    by_key, by_cancelled_number, parties, scoped_efd = _efd_links(efd, company, issues)
    used_records: set[str] = set()
    operations: list[Operation] = []
    revenue_iss: list[Decimal | None] = []
    for key, entry in sorted(documents.items()):
        note = entry.document
        roles = (note.provider_cnpj == company, note.taker_cnpj == company)
        if roles[0] == roles[1] or _period(note.competence) != competence:
            report("NFSE_CONTEXT_MISMATCH", entry.source_sha256, "Empresa ambígua, ausente ou competência divergente na NFS-e.")
            continue
        direction = "REVENUE" if roles[0] else "PURCHASE"
        indicator = "1" if roles[0] else "0"
        event = events.get(key)
        cancellation_unresolved = False
        if note.processed_at < note.issued_at:
            report("NFSE_CHRONOLOGY", entry.source_sha256, "dhProc da NFS-e anterior à emissão da DPS (dhEmi).")
            cancellation_unresolved = True
        if event and event.event.environment != note.environment:
            report("EVENT_CONTEXT_MISMATCH", event.source_sha256, "Ambiente do evento incompatível com a NFS-e.")
            event = None
            cancellation_unresolved = True
        if event and not (note.processed_at <= event.event.occurred_at <= event.event.processed_at):
            report("EVENT_CHRONOLOGY", event.source_sha256,
                   "Cronologia inválida. Esperado dhProc da NFS-e ≤ dhEvento ≤ dhProc do cancelamento.")
            event = None
            cancellation_unresolved = True
        cancelled = event is not None
        candidates = by_key.get(key, [])
        method = "CHV_NFSE"
        if not candidates:
            incomplete_context = False
            for candidate in by_cancelled_number.get(note.number, []):
                if candidate.values.get("IND_OPER") != indicator:
                    continue
                party_match = _party_matches(candidate, parties, note, direction)
                if party_match:
                    candidates.append(candidate)
                if party_match is None:
                    incomplete_context = True
            method = "CANCELLED_DOCUMENT_CONTEXT"
            if not candidates and not cancelled and incomplete_context:
                report("CANCELLATION_CONTEXT_UNVERIFIED", entry.source_sha256,
                       "A100 cancelado com mesmo número e direção, mas sem participante verificável.")
                cancellation_unresolved = True
        matched = candidates[0] if len(candidates) == 1 else None
        if len(candidates) > 1:
            report("AMBIGUOUS_NFSE_LINK", entry.source_sha256, "Mais de um A100 pode representar a NFS-e.")
        if matched and (matched.record_id in used_records or matched.values.get("IND_OPER") != indicator or not _party_matches(matched, parties, note, direction)):
            report("INCOMPATIBLE_NFSE_LINK", entry.source_sha256, "A100 já vinculado ou com direção ou participante incompatível.")
            matched = None
        if matched:
            used_records.add(matched.record_id)
            if (matched.values.get("COD_SIT") == "02") != cancelled:
                report("CANCELLATION_DIVERGENCE", entry.source_sha256,
                       "A100 cancelado sem evento válido ou evento de cancelamento com A100 regular.")
                cancellation_unresolved = True
            amount = matched.values.get("VL_DOC")
            if amount is not None and amount != note.service_value:
                report("DOCUMENT_VALUE_DIVERGENCE", entry.source_sha256, "Valor do A100 diverge do serviço na NFS-e.", blocking=False)
        elif not candidates:
            report("NFSE_WITHOUT_EFD_LINK", entry.source_sha256, "NFS-e sem A100 correspondente.", blocking=False)
        elif not cancelled and any(r.values.get("COD_SIT") == "02" for r in candidates):
            cancellation_unresolved = True

        status = "CANCELLED" if cancelled else "ACTIVE"
        if cancellation_unresolved:
            status = "UNRESOLVED"
        if status == "ACTIVE" and direction == "REVENUE":
            revenue_iss.append(note.iss_value)
        operations.append(Operation(key, note.number, direction, status, note.service_value, entry.source_sha256, matched.record_id if matched else None, method if matched else None, event.source_sha256 if event else None))

    active = [op for op in operations if op.status == "ACTIVE"]
    unresolved = [record for record in scoped_efd if record.record_id not in used_records]
    for record in unresolved:
        report("EFD_WITHOUT_NFSE_LINK", record.record_id, "A100 sem NFS-e correspondente.", blocking=False)
    counts = Counter(op.link_method for op in operations)
    coverage = Coverage(
        len(documents), counts["CHV_NFSE"], counts["CANCELLED_DOCUMENT_CONTEXT"],
        counts[None], len(unresolved),
        sum((op.value for op in active if op.direction == "REVENUE"), Decimal(0)),
        sum((op.value for op in active if op.direction == "PURCHASE"), Decimal(0)),
        sum((op.value for op in operations if op.status == "CANCELLED" and op.direction == "REVENUE"), Decimal(0)),
        _payment(efd, "M200", issues), _payment(efd, "M600", issues),
        _decimal_sum(revenue_iss), sum((op.value for op in active), Decimal(0)),
        sum((op.value for op in active if op.efd_record_id), Decimal(0)),
        _decimal_sum(record.values.get("VL_DOC") for record in unresolved) if efd else None,
    )
    if len(layouts) > 1:
        report("MIXED_NFSE_LAYOUTS", competence,
               "O manifesto aceita uma revisão de XSD por lote. Confira se notas e eventos usam o mesmo leiaute.")
    if schema_revision is None:
        schema_revision = NFSE_102_REVISION if "1.02" in layouts else NFSE_SCHEMA_REVISION
    schema_hash = nfse_schema_hash(schema_revision)
    identity = {
        "contract": INGESTION_CONTRACT_VERSION,
        "parser_version": PARSER_VERSION,
        "company": company,
        "competence": competence,
        "efd": efd_source.sha256,
        "xml": sorted(source.sha256 for source in sources[1:]),
        "schema": schema_revision,
        "schema_sha256": schema_hash,
        "efd_layout_sha256": efd_layout_hash(),
    }
    batch_id = sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return IngestionResult(
        batch_id=batch_id, company_cnpj=company, competence=competence,
        schema_revision=schema_revision, schema_sha256=schema_hash,
        efd_layout_sha256=identity["efd_layout_sha256"], parser_version=PARSER_VERSION,
        sources=tuple(sources), efd=efd, documents=tuple(documents.values()), events=tuple(events.values()),
        operations=tuple(operations), issues=tuple(issues), coverage=coverage,
    )
