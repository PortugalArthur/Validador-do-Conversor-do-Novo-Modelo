from __future__ import annotations

import importlib
from html import escape
from app_unificada.apresentacao import st
from .arquivos import Caso, COMPLEMENTOS, ErroEntrada, Arquivo, atualizar_resolucao
from .catalogo import FERRAMENTAS, POR_ID, disponibilidade, papeis_utilizados
from .integracao import escopo
from .visualizador import renderizar as visualizar_parquet
from .nomenclatura import padronizar_valor


CSS = """
<style>
.stApp {background:#fff;color:#111;font-family:Arial,sans-serif;}
/* Reserva espaço para a barra fixa do Streamlit, inclusive com zoom. */
[data-testid="stMainBlockContainer"] {max-width:1600px;padding-top:5rem;padding-bottom:2.5rem;}
[data-testid="stMain"] h1,[data-testid="stMain"] h2,[data-testid="stMain"] h3,
[data-testid="stMain"] h4,[data-testid="stMain"] h5,[data-testid="stMain"] h6 {
  color:#143d6b;font-family:Arial,sans-serif;font-weight:600;line-height:1.3;
}
[data-testid="stMain"] h1 {font-size:2rem;padding:0 0 1rem;}
[data-testid="stMain"] h2 {font-size:1.65rem;padding:1.1rem 0 .65rem;}
[data-testid="stMain"] h3 {font-size:1.35rem;padding:.85rem 0 .5rem;}
[data-testid="stMain"] h4 {font-size:1.15rem;padding:.65rem 0 .4rem;}
[data-testid="stMain"] h5,[data-testid="stMain"] h6 {font-size:1rem;padding:.5rem 0 .35rem;}
.st-key-cabecalho_app h1 {
  color:#1565c0!important;font-size:2.25rem!important;line-height:1.25;
  white-space:normal;overflow-wrap:anywhere;height:auto;max-height:none;
  overflow:visible;padding:.25rem 0 .75rem;
}
[data-testid="stMarkdownContainer"] p,[data-testid="stMarkdownContainer"] li {
  font-family:Arial,sans-serif;font-size:1rem;line-height:1.55;
}
[data-testid="stMarkdownContainer"] p {margin-bottom:.65rem;}
[data-testid="stMarkdownContainer"] p code {font-family:inherit;color:inherit;background:transparent;font-size:inherit;}
[data-testid="stCaptionContainer"] p {font-size:.9rem;line-height:1.5;}
[data-testid="stWidgetLabel"] p {font-size:.95rem;font-weight:500;}
[data-testid="stVerticalBlock"] {row-gap:1rem;}
[data-testid="stHorizontalBlock"] {column-gap:1.25rem;}
[data-testid="stTabs"] [data-baseweb="tab-list"] {gap:1rem;}
[data-testid="stTabs"] [data-baseweb="tab"] {font-family:Arial,sans-serif;padding:.5rem .15rem;}
[data-testid="stButton"] button,[data-testid="stDownloadButton"] button {
  font-family:Arial,sans-serif;min-height:2.5rem;border-radius:6px;padding:.45rem .85rem;
}
[data-testid="stButton"] button p,[data-testid="stDownloadButton"] button p {font-size:.95rem;margin:0;}
[data-testid="stButton"] button[kind="secondary"],
[data-testid="stDownloadButton"] button[kind="secondary"] {background:#fff;border-color:#cbd5e1;color:#143d6b;}
[data-testid="stMetric"] {border:1px solid #dfe7f0;border-radius:8px;padding:1rem;background:#f8fafc;}
[data-testid="stMetricLabel"] p {font-size:.9rem;line-height:1.4;}
[data-testid="stMetricValue"] {font-size:1.85rem;font-weight:600;line-height:1.25;font-variant-numeric:tabular-nums;}
[data-testid="stMetricDelta"] {font-size:.85rem;}
[data-testid="stDataFrame"] {border-radius:6px;}
/* Somente cartões explicativos próprios; alertas nativos preservam suas cores. */
.formula-card,.explain-card {background:transparent;color:#111;border:0;border-radius:0;padding:0;margin:.65rem 0;font:inherit;}
.formula-card .label,.formula-card .formula,.explain-card b,.explain-card code {
  color:inherit;font:inherit;background:transparent;
}
.menu-cartao-titulo {min-height:4.8rem;margin:0!important;padding:0!important;font-size:1.6rem;line-height:1.35;}
.menu-cartao-descricao {min-height:3.2rem;margin:0!important;padding:0!important;line-height:1.6;}
[class*="st-key-menu_cartao_"] button {min-height:2.5rem;}
@media (max-width:1100px) {
  .menu-cartao-titulo {min-height:7rem;}
  .menu-cartao-descricao {min-height:5rem;}
  [class*="st-key-menu_cartao_"] button {min-height:3.8rem;}
}
@media (max-width:640px) {
  [data-testid="stMainBlockContainer"] {padding-top:4.5rem;}
  .st-key-cabecalho_app h1 {font-size:1.75rem!important;}
  [data-testid="stMetric"] {padding:.75rem;}
  [data-testid="stMetricValue"] {font-size:1.5rem;}
}
</style>
"""


