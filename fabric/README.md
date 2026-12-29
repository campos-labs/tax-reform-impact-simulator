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

## Análise de impacto

1. No mesmo Pipeline, informe `MODO=PREVIEW_ANALYSIS` e `SIMULACAO_ID` de uma execução fiscal concluída. Envie os [complementos](#complementos-gerenciais) a `Files` e informe os caminhos relativos em `ARQUIVO_PONTE` e `ARQUIVO_CAIXA`. Ambos são opcionais. A omissão pode deixar resultados gerenciais indisponíveis.
2. Confira o retorno de **Registrar resultado** e o arquivo `Files/fiscal_operation/analytics/reviews/<review_id>/review.json` quando o estado for `READY`. Confira as fontes, os cenários, os componentes de caixa e os grupos da ponte. Em caso de `REJECTED`, consulte `diagnostics_path`. Um cenário parcial pode ser publicado com suas limitações.
3. Repita os parâmetros com `MODO=EXECUTE_ANALYSIS`, `REVISAO_ID` e `JUSTIFICATIVA`. Mudanças nos arquivos, caminhos, versão do pacote ou dados revisados exigem outra conferência. Uma nova revisão com premissas equivalentes, inclusive `0.50` e `0.5`, reutiliza a versão (`analytical_reused`). Uma alteração econômica gera outro `analytical_version_id` para a mesma execução.
4. Em `BUSY`, aguarde a liberação da trava. Em falha técnica, confira o diagnóstico em `Files/fiscal_operation/analytics/attempts/<attempt_id>` e repita a execução conferida. O escritor compara as projeções já gravadas antes de reutilizá-las. Nunca apague resultados para repetir uma execução.
5. Confira a versão concluída no endpoint SQL. Se as novas tabelas ainda não estiverem visíveis, aguarde a sincronização de metadados. Verifique também os valores consultados após atualizar o modelo.

```sql
DECLARE @version varchar(64) = '<analytical_version_id>';
WITH management AS (
    SELECT scenario_key, MAX(baseline_result) AS baseline_result,
           MAX(projected_result) AS projected_result, MAX(result_change) AS result_change,
           MAX(total_payment_need) AS total_payment_need
    FROM gold.impact_management
    WHERE analytical_version_id = @version
    GROUP BY scenario_key
    HAVING COUNT(*) = 13 AND COUNT(DISTINCT bridge_group) = 6 AND COUNT(DISTINCT cash_component) = 7
)
SELECT s.scenario_year, s.share_ppm, s.rtc_debit, s.rtc_credit_potential_known,
       s.rtc_net_potential, s.potential_coverage_status, s.rtc_net, s.coverage_status,
       m.baseline_result, m.projected_result, m.result_change, m.total_payment_need
FROM gold.impact_scenarios AS s
JOIN management AS m ON m.scenario_key = s.scenario_key
ORDER BY s.scenario_year, s.share_ppm;
```

Use `gold.impact_scenarios` como lado único de `scenario_key` para filtrar `gold.impact_components` e `gold.impact_management`. Não junte as duas tabelas de detalhe diretamente. No consumo gerencial valide também a presença da versão no cenário. Não agregue carteiras repetidas entre cenários ou versões.

* Para cargas bruta, líquida potencial e líquida apropriável use respectivamente `rtc_debit`, `rtc_net_potential` e `rtc_net`, identificando o denominador positivo (`active_revenue` ou `rtc_revenue_base`). Consulte `potential_coverage_reasons` e `coverage_reasons_json`. Parcelas conhecidas isoladas não suprem lacunas.
* Para detalhar por serviço e classificação, some `document_value` e `document_base` na linha CBS de cada documento ativo. `component_base` se repete entre tributos. Respeite direção e status. Use `nfse_key`, hashes e `efd_record_id` para rastrear a operação.
* Divida `share_ppm` e `regular_ppm` por um milhão para obter frações. Nas alíquotas `nominal_rate_scaled` e `effective_rate_scaled`, a mesma divisão recupera a unidade original. Preserve moeda decimal fixa. Calcule variação relativa somente com `result_change_base` disponível.

## Complementos gerenciais

Use os CSVs opcionais de [ponte](../examples/data/management/bridge.csv) e [caixa](../examples/data/management/cash.csv) em UTF-8, com vírgula como separador e cabeçalhos na ordem dos exemplos. Identifique a origem em `source` e informe cada grupo ou componente uma vez por `scenario_year` e `simple_share`. A fração vai de 0 a 1 com precisão de até seis casas decimais. O cenário deve existir na execução fiscal.

Informe valores em reais, sem sinal ou separador de milhar, com ponto decimal e precisão de centavos. Use zero explícito quando aplicável. Campos vazios preservam lacunas. A projeção verifica valores e agregados até R$ 922.337.203.685.477,58 em módulo.

Em `gold.impact_management`, filtre uma única `version_scenario_key` antes de totalizar. As seis linhas da ponte usam `bridge_group` e as sete de caixa usam `cash_component`. Consulte `bridge_reason` e `cash_reason` para identificar dados insuficientes.

### Ponte de resultado

Informe totais revisados da mesma competência em `baseline` (legado) e `projected` (cenário). Esses totais substituem a soma dos documentos. Revise a separação dos grupos na origem, pois o arquivo agregado não identifica lançamentos individuais repetidos entre grupos.

| `bridge_group` | Composição e ajuste |
|---|---|
| `REVENUE` | Em `GROSS`, deduzir uma vez o débito RTC da receita projetada. Em `NET`, o débito é apenas informativo em `rtc_debit_info`. |
| `DEDUCTIONS` | `NET`, incluindo deduções econômicas do legado e excluindo efeitos já tratados. O valor a recolher da EFD não alimenta este grupo. |
| `COSTS` | Em `GROSS`, descontar `baseline_credit` do custo legado e o crédito fiscal da base escolhida do custo projetado. Em `NET`, deixar `baseline_credit` e `credit_basis` vazios. |
| `PAYROLL`, `EXPENSES` | `NET`, folha e outras despesas em grupos separados. |

Somente custos brutos e componentes RTC do caixa aceitam `credit_basis`. Use `POTENTIAL` para hipótese com cobertura completa ou `APPROPRIABLE` para apropriação comprovada. A ponte exige cobertura do conjunto para a base escolhida. O caixa verifica o crédito por componente, preservando parcelas comprovadas mesmo quando outro tributo tem informação insuficiente. A escolha preserva o regime, o recolhimento e a elegibilidade da simulação. Em 2026, com dispensa assumida ou pendente de confirmação, informe totais `NET` para a ponte.

A linha `RESULT` subtrai da receita líquida os quatro demais grupos líquidos. Cada lado requer os cinco grupos completos. Na compra sintética dos [testes](../tests/test_managerial.py), o bruto sobe de R$ 120 para R$ 127 e o crédito passa de zero para R$ 27. O desembolso inicial cresce R$ 7 e o custo econômico cai R$ 20, para R$ 100.

### Caixa tributário da competência

Para `cbs`, `ibs_state` e `ibs_municipal`, informe `opening_credit` (saldo credor inicial) e `deferred_credit` (valor do crédito do período a liberar depois do fechamento). Calcule separadamente por componente.

1. O crédito disponível é o crédito da base escolhida menos o postergado.
2. O crédito usado é o menor entre o débito exigível e a soma do saldo inicial com o disponível.
3. A necessidade é o débito exigível menos o usado. O saldo final é a soma do inicial com o disponível menos o usado. Transporte o postergado separadamente do saldo final.

Em 2026, a dispensa zera a necessidade RTC sem gerar saldo credor. Havendo necessidade positiva sem dispensa, o total exige comprovação do recolhimento e da [compensação do art. 348](../docs/CAIXA.md). O cálculo parte da EFD líquida. Para ISS em 2026, 2027 e 2029 informe somente `iss_payable` e a origem, além da chave. O ISS observado não comprova pagamento.

### Transição de 2027

1. Antes da sincronização, interrompa publicações concorrentes e confira o esquema no Spark. Para uma tabela preexistente sem **ambas** as colunas, execute uma vez em Spark SQL no Lakehouse de destino:

   ```sql
   ALTER TABLE gold.impact_scenarios ADD COLUMNS (scenario_date STRING, tax_phase STRING)
   ```

   Se ambas já existem como STRING, pule o comando. Em caso de esquema parcial ou tipo divergente, interrompa e confira a origem. Uma instalação nova cria o esquema completo. Preserve as linhas históricas. As duas colunas recebem valores somente para 2027. As datas dos demais anos continuam em `simulation_runs.assumptions_json`.
2. Confirme a visibilidade das colunas no SQL Endpoint antes do modelo. Confira a conexão fixa, RLS, atualização automática desativada e as cinco origens Direct Lake. Publique a wheel no Environment e use uma sessão nova.
3. Gere os [lotes separados de dezembro](../docs/NFSE.md). Em cada pasta o gerador grava os arquivos de premissas `scenarios_2027_feb.json` e `scenarios_2027_mar.json` com chaves remapeadas. Use competência `2026-12`, a mesma empresa e uma revisão por arquivo. O CSV opcional de fornecedores exige a coluna adicional `scenario_date` nas linhas de 2027. O JSON de exemplo já inclui fornecedores.
4. Repita PREVIEW e EXECUTE para cada data, depois PREVIEW_ANALYSIS e EXECUTE_ANALYSIS por simulação. Comprove a reutilização do lote e identidades distintas. Confira na exportação de Evidências a data, fase, empresa e competência. Para 0% no Simples espere saldo potencial RTC zero no teste e R$ 8.134,86 em março. Sem complementos gerenciais, resultado e caixa ficam indisponíveis.

### Conferência e comparação

Em 2033 com fração zero, os exemplos produzem resultado de R$ 55.000 na base e R$ 57.475 no cenário. A variação monetária é projetado menos base, R$ 2.475. Calcule o percentual por `result_change / result_change_base`, equivalente a 4,5%. O denominador só existe com os dois resultados disponíveis e base positiva. Aplique o mesmo critério ao comparar cenários de caixa com cobertura completa. Em 2033, o caixa estimado soma R$ 21.993 após descontar R$ 200 de saldo inicial e postergar R$ 500 de crédito da CBS sobre os R$ 21.693 de saldo potencial.

## Power BI

O modelo `impact_model` e o relatório `impact_report` atendem ao mesmo workspace do Notebook. O relatório tem cinco abas. Selecione empresa, competência, simulação, ano, fração do Simples em partes por milhão e versão gerencial. A fração 500.000 equivale a 50%. Compare versões na tabela e escolha uma só para os cartões. Campo vazio pode sinalizar cobertura insuficiente ou seleção ambígua. Confira as limitações na abertura por tributo e em Evidências.

O saldo potencial é uma hipótese. O saldo apropriável exige evidência. Débito e crédito conhecidos podem ser parciais. Carga potencial divide saldo potencial pela receita ativa. Margem divide resultado projetado pela receita projetada após deduções. O impacto econômico inverte o sinal da variação do resultado, portanto benefício tem sinal negativo. O repasse aplica o percentual inteiro ao impacto, arredonda em centavos e atribui o residual à absorção. A sensibilidade mantém as premissas fiscais.

### Operação e recuperação

1. Em desenvolvimento, execute primeiro `PREVIEW_ANALYSIS` e confirme a revisão com `EXECUTE_ANALYSIS`. O refresh só começa depois de publicar a análise e conferir o manifesto, o conjunto cenário/documento/tributo, a origem e as combinações da ponte e do caixa. Uma versão nova entra no catálogo por append. Repetições conferem a publicação existente.
2. Na primeira implantação, aguarde a sincronização SQL das cinco tabelas físicas, inclusive `gold.bi_publications` e `gold.bi_access` (crie a última conforme abaixo). Se necessário, atualize os metadados do endpoint. Implante o modelo e faça o primeiro enquadramento. Confira `EVALUATE TABLETRAITS()` para as cinco origens do Lakehouse, sem fallback. A tabela de parâmetros Repasse é calculada localmente.
3. Verifique `status`, `bi_status`, `bi_stage` e `bi_refresh_id` em Registrar resultado. Sucesso do Pipeline ou da Gold sozinho é insuficiente. Apenas `AVAILABLE` confirma a atualização e a conferência de origem, contagens, chaves de cenário, integridade gerencial e cinco medidas da versão solicitada (crédito potencial conhecido, saldo potencial, saldo apropriável, resultado projetado e necessidade de caixa). O operador precisa poder consultar e atualizar o modelo.
4. Use `bi_reason` no diagnóstico. `MODEL_NOT_RECONCILED` pede conferir os valores DAX, as chaves, os nulos e a origem. `CHECK_REFRESH_HISTORY` pede conferir o histórico do serviço antes de repetir. Uma publicação da Gold pode terminar com `status=COMPLETED` e `bi_status=FAILED`. Após falha em RELEASE, corrija o motivo e repita a execução confirmada. Para uma versão liberada, use `MODO=REFRESH_BI`, `SIMULACAO_ID`, `VERSAO_ANALITICA_ID` e `JUSTIFICATIVA`. Esse caminho lê novamente as projeções e o catálogo, sem CSV ou recálculo. Em timeout confira primeiro o histórico do modelo, pois uma requisição aceita pode continuar. Erro DAX após refresh exige investigação e nova conferência. Não há reversão automática do enquadramento já concluído.
5. No portal, em Configurações do modelo → Atualização, desative [Keep your Direct Lake data up to date](https://learn.microsoft.com/en-us/fabric/fundamentals/direct-lake-how-it-works). Confira após reimplantar. Evite atualizações paralelas externas ao fluxo. A trava não controla uma chamada independente ao serviço.

### Segurança e reimplantação

Antes de implantar o modelo, crie no Lakehouse de destino a tabela Delta vazia com Spark SQL. Somente o responsável pela segurança deve administrar os vínculos. Não copie autorizações entre ambientes.

```sql
CREATE TABLE IF NOT EXISTS gold.bi_access (user_object_id STRING, company_cnpj STRING, user_upn STRING) USING DELTA
```

Para a instalação anterior com duas colunas, execute uma vez `ALTER TABLE gold.bi_access ADD COLUMNS (user_upn STRING)` e confira a coluna no endpoint antes de atualizar o modelo. Vínculos sem UPN permanecem bloqueados. Não recrie a tabela.

Valide no Entra o Object ID (UUID) e o UPN completo atual da mesma conta interna. Grave ambos em minúsculas com o CNPJ canônico de 14 caracteres. Use somente uma linha por identidade e empresa. Rejeite conflitos entre UUID e UPN antes de gravar. O UPN é o login de diretório, que pode diferir do endereço de email.

No ambiente testado, `USEROBJECTID()` devolveu o UPN na sessão real e na API. Exigimos correspondência exata de `USERPRINCIPALNAME()` com o UPN cadastrado. Se o serviço informar um UUID, ele também precisa coincidir. Quando só há UPN, o modelo não verifica o UUID no diretório em tempo real. **Antes de renomear, excluir ou reutilizar um login**, suspenda o acesso, remova os vínculos antigos, atualize o modelo e comprove a negativa. Só então autorize a nova identidade após reconferência no Entra. Não use esse fluxo para contas convidadas ou logins reciclados sem controle de ciclo de vida.

 Não versione identidades. A função única Gestor filtra Access pela identidade. Publications e Scenarios verificam diretamente o vínculo da empresa com o usuário. Scenarios exige também uma versão liberada para a empresa e execução. Uma consulta a Publications dentro do predicado de Scenarios, sozinha, não garantiu a restrição por usuário no teste do serviço. Sem vínculo, espere zero linhas de negócio. Não acumule papéis que ampliem a leitura.

**Troca de empresa ou revogação**

1. Suspenda o acesso efetivo pelo serviço, inclusive por grupos, aplicativos e permissões diretas. Confirme a negativa em sessão separada antes de prosseguir. Não suponha propagação imediata. Coordene com os operadores para evitar refresh concorrente.
2. Valide a lista completa de empresas do usuário, sem duplicatas nem campos vazios. Substitua seus vínculos em uma transação Delta com `replaceWhere` limitado ao UUID validado. Para revogação total use um único DELETE filtrado. Confira o conjunto gravado e a preservação dos demais usuários.
3. Toda gravação confirmada pode entrar no próximo refresh completo, inclusive em `REFRESH_BI` de outra versão. O refresh seletivo com `objects: [{"table":"Access"}]` é experimental. A alteração Delta por si só não comprova revogação no modelo.
4. Confira os vínculos enquadrados com operador autorizado. Em caso de falha ou atraso mantenha o bloqueio. Para troca, só então restabeleça a leitura restrita e teste isoladamente a empresa permitida e a anterior. Para revogação mantenha a negativa.
5. Em divergência DAX após refresh concluído, suspenda o consumo afetado, preserve o ID da atualização, confronte as chaves e medidas com a Gold e corrija a causa. Repita `REFRESH_BI`, confira `AVAILABLE` e valide novamente o isolamento antes de liberar o consumo.

A consulta `gerencial.dax` confere situações e motivos por cenário e versão, inclusive quando todas as medidas financeiras são nulas.

- Configure [identidade fixa](https://learn.microsoft.com/en-us/fabric/get-started/direct-lake-fixed-identity) com SSO desativado e leitura mínima das cinco tabelas. Consumidor pelo relatório ou App, sem função no workspace, Build ou acesso direto às fontes.
- Em outro workspace de teste, confira o Lakehouse e o Environment do Notebook, o ID do Notebook no Pipeline, servidor e banco SQL em `definition/expressions.tmdl`, conexão fixa, vínculo relativo em `definition.pbir` e papéis. O Notebook procura `impact_model` no workspace atual e confronta as cinco URIs com o Lakehouse local. Use um conjunto distinguível no destino e confirme a ausência dos dados de origem.
- Antes de conceder uma empresa, rode [sem_autorizacao.dax](../tests/dax/sem_autorizacao.dax) no contexto do consumidor de teste com a função Gestor, por exemplo via `executeQueries` com `impersonatedUserName`. Confirme a identidade efetiva com `USERPRINCIPALNAME()` e exija oito zeros. Compartilhe sem incluir filtros do operador. Em sessão separada, redefina para o padrão, abra as listas de empresa, simulação e versão e confira Evidências. Cartões vazios não comprovam isolamento.
- Com outro usuário, teste duas empresas e uma identidade sem autorização. Verifique seletores, consultas a fatos, exportações resumidas e navegação. Confirme a negativa no SQL, OneLake e refresh. Repita com interrupções após componentes, cenários e segunda versão, inclusive durante refresh manual. Apenas versões liberadas devem ser acessíveis. Administradores podem acessar linhas físicas fora da RLS.
- Reexecute as [consultas DAX](../tests/dax) com dados sintéticos. Compare `versoes.dax` por chave ao SQL abaixo, mantendo nulos. Em `repasse.dax` as 808 linhas devem reconciliar as parcelas ou preservar a ausência. Em `grupos.dax` a contagem permanece 13 apesar do grupo ausente.

```sql
SELECT s.scenario_key, p.analytical_version_id, MAX(s.rtc_net_potential) potencial,
 MAX(s.rtc_net) apropriavel, MAX(m.projected_result) projetado, MAX(m.total_payment_need) caixa,
 MAX(s.rtc_debit_known) debito, MAX(s.rtc_credit_potential_known) credito
FROM gold.bi_publications p
JOIN gold.impact_scenarios s ON s.simulation_run_id=p.simulation_run_id AND s.company_cnpj=p.company_cnpj
JOIN gold.impact_management m ON m.scenario_key=s.scenario_key AND m.analytical_version_id=p.analytical_version_id
GROUP BY s.scenario_key,p.analytical_version_id
```

### Primeira carga em outro workspace

1. Mantenha o destino privado. Após sincronizar o Git, verifique as bibliotecas **publicadas** do Environment. Se as wheels estiverem somente em preparação, publique e aguarde a conclusão.
2. Antes de executar cada Notebook, confira o Environment, o workspace e o Lakehouse padrão, inclusive a lista de Lakehouses conhecidos. Na reimplantação de teste, o Environment mudou automaticamente e os três Notebooks conservaram o Lakehouse original.
3. Antes de consultar ou atualizar o modelo, confira o servidor e o banco SQL efetivos. Na prova, ambos continuaram apontando para a origem. Corrija no destino, releia as referências e configure a conexão fixa local. Não envie ao Git compartilhado os identificadores ajustados para o teste. Repita as conferências após nova sincronização.
4. Carregue apenas uma empresa sintética distinguível no destino, com `bi_access` inicialmente vazia. Confira as cinco URIs de `TABLETRAITS()`, a ausência de fallback e o conjunto de empresas, versões e vínculos. Confira também o relatório e o Pipeline antes de liberar o acesso.
5. Com duas empresas publicadas e um único vínculo, execute [isolamento.dax](../tests/dax/isolamento.dax) sob Gestor. As cinco contagens devem ser zero. Uma sessão sem dados também passa nesse teste. Confirme o CNPJ esperado com [empresa_autorizada.dax](../tests/dax/empresa_autorizada.dax) e confira seletores e exportação resumida sem filtros na sessão real. Para testar a liberação separadamente, interrompa a publicação de uma nova versão da **empresa autorizada**.

### Conferência dos visuais

Execute [credito.dax](../tests/dax/credito.dax) para conferir cartão e componentes. Nas compras ativas de CBS e IBS, o valor integral tem precedência. Quando ele falta, a parcela regular documenta o valor conhecido. Com ambos ausentes, mantenha a lacuna. Na massa de exemplo a 50% do Simples, o conhecido soma R$ 4.828,70 em 2029 e R$ 12.404,00 em 2033. Nos dois casos o saldo potencial continua indisponível.

Execute [caixa.dax](../tests/dax/caixa.dax) para comparar as versões. Os saldos e créditos consideram apenas os três componentes RTC. A necessidade inclui também PIS, Cofins e ISS. As linhas sem aplicação não equivalem a zero. Os cartões preservam o total da versão ao filtrar o detalhe. Em Evidências, use a tabela de contexto para exportar identificação, métricas e motivos por versão. Confira o arquivo efetivamente exportado com o perfil de consumo.
