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

O Environment usa Runtime 2.0 e as wheels do simulador e de `lxml` em `Libraries/CustomLibraries`. Ao atualizar a wheel do simulador, substitua a versão anterior no Environment e registre no PR a versão, o commit de origem e o SHA-256. Publique as alterações do Environment após sincronizar as bibliotecas e confirme o término da publicação. Ao executar pela API, informe o Environment e o Lakehouse na configuração Spark da execução.

1. Enviar uma EFD-Contribuições TXT e os XMLs NFS-e/eventos para uma pasta de lote em `Files`.
2. Informar `PASTA_LOTE` (relativa a `Files`), `CNPJ` e `COMPETENCIA` (`AAAA-MM`). Executar com `PUBLICAR=False` para revisar diagnósticos e cobertura.
3. Habilitar `PUBLICAR` para preservar os originais e persistir o lote. Lotes bloqueados recebem `REJECTED`, com diagnóstico em Bronze e sem publicação Silver.

Os originais ficam em `Files/fiscal_ingestion/originals/<prefixo SHA-256>/<SHA-256>`, com verificação dos bytes. Bronze registra manifesto, linhas EFD, diagnósticos e cobertura; Silver contém documentos, itens, eventos e operações tipados. Dinheiro usa `DECIMAL(24,2)`; percentuais, `DECIMAL(24,6)`; valores ausentes permanecem nulos.

`bronze.ingestion_batches` registra `COMPLETED` **após** as demais gravações. Consumidores devem filtrar esse registro, como faz `SparkDeltaStore.published_rows()`: tabelas físicas podem conter partições ainda não publicadas. Não há transação conjunta entre tabelas. O fluxo exige um escritor serial; reexecução de lote incompleto substitui apenas sua partição, e lote concluído é imutável.

A versão da última wheel que alterou a ingestão integra a identidade do lote e fica em `bronze.ingestion_batches.parser_version`. Atualize `PARSER_VERSION` quando mudar a interpretação fiscal na ingestão. A primeira publicação com a coluna nova a adiciona à tabela existente, preservando IDs, fingerprints e datas anteriores.

No SQL Analytics Endpoint, use o `batch_id` retornado pelo Notebook para conferir as operações desse lote após a sincronização das tabelas.

```sql
DECLARE @batch_id varchar(64) = '<batch_id>';

SELECT s.status, s.direction, COUNT(*) AS operations, SUM(s.service_value) AS amount
FROM silver.service_operations AS s
JOIN bronze.ingestion_batches AS b ON b.batch_id = s.batch_id
WHERE b.status = 'COMPLETED' AND b.batch_id = @batch_id
GROUP BY s.status, s.direction;
```