def abrir(ferramenta):
    st.session_state["ferramenta"] = ferramenta
    st.session_state["navegacao"] = "Comparadores e visualizador"


def limpar():
    caso = st.session_state.pop("caso", None)
    if caso:
        caso.fechar()
    for chave in list(st.session_state):
        if chave.startswith(("modulo.", "widget.", "parametro.", "abas.", "entrada.", "selecao.")):
            del st.session_state[chave]
    st.session_state.pop("consulta_csv", None)
    st.session_state.pop("lote_validacoes", None)
    st.session_state["navegacao"] = "Entrada de dados e menu"


def entrada():
    # Atualiza a leitura de casos preparados antes de uma mudança no catálogo,
    # inclusive quando a aba de entrada está oculta durante a navegação.
    ativo_anterior = st.session_state.get("caso")
    ativo_atual = atualizar_resolucao(ativo_anterior)
    if ativo_atual is not ativo_anterior:
        st.session_state["caso"] = ativo_atual
    st.subheader("Entrada de dados")
    st.write("Envie os dois decks em ZIP e o pmo.dat separado. Os mesmos arquivos serão utilizados por todas as ferramentas.")
    colunas = st.columns(3)
    newave = colunas[0].file_uploader("Deck NEWAVE (.zip)", type=["zip"], key="entrada.newave")
    cobre = colunas[1].file_uploader("Deck Novo Modelo (.zip)", type=["zip"], key="entrada.cobre")
    pmo = colunas[2].file_uploader("Relatório NEWAVE — pmo.dat", type=["dat", "txt"], key="entrada.pmo")
    with st.expander("Envio do fpha.eco"):
        st.caption("Opcional. O envio separado tem prioridade sobre o ZIP.")
        extras = st.file_uploader("Arquivo fpha_eco.csv", accept_multiple_files=True, type=["dat", "csv", "txt"], key="entrada.extras")
    ativo = st.session_state.get("caso")
    nw_entrada = newave if newave is not None else (Arquivo("newave.zip", ativo.newave.nome, ativo.newave.conteudo, "Caso ativo").upload(ativo.newave.nome) if ativo else None)
    cb_entrada = cobre if cobre is not None else (Arquivo("cobre.zip", ativo.cobre.nome, ativo.cobre.conteudo, "Caso ativo").upload(ativo.cobre.nome) if ativo else None)
    pmo_entrada = pmo if pmo is not None else (ativo.pmo.upload(ativo.pmo.nome) if ativo else None)
    if ativo:
        st.caption("Campos principais vazios mantêm os arquivos do caso ativo. Use Limpar caso para removê-los.")
    if st.button("Preparar dados", type="primary", disabled=not all(x is not None for x in (nw_entrada, cb_entrada, pmo_entrada)), key="preparar"):
        try:
            with st.spinner("Identificando os arquivos e as comparações disponíveis..."):
                novo = Caso.preparar(nw_entrada, cb_entrada, pmo_entrada, extras)
                # Verifica formato dos arquivos Novo Modelo sem executar as comparações.
                for papel in papeis_utilizados() | set(COMPLEMENTOS):
                    novo.obter(papel)
            antigo = st.session_state.get("caso")
            if antigo and antigo.assinatura == novo.assinatura:
                # Os bytes são os mesmos, mas a leitura recém-preparada pode
                # reconhecer novos papéis ou recuperar uma busca negativa antiga.
                novo._temporario, antigo._temporario = antigo._temporario, None
                st.session_state["caso"] = novo
                st.success("Os dados já estão preparados. O caso e seus resultados foram mantidos.")
            else:
                if antigo:
                    antigo.fechar()
                for chave in list(st.session_state):
                    if chave.startswith(("modulo.", "widget.", "parametro.", "abas.", "selecao.")):
                        del st.session_state[chave]
                st.session_state["caso"] = novo
                st.session_state.pop("lote_validacoes", None)
                st.session_state.pop("consulta_csv", None)
                st.success("Dados preparados. Escolha uma ferramenta no menu abaixo.")
        except Exception as exc:
            st.error(f"Os novos dados não foram ativados: {exc}")
    caso = st.session_state.get("caso")
    if caso is None:
        st.info("Envie as três entradas principais e clique em Preparar dados para liberar as ferramentas.")
        from .validacao_global import mostrar_resumo
        mostrar_resumo(None)
        menu(None)
        return
    st.caption(f"Caso ativo: {caso.assinatura[:12]} · NEWAVE: {caso.newave.nome} · Novo Modelo: {caso.cobre.nome} · PMO separado: {caso.pmo.nome}")
    extras_enviados = sorted((x.name, x.getvalue()) for x in extras or ())
    extras_ativos = sorted((x.nome, x.conteudo) for x in caso.extras.values())
    entradas_pendentes = ((newave is not None and newave.getvalue() != caso.newave.conteudo)
        or (cobre is not None and cobre.getvalue() != caso.cobre.conteudo)
        or (pmo is not None and pmo.getvalue() != caso.pmo.conteudo) or extras_enviados != extras_ativos)
    if entradas_pendentes:
        st.warning("Há uploads diferentes do caso ativo. Clique em Preparar dados para ativá-los.")
    with st.expander("Arquivos utilizados e suas origens"):
        st.dataframe(caso.proveniencia(papeis_utilizados() | set(COMPLEMENTOS)), hide_index=True, width="stretch")
    st.button("Limpar caso e carregar outro", on_click=limpar, key="limpar")
    from .validacao_global import mostrar_resumo
    mostrar_resumo(caso, entradas_pendentes=entradas_pendentes)
    menu(caso)


