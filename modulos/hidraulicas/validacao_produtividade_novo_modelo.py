"""Interface aditiva da aba 4; estado isolado da comparação com o PMO."""
from hashlib import sha256
import json

from app_unificada.apresentacao import st

from app_unificada.integracao import caso_atual, estado, widget
from .produtividade_pelas_entradas import (
    FONTES, PERFIL, VERSAO_MOTOR, FonteEntrada,
    executar_validacao_produtividade_entradas, gerar_csv,
)

ALVOS = ("system/hydros.json", "stages.json", "system/hydro_energy_productivity.parquet", "conversion_manifest.json")


def fontes_do_caso(caso):
    """Resolução de disponibilidade; sem ler grandezas ou interpretar o deck."""
    fontes = {}
    for nome in FONTES:
        arquivo = caso.obter(nome)
        if arquivo is not None:
            fontes[nome] = FonteEntrada(arquivo.conteudo, "Encontrado", arquivo.origem, arquivo.nome,
                                       f"Substitui: {arquivo.substitui}" if arquivo.substitui else "")
        elif nome in caso.erros or "ARQUIVOS.DAT" in caso.erros:
            fontes[nome] = FonteEntrada(None, "Indisponível", motivo=caso.erros.get(nome, caso.erros.get("ARQUIVOS.DAT")))
        elif nome in FONTES[:3] or caso.mapa.get(nome, "").strip():
            fontes[nome] = FonteEntrada(None, "Indisponível", motivo=caso.motivo(nome))
        else:
            catalogo = caso.newave.localizar("ARQUIVOS.DAT", nome_base=True)
            if catalogo is None:
                fontes[nome] = FonteEntrada(None, "Indisponível", motivo="Sem catálogo para comprovar ausência do arquivo condicional.")
            else:
                fontes[nome] = FonteEntrada(None, "Ausência confirmada", catalogo.origem,
                                           motivo="Não declarado em ARQUIVOS.DAT e não encontrado no ZIP/complementos.")
    return fontes


