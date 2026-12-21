"""Atualização transacional do modelo de impacto no workspace do Notebook."""

from decimal import Decimal
import json
import re
from time import sleep
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import UUID

from . import bi_publication


TABLES = {"Scenarios": "impact_scenarios", "Components": "impact_components",
          "Management": "impact_management", "Publications": "bi_publications", "Access": "bi_access"}


def _request(get_token, url, body=None):
    headers = {"Authorization": f"Bearer {get_token('pbi')}", "Content-Type": "application/json"}
    request = Request(url, data=None if body is None else json.dumps(body).encode(), headers=headers)
    with urlopen(request, timeout=60) as response:
        return response.headers, json.loads(response.read() or "{}", parse_float=Decimal)


def _query(get_token, model, expression):
    _, data = _request(get_token, model + "/executeQueries", {
        "queries": [{"query": "EVALUATE " + expression}], "serializerSettings": {"includeNulls": True},
    })
    result, = data["results"]
    if result.get("error"):
        raise ValueError("Consulta DAX incompleta.")
    table, = result["tables"]
    return table["rows"]


def _binding(get_token, model, workspace, lakehouse):
    rows = _query(get_token, model, "TABLETRAITS()")
    sources = {row["[TableName]"]: row for row in rows}
    for name, physical in TABLES.items():
        row = sources[name]
        path = f"/{workspace}/{lakehouse}/tables/gold/{physical}"
        if (row["[StorageMode]"] != "DirectLake" or row["[DirectLakeFallbackInfo]"]
                or row["[DirectLakeUri]"].rstrip("/").lower() != path):
            raise ValueError("Modo de armazenamento ou origem do modelo incompatível.")


def _counts(run_id, version_id):
    return f"""ROW(
        "scenario_count", CALCULATE(COUNTROWS(Scenarios), Scenarios[simulation_run_id] = "{run_id}"),
        "component_count", CALCULATE(COUNTROWS(Components), Components[simulation_run_id] = "{run_id}"),
        "management_count", CALCULATE(COUNTROWS(Management), Management[simulation_run_id] = "{run_id}",
            Management[analytical_version_id] = "{version_id}"),
        "publication_count", CALCULATE(COUNTROWS(Publications), Publications[simulation_run_id] = "{run_id}",
            Publications[analytical_version_id] = "{version_id}")
    )"""


def _business(run_id, version_id):
    return f"""CALCULATETABLE(
        SUMMARIZECOLUMNS(Scenarios[scenario_key],
            "integrity", [Versão única], "credit", [Crédito potencial],
            "balance", [Saldo potencial], "net", [Saldo apropriável],
            "result", [Resultado projetado], "cash", [Caixa da competência]),
        Scenarios[simulation_run_id] = "{run_id}",
        Publications[analytical_version_id] = "{version_id}")"""


def _expected(spark, run_id, version_id, count):
    from pyspark.sql import functions as F

    fiscal = spark.table(bi_publication.SCENARIOS).where(
        F.col("simulation_run_id") == run_id
    ).select("scenario_key", "rtc_credit_potential_known", "rtc_net_potential", "rtc_net")
    managerial = spark.table(bi_publication.MANAGEMENT).where(
        F.col("analytical_version_id") == version_id
    ).groupBy("scenario_key").agg(F.max("projected_result").alias("result"),
                                  F.max("total_payment_need").alias("cash"))
    rows = fiscal.join(managerial, "scenario_key").take(count + 1)
    if len(rows) != count or len({r[0] for r in rows}) != count:
        raise ValueError("Versão analítica inconsistente.")
    return {r[0]: tuple(r[1:]) for r in rows}


def _validate_business(rows, expected):
    fields = ("[credit]", "[balance]", "[net]", "[result]", "[cash]")
    keys = set()
    for row in rows:
        key = row["Scenarios[scenario_key]"]
        if (key in keys or row["[integrity]"] is not True
                or tuple(row[f] for f in fields) != expected.get(key)):
            raise ValueError("Resultado DAX divergente.")
        keys.add(key)
    if not keys or keys != set(expected):
        raise ValueError("Cenários ausentes ou inesperados.")


def _wait(get_token, model, request_id):
    for _ in range(60):
        sleep(5)
        _, history = _request(get_token, model + "/refreshes?$top=10")
        for row in history["value"]:
            if row.get("requestId") != request_id:
                continue
            if row["status"] == "Completed":
                return
            if row["status"] in {"Failed", "Cancelled", "Disabled"}:
                raise RuntimeError("Atualização interrompida.")
    raise TimeoutError("Atualização não confirmada. Verifique o histórico antes de repetir.")


def refresh_bi(spark, context, get_token, run_id, version_id, *, release):
    """Chamado sob a trava de publicação. Nunca registrar tokens ou corpos de erros HTTP."""
    result = {"bi_status": "FAILED", "bi_stage": "CONTEXT"}
    try:
        workspace = UUID(context["currentWorkspaceId"])
        lakehouse = UUID(context["defaultLakehouseId"])
        if UUID(context.get("defaultLakehouseWorkspaceId") or str(workspace)) != workspace:
            raise ValueError("Lakehouse de outro workspace.")
        if not all(re.fullmatch("[a-f0-9]{64}", key) for key in (run_id, version_id)):
            raise ValueError("Identificadores inválidos.")
        result["bi_stage"] = "RELEASE" if release else "VERIFY"
        check = bi_publication.release if release else bi_publication.verify
        publication = check(spark, run_id, version_id)
        result["bi_stage"] = "BINDING"
        datasets = f"https://api.powerbi.com/v1.0/myorg/groups/{workspace}/datasets"
        _, items = _request(get_token, datasets)
        item, = [row for row in items["value"] if row["name"] == "impact_model"]
        model = f"{datasets}/{UUID(item['id'])}"
        _binding(get_token, model, workspace, lakehouse)
        result["bi_stage"] = "REFRESH"
        headers, _ = _request(get_token, model + "/refreshes", {
            "type": "full", "commitMode": "transactional", "retryCount": 0,
        })
        location = headers.get("Location", "").rstrip("/")
        request_id = str(UUID(location.split("/")[-1] or headers["x-ms-request-id"]))
        result["bi_refresh_id"] = request_id
        _wait(get_token, model, request_id)
        result["bi_stage"] = "DAX"
        row, = _query(get_token, model, _counts(run_id, version_id))
        expected = {f"[{key}]": publication[key] for key in ("scenario_count", "component_count", "management_count")}
        if row != expected | {"[publication_count]": 1}:
            raise ValueError("DAX diverge da publicação.")
        _validate_business(
            _query(get_token, model, _business(run_id, version_id)),
            _expected(spark, run_id, version_id, publication["scenario_count"]),
        )
        _binding(get_token, model, workspace, lakehouse)
        result.update(bi_status="AVAILABLE", bi_stage="VALIDATED")
    except Exception as error:
        result["bi_error"] = type(error).__name__
        result["bi_reason"] = {
            "CONTEXT": "INVALID_CONTEXT", "RELEASE": "RELEASE_FAILED",
            "VERIFY": "PUBLICATION_NOT_VERIFIED", "BINDING": "SOURCE_NOT_VERIFIED",
            "REFRESH": "CHECK_REFRESH_HISTORY", "DAX": "MODEL_NOT_RECONCILED",
        }[result["bi_stage"]]
        if isinstance(error, HTTPError):
            result["bi_http_status"] = error.code
    return result
