"""Três subabas por grandeza, com consultas independentes e execução manual."""
from app_unificada.metodologias import mostrar_metodologia
from hashlib import sha256
from pathlib import Path

import pandas as pd
from app_unificada.apresentacao import st

from app_unificada.integracao import escopo, estado, widget, resultado_sob_demanda, padrao
from app_unificada.filtros import intervalo_estagios, filtrar_estagios
from . import validador_CB_NW as legado
from .comparador import GRANDEZAS, COLUNAS_TELA, APROVADO, REPROVADO, validar, matriz, csv, excel
from .fontes_clast import FONTES_NEWAVE, carregar_custo, carregar_referencia, ler_clast, ler_horizonte
from . import fontes_geracao_maxima as maxima


FONTES_MODELO = ("system/thermals.json", "constraints/thermal_bounds.parquet", "stages.json")


def revisao():
    h = sha256()
    for nome in ("interface.py", "comparador.py", "pos_estudo.py", "validador_CB_NW.py", "fontes_clast.py", "fontes_geracao_maxima.py"):
        h.update(Path(__file__).with_name(nome).read_bytes())
    return h.hexdigest()


def renderizar(caso):
    from app_unificada.catalogo import POR_ID
    abas = POR_ID["termicas"].abas
    rotulos = [a.titulo for a in abas]
    chave = f"abas.{caso.assinatura}.termicas"
    salva = "selecao." + chave
    atual = st.session_state.get(chave, st.session_state.get(salva, rotulos[0]))
    if atual not in rotulos:
        prefixo = f"parametro.modulo.{caso.assinatura}.termicas.comparacao."
        variavel = st.session_state.get(prefixo + "comparacao_variavel", "Ger. mínima")
        indice = {"Ger. mínima": 0, "Ger. máxima": 1, "CVU": 2}.get(variavel, 0)
        st.session_state[chave] = rotulos[indice]
        st.session_state[salva] = rotulos[indice]
    tabs = legado._render_tabs_termicas(rotulos, chave)
    for tab, aba in zip(tabs, abas):
        if tab.open:
            with tab, escopo(caso, "termicas", aba.id):
                mostrar_grandeza(caso, aba.id)


def mostrar_grandeza(caso, grandeza):
    spec = GRANDEZAS[grandeza]
    st.subheader(spec.titulo)
    mostrar_metodologia(st, "termicas." + grandeza)
    codigo = revisao()
    if estado.get("revisao_termicas") != codigo:
        estado.pop("__resultado_manual.grandeza", None)
        estado.pop("excel_preparado", None)
        estado["revisao_termicas"] = codigo
    padrao_tolerancia = padrao("termicas_maxima_tolerancia" if grandeza == "maxima" else "termicas_tolerancia")
    antiga = st.session_state.get(
        f"parametro.modulo.{caso.assinatura}.termicas.comparacao.comparacao_tolerancia", padrao_tolerancia)
    tolerancia = widget(st.number_input, f"Tolerância absoluta ({spec.unidade})", min_value=0.0,
                        value=float(antiga), format="%.12g", key="tolerancia")
    fontes_newave = FONTES_NEWAVE if grandeza == "custo" else (() if grandeza == "maxima" else ("pmo.dat",))
    faltas = [caso.motivo(p) for p in (*fontes_newave, *FONTES_MODELO) if caso.obter(p) is None]
    if grandeza == "maxima":
        faltas += maxima.faltantes(caso)
    if faltas:
        st.warning("Comparação indisponível. As consultas de fontes disponíveis continuam abaixo.")
        for motivo in faltas:
            st.write(motivo)

    def calcular():
        estado.pop("excel_preparado", None)
        try:
            with st.spinner("Comparando o estudo e verificando o pós-estudo térmico..."):
                if grandeza == "custo":
                    dados = carregar_custo(caso)
                elif grandeza == "maxima":
                    dados = maxima.carregar_maxima(caso)
                else:
                    dados = legado._render_carregar_termicas(caso, True, True)
                resultado = validar(dados, grandeza, tolerancia)
            return {"dados": dados, "resultado": resultado}
        except Exception as erro:
            st.error(f"Não foi possível processar esta grandeza: {erro}")
            return None

    payload = resultado_sob_demanda("grandeza", calcular, disabled=bool(faltas))
    if payload is not None:
        mostrar_resultado(payload["resultado"], payload["dados"])
    consultas(caso, grandeza, payload["dados"] if payload else None)


