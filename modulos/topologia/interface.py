"""Renderizadores com entradas compartilhadas e execução exclusivamente manual."""
from app_unificada.integracao import caso_atual, widget, resultado_sob_demanda, estado
from .cadastros import ARQUIVOS, validar_topologia, ErroTopologia


TITULOS = {"hidreletricas": "Hidrelétricas", "termicas": "Termelétricas", "subsistemas": "Subsistemas",
           "interligacoes": "Interligações diretas", "agrints": "AGRINTs"}
FONTES = {
    "hidreletricas": "NEWAVE: cadastros da configuração hidráulica do pmo.dat, com a situação e as evidências de representação das usinas.",
    "termicas": "NEWAVE: cadastros da seção CONFIGURACAO DAS USINAS TERMICAS do pmo.dat.",
    "subsistemas": "NEWAVE: cadastros de subsistemas do pmo.dat, incluindo os nomes nos cabeçalhos de intercâmbio e os complementos do deck quando necessários.",
    "interligacoes": "NEWAVE: pares de subsistemas cadastrados nos cabeçalhos de intercâmbio do pmo.dat. O SISTEMA.DAT esclarece os códigos originais usados nos nomes das linhas.",
    "agrints": "NEWAVE: grupos e interligações participantes, com origem e destino, na tabela AGRUPAMENTOS DE INTERCAMBIOS do pmo.dat.",
}
OPCIONAIS = {
    "hidreletricas": ("CONFHD.DAT", "EXPH.DAT", "HIDR.DAT"), "termicas": ("CONFT.DAT",),
    "subsistemas": ("SISTEMA.DAT",), "interligacoes": ("SISTEMA.DAT",), "agrints": ("AGRINT.DAT", "DGER.DAT"),
}
FONTES_METODOLOGIA = {
    "hidreletricas": (
        "Do NEWAVE, as informações vêm do pmo.dat: da tabela de configuração hidráulica, nas colunas NUM, NOME, POSTO e STATUS; "
        "da tabela com a coluna PROD.ESP.; e do CRONOGRAMA DE EXPANSAO, no início do enchimento. "
        "Quando disponíveis no deck, usamos também CONFHD.DAT, nos campos NUM, NOME e U.EXIS, para conferir o cadastro; "
        "EXPH.DAT, no código da usina e em ENCHIMENTO — INICIO, para verificar o registro de enchimento; "
        "e HIDR.DAT, na produtividade específica do cadastro, quando é necessário esclarecer uma representação fictícia.",
        "Já no Novo Modelo, as informações vêm de system/hydros.json, na lista hydros: "
        "name fornece o nome de cada usina e id fornece seu identificador."
    ),
    "termicas": (
        "Do NEWAVE, as informações vêm do pmo.dat, na seção CONFIGURACAO DAS USINAS TERMICAS, "
        "nas colunas NUM, NOME e STATUS. Quando disponível no deck, CONFT.DAT complementa a conferência do cadastro "
        "pelos campos NUM, NOME e U.EXIS.",
        "Já no Novo Modelo, as informações vêm de system/thermals.json, na lista thermals: "
        "name fornece o nome de cada usina e id fornece seu identificador."
    ),
    "subsistemas": (
        "Do NEWAVE, as informações vêm do pmo.dat: da coluna NOME na seção DADOS DOS SUBSISTEMAS e dos nomes que aparecem "
        "nos cabeçalhos da seção CAPACIDADES DE INTERCAMBIO ENTRE OS SUBSISTEMAS. "
        "Quando disponível no deck, SISTEMA.DAT complementa a lista e informa os códigos originais, "
        "nos campos NUM e NOME SSIS. do bloco CUSTO DO DEFICIT. Apenas os cadastros são usados, não os custos.",
        "Já no Novo Modelo, as informações vêm de system/buses.json, na lista buses: "
        "name fornece o nome de cada subsistema e id fornece seu identificador."
    ),
    "interligacoes": (
        "Do NEWAVE, as informações vêm do pmo.dat, nos cabeçalhos da seção CAPACIDADES DE INTERCAMBIO ENTRE OS SUBSISTEMAS: "
        "lemos os nomes dos dois subsistemas de cada ligação. Quando disponível no deck, SISTEMA.DAT fornece os códigos originais "
        "desses subsistemas, nos campos NUM e NOME SSIS. do bloco CUSTO DO DEFICIT, para conferir o nome da linha convertida.",
        "Já no Novo Modelo, as informações vêm de system/lines.json, na lista lines: id identifica a linha, name informa seu nome, "
        "e source_bus_id e target_bus_id identificam os subsistemas nas duas extremidades. "
        "Para saber quais subsistemas são esses, buscamos esses IDs na lista buses de system/buses.json, nos campos id e name."
    ),
    "agrints": (
        "Do NEWAVE, as informações vêm do pmo.dat, nas colunas GRUPO, DE e PARA da seção AGRUPAMENTOS DE INTERCAMBIOS. "
        "GRUPO identifica o agrupamento; DE e PARA mostram a origem e o destino de cada interligação participante. "
        "A indicação CONSIDERA AGRUPAMENTO DE INTERCAMBIOS informa se os agrupamentos estão ativados. "
        "Quando disponíveis no deck, AGRINT.DAT permite conferir os números dos grupos na coluna #AG, "
        "e DGER.DAT permite conferir a ativação na opção AGRUPAMENTO LIVRE.",
        "Já no Novo Modelo, as informações vêm de constraints/generic_constraints.json, na lista constraints: "
        "selecionamos os registros cujo campo name é AGRINT_ seguido do número do grupo. "
        "Por exemplo, AGRINT_14 representa o grupo 14. O campo id é o identificador da restrição, não o número do grupo. "
        "No campo expression, line_direct indica fluxo da origem para o destino da linha e line_reverse indica o sentido contrário. "
        "O número entre parênteses é buscado no campo id da lista lines de system/lines.json. "
        "Os campos source_bus_id e target_bus_id dessa linha são ligados aos campos id e name da lista buses de system/buses.json, "
        "para identificar os nomes dos subsistemas envolvidos."
    ),
}
REGRAS = {
    "hidreletricas": "A comparação verifica se cada usina esperada do NEWAVE tem um cadastro único com o mesmo nome no Novo Modelo. "
        "Usinas EX e EE são existentes; EE significa existente em expansão. Usinas NE, novas, dependem de registro de enchimento. "
        "Uma representação fictícia com produtividade nula e posto compartilhado com uma geradora não exige uma usina independente no JSON. "
        "Um zero arredondado no pmo.dat precisa de confirmação no HIDR.DAT. Os registros não esperados continuam na tabela, com o motivo. "
        "Esses dados ajudam a decidir quais cadastros devem existir; não estamos comparando produtividade nem outros valores operacionais.",
    "termicas": "A comparação verifica se cada usina cadastrada no NEWAVE tem um cadastro único com o mesmo nome no Novo Modelo. "
        "Uma usina não é retirada da lista por ter potência ou geração zero. Potência, geração e custos não são comparados nesta aba.",
    "subsistemas": "A comparação verifica se cada subsistema do NEWAVE tem um cadastro único com o mesmo nome no Novo Modelo. "
        "Incluímos também nós fictícios e subsistemas isolados identificados nas fontes NEWAVE. Custos de déficit e outros valores não são comparados.",
    "interligacoes": "A comparação verifica se existe uma linha para cada par diretamente ligado no NEWAVE e confere seu nome pelos códigos originais. "
        "Repetições por patamar e os dois sentidos do mesmo par contam como uma ligação. "
        "Um caminho A–B–C não comprova uma linha direta A–C. Sem códigos originais únicos, a presença pode ser conferida, "
        "mas a verificação do nome fica inconclusiva. Capacidades e limites não são comparados.",
    "agrints": "A comparação verifica se cada grupo do NEWAVE aparece uma única vez no Novo Modelo, com o nome correspondente, "
        "as mesmas interligações participantes e os mesmos sentidos de fluxo. Por exemplo, ALFA → BETA não é BETA → ALFA. "
        "Troca, falta ou inclusão de uma interligação/sentido reprova a conferência, mesmo que o nome do grupo esteja correto. "
        "Várias linhas do mesmo grupo contam como um único agrupamento. RE e VminOP não entram nessa lista. "
        "Lemos a expressão apenas para identificar suas variáveis de fluxo; não comparamos coeficientes, limites ou slack, "
        "nem calculamos o efeito numérico dos pesos, inclusive sinais e zeros. Uma expressão não reconhecida fica inconclusiva. "
        "Se a ausência de grupos estiver comprovada, o resultado pode ser Não aplicável; faltar uma seção ou um arquivo, sozinho, não comprova essa ausência.",
}


