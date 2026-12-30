# Simulador de Impacto da Reforma Tributária

Estimativas de impacto tributário, resultado operacional e caixa a partir de dados fiscais, com premissas revisáveis e rastreabilidade por execução.

## Desenvolvimento

O desenvolvimento e os testes usam Python 3.13.18, fixado em `.python-version`. A wheel é compatível com a série 3.13 do Fabric Runtime 2.0 e usa `lxml` para validar XML offline.

### Lint, testes e cobertura

Na raiz do repositório, use o `uv` para instalar as dependências do lock, verificar os arquivos Python de `src/` e `tests/` com Ruff e executar a suíte.

```sh
uv sync --locked
uv run --locked ruff check src tests
uv run --locked pytest -q
```

Os testes usam massas sintéticas locais e substitutos em memória para os contratos de publicação. Depois de instalar as dependências, a suíte roda sem rede, credenciais, Spark, Fabric ou OneLake.

```sh
uv run --locked pytest -q --cov --cov-report=term-missing
uv run --locked pytest -q --cov --cov-report=term-missing --cov-report=html
```

O primeiro comando mostra a cobertura de linhas do pacote e as linhas ausentes por módulo. O segundo também gera `htmlcov/index.html`. A cobertura é informativa.

### Distribuição e validação isolada da wheel

Para construir a distribuição fonte e a wheel e validar a wheel gerada, execute na raiz do checkout com um shell POSIX e `sha256sum`:

```sh
sh scripts/validate-wheel.sh
```

O script usa um diretório temporário fora do checkout. Ele imprime o SHA-256 da wheel, instala o arquivo em um venv separado com as versões de runtime do lock e executa o verificador com `python -I` sobre cópias das massas sintéticas. O temporário é removido ao terminar. O provisionamento pode baixar Python e dependências.

O verificador confirma a origem do import no ambiente virtual, os recursos empacotados e a ingestão do lote sintético de janeiro de 2026. A saída registra o identificador do lote e os valores de receita ativa, compras ativas e receita cancelada.

### Integração contínua

O workflow `CI` executa o check `quality` em PRs para `main` e em pushes na `main`. O job usa `uv 0.13.13`, sincroniza o lock, executa Ruff e pytest com cobertura informativa e chama `sh scripts/validate-wheel.sh`. Os logs de cada run registram os resultados, a cobertura e a identidade da wheel e do lote.

O [DESIGN.md](DESIGN.md) descreve os contratos da v1.0 e as integrações planejadas com Lakehouse, Pipeline e Notebook no Microsoft Fabric e com Power BI em Direct Lake. A estratégia para as definições nativas está no [guia do Fabric](fabric/README.md).

O [fluxo operacional](fabric/README.md#operação-pelo-data-pipeline) permite enviar o lote, revisar os diagnósticos e confirmar uma simulação com parâmetros no Fabric.

## Ingestão fiscal

Use o [Notebook de ingestão](fabric/ingest_fiscal_batch.Notebook/notebook-content.py) com os parâmetros e o Environment descritos no [guia do Fabric](fabric/README.md). O lote aceita uma EFD-Contribuições `COD_VER=006` e XMLs da NFS-e Nacional de uma empresa e competência.

| Fonte | Recorte |
| --- | --- |
| EFD-Contribuições | `0000`, `0110`, `0140`, `0150`, `A010`, `A100`, `A170`, `M200` e `M600`. Os demais registros permanecem nas linhas de origem. |
| NFS-e Nacional | `NFSe` e cancelamento `101101`. Um leiaute por lote. 1.01 com CNPJ numérico ou 1.02 com CNPJ numérico ou alfanumérico. Consulte a [matriz documental](docs/NFSE.md). |

O ZIP do XSD preserva os bytes publicados e tem SHA-256 fixado no pacote. No leiaute histórico, o libxml2 rejeita as âncoras da expressão de série da DPS. Para essa única ocorrência o parser confere o valor pela expressão delimitada e registra `SERIE_DPS_XSD_20260209`. Os demais erros de XSD bloqueiam o lote. A validação é estrutural. [Pacote oficial](https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/documentacao-atual)

O catálogo EFD empacotado usa as linhas da obrigação e dos registros acima em `examples/data/sped_layout_fields.csv`, com seus níveis e posições. O cabeçalho do recorte registra o hash do catálogo original.

A pré-validação bloqueia divergências de cancelamento e lotes que misturam NFS-e de produção e homologação. Movimentos de outros blocos da EFD ficam preservados em Bronze e são sinalizados no diagnóstico de cobertura do Bloco A.

## Simulação tributária

Para [projetar 2027](docs/TRANSICAO.md), mantenha um lote de 2026 e use uma execução por data. Compare 28/02 e 01/03 com preços e fontes constantes. Consulte as [condições de caixa e compensação em 2026](docs/CAIXA.md) e o [procedimento de implantação](fabric/README.md#transição-de-2027).

O núcleo usa um `batch_id` concluído e uma configuração explícita de 2026, 2029 e 2033. O recorte inicial cobre operações domésticas de software, suporte e consultoria em São Paulo para a empresa em regime regular. O catálogo registra correlações candidatas. A ambiguidade e as lacunas de dados ficam na cobertura do resultado.

Use as [premissas sintéticas](examples/data/scenarios_v1.json) no Notebook de simulação. O [guia do Fabric](fabric/README.md#simulação-tributária) descreve as políticas de base, o registro de execução e a consulta aos resultados.

## Análise de impacto

Selecione uma simulação concluída e confira os [complementos sintéticos](examples/data/management) pelo mesmo [Pipeline](fabric/README.md#análise-de-impacto). O modo `PREVIEW_ANALYSIS` mostra saldos potenciais, resultado operacional e caixa por cenário. `EXECUTE_ANALYSIS` publica a versão conferida sem recalcular impostos.

Na massa de referência, em 2033 com 0% da base elegível no Simples, R$ 36.897 de débitos menos R$ 15.204 de créditos potenciais resultam em R$ 21.693 sob hipótese. O saldo com apropriação comprovada (`rtc_net`) continua indisponível. Com os CSVs do exemplo, o resultado operacional aumenta R$ 2.475 e a necessidade tributária de caixa é de R$ 21.993. São estimativas distintas para a mesma competência.

## Exemplo de referência

[Notebook da POC](examples/poc_fabric_tax_simulation.ipynb) com massa sintética e catálogos da [pesquisa original](https://github.com/campos-labs/project-hub/tree/6c301455fce7a182a044ea5f44bba88e8f6731c2/docs/rfcs/002-tax-reform-impact-simulator/research). XMLs, TXT e CSVs preservam os bytes da origem; o manifesto corrige o checksum de um XML com LF final.

Use um ambiente do notebook com Pandas, PyYAML e DuckDB. Execute a partir da raiz do repositório ou de `examples/`. A persistência no Fabric fica desativada por padrão.

## Origem e governança

[RFC #10](https://github.com/campos-labs/project-hub/issues/10) · [ADR #94](https://github.com/campos-labs/project-hub/issues/94) · [POC #78](https://github.com/campos-labs/project-hub/pull/78) · [Spike #80](https://github.com/campos-labs/project-hub/pull/80).

As pesquisas permanecem no `project-hub`. Aplicam-se a [governança](https://github.com/campos-labs/.github/blob/main/CONTRIBUTING.md) e a [política de segurança](https://github.com/campos-labs/.github/blob/main/SECURITY.md) da organização. Dados reais permanecem fora do Git.

[Licença MIT](LICENSE).