def menu(caso):
    st.subheader("Ferramentas")
    # Cada linha tem suas próprias colunas, sem acumular cartões em pilhas
    # independentes. A altura fixa mantém a grade alinhada ao abrir os motivos.
    for inicio in range(0, len(FERRAMENTAS), 3):
        colunas = st.columns(3)
        for coluna, ferramenta in zip(colunas, FERRAMENTAS[inicio:inicio + 3]):
            with coluna.container(border=True, height=410, key="menu_cartao_" + ferramenta.id):
                st.markdown(f'<h3 class="menu-cartao-titulo">{escape(ferramenta.titulo.upper())}</h3>', unsafe_allow_html=True)
                st.markdown(f'<p class="menu-cartao-descricao">{escape(ferramenta.descricao)}</p>', unsafe_allow_html=True)
                qtd, total = disponibilidade(ferramenta, caso) if caso else (0, len(ferramenta.abas) or 1)
                st.caption(f"{qtd} de {total} abas disponíveis" if caso else "Aguardando preparação dos dados")
                st.button("Abrir " + ferramenta.titulo, key="abrir." + ferramenta.id, disabled=qtd == 0,
                          on_click=abrir, args=(ferramenta.id,), width="stretch")
                if caso and qtd < total:
                    with st.expander("Comparações indisponíveis e motivos"):
                        if ferramenta.id == "parquet":
                            st.caption("Nenhum parquet encontrado no ZIP Novo Modelo.")
                        else:
                            for aba in ferramenta.abas:
                                faltas = aba.faltantes(caso)
                                if faltas:
                                    st.write(aba.titulo)
                                    for motivo in faltas:
                                        st.caption(motivo)


def mostrar_aba(caso, ferramenta, aba):
    faltas = aba.faltantes(caso)
    if faltas:
        st.warning("Esta comparação está indisponível para o caso ativo.")
        for motivo in faltas:
            st.write(motivo)
        st.caption("Envie os complementos na primeira aba ou revise os arquivos dos ZIPs. As outras comparações independentes continuam disponíveis.")
        st.button("Executar validação", disabled=True, key="indisponivel." + ferramenta.id + aba.id)
        return
    if ferramenta.id == "hidraulicas" and aba.id == "aba03" and caso.obter("VOLREF_SAZ.DAT") is None:
        st.write("A comparação adicional de referência sazonal não está habilitada: VOLREF_SAZ.DAT ausente. Os demais parâmetros podem ser comparados.")
    with escopo(caso, ferramenta.escopo_estado or ferramenta.id, aba.id):
        modulo = importlib.import_module(aba.modulo)
        getattr(modulo, aba.funcao)()