def executar_categoria(categoria):
    """Somente esta função lê inventários; nunca é chamada ao abrir a tela."""
    caso = caso_atual()
    papeis = [ARQUIVOS[categoria][0]]
    if categoria in {"interligacoes", "agrints"}:
        papeis.append("system/buses.json")
    if categoria == "agrints":
        papeis.append("system/lines.json")
    novos = {p: a.conteudo for p in papeis if (a := caso.obter(p)) is not None}
    extras = {p: a.conteudo for p in OPCIONAIS[categoria] if (a := caso.obter(p)) is not None}
    r = validar_topologia(categoria, caso.pmo.conteudo, novos, extras)
    falhas = [caso.motivo(p) for p in OPCIONAIS[categoria] if p in caso.erros]
    if falhas:
        r.veredito = "Inconclusiva"
        r.pendencias = (*r.pendencias, *falhas)
    return r


def mostrar_categoria(categoria):
    from app_unificada.apresentacao import st
    st.subheader(TITULOS[categoria])
    st.write("Esta validação confere somente a existência e a identificação dos cadastros. Não compara valores operacionais.")
    st.write(FONTES[categoria])
    st.write("Novo Modelo: cadastros em " + ARQUIVOS[categoria][0] +
             ("; system/lines.json e system/buses.json identificam as linhas e os sentidos usados na expressão."
              if categoria == "agrints" else "; buses.json identifica as extremidades das linhas." if categoria == "interligacoes" else "."))
    metodologia = "\n\n".join((*FONTES_METODOLOGIA[categoria], REGRAS[categoria],
        "Na conferência dos nomes, ignoramos apenas diferenças de maiúsculas/minúsculas e espaços. "
        "Acentos, pontuação e números são mantidos. Não relacionamos registros pela posição na lista nem exigimos IDs consecutivos. "
        "Cadastros ausentes, adicionais ou duplicados aparecem no resultado. Se as fontes forem insuficientes ou incompatíveis, "
        "a conclusão fica inconclusiva. A aprovação vale somente para os cadastros conferidos, não para toda a conversão."))
    if widget(st.button, "Mostrar metodologia", key="metodologia_topologia"):
        estado["mostrar_metodologia"] = not estado.get("mostrar_metodologia", False)
    if estado.get("mostrar_metodologia"):
        st.write(metodologia)
        widget(st.download_button, "Baixar metodologia", data=metodologia.encode("utf-8-sig"),
               file_name=f"metodologia_topologia_{categoria}.txt", key="metodologia_download")
    try:
        # A versão do cache impede reapresentar aprovação antiga só por nome.
        chave_resultado = "topologia_agrints_composicao_v1" if categoria == "agrints" else "topologia"
        r = resultado_sob_demanda(chave_resultado, lambda: executar_categoria(categoria))
    except (ErroTopologia, ValueError) as exc:
        st.error("Verificação inconclusiva: " + str(exc))
        return
    if r is None:
        return
    if r.veredito == "Aprovada":
        st.success("Aprovada: os cadastros esperados foram identificados no Novo Modelo.")
    elif r.veredito == "Reprovada":
        st.error("Reprovada: há diferenças cadastrais. Consulte os registros; a causa não é atribuída automaticamente ao conversor.")
    else:
        st.warning(r.veredito + ": esta conclusão refere-se somente à categoria cadastral selecionada.")
    for p in r.pendencias:
        st.write(p)
    colunas = st.columns(4)
    colunas[0].metric("Cadastros NEWAVE", r.total_newave)
    colunas[1].metric("Esperados no Novo Modelo", r.total_esperado)
    colunas[2].metric("Cadastros no Novo Modelo", r.total_novo_modelo)
    colunas[3].metric("Presenças conferidas", int(r.tabela.situacao.eq("Presente").sum()))
    filtro = widget(st.multiselect, "Situação cadastral", sorted(r.tabela.situacao.unique()), key="filtro_situacao")
    busca = widget(st.text_input, "Buscar nome ou código", key="busca_cadastro")
    tabela = r.tabela
    if filtro:
        tabela = tabela[tabela.situacao.isin(filtro)]
    if busca.strip():
        mask = tabela.astype(str).apply(lambda c: c.str.contains(busca.strip(), case=False, regex=False)).any(axis=1)
        tabela = tabela[mask]
    rotulos = {"codigo_newave": "Grupo NEWAVE" if categoria == "agrints" else "Código NEWAVE",
               "nome_newave": "Nome NEWAVE", "id_novo_modelo": "ID Novo Modelo",
               "nome_novo_modelo": "Nome Novo Modelo", "situacao": "Situação", "motivo": "Motivo",
               "referencia_newave": "Referência NEWAVE", "complemento": "Complemento cadastral",
               "arquivo_novo_modelo": "Arquivo Novo Modelo", "criterio": "Identificação",
               "nome_verificado": "Nome conferido", "subsistema_a": "Subsistema A", "subsistema_b": "Subsistema B",
               "source_bus_id": "ID barra de origem", "target_bus_id": "ID barra de destino",
               "chave_cadastral": "Chave cadastral", "participantes_newave": "Interligações/sentidos NEWAVE",
               "participantes_novo_modelo": "Interligações/sentidos Novo Modelo", "composicao_verificada": "Composição conferida",
               "interligacoes_ausentes": "Interligações/sentidos ausentes", "interligacoes_adicionais": "Interligações/sentidos adicionais"}
    ocultas = ["categoria", "chave_cadastral"]
    if categoria != "interligacoes":
        ocultas += ["subsistema_a", "subsistema_b", "source_bus_id", "target_bus_id"]
    st.dataframe(tabela.drop(columns=ocultas).rename(columns=rotulos), hide_index=True, width="stretch")
    widget(st.download_button, "Baixar cadastros (CSV)", data=tabela.to_csv(index=False, sep=";").encode("utf-8-sig"),
           file_name=f"topologia_{categoria}.csv", mime="text/csv", key="csv_cadastros")
    if categoria == "agrints" and r.composicao_agrints is not None and not r.composicao_agrints.empty:
        st.subheader("Interligações e sentidos por grupo")
        detalhes = r.composicao_agrints[r.composicao_agrints.grupo_newave.astype(str).isin(tabela.chave_cadastral)]
        st.dataframe(detalhes.rename(columns={"grupo_newave": "Grupo NEWAVE", "origem_newave": "DE NEWAVE", "destino_newave": "PARA NEWAVE",
                     "origem_novo_modelo": "DE Novo Modelo", "destino_novo_modelo": "PARA Novo Modelo", "line_id": "ID da linha",
                     "nome_linha": "Nome da linha", "sentido_json": "Sentido na expressão", "situacao": "Situação",
                     "referencia_newave": "Referência NEWAVE", "arquivo_novo_modelo": "Arquivos Novo Modelo"}), hide_index=True, width="stretch")
        widget(st.download_button, "Baixar interligações dos AGRINTs (CSV)", data=detalhes.to_csv(index=False, sep=";").encode("utf-8-sig"),
               file_name="topologia_agrints_interligacoes.csv", mime="text/csv", key="csv_agrints_interligacoes")
    with st.expander("Arquivos utilizados e suas origens"):
        papeis = ["pmo.dat", ARQUIVOS[categoria][0], *OPCIONAIS[categoria]]
        if categoria in {"interligacoes", "agrints"}:
            papeis.append("system/buses.json")
        if categoria == "agrints":
            papeis.append("system/lines.json")
        st.dataframe(caso_atual().proveniencia(papeis), hide_index=True, width="stretch")


def mostrar_hidreletricas():
    mostrar_categoria("hidreletricas")


def mostrar_termicas():
    mostrar_categoria("termicas")


def mostrar_subsistemas():
    mostrar_categoria("subsistemas")


def mostrar_interligacoes():
    mostrar_categoria("interligacoes")


def mostrar_agrints():
    mostrar_categoria("agrints")
