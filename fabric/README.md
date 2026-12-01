# Microsoft Fabric

As definições nativas desta pasta são geradas pela integração Git do Fabric, conforme o [DESIGN](../DESIGN.md). Preserve os arquivos e identificadores gerados ao atualizar os itens.

## Fluxo Git

Conectar o workspace de desenvolvimento a uma branch de trabalho deste repositório e à pasta `fabric/`. Revisar o sentido da sincronização inicial e os diffs antes de sincronizar. As mudanças seguem por PR para a `main`.

- **Notebook:** importa a wheel da release; conferir os vínculos de Environment e Lakehouse no destino.
- **Environment:** fixa runtime e dependências. A sincronização atualiza a preparação; publicar antes de usar a nova configuração.
- **Lakehouse:** versionar metadados. Arquivos, tabelas e dados do OneLake exigem preparação e recuperação próprias.
- **Data Pipeline:** conferir parâmetros, conexões e referências aos itens de destino.
- **Semantic Model e Report:** conferir os vínculos entre relatório, modelo e SQL Analytics Endpoint. A integração desses tipos está em preview.

## Ingestão fiscal

Sincronize o [Notebook](ingest_fiscal_batch.Notebook/notebook-content.py), o [Environment](fiscal_ingestion_runtime.Environment) e o [Lakehouse](fiscal_ingestion_lakehouse.Lakehouse) pela integração Git. Em outro workspace, confira o Lakehouse padrão do Notebook e associe o Lakehouse local **com schemas** antes de executar. A definição exportada do Notebook referencia o Lakehouse do workspace de origem.

O Environment usa Runtime 2.0 e as wheels do simulador e de `lxml` em `Libraries/CustomLibraries`. A wheel `0.2.0.dev1` foi construída a partir do commit `e2dd638`, com SHA-256 `4ef4f423260eca947948990194170ced8c2813ab5a62b7d11f557da204d78964`. Publique as alterações do Environment após sincronizar as bibliotecas e confirme o término da publicação. Ao executar pela API, informe o Environment e o Lakehouse na configuração Spark da execução.

1. Enviar uma EFD-Contribuições TXT e os XMLs NFS-e/eventos para uma pasta de lote em `Files`.
2. Informar `PASTA_LOTE` (relativa a `Files`), `CNPJ` e `COMPETENCIA` (`AAAA-MM`). Executar com `PUBLICAR=False` para revisar diagnósticos e cobertura.
3. Habilitar `PUBLICAR` para preservar os originais e persistir o lote. Lotes bloqueados recebem `REJECTED`, com diagnóstico em Bronze e sem publicação Silver.

Os originais ficam em `Files/fiscal_ingestion/originals/<prefixo SHA-256>/<SHA-256>`, com verificação dos bytes. Bronze registra manifesto, linhas EFD, diagnósticos e cobertura; Silver contém documentos, itens, eventos e operações tipados. Dinheiro usa `DECIMAL(24,2)`; percentuais, `DECIMAL(24,6)`; valores ausentes permanecem nulos.

`bronze.ingestion_batches` registra `COMPLETED` **após** as demais gravações. Consumidores devem filtrar esse registro, como faz `SparkDeltaStore.published_rows()`: tabelas físicas podem conter partições ainda não publicadas. Não há transação conjunta entre tabelas. O fluxo exige um escritor serial; reexecução de lote incompleto substitui apenas sua partição, e lote concluído é imutável.

No SQL Analytics Endpoint, conferir as operações disponíveis após a sincronização das tabelas.

```sql
SELECT s.status, s.direction, COUNT(*) AS operations, SUM(s.service_value) AS amount
FROM silver.service_operations AS s
JOIN bronze.ingestion_batches AS b ON b.batch_id = s.batch_id
WHERE b.status = 'COMPLETED'
  AND b.company_cnpj = '99999999000191' AND b.competence = '2026-01'
GROUP BY s.status, s.direction;
```

Os testes locais verificam contratos e recuperação entre gravações. Use o workspace de desenvolvimento para validar alterações na wheel, no acesso ao OneLake, nas operações Delta e na sincronização. [Arquivos e tabelas do Lakehouse](https://learn.microsoft.com/en-us/fabric/data-engineering/lakehouse-notebook-load-data) e [gravação Delta com predicado](https://learn.microsoft.com/en-us/fabric/data-engineering/delta-optimization-and-v-order).

Referências: [conexão Git](https://learn.microsoft.com/en-us/fabric/cicd/git-integration/git-get-started), [tipos suportados](https://learn.microsoft.com/en-us/fabric/cicd/git-integration/intro-to-git-integration), [Environment](https://learn.microsoft.com/en-us/fabric/data-engineering/environment-git-and-deployment-pipeline) e [Lakehouse](https://learn.microsoft.com/en-us/fabric/data-engineering/lakehouse-git-deployment-pipelines).
