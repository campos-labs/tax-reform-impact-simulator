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

# MARKDOWN ********************

# # Ingestão fiscal — Bronze e Silver
# 
# Importar este Notebook no workspace de desenvolvimento, anexar um Lakehouse com schemas e selecionar o Environment publicado com a wheel desta versão.
# 
# A primeira execução apenas interpreta os arquivos. Revise os diagnósticos e a cobertura antes de habilitar `PUBLICAR`. Um único escritor deve operar o Lakehouse. A publicação grava os originais, substitui somente a partição do lote e registra a conclusão por último.


# PARAMETERS CELL ********************

# Parâmetros obrigatórios; pasta relativa a Files do Lakehouse padrão.
PASTA_LOTE = ""
CNPJ = ""
COMPETENCIA = ""
PUBLICAR = False


# CELL ********************

from dataclasses import asdict
from pathlib import Path
import json

import notebookutils
from tax_reform_impact_simulator.normalization import ingest_fiscal_batch
from tax_reform_impact_simulator.fabric_delta import SparkDeltaStore, publish_ingestion

if not PASTA_LOTE or not CNPJ or not COMPETENCIA:
    raise ValueError("Informe PASTA_LOTE, CNPJ e COMPETENCIA (AAAA-MM).")
if not notebookutils.runtime.context.get("defaultLakehouseId"):
    raise ValueError("Anexe um Lakehouse padrão e reinicie a sessão.")

files_root = Path("/lakehouse/default/Files").resolve()
incoming = (files_root / PASTA_LOTE).resolve()
if incoming == files_root or not incoming.is_relative_to(files_root) or not incoming.is_dir():
    raise ValueError("PASTA_LOTE deve identificar uma pasta existente dentro de Files.")

files = sorted(path for path in incoming.rglob("*") if path.is_file())
efd_files = [path for path in files if path.suffix.lower() == ".txt"]
xml_files = [path for path in files if path.suffix.lower() == ".xml"]
if len(efd_files) != 1 or not xml_files:
    raise ValueError("O lote deve conter exatamente uma EFD TXT e ao menos um XML NFS-e/evento.")
if any(not path.resolve().is_relative_to(incoming) for path in files):
    raise ValueError("O lote contém caminho que sai da pasta selecionada.")
result = ingest_fiscal_batch(
    efd_files[0].read_bytes(),
    {path.relative_to(incoming).as_posix(): path.read_bytes() for path in xml_files},
    company_cnpj=CNPJ,
    competence=COMPETENCIA,
    efd_filename=efd_files[0].relative_to(incoming).as_posix(),
)


# CELL ********************

print(json.dumps({
    "batch_id": result.batch_id,
    "publishable": result.publishable,
    "coverage": asdict(result.coverage),
    "issues": [asdict(issue) for issue in result.issues],
}, ensure_ascii=False, indent=2, default=str))


# CELL ********************

if PUBLICAR:
    store = SparkDeltaStore(spark)
    from tax_reform_impact_simulator.operation_guard import one_lake_writer
    import notebookutils
    with one_lake_writer(notebookutils.runtime.context, notebookutils.credentials.getToken):
        receipt = publish_ingestion(result, store, files_root)
    print(json.dumps(asdict(receipt), ensure_ascii=False, indent=2))
    if receipt.status == "COMPLETED":
        display(store.published_rows("silver.service_operations").filter(
            "batch_id = '" + receipt.batch_id + "'"
        ))
else:
    print("Pré-validação concluída; habilite PUBLICAR após revisar o lote.")