def filtrar(tabela, calendario):
    f1, f2, f3 = st.columns([2, 1, 1])
    usinas = widget(f1.multiselect, "Usina", sorted(tabela.Usina.unique()), key="usinas")
    horizonte = widget(f2.selectbox, "Horizonte", ["Todos", "Estudo", "Pós-estudo"], key="horizonte")
    status = widget(f3.selectbox, "Resultado", ["Todos", APROVADO, REPROVADO], key="resultado_filtro")
    intervalo = intervalo_estagios(calendario.stage_id, key="intervalo_estagios")
    with st.expander("Filtros adicionais"):
        anos = sorted(pd.to_datetime(tabela.Período).dt.year.unique().tolist())
        ano = widget(st.selectbox, "Ano", ["Todos", *anos], key="ano")
        meses = sorted(tabela.Período.unique())
        periodo = widget(st.selectbox, "Mês", ["Todos", *meses], key="mes")
    recorte = tabela.copy()
    if usinas:
        recorte = recorte[recorte.Usina.isin(usinas)]
    if horizonte != "Todos":
        recorte = recorte[recorte.Horizonte.eq(horizonte)]
    if status != "Todos":
        recorte = recorte[recorte.Resultado.eq(status)]
    recorte = filtrar_estagios(recorte, "Estágio", intervalo)
    if ano != "Todos":
        recorte = recorte[pd.to_datetime(recorte.Período).dt.year.eq(ano)]
    if periodo != "Todos":
        recorte = recorte[recorte.Período.eq(periodo)]
    return recorte


