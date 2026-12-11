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

BATCH_ID = ""
PREMISSAS_JSON = ""
PUBLICAR = False


# CELL ********************

from dataclasses import asdict
from decimal import Decimal
import json

from tax_reform_impact_simulator.simulation import simulate
from tax_reform_impact_simulator.simulation_delta import SparkSimulationStore, publish_simulation
from tax_reform_impact_simulator.simulation_input import load_batch

if not BATCH_ID or not PREMISSAS_JSON:
    raise ValueError("Informe BATCH_ID de um lote concluído e PREMISSAS_JSON.")

premissas = json.loads(PREMISSAS_JSON, parse_float=Decimal)
lote = load_batch(spark, BATCH_ID)
resultado = simulate(lote, premissas)
print(json.dumps({"simulation_run_id": resultado.run_id, "scenarios": resultado.summary},
                 ensure_ascii=False, default=str, indent=2))
if PUBLICAR:
    store = SparkSimulationStore(spark)
    from tax_reform_impact_simulator.operation_guard import one_lake_writer
    import notebookutils
    with one_lake_writer(notebookutils.runtime.context, notebookutils.credentials.getToken):
        receipt = publish_simulation(resultado, store)
    print(json.dumps(asdict(receipt), ensure_ascii=False))