Os testes locais verificam contratos e recuperação entre gravações. Use o workspace de desenvolvimento para validar alterações na wheel, no acesso ao OneLake, nas operações Delta e na sincronização. [Arquivos e tabelas do Lakehouse](https://learn.microsoft.com/en-us/fabric/data-engineering/lakehouse-notebook-load-data) e [gravação Delta com predicado](https://learn.microsoft.com/en-us/fabric/data-engineering/delta-optimization-and-v-order).

## Operação pelo Data Pipeline

Vincule o Notebook `operate_tax_simulation` ao Lakehouse com schemas e ao Environment publicado. Confira a referência desse Notebook na atividade **Operar lote fiscal** do Pipeline `tax_reform_simulation_pipeline`. A identidade efetiva da atividade precisa ler os insumos e gravar em `Files` e nas tabelas Delta do Lakehouse. Os diagnósticos fiscais e os arquivos de entrada ficam no OneLake.

1. Envie o TXT e os XMLs para uma pasta em `Files`. Envie as [premissas sintéticas](../examples/data/scenarios_v1.json) em JSON. Para complementar fornecedores, envie opcionalmente um CSV UTF-8 com cabeçalho `ano,cnpj,elegivel,cbs,ibs_estadual,ibs_municipal,origem`. `elegivel` aceita `true` ou `false`. Cada componente aceita `REGULAR`, `SIMPLES` ou `UNKNOWN`. Informe cada fornecedor e ano uma vez, no CSV ou no JSON.
2. Execute com `MODO=PREVIEW`, `PASTA_LOTE`, `CNPJ`, `COMPETENCIA` e `ARQUIVO_PREMISSAS`. Preencha `ARQUIVO_COMPLEMENTOS` quando usado. Os caminhos são relativos a `Files`. Na saída de **Registrar resultado**, consulte `diagnostics_path` para conferir fontes, cobertura e premissas efetivas. Incompatibilidades fiscais geram `REJECTED` com diagnóstico. Uma revisão válida gera `READY` e `review_id`, inclusive quando a cobertura fiscal é parcial.
3. Execute com `MODO=EXECUTE`, os mesmos parâmetros, `REVISAO_ID` e `JUSTIFICATIVA`. Mudança nas fontes, arquivos de configuração ou versão da wheel exige nova revisão. `REJECTED`, `REVIEW_REQUIRED` e `BUSY` são estados de negócio consultáveis na saída. Falhas técnicas aparecem no monitoramento do Pipeline. `COMPLETED` indica publicação técnica, com cobertura fiscal própria por cenário.
4. Consulte os diagnósticos por `attempt_id`, o lote por `batch_id` e a Gold por `simulation_run_id`. Repetições com assinatura equivalente reutilizam o resultado. Uma mudança de premissa pode gerar nova simulação a partir do mesmo lote. Uma retificação fiscal exige nova revisão e preserva os resultados anteriores.

O Pipeline e os caminhos manuais de publicação disputam a mesma trava `Files/.fiscal-publication.lock`. `BUSY` exige aguardar e reexecutar. Após interrupção abrupta, confirme no monitoramento que o processo indicado pelo metadado `attempt` terminou e que os escritores estão parados antes de remover manualmente uma trava abandonada. Reexecute com a mesma revisão para recuperar a publicação. Restrinja a escrita direta no Lakehouse a operadores autorizados, pois alterações feitas fora dos Notebooks não passam pela trava.

As conferências PySpark verificam cardinalidade e proveniência entre Bronze e Silver, presença de chaves e rastreabilidade na Gold e reconciliação do ISS por cenário. O Pipeline e o Notebook manual de simulação aplicam essas conferências antes de concluir a publicação Gold. Use as consultas da seção seguinte com o ID devolvido pelo Pipeline.

## Simulação tributária

Abra o Notebook `run_tax_simulation` com o mesmo Lakehouse e Environment. Informe `BATCH_ID` de uma ingestão concluída e o conteúdo JSON em `PREMISSAS_JSON`. O [exemplo sintético](../examples/data/scenarios_v1.json) declara a data fiscal, as alíquotas em pontos percentuais, as hipóteses de fornecedor e as frações monetárias do Simples entre 0 e 1. Use `PUBLICAR=False` para conferir a saída antes de materializar em Gold.

- `DOCUMENT_2026` usa a base documental na competência do lote. A condição de dispensa do ano-teste fica em `test_relief`. `rtc_net`, quando disponível, representa débitos menos créditos comprovados antes da dispensa.
- `NET_PRICE` usa o preço líquido informado para cada operação. `GROSS_LESS_LEGACY` preserva o bruto e deduz desconto incondicional e tributos legados vigentes com evidência. Em 2029, o ISS explícito em `operations` compõe a base e a projeção de ISS.
- `regular_credit_assumed` permite estimar potencial regular sob hipótese. `simple_credit` recebe hipótese por componente com fonte. `withholding_mode` registra a forma de apuração por componente. O crédito documentado e a evidência de apropriação têm campos distintos. IBS agregado do Simples permanece sem repartição quando faltam valores por componente.
- `simple_credit` e `appropriation` aceitam valores em centavos por `cbs`, `ibs_state` e `ibs_municipal`. Informe `simple_credit_source` ou `appropriation_source` conforme o caso. A apropriação documentada exige operação de compra no regime regular e na competência do ano-teste.
- A base regular publicada é usada no cálculo do crédito. O resumo de ISS soma as projeções arredondadas das receitas ativas. As compras do Simples ficam fora das alíquotas do ano-teste, conforme o art. 348, III, c, da [LC 214/2025](https://www.planalto.gov.br/ccivil_03/leis/lcp/lcp214.htm#art348).

A [referência de testes](../tests/fixtures/rtc_oracle.json) guarda os commits, o hash da base usada, as requisições e os recortes das respostas. Para repetir o confronto, gere a base SQLite com `flyway:migrate` no checkout do Regime Regular e copie `calculadora/db/calculadora-pro.db` para o checkout do Simples. Com Java 25, construa os JARs pelo Maven Wrapper e execute no perfil `offline`, com `--server.address=127.0.0.1`. Envie os JSONs aos endpoints registrados sob `/api` e compare os campos selecionados. O pytest usa as respostas versionadas. [Regime Regular 1.7.3](https://github.com/ReceitaFederal/calculadora-rtc-regime-regular/tree/354241487cc78173aa4836084b4a29c4da29d353) · [Simples Nacional 1.0.2](https://github.com/ReceitaFederal/calculadora-rtc-simples-nacional/tree/f90b6525e6d5823e784baecfc6fef0ad2f04b74f).

Gold registra `simulation_runs`, `simulation_detail`, `simulation_summary` e `source_trace`. Consuma uma execução e um cenário de cada vez. O manifesto `COMPLETED` é gravado após as demais tabelas. `coverage_status` e `coverage_reasons_json` indicam a disponibilidade fiscal. A mesma assinatura reutiliza a execução e uma alteração nas premissas gera outro ID. Use um único escritor e dimensione o recorte ao volume que cabe na sessão Spark.

```sql
DECLARE @run_id varchar(64) = '<simulation_run_id>';

SELECT s.scenario_year, s.simple_share, s.coverage_status, s.active_operations,
       s.rtc_debit_known, s.rtc_credit_potential_known, s.rtc_net
FROM gold.simulation_summary AS s
JOIN gold.simulation_runs AS r ON r.simulation_run_id = s.simulation_run_id
WHERE r.status = 'COMPLETED' AND r.simulation_run_id = @run_id
ORDER BY s.scenario_year, s.simple_share;
```

[Conexão Git](https://learn.microsoft.com/en-us/fabric/cicd/git-integration/git-get-started) · [Environment](https://learn.microsoft.com/en-us/fabric/data-engineering/environment-git-and-deployment-pipeline) · [Lakehouse](https://learn.microsoft.com/en-us/fabric/data-engineering/lakehouse-git-deployment-pipelines).
