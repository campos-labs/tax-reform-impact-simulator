# NFS-e Nacional em dezembro de 2026

## Uso ou consumo pessoal nas aquisições

Nos leiautes 1.01 e 1.02, a trilha de origem registra `DPS/infDPS/IBSCBS/indFinal` como
`"0"` (não), `"1"` (sim) ou `null` (ausente). A ausência e o valor zero mantêm as
regras usuais de evidência e premissas. Nenhum dos dois comprova direito ao crédito.

Com `indFinal=1`, a v1.0 não avalia as exceções dos [arts. 47 e 57 da LC 214](https://www2.camara.leg.br/legin/fed/leicom/2025/leicomplementar-214-16-janeiro-2025-796905-normaatualizada-pl.pdf#page=33).
A pré-validação rejeita complementos de apropriação ou de crédito do Simples nessa compra.
Sem complemento, a operação calculável preserva valor, base e origem, com crédito indisponível
e motivo `PERSONAL_USE_REVIEW_REQUIRED`. O saldo potencial fica parcial, assim como os
indicadores gerenciais que dependem do crédito. Os valores conhecidos de outras compras continuam visíveis.
Cancelamentos, exclusão do Simples em 2026 e destaque de teste de janeiro e fevereiro de 2027
mantêm o tratamento próprio. O indicador não elimina débitos de vendas.

## Reingestão e cronologia

Desde o parser `0.7.0.dev3`, comentários e instruções de processamento não separam
fragmentos de texto na árvore usada para validação e leitura. A Bronze conserva os bytes
originais e seus hashes. Para corrigir campos perdidos ou truncados, reingira os arquivos
originais e refaça a simulação e a análise. Repetir a simulação sobre a Silver antiga
não recupera o texto. Nos dois leiautes, a versão do parser muda o identificador do lote,
mesmo se os valores forem iguais. A repetição com a mesma versão e os mesmos insumos
reutiliza o lote concluído e preserva as publicações anteriores.

O simulador exige `dhEmi da DPS ≤ dhProc da NFS-e ≤ dhEvento ≤ dhProc do cancelamento`.
Sem evento, aplica apenas a primeira comparação. Os instantes são comparados com fuso
e sem tolerância para inversões. É um critério de consistência do simulador.
`NFSE_CHRONOLOGY` ou `EVENT_CHRONOLOGY` bloqueiam a publicação na Silver.

## Leiautes e integridade

A [documentação de produção](https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/documentacao-atual) mantém os dois leiautes em paralelo. O pacote Python inclui os ZIPs oficiais abaixo sem alteração. O parser escolhe o XSD pela versão da raiz, confere o SHA-256 local e resolve as inclusões sem rede.

| XML | Revisão e SHA-256 do ZIP | Cobertura |
|---|---|---|
| [1.01](https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/documentacao-atual/esquemas-xsd-v1.01-20260209.zip/@@download/file) | 09/02/2026 · `e7935cbd9470527c6cc32984c1b2263e614183bf0139ce2733eaaed2de9a8072` | CNPJ numérico. A única exceção é a expressão com âncoras da série DPS, conferida separadamente e registrada no diagnóstico. |
| [1.02](https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/documentacao-atual/esquemas-xsd-v1.02-20261208.zip/@@download/file) | 08/12/2026 · `1674752917cda3f7d7ba318c4550e2dd9a1c5af93009680f24f42616db4529e3` | CNPJ numérico ou alfanumérico. NFS-e regular emitida pelo prestador PJ, com o tomador como destinatário. A série segue o novo XSD sem exceção. |

A [implantação da NT 009](https://www.gov.br/nfse/pt-br/noticias/releases-1-2-e-3-em-producao) orienta o corte de processamento da 1.02. O simulador rejeita `dhProc` anterior a 08/12/2026, inclusive nos dados sintéticos. O corte é diário. A competência da DPS e a data projetada têm funções distintas.

## Obtenção e limites

A [Prefeitura de São Paulo](https://notadomilhao.sf.prefeitura.sp.gov.br/reforma-tributaria/) mantém emissor próprio e compartilha dados com o Ambiente de Dados Nacional. O [guia do Emissor Nacional](https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/documentacao-atual/guia-emissor-publico-nacional-web-snnfse-erv-v1.4-20261208.pdf/@@download/file) descreve a opção **Download XML** na consulta de notas. Verifique a disponibilidade do documento para o contribuinte e o namespace `http://www.sped.fazenda.gov.br/nfse`. Não foi testado o acesso autenticado a notas paulistanas reais. XML municipal proprietário, DPS isolada e PDF do DANFSe não são entradas suportadas.

- Cada lote recebe uma EFD-Contribuições 006 e uma única revisão de XSD para notas e eventos. O manifesto guarda revisão, hash e versão do parser. O XML original, seu hash e a versão da raiz acompanham a evidência de cada documento. Lote misto é bloqueado. Não divida a escrituração sem conciliar a cobertura da competência.
- Na 1.02 o parser confere o identificador da DPS e os segmentos de município, ambiente gerador, inscrição, número e série da chave. Mantém os caminhos originais de CST e cClassTrib em `IBSCBS/valores/trib`, antes sob `gIBSCBS`. A série e o código aleatório da chave não substituem o vínculo por chave completa com o A100.
- O cancelamento 101101 exige vínculo com a nota, identificadores coerentes, mesmo ambiente e data compatível. O vínculo alternativo de A100 cancelado sem chave exige número, direção e participante. Outro evento, chave repetida, DPS repetida, substituição ou referência a outra NFS-e no grupo RTC bloqueiam a publicação. Não há reconstrução automática de cadeias de substituição.
- A validação é estrutural e de consistência no recorte. Não certifica autenticidade das assinaturas, dígito da chave, validade cadastral, antecipações, pagamento ou extinção de débitos. A ausência de evento nos arquivos não confirma sua inexistência no ADN.

## Reprodução local

Com o ambiente do projeto, crie dois diretórios novos fora dos dados versionados.

```sh
uv run --locked python scripts/nfse_december.py ../dezembro-101 --layout 1.01
uv run --locked python scripts/nfse_december.py ../dezembro-102 --layout 1.02
uv run --locked pytest -q tests/test_nfse_december.py tests/test_transition_projection.py
```

O gerador deriva documentos sintéticos do exemplo de janeiro, atualiza datas e chaves na EFD e nos XMLs e grava `keys.json` para remapear os complementos. Os identificadores e as assinaturas são ilustrativos. Não use esses arquivos para emissão. Cada lote de dezembro tem cinco notas, um evento, quatro vínculos exatos e um cancelamento por contexto. Esperam-se R$ 150.000 em receitas ativas, R$ 60.000 em compras e R$ 25.000 em receita cancelada. As projeções com a mesma data e premissas preservam a interpretação econômica, com origens distintas.
