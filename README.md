# Simulador de Impacto da Reforma Tributária

Estimativas de impacto tributário, resultado operacional e caixa a partir de dados fiscais, com premissas revisáveis e rastreabilidade por execução.

## Desenvolvimento

O desenvolvimento e os testes usam Python 3.13.18, fixado em `.python-version`. A wheel é compatível com a série 3.13 do Fabric Runtime 2.0 e usa `lxml` para validar XML offline.

### Testes e cobertura

Na raiz do repositório, use o `uv` para instalar as dependências do lock e executar a suíte.

```sh
uv sync --locked
uv run --locked pytest -q
```

Os testes usam massas sintéticas locais e substitutos em memória para os contratos de publicação. Depois de instalar as dependências, a suíte roda sem rede, credenciais, Spark, Fabric ou OneLake.

```sh
uv run --locked pytest -q --cov --cov-report=term-missing
uv run --locked pytest -q --cov --cov-report=term-missing --cov-report=html
```

O primeiro comando mostra a cobertura de linhas do pacote e as linhas ausentes por módulo. O segundo também gera `htmlcov/index.html`. A cobertura é informativa.

### Distribuição e validação isolada da wheel

`uv build` gera a distribuição fonte e a wheel em `dist/`. Para verificar uma wheel recém-construída, execute o bloco abaixo na raiz do checkout com um shell POSIX e `sha256sum`. O bloco usa um diretório temporário fora do checkout e o remove ao terminar. O provisionamento pode baixar Python e dependências.

```sh
(
  set -eu
  work="$(mktemp -d /tmp/tax-reform-wheel.XXXXXXXX)"
  trap 'rm -rf -- "$work"' EXIT

  uv build --out-dir "$work/dist"
  uv export --locked --no-dev --no-emit-project --no-hashes \
    --format requirements.txt --output-file "$work/runtime-constraints.txt"

  mkdir -p "$work/input/nfse_nacional" "$work/run"
  cp examples/data/efd_contribuicoes_reference.txt "$work/input/"
  cp examples/data/nfse_nacional/*.xml "$work/input/nfse_nacional/"
  cp tests/wheel_smoke.py "$work/"

  cd "$work/run"
  uv venv --python 3.13.18 "$work/venv"
  set -- "$work"/dist/*.whl
  test "$#" -eq 1
  test -f "$1"
  sha256sum "$1"
  uv pip install --python "$work/venv/bin/python" \
    --constraints "$work/runtime-constraints.txt" "$1"
  "$work/venv/bin/python" -I "$work/wheel_smoke.py" "$work/input"
)
```

O verificador confirma a origem do import no ambiente virtual, os recursos empacotados e a ingestão do lote sintético de janeiro de 2026. A saída registra o identificador do lote e os valores de receita ativa, compras ativas e receita cancelada.

O [DESIGN.md](DESIGN.md) descreve os contratos da v1.0 e as integrações planejadas com Lakehouse, Pipeline e Notebook no Microsoft Fabric e com Power BI em Direct Lake. A estratégia para as definições nativas está no [guia do Fabric](fabric/README.md).

## Ingestão fiscal

Use o [Notebook de ingestão](fabric/ingest_fiscal_batch.Notebook/notebook-content.py) com os parâmetros e o Environment descritos no [guia do Fabric](fabric/README.md). O lote aceita uma EFD-Contribuições `COD_VER=006` e XMLs da NFS-e Nacional de uma empresa e competência.

| Fonte | Recorte |
| --- | --- |
| EFD-Contribuições | `0000`, `0110`, `0140`, `0150`, `A010`, `A100`, `A170`, `M200` e `M600`. Os demais registros permanecem nas linhas de origem. |
| NFS-e Nacional | `NFSe` e evento de cancelamento `101101`, leiaute 1.01, pacote de produção de 09/02/2026. A revisão histórica valida CNPJ numérico no XML; o TXT aceita CNPJ alfanumérico. |

O ZIP do XSD preserva os bytes publicados e tem SHA-256 fixado no pacote. No leiaute histórico, o libxml2 rejeita as âncoras da expressão de série da DPS. Para essa única ocorrência o parser confere o valor pela expressão delimitada e registra `SERIE_DPS_XSD_20260209`. Os demais erros de XSD bloqueiam o lote. A validação é estrutural. [Pacote oficial](https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/documentacao-atual)

O catálogo EFD empacotado usa as linhas da obrigação e dos registros acima em `examples/data/sped_layout_fields.csv`, com seus níveis e posições. O cabeçalho do recorte registra o hash do catálogo original.

A pré-validação bloqueia divergências de cancelamento e lotes que misturam NFS-e de produção e homologação. Movimentos de outros blocos da EFD ficam preservados em Bronze e são sinalizados no diagnóstico de cobertura do Bloco A.

## Simulação tributária

O núcleo usa um `batch_id` concluído e uma configuração explícita de 2026, 2029 e 2033. O recorte inicial cobre operações domésticas de software, suporte e consultoria em São Paulo para a empresa em regime regular. O catálogo registra correlações candidatas. A ambiguidade e as lacunas de dados ficam na cobertura do resultado.

Use as [premissas sintéticas](examples/data/scenarios_v1.json) no Notebook de simulação. O [guia do Fabric](fabric/README.md#simulação-tributária) descreve as políticas de base, o registro de execução e a consulta aos resultados.

## Exemplo de referência

[Notebook da POC](examples/poc_fabric_tax_simulation.ipynb) com massa sintética e catálogos da [pesquisa original](https://github.com/campos-labs/project-hub/tree/6c301455fce7a182a044ea5f44bba88e8f6731c2/docs/rfcs/002-tax-reform-impact-simulator/research). XMLs, TXT e CSVs preservam os bytes da origem; o manifesto corrige o checksum de um XML com LF final.

Use um ambiente do notebook com Pandas, PyYAML e DuckDB. Execute a partir da raiz do repositório ou de `examples/`. A persistência no Fabric fica desativada por padrão.

## Origem e governança

[RFC #10](https://github.com/campos-labs/project-hub/issues/10) · [ADR #94](https://github.com/campos-labs/project-hub/issues/94) · [POC #78](https://github.com/campos-labs/project-hub/pull/78) · [Spike #80](https://github.com/campos-labs/project-hub/pull/80).

As pesquisas permanecem no `project-hub`. Aplicam-se a [governança](https://github.com/campos-labs/.github/blob/main/CONTRIBUTING.md) e a [política de segurança](https://github.com/campos-labs/.github/blob/main/SECURITY.md) da organização. Dados reais permanecem fora do Git.

[Licença MIT](LICENSE).