def mostrar_resultado(resultado, dados):
    for horizonte in ("Estudo", "Pós-estudo"):
        parte = resultado.tabela[resultado.tabela.Horizonte.eq(horizonte)]
        if horizonte == "Pós-estudo" and not (resultado.calendario.Data > resultado.dezembro).any():
            st.write("Não há pós-estudo neste caso.")
            continue
        st.write(horizonte)
        colunas = st.columns(3)
        colunas[0].metric("Comparações — " + horizonte, len(parte))
        colunas[1].metric("Aprovadas — " + horizonte, int(parte.Resultado.eq(APROVADO).sum()))
        colunas[2].metric("Reprovadas — " + horizonte, int(parte.Resultado.eq(REPROVADO).sum()))
        if resultado.aprovado(horizonte):
            st.success(horizonte + ": " + APROVADO)
        else:
            st.error(horizonte + ": " + REPROVADO)
    st.write("Resultado integral da grandeza: " + (APROVADO if resultado.aprovado() else REPROVADO))
    if resultado.fonte_referencia == "CLAST.DAT":
        st.write("Referência do pós-estudo: custo de dezembro/" + str(resultado.dezembro.year) +
                 " reconstruído do CLAST.DAT. Diferença = referência − Novo Modelo.")
    elif resultado.fonte_referencia == maxima.FONTE:
        st.write("Referência calculada das entradas NEWAVE, em MW. No pós-estudo, repete dezembro/" +
                 str(resultado.dezembro.year) + ". Diferença = referência − Novo Modelo.")
    else:
        st.write("Referência do pós-estudo: dezembro/" + str(resultado.dezembro.year) +
                 " do PMO. Não há valor PMO impresso para cada estágio pós-estudo. "
                 "Diferença = referência − Novo Modelo.")
    recorte = filtrar(resultado.tabela, resultado.calendario)
    st.write(f"{len(recorte)} de {len(resultado.tabela)} comparações exibidas.")
    if recorte.empty:
        st.info("Nenhum registro encontrado para os filtros selecionados.")
    formatos = {c: st.column_config.NumberColumn(c, format="%.12g") for c in
                ("Valor de referência", "Valor Novo Modelo", "Diferença", "Erro absoluto", "Tolerância")}
    st.dataframe(recorte[COLUNAS_TELA], hide_index=True, width="stretch", column_config=formatos, height=540)
    widget(st.download_button, "Baixar comparação completa em CSV", data=csv(resultado.tabela),
           file_name=f"termicas_{resultado.grandeza}_completo.csv", mime="text/csv", key="csv_completo")
    widget(st.download_button, "Baixar recorte exibido em CSV", data=csv(recorte),
           file_name=f"termicas_{resultado.grandeza}_recorte.csv", mime="text/csv", key="csv_recorte")
    with st.expander("Usinas com divergências"):
        st.dataframe(resultado.tabela.loc[resultado.tabela.Resultado.eq(REPROVADO),
                                         ["Usina", "Horizonte", "Motivo"]].drop_duplicates(),
                     hide_index=True, width="stretch")
    with st.expander("Matrizes mensais"):
        for nome, coluna in (("Novo Modelo", "Valor Novo Modelo"), ("Referência", "Valor de referência"),
                             ("Diferença — referência menos Novo Modelo", "Diferença")):
            st.write(nome)
            tabela_matriz = matriz(recorte, coluna)
            if coluna == "Diferença":
                tabela_matriz = tabela_matriz.style.map(
                    lambda v: "background-color: #FECACA; color: #991B1B" if
                    pd.notna(v) and abs(v) > resultado.tolerancia else "",
                    subset=list(legado.MESES.values()))
            st.dataframe(tabela_matriz, hide_index=True, width="stretch")
    with st.expander("Auditoria, fontes e cobertura"):
        st.dataframe(resultado.tabela, hide_index=True, width="stretch")
        st.dataframe(resultado.inconsistencias, hide_index=True, width="stretch")
        if "proveniencia" in dados:
            st.dataframe(pd.DataFrame(dados["proveniencia"]), hide_index=True, width="stretch")
        widget(st.download_button, "Baixar inconsistências em CSV", data=csv(resultado.inconsistencias),
               file_name=f"termicas_{resultado.grandeza}_inconsistencias.csv", mime="text/csv", key="csv_erros")
    if resultado.fonte_referencia == maxima.FONTE:
        conferencia_maxima(resultado, recorte)
    # Excel é preparado apenas por solicitação, evitando reconstruir planilhas em cada filtro.
    assinatura = sha256(pd.util.hash_pandas_object(recorte, index=True).values.tobytes()).hexdigest()
    if widget(st.button, "Preparar exportação Excel", key="preparar_excel"):
        with st.spinner("Preparando as planilhas..."):
            estado["excel_preparado"] = (assinatura, excel(resultado, recorte, dados))
    preparado = estado.get("excel_preparado")
    if preparado and preparado[0] == assinatura:
        widget(st.download_button, "Exportar Excel", data=preparado[1],
               file_name=f"termicas_{resultado.grandeza}.xlsx",
               mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", key="excel")


def consultas(caso, grandeza, dados_completos):
    """Leitura parcial continua acessível quando falta a outra fonte da comparação."""
    spec = GRANDEZAS[grandeza]
    fontes = [("novo", "Dados do Novo Modelo e cadastro"),
              ("clast" if grandeza == "custo" else "pmo", "Dados do NEWAVE")]
    if grandeza == "maxima":
        fontes = [("novo", "Dados do Novo Modelo e cadastro"),
                  ("entradas", "Dados do NEWAVE — referência calculada")]
    for fonte, titulo in fontes:
        if fonte == "entradas":
            consulta_maxima(caso, dados_completos)
            continue
        if fonte == "clast":
            consulta_clast(caso, dados_completos)
            continue
        with st.expander(titulo), escopo(caso, "termicas", grandeza + "_consulta_" + fonte):
            necessarios = FONTES_MODELO if fonte == "novo" else ("pmo.dat",)
            faltas = [caso.motivo(p) for p in necessarios if caso.obter(p) is None]
            if faltas:
                for motivo in faltas:
                    st.write(motivo)
                continue
            if widget(st.button, "Carregar consulta", key="carregar", disabled=False):
                estado.pop("consulta", None)
                try:
                    estado["consulta"] = legado._render_carregar_termicas(caso, fonte == "novo", fonte == "pmo")
                except Exception as erro:
                    st.error(f"Não foi possível carregar esta consulta: {erro}")
            dados = dados_completos if dados_completos is not None else estado.get("consulta")
            if dados is None:
                st.write("Clique em Carregar consulta. A consulta não executa a comparação.")
                continue
            if fonte == "novo":
                tabela = dados["df_cobre"].copy()
                nomes = sorted(tabela.Usina.dropna().unique())
            else:
                if "df_pmo" not in dados:
                    st.write("pmo.dat não disponível nesta execução. Use Carregar consulta para tentar novamente.")
                    continue
                tabela = dados["df_pmo"].loc[dados["df_pmo"]["Variável"].eq(spec.pmo)].copy()
                nomes = sorted(tabela.Usina.dropna().unique())
            usinas = widget(st.multiselect, "Usina", nomes, key="usinas")
            if usinas:
                tabela = tabela[tabela.Usina.isin(usinas)]
            tabela["Período"] = tabela.Data.dt.strftime("%Y-%m")
            ano = widget(st.selectbox, "Ano", ["Todos", *sorted(tabela.Data.dt.year.dropna().unique())], key="ano")
            periodo = widget(st.selectbox, "Mês", ["Todos", *sorted(tabela["Período"].dropna().unique())], key="mes")
            if ano != "Todos":
                tabela = tabela[tabela.Data.dt.year.eq(ano)]
            if periodo != "Todos":
                tabela = tabela[tabela["Período"].eq(periodo)]
            if fonte == "novo":
                intervalo = intervalo_estagios(dados["df_stages"].stage_id, key="intervalo")
                tabela = filtrar_estagios(tabela, "stage_id", intervalo)
                campos = ["Usina", "stage_id", "Período", spec.coluna]
                if grandeza == "custo":
                    campos += ["CVU estágio", "Origem CVU"]
                st.dataframe(tabela[campos].rename(columns={"stage_id": "Estágio",
                             spec.coluna: "Valor Novo Modelo"}), hide_index=True, width="stretch")
                st.write("Matriz mensal do Novo Modelo")
                try:
                    st.dataframe(matriz(tabela.rename(columns={spec.coluna: "Valor Novo Modelo"}),
                                        "Valor Novo Modelo"), hide_index=True, width="stretch")
                except ValueError as erro:
                    st.warning(str(erro))
                with st.expander("Cadastro das térmicas"):
                    cadastro = dados["df_thermals"].copy()
                    barra = widget(st.selectbox, "Barra", ["Todas", *sorted(cadastro.bus_id.dropna().unique())], key="barra")
                    if usinas:
                        cadastro = cadastro[cadastro.Usina.isin(usinas)]
                    if barra != "Todas":
                        cadastro = cadastro[cadastro.bus_id.eq(barra)]
                    st.dataframe(cadastro, hide_index=True, width="stretch")
            else:
                st.dataframe(tabela, hide_index=True, width="stretch")
                consulta_matriz = tabela.rename(columns={"Usina": "Usina PMO"})
                st.dataframe(legado.criar_matriz_comparacao(consulta_matriz, "Valor"), hide_index=True, width="stretch")
            widget(st.download_button, "Baixar dados da consulta em CSV", data=csv(tabela),
                   file_name=f"termicas_{grandeza}_consulta_{fonte}.csv", mime="text/csv", key="csv")


def conferencia_maxima(resultado, recorte):
    with st.expander("Comparação auxiliar — entradas NEWAVE × Novo Modelo"):
        st.write("Utiliza os mesmos valores, estágios, tolerância e resultados da comparação principal: "
                 "referência calculada das entradas NEWAVE × valor original do Novo Modelo.")
        st.dataframe(recorte, hide_index=True, width="stretch")
        widget(st.download_button, "Baixar comparação auxiliar completa em CSV", data=csv(resultado.tabela),
               file_name="termicas_maxima_auxiliar_completa.csv", mime="text/csv", key="aux_completa")
        widget(st.download_button, "Baixar recorte da comparação auxiliar em CSV", data=csv(recorte),
               file_name="termicas_maxima_auxiliar_recorte.csv", mime="text/csv", key="aux_recorte")

def consulta_maxima(caso, dados_completos):
    with st.expander("Dados do NEWAVE — referência calculada"), escopo(caso, "termicas", "maxima_consulta_entradas"):
        codigo = revisao()
        if estado.get("revisao_consulta") != codigo:
            estado.pop("consulta", None)
            estado["revisao_consulta"] = codigo
        faltas = maxima.faltantes(caso)
        for motivo in faltas:
            st.write(motivo)
        if widget(st.button, "Carregar consulta", key="carregar", disabled=bool(faltas)):
            estado.pop("consulta", None)
            try:
                estado["consulta"] = maxima.carregar_referencia(caso)
            except Exception as erro:
                st.error(f"Não foi possível reconstruir a referência NEWAVE: {erro}")
        dados = dados_completos if dados_completos is not None else estado.get("consulta")
        if dados is None:
            st.write("Carregue a consulta para ver as entradas e a referência calculada, sem executar a comparação.")
            return
        tabela = dados["df_referencia"].copy()
        tabela["Período"] = tabela.Data.dt.strftime("%Y-%m")
        usinas = widget(st.multiselect, "Usina", sorted(tabela.Usina.unique()), key="usinas")
        ano = widget(st.selectbox, "Ano", ["Todos", *sorted(tabela.Data.dt.year.unique())], key="ano")
        periodo = widget(st.selectbox, "Mês", ["Todos", *sorted(tabela["Período"].unique())], key="mes")
        if usinas:
            tabela = tabela[tabela.Usina.isin(usinas)]
        if ano != "Todos":
            tabela = tabela[tabela.Data.dt.year.eq(ano)]
        if periodo != "Todos":
            tabela = tabela[tabela["Período"].eq(periodo)]
        st.dataframe(tabela, hide_index=True, width="stretch")
        widget(st.download_button, "Baixar referência NEWAVE em CSV", data=csv(tabela),
               file_name="termicas_maxima_referencia_newave.csv", mime="text/csv", key="referencia_csv")
        for nome, chave in (("term.dat", "df_term"), ("conft.dat", "df_conft"),
                            ("expt.dat", "df_expt"), ("manutt.dat", "df_manutt")):
            st.write(nome)
            st.dataframe(dados[chave], hide_index=True, width="stretch")


def consulta_clast(caso, dados_completos):
    with st.expander("Dados do NEWAVE"), escopo(caso, "termicas", "custo_consulta_clast"):
        arquivo = caso.obter("CLAST.DAT")
        if arquivo is None:
            st.write("CLAST.DAT não encontrado ou inválido no ZIP NEWAVE já enviado. "
                     "Confira o conteúdo desse ZIP; não há envio adicional obrigatório.")
            st.write(caso.motivo("CLAST.DAT"))
            return
        codigo = revisao()
        if estado.get("revisao_consulta") != codigo:
            estado.pop("consulta", None)
            estado["revisao_consulta"] = codigo
        if widget(st.button, "Carregar consulta", key="carregar"):
            estado.pop("consulta", None)
            try:
                dger = caso.obter("DGER.DAT")
                anos = None
                if dger is not None:
                    try:
                        anos = ler_horizonte(dger.conteudo)["anos_estudo"]
                    except ValueError:
                        pass  # O template ainda permite a consulta bruta sem um horizonte válido.
                bruto = ler_clast(arquivo.conteudo, anos)
                estado["consulta"] = bruto
                if all(caso.obter(p) is not None for p in FONTES_NEWAVE):
                    try:
                        estado["consulta"] = carregar_referencia(caso)
                    except Exception as erro:
                        st.warning(f"CLAST disponível para consulta; reconstrução mensal indisponível: {erro}")
            except Exception as erro:
                st.error(f"Não foi possível ler o CLAST.DAT do ZIP NEWAVE: {erro}")
        dados = dados_completos if dados_completos is not None else estado.get("consulta")
        if dados is None:
            st.write("Clique em Carregar consulta para ler o CLAST.DAT do ZIP NEWAVE. Nenhum custo é lido do PMO.")
            return
        for nome, chave in (("Custos anuais do CLAST", "df_clast_anual"),
                            ("Modificações do CLAST", "df_clast_modificacoes")):
            st.write(nome)
            st.dataframe(dados[chave], hide_index=True, width="stretch")
            widget(st.download_button, "Baixar " + nome + " em CSV", data=csv(dados[chave]),
                   file_name=chave + ".csv", mime="text/csv", key=chave)
        if "df_referencia" in dados:
            st.write("Referência mensal reconstruída do CLAST")
            tabela = dados["df_referencia"].copy()
            tabela["Período"] = tabela.Data.dt.strftime("%Y-%m")
            usinas = widget(st.multiselect, "Usina", sorted(tabela.Usina.dropna().unique()), key="usinas")
            if usinas:
                tabela = tabela[tabela.Usina.isin(usinas)]
            ano = widget(st.selectbox, "Ano", ["Todos", *sorted(tabela.Data.dt.year.unique())], key="ano")
            periodos = sorted(tabela["Período"].unique())
            periodo = widget(st.selectbox, "Mês", ["Todos", *periodos], key="mes")
            if ano != "Todos":
                tabela = tabela[tabela.Data.dt.year.eq(ano)]
            if periodo != "Todos":
                tabela = tabela[tabela["Período"].eq(periodo)]
            st.dataframe(tabela, hide_index=True, width="stretch")
            st.write("Matriz mensal da referência NEWAVE")
            try:
                st.dataframe(matriz(tabela, "Valor"), hide_index=True, width="stretch")
            except ValueError as erro:
                st.warning(str(erro))
            widget(st.download_button, "Baixar referência CLAST em CSV", data=csv(tabela),
                   file_name="referencia_clast.csv", mime="text/csv", key="referencia")
        else:
            st.write("Consulta bruta disponível. A reconstrução mensal exige DGER.DAT e CONFT.DAT válidos no mesmo ZIP.")
