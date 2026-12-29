"""Pré-validação, confirmação e publicação operacional de um lote revisado."""

import csv
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
from importlib.metadata import version
from io import StringIO
import json
from pathlib import Path
from time import monotonic
from uuid import UUID, uuid4

from .fabric_delta import SparkDeltaStore, publish_ingestion
from .normalization import IngestionResult, ingest_fiscal_batch, normalize_cnpj
from .operation_checks import check_gold, check_silver
from .operation_guard import PublicationBusy
from .simulation import calculate_simulation, canonical_json, prepare_simulation, validate_simulation_preview
from .simulation_delta import SparkSimulationStore, publish_simulation
from .simulation_input import load_batch, preview_inputs


CONTROL = "fiscal_operation"
WHEEL_VERSION = version("tax-reform-impact-simulator")
SUPPLIER_FIELDS = {"ano", "cnpj", "elegivel", "cbs", "ibs_estadual", "ibs_municipal", "origem"}


def _child(root, relative):
    candidate = (root / relative).resolve()
    if candidate == root or not relative or not candidate.is_relative_to(root) or Path(relative).is_absolute():
        raise ValueError("Informe um caminho relativo dentro de Files.")
    if candidate.is_relative_to(root / CONTROL) or candidate.is_relative_to(root / "fiscal_ingestion"):
        raise ValueError("Selecione arquivos de entrada fora dos diretórios internos do simulador.")
    return candidate


def read_fiscal_lot(files_root, folder, company, competence):
    incoming = _child(files_root.resolve(), folder)
    if not incoming.is_dir():
        raise ValueError("A pasta do lote não existe.")
    paths = sorted(path for path in incoming.rglob("*") if path.is_file())
    efd = [path for path in paths if path.suffix.lower() == ".txt"]
    xml = [path for path in paths if path.suffix.lower() == ".xml"]
    if len(efd) != 1 or not xml:
        raise ValueError("O lote exige uma EFD TXT e ao menos um XML de NFS-e ou evento.")
    if any(not path.resolve().is_relative_to(incoming) for path in [*efd, *xml]):
        raise ValueError("O lote contém caminho que sai da pasta selecionada.")
    return ingest_fiscal_batch(efd[0].read_bytes(), {path.relative_to(incoming).as_posix(): path.read_bytes() for path in xml},
                              company_cnpj=company, competence=competence,
                              efd_filename=efd[0].relative_to(incoming).as_posix())


def _include_suppliers(config, contents):
    reader = csv.DictReader(StringIO(contents.decode("utf-8-sig")))
    fields = reader.fieldnames or []
    if set(fields) not in (SUPPLIER_FIELDS, SUPPLIER_FIELDS | {"scenario_date"}) or len(fields) != len(set(fields)):
        raise ValueError("Cabeçalho inválido no CSV de complementos por fornecedor.")
    scenarios = {scenario["date"][:4]: scenario for scenario in config["scenarios"]}
    for row in reader:
        if not all(row.get(name) and row[name].strip() for name in SUPPLIER_FIELDS) or None in row:
            raise ValueError("Complemento de fornecedor incompleto.")
        if row["ano"] not in scenarios or row["elegivel"].lower() not in {"true", "false"}:
            raise ValueError("Ano ou elegibilidade incompatível no complemento de fornecedor.")
        day = row.get("scenario_date")
        if (row["ano"] == "2027" or day) and day != scenarios[row["ano"]]["date"]:
            raise ValueError("scenario_date deve coincidir com a data da projeção do fornecedor.")
        company = normalize_cnpj(row["cnpj"])
        suppliers = scenarios[row["ano"]].setdefault("suppliers", {})
        if company in suppliers:
            raise ValueError("Complemento repetido para fornecedor e ano.")
        suppliers[company] = {"eligible": row["elegivel"].lower() == "true", "source": row["origem"],
                              "components": {"cbs": row["cbs"], "ibs_state": row["ibs_estadual"],
                                             "ibs_municipal": row["ibs_municipal"]}}


@dataclass(frozen=True)
class Prepared:
    lot: IngestionResult
    assumptions: dict
    signature: str
    inputs: dict


def prepare(files_root, folder, company, competence, assumptions_path, suppliers_path=""):
    lot = read_fiscal_lot(files_root, folder, company, competence)
    source = _child(files_root.resolve(), assumptions_path).read_bytes()
    suppliers = _child(files_root.resolve(), suppliers_path).read_bytes() if suppliers_path else None
    config = json.loads(source.decode("utf-8-sig"), parse_float=Decimal)
    if not isinstance(config, dict):
        raise ValueError("O JSON de premissas deve conter um objeto.")
    if suppliers is not None:
        _include_suppliers(config, suppliers)
    inputs = {
        "folder": folder, "company_cnpj": lot.company_cnpj, "competence": lot.competence,
        "batch_id": lot.batch_id, "parser_version": lot.parser_version, "schema_sha256": lot.schema_sha256,
        "wheel_version": WHEEL_VERSION, "assumptions_path": assumptions_path,
        "assumptions_sha256": sha256(source).hexdigest(), "suppliers_path": suppliers_path,
        "suppliers_sha256": sha256(suppliers).hexdigest() if suppliers is not None else None,
        "files": sorted((item.name, item.kind, item.sha256) for item in lot.sources),
    }
    return Prepared(lot, config, sha256(canonical_json(inputs).encode()).hexdigest(), inputs)


