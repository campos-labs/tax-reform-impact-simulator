# Caixa da competência e ponte gerencial

## Caixa de 2026

O [art. 348 da LC 214](https://www.planalto.gov.br/ccivil_03/leis/lcp/lcp214compilado.htm) prevê compensação do IBS e da CBS recolhidos com contribuições devidas no mesmo período. O valor calculado isoladamente não comprova pagamento. O analista confirma os documentos e informa a origem de cada ajuste. O simulador confere a coerência e os limites dos valores fornecidos.

| Premissa `test_relief` | Tratamento |
| --- | --- |
| `true` | A dispensa zera a necessidade de pagamento RTC e preserva PIS/Cofins. O destaque não gera saldo utilizável. |
| Ausente ou `null` | A necessidade RTC e o total ficam indisponíveis. |
| `false` | Com necessidade RTC positiva, o total líquido requer evidências de recolhimento e compensação. Sem elas preservam-se os componentes antes do ajuste, com motivo `ART348_UNCONFIRMED` no total. |

Para declarar a compensação na última hipótese, acrescente três colunas monetárias ao [CSV de caixa](../examples/data/management/cash.csv). Use ponto decimal, valores não negativos e no máximo duas casas. Informe os zeros explicitamente.

* `rtc_paid` informa o recolhimento comprovado por componente RTC na competência, limitado à sua necessidade calculada.
* `offset_amount` informa o total a compensar em cada contribuição, PIS e Cofins. A soma das duas parcelas não pode superar o recolhimento.
* `offset_in_efd` informa quanto dessa compensação já está refletido na EFD. Apenas a diferença reduz o caixa, limitada ao saldo líquido da respectiva contribuição em M200 ou M600. Não se presume restituição ou uso de excesso em outros tributos.

```csv
scenario_year,simple_share,component,opening_credit,deferred_credit,credit_basis,iss_payable,source,rtc_paid,offset_amount,offset_in_efd
2026,0,cbs,0,0,APPROPRIABLE,,Guia CBS,1085.97,,
2026,0,ibs_state,0,0,APPROPRIABLE,,Guia UF,121.77,,
2026,0,ibs_municipal,0,0,APPROPRIABLE,,Sem saldo,0,,
2026,0,iss,,,,4100,Estimativa,,,
2026,0,pis,,,,,Registro PIS,,0,0
2026,0,cofins,,,,,Registro Cofins,,1207.74,0
```

O exemplo requer também a configuração fiscal sem dispensa e a apropriação comprovada de [test_managerial.py](../tests/test_managerial.py). A necessidade de caixa da competência inclui a parcela já recolhida. O indicador não mede apenas o que falta pagar.

| Caso sintético | PIS e Cofins | ISS | RTC | Total |
| --- | ---: | ---: | ---: | ---: |
| Dispensa assumida | 10.175,00 | 4.100,00 | 0,00 | 14.275,00 |
| Sem dispensa e sem confirmação da compensação | 10.175,00 antes do ajuste | 4.100,00 | 1.207,74 | Indisponível |
| Compensação integral ainda não refletida | 8.967,26 | 4.100,00 | 1.207,74 | 14.275,00 |
| Dos 1.207,74, já constam 1.000,00 na EFD | 9.967,26 | 4.100,00 | 1.207,74 | 15.275,00 |
| Compensação integral já refletida | 10.175,00 | 4.100,00 | 1.207,74 | 15.482,74 |

Os casos mantêm constante o valor de entrada da EFD para isolar o efeito da hipótese. A Gold preserva os componentes, a origem e a base do caixa. A revisão arquiva o CSV com os valores comprobatórios que integram a identidade analítica.

## Complementos de 2027

O [comunicado conjunto RFB e CGIBS](https://www.gov.br/fazenda/pt-br/canais_atendimento/imprensa/notas-conjuntas/comite-gestor-do-IBS-e-receita-federal-emitem-comunicado-conjunto-sobre-adiamento-da-reforma-tributaria) separa o destaque de teste até fevereiro da cobrança a partir de 1º de março. Simule uma data de 2027 por execução sobre o mesmo lote-base. Use `scenario_date` após `source` nos dois CSVs. A data precisa coincidir exatamente com a projeção. Deixe a coluna vazia nos demais anos. As três colunas opcionais do art. 348 vêm ao final e só podem ser preenchidas para 2026. Os cabeçalhos anteriores continuam válidos para linhas sem 2027.

* Até 28/02, use totais `NET` revisados na ponte e informe apenas ISS no caixa. PIS e Cofins projetados usam o período-base como aproximação. O destaque RTC não produz pagamento ou crédito utilizável.
* A partir de 01/03, estime o ISS e informe saldos e postergações por componente RTC. Não há transporte automático de créditos de PIS/Cofins para a CBS. As linhas de PIS/Cofins representam apenas a incidência corrente do recorte. A escrituração efetiva de 2027 permanece fora do escopo.

```csv
scenario_year,simple_share,component,opening_credit,deferred_credit,credit_basis,iss_payable,source,scenario_date
2027,0,iss,,,,4100,Estimativa sintética,2027-02-28
```
