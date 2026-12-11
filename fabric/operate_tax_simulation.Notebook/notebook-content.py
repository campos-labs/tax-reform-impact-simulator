# Fabric notebook source

# METADATA ********************

# META {
# META   "kernel_info": {
# META     "name": "synapse_pyspark"
# META   },
# META   "dependencies": {
# META     "lakehouse": {
# META       "default_lakehouse": "2d87374d-352c-4a80-9fec-0eb561ff3817",
# META       "default_lakehouse_name": "fiscal_ingestion_lakehouse",
# META       "default_lakehouse_workspace_id": "aabe1e6d-9589-480b-bcbf-25db51fad907",
# META       "known_lakehouses": [
# META         {
# META           "id": "2d87374d-352c-4a80-9fec-0eb561ff3817"
# META         }
# META       ]
# META     },
# META     "environment": {
# META       "environmentId": "5ac1f5f0-f9ea-827b-459e-ae2429cb79d3",
# META       "workspaceId": "00000000-0000-0000-0000-000000000000"
# META     }
# META   }
# META }

# PARAMETERS CELL ********************

MODO = "PREVIEW"
PASTA_LOTE = ""
CNPJ = ""
COMPETENCIA = ""
ARQUIVO_PREMISSAS = ""
ARQUIVO_COMPLEMENTOS = ""
REVISAO_ID = ""
JUSTIFICATIVA = ""
TENTATIVA_ID = ""


# CELL ********************

import json
from functools import partial
from pathlib import Path

import notebookutils
from tax_reform_impact_simulator.fiscal_operation import run_operation
from tax_reform_impact_simulator.operation_guard import one_lake_writer

context = notebookutils.runtime.context
if not context.get("defaultLakehouseId"):
    raise ValueError("Anexe o Lakehouse padrão com schemas antes de executar.")
if not PASTA_LOTE or not CNPJ or not COMPETENCIA or not ARQUIVO_PREMISSAS:
    raise ValueError("Informe pasta do lote, CNPJ, competência e arquivo de premissas.")
result = run_operation(Path("/lakehouse/default/Files"), spark,
    partial(one_lake_writer, context, notebookutils.credentials.getToken),
    mode=MODO, folder=PASTA_LOTE, company=CNPJ, competence=COMPETENCIA,
    assumptions_path=ARQUIVO_PREMISSAS, suppliers_path=ARQUIVO_COMPLEMENTOS,
    review_id=REVISAO_ID, attempt_id=TENTATIVA_ID, reason=JUSTIFICATIVA,
    actor=context.get("userName") or context.get("userId") or "",
)
print(json.dumps(result, ensure_ascii=False, indent=2))


# CELL ********************

if context.get("isForPipeline"):
    notebookutils.notebook.exit(json.dumps(result, ensure_ascii=False))