def ferramenta_selecionada():
    caso = st.session_state.get("caso")
    ferramenta = POR_ID.get(st.session_state.get("ferramenta", ""))
    if caso is None or ferramenta is None:
        st.info("Prepare os dados e escolha uma ferramenta na primeira aba.")
        return
    # Redireciona a seleção antiga sem apagar o estado do comparador de custos.
    chave_risco = f"abas.{caso.assinatura}.risco"
    if ferramenta.id == "risco" and st.session_state.get(
            chave_risco, st.session_state.get("selecao." + chave_risco)) in {
                "2. Penalidades das variáveis slack", "2. Custos das penalidades"}:
        st.session_state[chave_risco] = POR_ID["risco"].abas[0].titulo
        st.session_state["selecao." + chave_risco] = POR_ID["risco"].abas[0].titulo
        st.session_state["ferramenta"] = "penalidades"
        ferramenta = POR_ID["penalidades"]
    st.subheader(ferramenta.titulo)
    rotulos = [a.titulo for a in ferramenta.abas]
    chave_abas = f"abas.{caso.assinatura}.{ferramenta.id}"
    chave_salva = "selecao." + chave_abas
    selecionada = st.session_state.get(chave_abas, st.session_state.get(chave_salva, rotulos[0] if rotulos else None))
    if ferramenta.id == "risco" and selecionada not in rotulos:
        selecionada = rotulos[0]
        st.session_state[chave_abas] = selecionada
        st.session_state[chave_salva] = selecionada
    if ferramenta.id != "carga" or selecionada != ferramenta.abas[0].titulo:
        st.caption(f"Caso ativo: {caso.assinatura[:12]} · PMO: {caso.pmo.nome}")
    if ferramenta.id == "parquet":
        with escopo(caso, "parquet", "consulta"):
            visualizar_parquet(caso)
        return
    if ferramenta.id == "termicas":
        with escopo(caso, "termicas", "todas"):
            importlib.import_module("modulos.termicas.validador_CB_NW").renderizar_termicas(caso)
        return
    tabs = st.tabs(rotulos, default=selecionada, key=chave_abas, on_change="rerun")
    st.session_state[chave_salva] = st.session_state.get(chave_abas, selecionada)
    for tab, aba in zip(tabs, ferramenta.abas):
        if tab.open:
            with tab:
                try:
                    mostrar_aba(caso, ferramenta, aba)
                except Exception as exc:
                    st.error(f"Não foi possível concluir esta comparação: {exc}")
                    with st.expander("Detalhes técnicos"):
                        st.exception(exc)


def _atualizar_nomenclatura_da_sessao():
    if st.session_state.get("interface.nomenclatura") == "Novo Modelo":
        return
    for chave in list(st.session_state):
        if chave.startswith(("modulo.", "widget.")):
            del st.session_state[chave]
        elif chave.startswith(("parametro.", "abas.", "selecao.")):
            st.session_state[chave] = padronizar_valor(st.session_state[chave])
    st.session_state["interface.nomenclatura"] = "Novo Modelo"


def renderizar():
    _atualizar_nomenclatura_da_sessao()
    st.set_page_config(page_title="VALIDADOR NEWAVE → NOVO MODELO", page_icon="✓", layout="wide")
    st.markdown(CSS, unsafe_allow_html=True)
    with st.container(key="cabecalho_app"):
        st.title("VALIDADOR NEWAVE → NOVO MODELO")
    tabs = st.tabs(["Entrada de dados e menu", "Comparadores e visualizador"],
                   default=st.session_state.get("navegacao", "Entrada de dados e menu"),
                   key="navegacao", on_change="rerun")
    # Os uploads permanecem registrados mesmo enquanto a primeira aba está
    # oculta. Não são repetidos nas abas internas dos comparadores.
    with tabs[0]:
        entrada()
    if tabs[1].open:
        with tabs[1]:
            try:
                ferramenta_selecionada()
            except Exception as exc:
                st.error(f"Não foi possível abrir a ferramenta: {exc}")
                with st.expander("Detalhes técnicos"):
                    st.exception(exc)