def _write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{uuid4().hex}.tmp")
    try:
        temporary.write_text(canonical_json(data) + "\n", encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def run_operation(files_root, spark, lock, *, mode, folder, company, competence, assumptions_path,
                  suppliers_path="", review_id="", attempt_id="", reason="", actor=""):
    if mode not in {"PREVIEW", "EXECUTE"}:
        raise ValueError("Selecione PREVIEW ou EXECUTE.")
    if not actor or (mode == "EXECUTE" and (not review_id or not reason.strip())):
        raise ValueError("A execução exige revisão e justificativa. Identifique o operador.")
    attempt_id = str(UUID(attempt_id)) if attempt_id else str(uuid4())
    directory = files_root / CONTROL
    path = directory / "attempts" / attempt_id / f"{uuid4().hex}.json"
    began = monotonic()
    response = {"attempt_id": attempt_id, "mode": mode, "actor": actor, "reason": reason,
                "started_at": datetime.now(timezone.utc).isoformat(), "review_id": review_id or None}

    try:
        prepared = prepare(files_root, folder, company, competence, assumptions_path, suppliers_path)
        lot = prepared.lot
        response.update(batch_id=lot.batch_id, coverage=asdict(lot.coverage), issues=[asdict(issue) for issue in lot.issues])
        response["inputs"] = prepared.inputs
        if mode == "PREVIEW":
            response["status"] = "REJECTED"
            response["effective_assumptions"] = prepared.assumptions
            if lot.publishable:
                regime, operations = preview_inputs(lot)
                try:
                    response["effective_assumptions"] = validate_simulation_preview(
                        regime, operations, lot.competence, prepared.assumptions,
                    )
                except ValueError as error:
                    response["simulation_error"] = str(error)
                else:
                    from .transition import periods

                    response["projection_periods"] = list(periods(response["effective_assumptions"]).values())
                    review = str(uuid4())
                    response.update(status="READY", review_id=review)
                    _write_json(directory / "reviews" / f"{review}.json", response | {"signature": prepared.signature})
        else:
            reviewed_path = directory / "reviews" / f"{UUID(review_id)}.json"
            review = json.loads(reviewed_path.read_text(encoding="utf-8")) if reviewed_path.is_file() else {}
            if review.get("signature") != prepared.signature or not lot.publishable:
                response["status"] = "REVIEW_REQUIRED"
            else:
                _write_json(path, response | {"status": "STARTED"})
                with lock(attempt_id=attempt_id):
                    _publish(prepared, spark, files_root, response)
    except PublicationBusy:
        response["status"] = "BUSY"
    except Exception as error:
        response.update(status="FAILED", error=type(error).__name__)
        raise
    finally:
        response["seconds"] = round(monotonic() - began, 3)
        _write_json(path, response)

    compact = {key: response[key] for key in ("attempt_id", "status", "review_id", "batch_id", "simulation_run_id",
                                              "batch_reused", "simulation_reused", "seconds") if key in response}
    return compact | {"diagnostics_path": path.relative_to(files_root).as_posix()}


def _publish(prepared, spark, files_root, response):
    lot = prepared.lot
    receipt = publish_ingestion(lot, SparkDeltaStore(spark), files_root)
    if receipt.status != "COMPLETED":
        raise ValueError("A simulação exige lote concluído.")
    response["batch_reused"] = receipt.reused
    check_silver(spark, lot.batch_id, lot.company_cnpj, lot.competence, lot.coverage.document_count)
    batch = load_batch(spark, lot.batch_id)
    plan = prepare_simulation(batch, prepared.assumptions)
    run_id = plan.run["simulation_run_id"]
    response["simulation_run_id"] = run_id
    store = SparkSimulationStore(spark)
    existing = store.completed_run(run_id)
    if existing is not None:
        if any(existing[key] != value for key, value in plan.run.items()):
            raise ValueError("A simulação concluída diverge da assinatura revisada.")
        check_gold(spark, plan, batch.operations)
    else:
        result = calculate_simulation(batch, plan)
        publish_simulation(result, store, before_complete=lambda: check_gold(spark, plan, batch.operations))
    response.update(status="COMPLETED", simulation_reused=existing is not None)
