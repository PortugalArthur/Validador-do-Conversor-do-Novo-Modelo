"""Textos de apresentação; não participam de cálculos, fontes ou vereditos."""
from html import escape
import re
from textwrap import dedent


TEXTOS = {
    "hidraulicas.presenca": """Confere a presença e a identificação das hidrelétricas.

**NEWAVE:** cadastro hidráulico e situação das usinas no pmo.dat. Usinas EX/EE e NE com enchimento compõem o universo; representações fictícias seguem a classificação cadastral.

**Novo Modelo:** id e name de system/hydros.json. A comparação é cadastral, sem cálculo ou conversão de unidades.
""",
    "hidraulicas.cascatas": """Confere as ligações entre usinas na cascata hidráulica.

**NEWAVE:** tabela de cascatas do pmo.dat.

**Novo Modelo:** id e downstream_id de system/hydros.json indicam cada usina e sua ligação a jusante. A comparação relaciona os nomes das usinas; não há cálculo nem conversão de unidades.
""",
    "hidraulicas.parametros": """Confere os parâmetros cadastrais e de expansão das hidrelétricas.

**NEWAVE:** cadastro, evaporação e cronograma do pmo.dat. Para vazão mínima cadastral, utiliza HIDR.DAT com VAZMIN do MODIF.DAT e habilitação do DGER.DAT ou do pmo.dat. Referências sazonais vêm do VOLREF_SAZ.DAT.

**Novo Modelo:** campos de system/hydros.json indicados abaixo.

**Volumes:** VMIN/VMAX contra reservoir.min_storage_hm3 e max_storage_hm3. Para regulação diária/semanal, usa VREF nos dois limites. Unidade: hm³.

**Potência instalada final:** PINST + potências do cronograma de expansão, contra generation.max_generation_mw. Unidade: MW, sem TEIF/IP.

**Produtividade específica:** PROD.ESP. contra specific_productivity_mw_per_m3s_per_m. Unidade: MW/[(m³/s)·m].

**Perdas e canal de fuga:** P.HID./UNID. e CFMED contra hydraulic_losses e tailrace.coefficients[0]. Perda em metros usa value_m; percentual usa 100 × value. CFMED é comparado em metros.

**Vazão mínima cadastral:** compara a referência obtida com outflow.min_outflow_m3s, em m³/s.

**Evaporação:** coeficientes mensais contra evaporation.coefficients_mm, em mm/mês.

**Estágio de entrada:** início do enchimento + duração em meses, convertido em estágio, contra entry_stage_id. Sem enchimento válido, utiliza a primeira máquina. O calendário começa no mês inicial do estudo, com estágio zero.

**Enchimento:** início convertido em estágio contra filling.start_stage_id; vazão = VMIN × 10⁶ ÷ duração exata em segundos, contra filling.filling_min_rate_m3s, em m³/s. Essas verificações usam início e duração positivos.

**Referência sazonal:** VMIN + volume útil mensal do VOLREF_SAZ.DAT, limitado a VMIN/VMAX, contra evaporation.reference_volumes_hm3. Unidade: hm³. O campo é dispensado quando não há volume útil sazonal ou evaporação ativa.
""",
    "hidraulicas.pdtmed": """Compara a produtividade de geração da mesma usina e período.

**NEWAVE:** PDTMED da seção PRODUTIBILIDADE do pmo.dat, associada à altura a 65% do volume útil. Quando a usina não tem PDTMED na configuração, utiliza PRODT da mesma configuração.

**Novo Modelo:** equivalent_productivity_mw_per_m3s de system/hydro_energy_productivity.parquet. O registro do estágio prevalece sobre o padrão da usina com stage_id nulo. system/hydros.json identifica as usinas; o quadro de configurações do pmo.dat determina os períodos.

**Unidade:** MW/(m³/s) nos dois lados, sem conversão ou recálculo da produtividade.
""",
    "hidraulicas.entradas": """Recalcula a produtividade de geração a partir das entradas NEWAVE.

**NEWAVE:** cadastro do HIDR.DAT, alterações do MODIF.DAT, cascata do CONFHD.DAT, calendário do DGER.DAT, referências mensais do VOLREF_SAZ.DAT e enchimento do EXPH.DAT.

**Cálculo:** produtividade específica × queda líquida. A queda resulta da cota de montante menos o canal de fuga, aplicando a perda hidráulica em metros ou percentual. A referência de volume é VMIN + volume útil sazonal; sem referência sazonal, usa VMIN + 65% do volume útil para regulação mensal, ou VREF para diária/semanal. CMONT substitui a cota de montante; CFUGA substitui o canal de fuga. São incorporadas as parcelas fictícias previstas na cascata.

**Temporalidade:** alterações valem a partir da data indicada. No pós-estudo, a opção do DGER.DAT determina repetição do perfil mensal do último ano ou conservação do último estado.

**Novo Modelo:** equivalent_productivity_mw_per_m3s de system/hydro_energy_productivity.parquet. O registro específico prevalece sobre o padrão da usina. hydros.json identifica as usinas e stages.json confere o calendário.

**Unidade:** MW/(m³/s), sem conversão após o cálculo.
""",
    "hidraulicas.alteracoes": """Compara os limites hidráulicos de cada usina e estágio.

**Novo Modelo — prioridade comum:** usa a célula não nula de constraints/hydro_bounds.parquet; na ausência de valor, usa o campo correspondente em system/hydros.json. Zero no parquet tem prioridade. Os volumes limitam o armazenamento, as vazões limitam os fluxos e as gerações limitam a potência.

**Volumes mínimo e máximo — hm³**

NEWAVE: HIDR.DAT com VOLMIN/VOLMAX e VMINT/VMAXT do MODIF.DAT. Percentuais de volume útil são convertidos por VMIN + percentual/100 × (VMAX − VMIN). Usinas D/S usam VMIN = VMAX = VREF. A sazonalização do DGER.DAT determina a extensão ao pós-estudo. Compara min_storage_hm3 e max_storage_hm3.

**Turbinamento mínimo — m³/s**

NEWAVE: base zero, alterada por TURBMINT do MODIF.DAT. Cada valor vigora até a próxima alteração; no pós-estudo conserva o último valor. Compara min_turbined_m3s.

**Turbinamento máximo — m³/s**

NEWAVE: máquinas, vazões e quedas nominais, potências, produtividade específica, TEIF/IP e polinômio volume–cota do HIDR.DAT, com alterações do MODIF.DAT e entradas do EXPH.DAT. A cota de montante é a média integrada entre VMIN e V65 = VMIN + 0,65 × (VMAX − VMIN) para regulação mensal, ou a cota em VREF para D/S. CFUGA e CMONT alteram as cotas vigentes. Descontam-se o canal de fuga e as perdas hidráulicas para obter a queda líquida H.

Q_turbinas = Σ[máquinas × vazão nominal × (H/queda nominal)^k], com k = 0,5 para Francis/Pelton e 0,2 para Kaplan.

Q_geradores = potência nominal total ÷ (produtividade específica × H).

Turbinamento máximo = menor(Q_turbinas, Q_geradores) × (1 − TEIF/100) × (1 − IP/100). Sem condições para corrigir pela queda, usa a soma das vazões nominais × disponibilidade.

Quando há limite explícito, usa o menor entre TURBMAXT e o teto declarado em hydros.json, registrando quando foi limitado. Essa comparação não certifica, por si só, o cálculo do teto. Sem TURBMAXT vigente, utiliza o cálculo físico. Compara generation.max_turbined_m3s e max_turbined_m3s do parquet. No pós-estudo, CFUGA/CMONT seguem a sazonalização do DGER.DAT; TURBMAXT conserva o último valor.

**Defluência mínima — m³/s**

NEWAVE: vazão histórica do HIDR.DAT, VAZMIN e VAZMINT do MODIF.DAT. A referência temporal é conservada no pós-estudo. Compara min_outflow_m3s.

**Retirada ou adição de água — m³/s**

NEWAVE: soma dos componentes de DSVAGUA.DAT por usina e mês, com inversão de sinal: water_withdrawal_m3s = −DSVAGUA. Registros de usinas não representadas são encaminhados à primeira representada a jusante, interrompendo a propagação em fictícias. O pós-estudo repete o último ano disponível.

**Geração hidráulica mínima — MW**

NEWAVE: GHMIN.DAT, patamar 0, com vigência desde cada data. No pós-estudo, POS tem prioridade sobre o perfil do último ano. Antes da operação, a geração mínima é zero. Compara min_generation_mw.

**Potência máxima por estágio — MW**

Representa a potência disponível das máquinas em operação, após TEIF/IP. NEWAVE: máquinas e potências do HIDR.DAT, com NUMCNJ, NUMMAQ e POTEFE do MODIF.DAT; entradas e enchimento do EXPH.DAT; situação do CONFHD.DAT e calendário do DGER.DAT.

Potência disponível = Σ(máquinas em operação × potência nominal por máquina) × (1 − TEIF/100) × (1 − IP/100).

Usinas novas disponibilizam máquinas após o enchimento e suas entradas. O pós-estudo conserva a configuração final. Compara max_generation_mw do parquet, com generation.max_generation_mw do JSON como base.

**Unidades:** permanecem hm³, m³/s e MW, conforme a grandeza. As contas acima já produzem os valores nas unidades do Novo Modelo.
""",
    "hidraulicas.geometria": """Confere as curvas volume–cota e cota–área utilizadas para representar o reservatório.

**NEWAVE:** coeficientes e volumes do HIDR.DAT, com VOLMIN, VOLMAX, VOLCOTA e COTAREA do MODIF.DAT; prevalece a última alteração permanente. CONFHD.DAT e EXPH.DAT identificam as usinas. DGER.DAT e o CSV de referências indicado em indices.csv fornecem as referências aplicáveis à FPHA.

**Cálculo:** D/S usam um ponto em VREF. As demais usam 100 volumes entre o menor de VMIN/referências e o maior de VMAX/referências; sem referência externa, usam VMIN/VMAX. Faixa sem amplitude usa um ponto. Calcula cota pelo polinômio volume–cota e área pelo polinômio cota–área.

**Novo Modelo:** volume_hm3, height_m e area_km2 de system/hydro_geometry.parquet, ordenados por volume em cada usina. system/hydros.json identifica as usinas.

**Unidades:** hm³ para volume, m para cota e km² para área, sem conversão.
""",
    "hidraulicas.jusante": """Confere os polinômios que relacionam a vazão defluente à cota de jusante.

**NEWAVE:** famílias, segmentos, limites de vazão, coeficientes e nível de referência do polinjus.csv. HIDR.DAT e pmo.dat identificam as usinas.

**Novo Modelo:** os mesmos campos em system/tailrace_curves.parquet; system/hydros.json identifica as usinas. A comparação é direta por usina, família e segmento, sem recalcular a curva.

**Unidades:** limites em m³/s, cotas em m e coeficientes nas unidades correspondentes às potências da vazão; sem conversão.
""",
    "hidraulicas.fpha": """Confere o uso da FPHA e a faixa de volumes utilizada no ajuste da função de produção.

**NEWAVE:** modelo e janela de ajuste do fpha_eco.csv; DGER.DAT indica a opção de função de produção e pmo.dat identifica as usinas.

**Novo Modelo:** system/hydro_production_models.json fornece os modelos e janelas por faixa de estágios ou estação. Na seleção sazonal, a estação específica prevalece sobre default_model desse mesmo arquivo. Confere também generation.model de system/hydros.json; stages.json determina as datas. A comparação verifica o modelo efetivo e os extremos da janela, sem refazer o ajuste da FPHA.

**Unidade:** volumes em hm³, sem conversão. VMIN = VMAX é uma janela válida; a janela não é comparada quando o modelo efetivo é de produtividade constante.
""",
    "hidraulicas.prodt": """Compara a produtividade própria para energia armazenada, não acumulada na cascata.

**NEWAVE:** coluna PRODT da tabela USINA PRODT do pmo.dat, por configuração e período. Não utiliza PDTMED como substituição.

**Novo Modelo:** integrated_equivalent_productivity_mw_per_m3s de system/hydro_energy_productivity.parquet. O valor não nulo do estágio prevalece sobre o padrão da usina com stage_id nulo; zero é válido. system/hydros.json identifica as usinas e stages.json confere o calendário.

**Unidade:** MW/(m³/s) nos dois lados, sem conversão ou recálculo. A comparação abrange os períodos com referência no pmo.dat.
""",
    "intercambios.linhas": """Confere a capacidade de intercâmbio por linha, estágio e patamar.

**NEWAVE:** capacidades entre subsistemas do pmo.dat.

**Novo Modelo:** limites de constraints/line_bounds.parquet. system/lines.json identifica a linha e sua orientação; system/buses.json identifica as extremidades. O registro específico do patamar prevalece sobre o registro com block_id nulo da mesma linha e estágio.

**Pós-estudo:** a referência utiliza dezembro e o perfil mensal por patamar do último ano do próprio Novo Modelo.

**Unidade:** MW, comparação direta.
""",
    "intercambios.agrints": """Confere a composição, os coeficientes e os limites dos agrupamentos de intercâmbio.

**NEWAVE:** agrupamentos e limites do pmo.dat. No pós-estudo, repete o perfil mensal POS para cada grupo e patamar.

**Novo Modelo:** expressões AGRINT de constraints/generic_constraints.json e limites de constraints/generic_constraint_bounds.parquet. lines.json e buses.json identificam os sentidos dos fluxos. A ordem dos termos não altera a composição.

**Correspondência:** patamares NEWAVE 1–3 correspondem a block_id 0–2. Valor −1 no pmo.dat indica período inativo; registros com block_id nulo não participam desta comparação.

**Unidade:** limites em MW e coeficientes adimensionais, sem conversão.
""",
    "intercambios.eletricas": """Confere as expressões e os limites das restrições elétricas especiais.

**NEWAVE:** RESTRIÇÕES ELÉTRICAS ESPECIAIS do pmo.dat fornece composição, coeficientes, vigência e patamares; DADOS RESTRIÇÃO ELÉTRICA fornece os limites posteriores.

**Novo Modelo:** expressões RE_<código> de constraints/generic_constraints.json e limites de constraints/generic_constraint_bounds.parquet. hydros.json e lines.json identificam usinas e intercâmbios.

**Correspondência:** patamares 1–3 correspondem a block_id 0–2. Limite infinito representa ausência de limite; a comparação respeita a vigência de cada restrição.

**Unidade:** limites em MW e coeficientes adimensionais, sem conversão.
""",
    "condicoes.volume": """Confere o volume total armazenado no início do estudo.

**NEWAVE:** percentual da seção VOLUME ARMAZENADO INICIAL do pmo.dat.

**Cálculo:** volume esperado = VMIN + percentual/100 × (VMAX − VMIN), usando os limites de reservoir de system/hydros.json.

**Novo Modelo:** value_hm3 de storage em initial_conditions.json. Reservatórios declarados em filling_storage são tratados separadamente como em enchimento.

**Unidade:** percentual de volume útil convertido em volume total, em hm³.
""",
    "condicoes.gnl": """Confere a geração térmica antecipada comprometida em cada LAG.

**NEWAVE:** seção ANTECIPACAO DE GERACAO POR USINA TERMICA E POR PATAMAR do pmo.dat. Soma as contribuições MWmed dos patamares por usina e período; o mês inicial do estudo determina as datas de cada LAG.

**Novo Modelo:** value_mw de past_anticipated_commitments em initial_conditions.json; system/thermals.json identifica as usinas.

**Unidade:** MW médios, sem conversão após a soma.
""",
    "condicoes.passadas": """Confere as vazões incrementais dos meses anteriores ao estudo.

**NEWAVE:** vazões naturais por posto do VAZPAST.DAT. MESPLAN/ANOPLAN determinam o calendário; o mês anterior ao início é LAG 1. pmo.dat relaciona as usinas aos postos e system/hydros.json fornece a cascata.

**Cálculo:** vazão incremental = vazão natural no posto da usina − soma das vazões naturais das usinas imediatamente a montante. Valores negativos são preservados.

**Novo Modelo:** value_m3s de recent_observations em initial_conditions.json, na mesma janela mensal start_date/end_date.

**Unidade:** m³/s, sem conversão.
""",
    "condicoes.historico": """Confere o histórico de vazões incrementais até o mês anterior ao estudo.

**NEWAVE:** vazões naturais do binário VAZOES.DAT; POSTOS.DAT identifica os postos, DGER.DAT define o período histórico e pmo.dat relaciona usinas e postos. system/hydros.json fornece a cascata.

**Cálculo:** vazão incremental = vazão natural no posto da usina − soma das vazões naturais das usinas imediatamente a montante. Valores negativos são preservados.

**Novo Modelo:** value_m3s de scenarios/inflow_history.parquet, para a mesma usina e janela mensal start_date/end_date.

**Unidade:** m³/s, sem conversão.
""",
    "risco.cvar": """Confere Alpha e Lambda do CVaR: Alpha define a fração da cauda de maior custo e Lambda, seu peso na medida de risco.

**NEWAVE:** matrizes ALFA e LAMBDA da seção DADOS DO MECANISMO DE AVERSAO AO RISCO (CVAR) do pmo.dat.

**Novo Modelo:** risk_measure.cvar.alpha e lambda de stages.json, para o mesmo mês.

**Conversão:** valor NEWAVE ÷ 100, de percentual para fração adimensional. No pós-estudo, repete o perfil mensal do último ano numérico do estudo.
""",
    "penalidades.custos": """Compara os custos unitários das penalidades, separando custos constantes e declarados por estágio.

**NEWAVE:** custos impressos no pmo.dat; quando necessário, utiliza as declarações de SISTEMA.DAT, PENALID.DAT e CURVA.DAT, com identificação dos REEs em REE.DAT. A referência efetivamente utilizada aparece na comparação.

**Micropenalidades:** constantes do manual para intercâmbio (0,000273), excesso de energia (0,000355) e corte eólico (0,000344). Vertimento e volume desviado = 0,000300 × PROD_MEDIA_SIN; turbinamento = 0,000333 × PROD_MEDIA_SIN. PROD_MEDIA_SIN é a média da coluna PRODT da configuração impressa no pmo.dat, incluindo seus zeros.

**Conversão:** custos hidráulicos periódicos em (R$/hm³)·(mês/h) são multiplicados por {fator} para R$/[(m³/s)·h]. As fórmulas das micropenalidades já produzem a unidade comparável. Os demais custos são comparados em R$/MWh. Ingredientes e fórmulas específicos aparecem abaixo para a comparação selecionada.

**Novo Modelo:** penalties.json fornece os custos globais. Para hidráulicas, o valor preenchido em constraints/penalty_overrides_hydro.parquet prevalece sobre o custo específico de system/hydros.json e depois sobre o global. Déficit usa deficit_segments[].cost de system/buses.json, com o global como base; restrições elétricas e VMIN_OP usam slack.penalty de constraints/generic_constraints.json. Corte eólico considera também o custo específico de system/non_controllable_sources.json.

**Correspondência:** TURBMX é comparado com hydro.outflow_violation_above_cost. Valores únicos são repetidos quando a referência NEWAVE é por período; custos diferentes entre usinas permanecem evidenciados, sem média.
""",
    "carga.bruta": """Confere a carga média mensal bruta por subsistema.

**NEWAVE:** DADOS DE MERCADO TOTAL DE ENERGIA + DADOS DE CARGA ADICIONAL DE ENERGIA do pmo.dat.

**Novo Modelo:** mean_mw de scenarios/load_seasonal_stats.parquet, por barra e estágio.

**Unidade:** MW, sem conversão após a soma.
""",
    "carga.fatores": """Confere os fatores que transformam a carga média mensal em carga por patamar.

**NEWAVE:** CARGA (P.U. DEMANDA MED.) do PATAMAR.DAT; SISTEMA.DAT identifica os subsistemas e períodos.

**Novo Modelo:** block_factors[].factor de scenarios/load_factors.json, por barra, estágio e patamar.

**Unidade:** fator adimensional (pu), comparação direta.
""",
    "carga.ncs": """Confere a geração média mensal das fontes não simuladas por subsistema.

**NEWAVE:** geração por fonte, subsistema e mês do SISTEMA.DAT.

**Novo Modelo e cálculo:** max_generation_mw de system/non_controllable_sources.json × mean de scenarios/non_controllable_stats.parquet. O cadastro fornece a potência e o parquet fornece a disponibilidade média.

**Unidade:** potência em MW × fração adimensional = geração média em MW.
""",
    "carga.fatores_ncs": """Confere os fatores que distribuem a geração não simulada entre os patamares.

**NEWAVE:** fatores do PATAMAR.DAT, com fontes e subsistemas identificados pelo SISTEMA.DAT.

**Novo Modelo:** non_controllable_factors[].block_factors[].factor de scenarios/non_controllable_factors.json, por fonte, estágio e patamar.

**Unidade:** fator adimensional (pu), comparação direta.
""",
    "carga.liquida": """Confere a carga líquida de cada subsistema e patamar, após descontar a geração não simulada.

**NEWAVE:** DADOS DE MERCADO LIQUIDO DE ENERGIA do pmo.dat.

**Novo Modelo e cálculo:** carga líquida = mean_mw × fator da carga − Σ(max_generation_mw × mean × fator da fonte). As parcelas vêm de load_seasonal_stats.parquet, load_factors.json, non_controllable_sources.json, non_controllable_stats.parquet e non_controllable_factors.json; buses.json identifica os subsistemas.

**Unidade:** MW em cada patamar, sem conversão após o cálculo.
""",
    "carga.duracoes": """Confere a participação de cada patamar na duração mensal.

**NEWAVE:** durações relativas do PATAMAR.DAT.

**Novo Modelo e cálculo:** horas do patamar ÷ soma das horas dos patamares do estágio, a partir de stages.json. Assim, meses com números diferentes de horas são comparados pelas suas participações relativas.

**Unidade:** fração adimensional (pu).
""",
    "termicas.minima": """Confere o limite mínimo de geração térmica por usina e estágio.

**NEWAVE:** GERACAO TERMICA MINIMA POR USINA do pmo.dat. No pós-estudo, conserva dezembro do último ano impresso.

**Novo Modelo:** min_generation_mw de constraints/thermal_bounds.parquet; system/thermals.json identifica as usinas e stages.json fornece o calendário. Esta comparação lê o limite temporal do parquet.

**Unidade:** MW, comparação direta.
""",
    "termicas.maxima": """Confere o limite máximo de geração térmica por usina e estágio.

**NEWAVE:** potência e percentuais do term.dat, substituídos pelas alterações vigentes do expt.dat, com a configuração do conft.dat e o horizonte do dger.dat. A manutenção do manutt.dat é ponderada pelos dias de cada mês e substitui a IP cadastral nos anos de manutenção explícita. Alterações conflitantes ou combinação não comprovada de IPTER e manutenção ficam identificadas na auditoria.

**Cálculo:** (potência vigente − manutenção média mensal) × FCMAX/100 × (1 − TEIF/100) × (1 − IP aplicada/100). Se a geração mínima vigente (GTMIN) superar essa capacidade, o máximo de referência é elevado até GTMIN; o valor anterior e o ajuste ficam na auditoria. No pós-estudo, repete a referência de dezembro do último ano de estudo. A comparação auxiliar reutiliza a mesma comparação integral com o Novo Modelo, incluindo valores, estágios e tolerância; não utiliza o pmo.dat.

**Novo Modelo:** max_generation_mw de constraints/thermal_bounds.parquet; system/thermals.json identifica as usinas e stages.json fornece o calendário. Esta comparação lê o limite temporal do parquet.

**Unidade:** MW nos dois lados, sem conversão para energia.
""",
    "termicas.custo": """Confere o custo variável de geração por usina e estágio.

**NEWAVE:** custo anual da classe no CLAST.DAT, substituído por modificação vigente quando existente. CONFT.DAT associa as usinas às classes e DGER.DAT define o calendário. No pós-estudo, conserva o custo de dezembro do último ano de estudo.

**Novo Modelo:** cost_per_mwh de constraints/thermal_bounds.parquet; se a célula estiver vazia, utiliza cost_per_mwh de system/thermals.json. Zero no parquet tem prioridade sobre o cadastro.

**Unidade:** R$/MWh, comparação direta.
""",
}

