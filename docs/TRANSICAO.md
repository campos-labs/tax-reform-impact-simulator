# Serviços em São Paulo · projeções de 2027

Posição consultada em 29/12/2026. A projeção usa documentos-base de **2026**. Ela não valida uma escrituração efetiva de 2027. A decisão sobre o início da incidência foi homologada sob referendo do plenário do STF. Revalidar o cronograma antes de usar fatos de março.

## Como comparar

Execute sobre o mesmo lote de janeiro/2026 os arquivos [fevereiro](../examples/data/scenarios_2027_feb.json) e [março](../examples/data/scenarios_2027_mar.json). Só a data muda. Cada execução admite uma data por ano. O identificador inclui o lote, motor, catálogo e premissas, inclusive o dia. A repetição preserva a identidade. As chaves de operação dos exemplos pertencem ao lote sintético de referência. Para outro lote, associe explicitamente os preços e complementos às chaves correspondentes.

| Tratamento no recorte | Até 28/02 · `TEST_2027` | Desde 01/03 · `REGULAR_2027` |
|---|---|---|
| PIS/Cofins da atividade corrente | Valor líquido da EFD-base como hipótese | Zero |
| ISS | Sem redução | Sem redução |
| CBS/IBS para a empresa regular | Destaque de teste se exigido. Débitos e créditos RTC iguais a zero | Incidência pelas alíquotas aplicáveis. Apropriação exige comprovação |
| 1.05 · licença de software | Sem destaque obrigatório neste recorte | Incidência regular |
| 1.07 · suporte e 17.01 · consultoria | Destaque de teste na parcela regular | Incidência regular |
| Fornecedor do Simples sem opção regular | Sem destaque obrigatório | Crédito depende de hipótese explícita por componente |

A [Resolução SF 61/2026](https://legis.senado.leg.br/norma/44612226/publicacao/44616287) fixou a referência em 10,5%. Pela [LC 214, arts. 344 e 347](https://www.planalto.gov.br/ccivil_03/leis/lcp/lcp214compilado.htm), a redução é de 0,1 ponto percentual. O motor exige a CBS **já ajustada** de 10,4% e IBS estadual e municipal de 0,05% cada. O [comunicado conjunto](https://www.gov.br/receitafederal/pt-br/assuntos/noticias/2026/dezembro/comunicado-conjunto-receita-federal-do-brasil-2013-rfb-e-comite-gestor-do-ibs-2013-cgibs) distingue a cobrança do [cronograma documental](https://www.gov.br/receitafederal/pt-br/acesso-a-informacao/acoes-e-programas/reforma-tributaria-do-consumo/orientacoes-da-reforma-tributaria/cronograma). A exceção documental do subitem 1.05 alcança o destaque dos novos tributos. As obrigações municipais do ISS continuam.

Em janeiro e fevereiro, consulte `gold.source_trace.assumptions_json` por execução, documento e fração monetária. O campo `test_highlights` preserva a base, alíquota e valor de teste por componente ou o motivo de indisponibilidade. A classificação inconclusiva não autoriza inventar o destaque. A ausência de incidência RTC independe dessa simulação documental. Em março não há transferência automática de crédito de PIS/Cofins de janeiro e fevereiro. O comunicado admite aproveitamento sujeito à disciplina aplicável, mas a EFD-base de 2026 não demonstra tal saldo. O exemplo pressupõe saldo de transição nulo.

## Conferência dos exemplos

Para a fração de 0% no Simples, os preços líquidos são hipóteses comuns aos dois cenários. Em fevereiro, PIS/Cofins projetados somam R$ 10.175,00 e a necessidade RTC é zero. Em março, o débito RTC é R$ 13.836,36 e o crédito potencial é R$ 5.701,50. O saldo potencial é R$ 8.134,86. A parcela comprovadamente apropriável permanece indeterminada. Com permanência de 50% ou 100%, falta a hipótese de crédito do Simples e o saldo potencial consolidado fica indisponível.

O ISS sobre as receitas usa os R$ 4.350,00 documentais como aproximação nos exemplos. A indicação de ISS a pagar no caixa é independente. Para `GROSS_LESS_LEGACY`, informe ISS por operação. Sobre R$ 50.000,00 antes da adição da RTC, desconto zero e ISS de R$ 1.450,00, a base de teste de fevereiro desconta ainda R$ 825,00 de PIS e R$ 3.800,00 de Cofins, chegando a R$ 43.925,00. Em março resulta R$ 48.550,00. Esse cálculo não resolve um preço final travado já incluindo CBS e IBS. Retenções, antecipações, recolhimento pelo adquirente, setor público, redutores e tratamentos especiais não estão homologados. Consulte a [orientação municipal sobre o ISS](https://www2.prefeitura.sp.gov.br/web/fazenda/w/servicos/iss/2478).

## Referência executada

O [teste de transição](../tests/test_transition.py) registra sete respostas selecionadas da [calculadora regular 1.7.3](https://github.com/ReceitaFederal/calculadora-rtc-regime-regular/tree/354241487cc78173aa4836084b4a29c4da29d353). SQLite com SHA-256 `fd8598c5eba486e21a61b4cbfa4d0fa35e537d20b5a801f1b69af550f6ce578a`. Em `CLASSIF_NBS_INDOP_LC` e `INDICADOR_OPERACAO_IBS_CBS` foram conferidas as cinco combinações candidatas do catálogo para esses serviços vigentes desde 07/12/2026. Suporte sem indicador conclusivo permanece ambíguo.

Com o perfil offline, envie a `POST /api/calculadora/observabilidade/regime-geral` o exemplo a seguir, substituindo data, NBS e base pelos valores dos testes.

```json
{
  "id": "regular-2027-03-01-10000.00",
  "versao": "1.0.0",
  "dhFatoGerador": "2027-03-01T10:00:00-03:00",
  "municipio": 3550308,
  "uf": "SP",
  "itens": [{
    "numero": 1, "nbs": "115013000", "cst": "000", "cClassTrib": "000001",
    "baseCalculo": "10000.00",
    "aliquotasNominais": {"cbs": "10.4", "ibsEstadual": "0.05", "ibsMunicipal": "0.05"}
  }]
}
```

O retorno simulado para a base de R$ 10.000,00 contém R$ 1.040,00, R$ 5,00 e R$ 5,00. A comparação valida a aritmética sobre base e taxas fornecidas. A vigência e a obrigação de destaque vêm das fontes normativas acima.

