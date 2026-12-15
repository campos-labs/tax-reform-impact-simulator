"""Conferência de complementos e publicação analítica pelo Pipeline operacional."""

from datetime import datetime, timezone
from hashlib import sha256
import json
from time import monotonic
from uuid import UUID, uuid4

from .analytics import digest
from .analytics_delta import publish_projection, read_projection
from .bi_refresh import refresh_bi
from .fiscal_operation import CONTROL, WHEEL_VERSION, _child, _write_json
from .managerial import parse_management
from .operation_guard import PublicationBusy


def _signature(info, projection):
    # A assinatura da revisão inclui os bytes originais. A versão usa valores normalizados.
    return digest({
        "inputs": info,
        "analytical_version_id": projection.version_id,
        "scenarios": projection.scenarios,
        "components": sorted(projection.documents, key=lambda row: (
            row["scenario_key"], row["nfse_key"], row["component"],
        )),
        "management": projection.management,
    })


def _review(directory, response, inputs, signature, projection):
    review_id = str(uuid4())
    folder = directory / "reviews" / review_id
    folder.mkdir(parents=True)
    for name, contents in inputs.items():
        if contents is not None:
            (folder / f"{name}.csv").write_bytes(contents)
    response.update(status="READY", review_id=review_id)
    _write_json(folder / "review.json", response | {
        "signature": signature, "scenarios": projection.scenarios, "management": projection.management,
    })


def run_analysis(files_root, spark, lock, *, mode, run_id, bridge_path="", cash_path="",
                 review_id="", attempt_id="", reason="", actor="", version_id="", bi_context=None):
    if mode not in {"PREVIEW_ANALYSIS", "EXECUTE_ANALYSIS", "REFRESH_BI"} or not actor.strip():
        raise ValueError("Informe o modo e o operador da análise.")
    if mode == "REFRESH_BI" and (not version_id or not run_id or not reason.strip() or not bi_context):
        raise ValueError("A atualização exige simulação, versão analítica, justificativa e contexto do BI.")
    if mode == "EXECUTE_ANALYSIS" and (not review_id or not reason.strip()):
        raise ValueError("A publicação exige revisão e justificativa.")
    attempt = str(UUID(attempt_id)) if attempt_id else str(uuid4())
    directory = files_root / CONTROL / "analytics"
    path = directory / "attempts" / attempt / f"{uuid4().hex}.json"
    response = {"attempt_id": attempt, "mode": mode, "actor": actor, "reason": reason,
                "started_at": datetime.now(timezone.utc).isoformat(), "simulation_run_id": run_id,
                "diagnostics_path": path.relative_to(files_root).as_posix(), "review_id": review_id or None}
    start = monotonic()
    try:
        if mode == "REFRESH_BI":
            response.update(analytical_version_id=version_id, status="STARTED")
            _write_json(path, response)
            with lock(attempt_id=attempt):
                response.update(refresh_bi(spark, *bi_context, run_id, version_id, release=False))
                response["status"] = "COMPLETED" if response["bi_status"] == "AVAILABLE" else "FAILED"
        else:
            inputs = {key: _child(files_root.resolve(), name).read_bytes() if name else None
                      for key, name in (("bridge", bridge_path), ("cash", cash_path))}
            info = {"wheel": WHEEL_VERSION, "bridge_path": bridge_path, "cash_path": cash_path,
                    "hashes": {key: sha256(data).hexdigest() for key, data in inputs.items() if data is not None}}
            response["inputs"] = info
            try:
                management = parse_management(**inputs)
                projection = read_projection(spark, run_id, management)
            except ValueError as error:
                response.update(status="REJECTED", diagnostic=str(error))
            else:
                response["analytical_version_id"] = projection.version_id
                signature = _signature(info, projection)
                if mode == "PREVIEW_ANALYSIS":
                    _review(directory, response, inputs, signature, projection)
                else:
                    folder = directory / "reviews" / str(UUID(review_id))
                    saved = folder / "review.json"
                    review = json.loads(saved.read_text(encoding="utf-8")) if saved.is_file() else {}
                    if review.get("signature") != signature or any(
                        not (folder / f"{key}.csv").is_file() or (folder / f"{key}.csv").read_bytes() != data
                        for key, data in inputs.items() if data is not None
                    ):
                        response["status"] = "REVIEW_REQUIRED"
                    else:
                        _write_json(path, response | {"status": "STARTED"})
                        with lock(attempt_id=attempt):
                            reused = publish_projection(spark, projection)
                            response.update(status="COMPLETED", analytical_reused=reused, bi_status="NOT_REQUESTED")
                            if bi_context:
                                response["bi_status"] = "PENDING"
                                _write_json(path, response)
                                response.update(refresh_bi(spark, *bi_context, run_id, projection.version_id, release=True))
    except PublicationBusy:
        response["status"] = "BUSY"
    except Exception as error:
        response.update(status="FAILED", error=type(error).__name__)
        raise
    finally:
        response["seconds"] = round(monotonic() - start, 3)
        _write_json(path, response)
    return {k: v for k, v in response.items() if k not in {"actor", "reason", "inputs", "started_at", "diagnostic"}}
