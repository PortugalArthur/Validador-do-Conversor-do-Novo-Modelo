"""Consulta somente leitura, sem reutilizar rotinas de salvamento do editor."""
from io import BytesIO
import importlib
from pathlib import PurePosixPath
import pandas as pd
import pyarrow.parquet as pq
from app_unificada.apresentacao import st
from .integracao import widget, estado, _prefixo
from .filtros import intervalo_estagios, filtrar_estagios

ESPECIALIZADOS = {
    "generic_constraint_bounds", "hydro_bounds", "hydro_energy_productivity",
    "hydro_geometry", "inflow_history", "inflow_seasonal_stats", "line_bounds",
    "load_seasonal_stats", "non_controllable_stats", "penalty_overrides_bus",
    "penalty_overrides_hydro", "tailrace_curves", "thermal_bounds",
}


@st.cache_data(show_spinner=False, max_entries=4)
def ler_parquet(conteudo):
    tabela = pq.read_table(BytesIO(conteudo))
    return tabela.to_pandas(), [(f.name, str(f.type), f.nullable) for f in tabela.schema]


def renderizar(caso):
    if not caso.parquets:
        st.warning("Nenhum arquivo parquet foi encontrado no ZIP Novo Modelo.")
        return
    caminho = widget(st.selectbox, "Arquivo parquet", caso.parquets, key="arquivo")
    if estado.get("arquivo_colunas") != caminho:
        # Uma troca de arquivo começa com todas as colunas, inclusive ao voltar
        # a um arquivo já consultado. Reruns do mesmo arquivo conservam a escolha.
        for namespace in ("widget.", "parametro."):
            st.session_state.pop(namespace + _prefixo() + "colunas", None)
        estado["arquivo_colunas"] = caminho
    try:
        dados, esquema = ler_parquet(caso.cobre.ler(caminho))
    except Exception as exc:
        st.error(f"Não foi possível ler {caminho}: {exc}")
        return
    c1, c2 = st.columns(2)
    c1.metric("Linhas no arquivo", len(dados))
    c2.metric("Colunas", len(dados.columns))
    st.caption("Somente leitura. A consulta não modifica o parquet nem o deck.")
    nome_modulo = PurePosixPath(caminho).stem
    if nome_modulo in ESPECIALIZADOS:
        config = importlib.import_module("modulos.parquet." + nome_modulo).get_config(dados)
    else:
        config = {"filters": [], "date_filter": None}
    if config.get("title"):
        st.write(config["title"])
    if config.get("description"):
        st.caption(config["description"])
    with st.expander("Colunas e tipos"):
        st.dataframe(pd.DataFrame(esquema, columns=["Coluna", "Tipo", "Aceita nulo"]), hide_index=True,
                     column_order=["Coluna", "Tipo", "Aceita nulo"])
    colunas = widget(st.multiselect, "Colunas exibidas", list(dados.columns), default=list(dados.columns), key="colunas")
    decimais = {nome for nome, tipo, _ in esquema if tipo.startswith("decimal")}
    formatos = {c: st.column_config.NumberColumn(c, format="%.8f") for c in dados.columns
                if pd.api.types.is_float_dtype(dados[c]) or c in decimais}
    filtrado = dados
    filtros_especializados = []
    with st.expander("Filtros específicos do arquivo"):
        for coluna_id in config.get("filters", []):
            if coluna_id not in filtrado:
                continue
            if coluna_id == "stage_id":
                intervalo = intervalo_estagios(dados[coluna_id], key=f"{caminho}.intervalo_estagios")
                filtros_especializados.append((coluna_id, intervalo))
                filtrado = filtrar_estagios(filtrado, coluna_id, intervalo)
                continue
            valores = dados[coluna_id].dropna().unique().tolist()
            if len(valores) > 5000:
                st.caption(f"{coluna_id}: muitos valores distintos; utilize os filtros de consulta abaixo.")
                continue
            selecionados = widget(st.multiselect, coluna_id, sorted(valores, key=str), key=f"{caminho}.ids.{coluna_id}")
            filtros_especializados.append((coluna_id, tuple(selecionados)))
            if selecionados:
                filtrado = filtrado[filtrado[coluna_id].isin(selecionados)]
        data_col = config.get("date_filter")
        if data_col and data_col in filtrado:
            datas = pd.to_datetime(dados[data_col], errors="coerce")
            if datas.notna().any():
                periodo = widget(st.date_input, "Período", value=(datas.min().date(), datas.max().date()), key=f"{caminho}.periodo")
                filtros_especializados.append((data_col, tuple(periodo)))
                if len(periodo) == 2:
                    mascara = datas.between(pd.Timestamp(periodo[0]), pd.Timestamp(periodo[1]) + pd.Timedelta(days=1) - pd.Timedelta(microseconds=1))
                    filtrado = filtrado.loc[mascara.loc[filtrado.index]]
        if not config.get("filters") and not data_col:
            st.caption("Arquivo genérico. Utilize os filtros de consulta abaixo.")
    filtros = (tuple(filtros_especializados), None)
    with st.expander("Filtros de consulta"):
        coluna = widget(st.selectbox, "Filtrar coluna", ["Sem filtro", *dados.columns], key="coluna_filtro")
        if coluna != "Sem filtro":
            serie = dados[coluna]
            if coluna == "stage_id":
                intervalo = intervalo_estagios(serie, key=f"{caminho}.consulta_intervalo_estagios")
                filtros = (tuple(filtros_especializados), (coluna, intervalo))
                filtrado = filtrar_estagios(filtrado, coluna, intervalo)
            elif pd.api.types.is_numeric_dtype(serie):
                limites = st.columns(2)
                formato = "%.8f" if coluna in formatos else None
                minimo = widget(limites[0].number_input, "Valor mínimo", value=float(serie.min()) if serie.notna().any() else 0.0, format=formato, key=f"min.{coluna}")
                maximo = widget(limites[1].number_input, "Valor máximo", value=float(serie.max()) if serie.notna().any() else 0.0, format=formato, key=f"max.{coluna}")
                filtros = (tuple(filtros_especializados), (coluna, minimo, maximo))
                filtrado = filtrado[filtrado[coluna].between(minimo, maximo)]
            else:
                busca = widget(st.text_input, "Contém texto", key=f"texto.{coluna}")
                filtros = (tuple(filtros_especializados), (coluna, busca))
                if busca:
                    filtrado = filtrado[filtrado[coluna].astype(str).str.contains(busca, case=False, regex=False, na=False)]
    limite = int(widget(st.number_input, "Máximo de linhas exibidas", min_value=1, value=5000, max_value=100000, step=1000, key="limite"))
    st.caption(f"Exibindo {min(len(filtrado), limite)} de {len(filtrado)} linhas da consulta ({len(dados)} no arquivo). Os validadores utilizam os arquivos integrais.")
    st.dataframe(filtrado[colunas].head(limite), hide_index=True, width="stretch", column_config=formatos,
                 column_order=colunas)
    if widget(st.button, "Preparar CSV da consulta completa", key="csv"):
        st.session_state["consulta_csv"] = (caso.assinatura, caminho, tuple(colunas), filtros,
            filtrado[colunas].to_csv(index=False, sep=";", decimal=",").encode("utf-8-sig"))
    csv = st.session_state.get("consulta_csv")
    if csv and csv[:4] == (caso.assinatura, caminho, tuple(colunas), filtros):
        widget(st.download_button, "Baixar CSV da consulta", data=csv[4], file_name=caminho.rsplit("/", 1)[-1] + ".csv", mime="text/csv", key="baixar_csv")