TOPOLOGIA = {
    "hidreletricas": ("Cadastro e situação hidráulica do pmo.dat, complementados por CONFHD.DAT, EXPH.DAT e HIDR.DAT quando necessários. EX/EE e NE com enchimento compõem o universo, considerando as representações fictícias.",
                       "id e name de system/hydros.json."),
    "termicas": ("CONFIGURACAO DAS USINAS TERMICAS do pmo.dat, complementada por CONFT.DAT quando necessário.",
                  "id e name de system/thermals.json."),
    "subsistemas": ("DADOS DOS SUBSISTEMAS e cabeçalhos de intercâmbio do pmo.dat, complementados por SISTEMA.DAT.",
                     "id e name de system/buses.json, incluindo subsistemas fictícios e isolados."),
    "interligacoes": ("Pares diretamente ligados nos cabeçalhos de intercâmbio do pmo.dat. SISTEMA.DAT informa os códigos originais.",
                       "system/lines.json, com source_bus_id e target_bus_id identificados em system/buses.json. Confere presença e nome de cada ligação direta."),
    "agrints": ("GRUPO, DE e PARA de AGRUPAMENTOS DE INTERCAMBIOS do pmo.dat; AGRINT.DAT e DGER.DAT complementam identificação e ativação.",
                 "Expressões AGRINT_<grupo> de constraints/generic_constraints.json. line_direct/line_reverse, system/lines.json e system/buses.json identificam a composição e os sentidos. Esta conferência é cadastral; os limites e coeficientes são comparados na área de intercâmbios."),
}