def assinatura(fontes, alvos, tolerancia, confirmado, erros):
    payload = dict(motor=VERSAO_MOTOR, perfil=PERFIL, tolerancia=tolerancia, confirmado=confirmado, erros=erros,
                   fontes={n: dict(situacao=f.situacao, origem=f.origem, nome=f.nome, motivo=f.motivo,
                                    hash=sha256(f.conteudo).hexdigest() if f.conteudo is not None else None)
                           for n, f in fontes.items()},
                   alvos={n: sha256(a.conteudo).hexdigest() if a else None for n, a in alvos.items()})
    return sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def mostrar_validacao_entradas():
    st.divider()
    st.subheader("Validação do Novo Modelo pelas entradas NEWAVE")
    st.write("Esta validação confere a aplicação correta da metodologia de produtividade, "
             "independentemente da comparação com o PMO apresentada acima.")
    with st.expander("Explicação desta validação", expanded=False):
        st.write("Do NEWAVE, usamos o cadastro do HIDR.DAT, as usinas e ligações do CONFHD.DAT "
                 "e o calendário do DGER.DAT. Quando presentes, aplicamos as alterações do MODIF.DAT, "
                 "os volumes úteis mensais do VOLREF_SAZ.DAT e a identificação de enchimento do EXPH.DAT.")
        st.write("No Novo Modelo, lemos equivalent_productivity_mw_per_m3s de "
                 "system/hydro_energy_productivity.parquet por hydro_id e stage_id. Usamos os nomes e IDs "
                 "de system/hydros.json somente para identificar as usinas e stages.json para conferir "
                 "o calendário. O PMO.DAT não é usado neste cálculo.")
        st.write("Sem CMONT, a cota vem do polinômio volume–cota: com referência sazonal, usamos "
                 "VMIN + volume útil do mês; sem ela, 65% do volume útil para regulação mensal, "
                 "ou o volume de referência cadastral para diária/semanal. CMONT substitui essa cota; "
                 "CFUGA substitui o canal de fuga. Aplicamos as perdas e multiplicamos a queda líquida "
                 "pela produtividade específica, incluindo a parcela fictícia quando a regra a incorpora.")
        st.write("CMONT e CFUGA seguem a regra temporal do NEWAVE: durante o estudo, cada alteração "
                 "vale até a próxima. Com sazonalização habilitada no DGER.DAT, o pós-estudo repete "
                 "os valores efetivamente vigentes em cada mês do último ano do estudo, inclusive "
                 "os meses sem novo registro. Sem sazonalização, mantém o estado do último mês do estudo.")
        st.write("No cálculo pontual do parquet da versão 0.17, não há limitador de volume sazonal "
                 "entre VMIN/VMAX nem de queda negativa. Essas condições são expostas na auditoria, "
                 "sem ajustar os valores. Aprovação aqui significa reprodução da regra, não "
                 "certificação de todas as premissas físicas.")
    caso = caso_atual()
    fontes = fontes_do_caso(caso)
    alvos = {nome: caso.obter(nome) for nome in ALVOS}
    erros = {n: caso.erros[n] for n in (*FONTES, *ALVOS) if n in caso.erros}
    tolerancia = float(widget(st.number_input, "Tolerância da produtividade calculada [MW/(m³/s)]",
                             min_value=0.0, value=0.0001, step=0.0001, format="%.10f", key="tolerancia"))
    confirmado = False
    if alvos["conversion_manifest.json"] is None and "conversion_manifest.json" not in erros:
        confirmado = widget(st.checkbox, "Confirmo que o deck convertido utiliza as regras da versão 0.17.0 (manifesto ausente)",
                            value=False, key="perfil_confirmado")
    sig = assinatura(fontes, alvos, tolerancia, confirmado, erros)
    faltantes = [n for n in FONTES[:3] if fontes[n].conteudo is None]
    faltantes += [n for n in ALVOS[:3] if alvos[n] is None]
    clicou = widget(st.button, "Executar apenas validação do Novo Modelo", type="primary",
                    key="executar", disabled=bool(faltantes), preservar_rotulo=True)
    if clicou:
        estado.pop("cache", None)
        estado.pop("erro", None)
        try:
            if "conversion_manifest.json" in erros:
                raise ValueError("Manifesto inválido: " + erros["conversion_manifest.json"])
            with st.spinner("Reconstruindo a produtividade pelas entradas e conferindo o parquet..."):
                resultado = executar_validacao_produtividade_entradas(
                    fontes, alvos[ALVOS[0]].conteudo, alvos[ALVOS[1]].conteudo, alvos[ALVOS[2]].conteudo,
                    tolerancia=tolerancia,
                    manifesto_bytes=alvos[ALVOS[3]].conteudo if alvos[ALVOS[3]] else None,
                    perfil_confirmado=bool(confirmado))
            estado["cache"] = dict(assinatura=sig, resultado=resultado)
        except Exception as exc:
            estado["erro"] = str(exc)
    if faltantes:
        st.caption("Nova validação indisponível: " + "; ".join(faltantes) + ". A comparação anterior permanece independente.")
        return
    if estado.get("erro"):
        st.error("Não foi possível concluir a nova validação: " + estado["erro"])
    cache = estado.get("cache")
    if not cache or cache["assinatura"] != sig:
        st.info("Clique em Executar apenas validação do Novo Modelo para processar os dados atuais.")
        return
    r = cache["resultado"]
    for i in range(0, len(r.metricas), 4):
        itens = list(r.metricas.items())[i:i + 4]
        for coluna, (rotulo, valor) in zip(st.columns(len(itens)), itens):
            coluna.metric(rotulo, valor)
    if r.conclusao == "Aprovada":
        st.success("APROVADA nesta validação: cobertura completa e todos os valores dentro da tolerância escolhida.")
    elif r.conclusao.startswith("Reprovada"):
        st.error(r.conclusao.upper() + ": há diferenças ou inconsistências comprovadas. Consulte os resultados e a cobertura.")
    else:
        st.warning("INCONCLUSIVA: faltam evidências para certificar integralmente a reprodução da regra. Consulte as pendências.")
    with st.expander("Auditoria do cálculo e advertências", expanded=False):
        st.dataframe(r.auditoria, hide_index=True, width="stretch")
    busca = widget(st.text_input, "Filtrar usina, código ou ID", key="busca")
    statuses = ["Todos", *sorted(r.comparacao.resultado.unique())]
    status = widget(st.selectbox, "Resultado da validação pelas entradas", statuses, key="status")
    from app_unificada.filtros import intervalo_estagios, filtrar_estagios
    intervalo = intervalo_estagios(r.comparacao.stage_id, key="intervalo_estagios")
    tabela = filtrar_estagios(r.comparacao, "stage_id", intervalo)
    if busca.strip():
        mascara = tabela[["nome_usina", "codigo_newave", "hydro_id"]].astype(str).apply(
            lambda col: col.str.contains(busca.strip(), case=False, regex=False)).any(axis=1)
        tabela = tabela[mascara]
    if status != "Todos":
        tabela = tabela[tabela.resultado.eq(status)]
    rotulos = {"nome_usina": "Usina", "codigo_newave": "Código NEWAVE", "hydro_id": "ID Novo Modelo",
               "stage_id": "Estágio", "mes_ano": "Mês/ano", "calculado_entradas_mw_por_m3s": "Calculado pelas entradas NEWAVE",
               "lido_parquet_mw_por_m3s": "Lido no parquet", "diferenca_absoluta": "Diferença absoluta",
               "tolerancia": "Tolerância", "resultado": "Resultado", "motivo": "Motivo"}
    st.write(f"{len(tabela)} de {len(r.comparacao)} pares exibidos. Valores em MW/(m³/s).")
    st.dataframe(tabela.drop(columns="diferenca_assinada").rename(columns=rotulos), hide_index=True, width="stretch",
                 column_config={rotulos[n]: st.column_config.NumberColumn(rotulos[n], format="%.10f")
                                for n in ("calculado_entradas_mw_por_m3s", "lido_parquet_mw_por_m3s", "diferenca_absoluta", "tolerancia")})
    exportacoes = [("Exportar nova comparação exibida em CSV", tabela, "comparacao_exibida"),
                  ("Exportar nova comparação completa em CSV", r.comparacao, "comparacao_completa"),
                  ("Exportar pendências em CSV", r.diagnosticos, "pendencias"),
                  ("Exportar auditoria em CSV", r.auditoria, "auditoria")]
    for rotulo, dados, chave in exportacoes:
        widget(st.download_button, rotulo, gerar_csv(dados), f"aba04_produtividade_entradas_{chave}.csv",
               "text/csv", key="csv_" + chave)