def texto_metodologia(chave):
    return dedent(TEXTOS[chave]).strip()


def texto_topologia(categoria):
    newave, modelo = TOPOLOGIA[categoria]
    return ("Confere a presença, a identificação e a composição dos cadastros.\n\n"
            f"**NEWAVE:** {newave}\n\n**Novo Modelo:** {modelo}\n\n"
            "**Comparação:** nomes cadastrais e ligações correspondentes, sem cálculo ou conversão de unidades.")


def mostrar_metodologia(st, chave):
    """Markdown nativo: mesma fonte do aplicativo, sem caixas ou fontes de código."""
    st.markdown(texto_metodologia(chave))


def html_metodologia(titulo, texto):
    """A versão baixada mantém o conteúdo e a tipografia uniforme da explicação."""
    paragrafos = []
    for paragrafo in texto.strip().split("\n\n"):
        conteudo = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", escape(paragrafo))
        paragrafos.append("<p>" + conteudo.replace("\n", "<br>") + "</p>")
    return ("<!doctype html><html lang='pt-BR'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width, initial-scale=1'>"
            "<title>Metodologia — " + escape(titulo) + "</title><style>"
            "body{font-family:Arial,sans-serif;font-size:16px;line-height:1.55;color:#111;"
            "max-width:980px;margin:32px auto;padding:0 24px;text-align:left;}"
            "h1{font-family:inherit;font-size:1.25rem;font-weight:600;}"
            "p{margin:0 0 16px;}strong{font-family:inherit;}"
            "</style></head><body><h1>" + escape(titulo) + "</h1>" +
            "".join(paragrafos) + "</body></html>").encode("utf-8")
