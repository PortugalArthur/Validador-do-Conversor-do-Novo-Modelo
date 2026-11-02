"""Aba 9: confronto direto de PRODT com a produtividade própria de energia armazenada.

Não reconstrói produtividades, não converte unidades e não altera os motores
existentes da aba 4. Identidade, calendário e cobertura precedem a aprovação.
"""
from __future__ import annotations

from app_unificada.metodologias import texto_metodologia, html_metodologia
from dataclasses import dataclass, field
from datetime import date
from hashlib import sha256
from io import BytesIO
import json
import math
from numbers import Real
import re

import pandas as pd
import pyarrow.parquet as pq

from . import aba_04_produtividade_hidraulica as anterior


CAMPO = "integrated_equivalent_productivity_mw_per_m3s"
UNIDADE = "MW/(m³/s)"
VERSAO = "prodt-direta-1"
ALVOS = ("pmo.dat", "system/hydros.json", "stages.json",
         "system/hydro_energy_productivity.parquet")
COLUNAS = (
    "nome_usina", "stage_id", "periodo", "unidade", "valor_newave",
    "valor_novo_modelo", "diferenca_absoluta", "resultado", "tolerancia",
    "configuracao_pmo", "codigo_newave", "hydro_id", "diferenca_assinada",
    "diferenca_percentual", "origem_parquet", "linha_pmo", "linha_parquet",
    "linha_padrao_parquet", "linha_especifica_parquet", "nome_original_pmo", "nome_original_novo_modelo",
    "valor_original_especifico", "valor_original_padrao",
    "prodt_original_pmo", "valor_original_parquet", "campo_parquet", "motivo",
)
COLUNAS_COBERTURA = (
    "categoria", "nome_usina", "codigo_newave", "hydro_id", "stage_id",
    "linha_pmo", "linha_parquet", "bloqueante", "mensagem",
)
METODOLOGIA = texto_metodologia("hidraulicas.prodt")


class ErroProdt(ValueError):
    """Fonte inválida ou evidência insuficiente para o confronto direto."""


def _tabela(registros, colunas):
    df = pd.DataFrame(registros, columns=colunas)
    for coluna in ("codigo_newave", "hydro_id", "stage_id", "configuracao_pmo",
                   "linha_pmo", "linha_parquet", "linha_padrao_parquet", "linha_especifica_parquet"):
        if coluna in df:
            df[coluna] = pd.array(df[coluna], dtype="Int64")
    return df


def _pendencia(registros, categoria, mensagem, *, bloqueante=True, **campos):
    registros.append(dict(categoria=categoria, mensagem=mensagem,
                          bloqueante=bloqueante, **campos))


@dataclass
class ResultadoProdt:
    comparacao: pd.DataFrame
    cobertura: pd.DataFrame
    depara: pd.DataFrame = field(default_factory=pd.DataFrame)
    proveniencia: pd.DataFrame = field(default_factory=pd.DataFrame)
    avisos: tuple[str, ...] = ()
    disponivel: bool = True

    @property
    def metricas(self):
        status = self.comparacao["resultado"]
        return {
            "Comparações": int(status.isin(["Coincidente", "Divergente"]).sum()),
            "Coincidentes": int(status.eq("Coincidente").sum()),
            "Divergências": int(status.eq("Divergente").sum()),
            "Pendências de cobertura": int(self.cobertura["bloqueante"].sum()),
        }

    @property
    def conclusao(self):
        if not self.disponivel:
            return "Indisponível"
        if self.metricas["Divergências"]:
            return "Reprovado"
        if self.metricas["Pendências de cobertura"] or not self.metricas["Comparações"]:
            return "Não concluído"
        return "Aprovado"


def ler_prodt(conteudo: bytes) -> pd.DataFrame:
    """Lê somente USINA PRODT; outras tabelas não fornecem alternativas."""
    dentro = False
    lendo = False
    config = None
    atuais = []
    tabelas = {}

    def fechar():
        nonlocal lendo, atuais
        if not lendo:
            return
        if not atuais:
            raise ErroProdt(f"Tabela PRODT vazia na configuração {config}.")
        nomes = [anterior.normalizar_nome(r["nome_referencia_newave"]) for r in atuais]
        if len(nomes) != len(set(nomes)):
            raise ErroProdt(f"Nomes duplicados na tabela PRODT da configuração {config}.")
        if config in tabelas:
            comparar = lambda itens: {anterior.normalizar_nome(r["nome_referencia_newave"]):
                                     r["valor_newave"] for r in itens}
            if comparar(tabelas[config]) != comparar(atuais):
                raise ErroProdt(f"PRODT conflitante na configuração repetida {config}.")
            # Repetição integral idêntica não produz um segundo par numérico.
            for registro in tabelas[config]:
                registro["tabela_repetida"] = True
        else:
            tabelas[config] = atuais
        lendo, atuais = False, []

    for numero, linha in enumerate(anterior.decodificar_texto(conteudo).splitlines(), 1):
        if not dentro:
            dentro = "***PRODUTIBILIDADE***" in linha.upper()
            continue
        if anterior.RE_SECAO.search(linha):
            fechar()
            break
        m = anterior.RE_CONFIG.fullmatch(linha)
        if m:
            fechar()
            config = int(m[1])
            if config < 1:
                raise ErroProdt("Configuração PRODT deve ser positiva.")
            continue
        if linha.strip().upper().startswith("CONFIGURACAO"):
            raise ErroProdt(f"Configuração não identificada na linha {numero}.")
        if anterior.RE_CABECALHO_PRODT.fullmatch(linha):
            fechar()
            if config is None:
                raise ErroProdt(f"Tabela PRODT sem configuração na linha {numero}.")
            lendo = True
            continue
        if not lendo or not linha.strip():
            continue
        if anterior.RE_DELIMITADOR.fullmatch(linha):
            if atuais:
                fechar()
            continue
        m = anterior.RE_LINHA_PRODT.fullmatch(linha)
        if not m:
            raise ErroProdt(f"PRODT malformada na linha {numero}: {linha.strip()}")
        texto = m["prodt"]
        valor = float(texto.replace("D", "E").replace("d", "e"))
        if not math.isfinite(valor):
            raise ErroProdt(f"PRODT não finita na linha {numero}.")
        atuais.append(dict(configuracao_pmo=config, nome_referencia_newave=m["nome"].strip(),
                           valor_newave=valor, prodt_original_pmo=texto, linha_pmo=numero,
                           tabela_repetida=False))
    fechar()
    if not tabelas:
        raise ErroProdt("Nenhuma tabela USINA PRODT foi encontrada no pmo.dat.")
    return pd.DataFrame([r for tabela in tabelas.values() for r in tabela])


def _inteiro(valor):
    if isinstance(valor, bool) or not isinstance(valor, Real):
        return None
    if valor < 0 or valor >= 2**63 or not math.isfinite(valor) or int(valor) != valor:
        return None
    return int(valor)


def ler_calendario(pmo: bytes, stages: bytes) -> tuple[list[dict], set[int]]:
    """Associa meses explícitos a IDs reais; não presume configuração - 1."""
    linhas = anterior.decodificar_texto(pmo).splitlines()
    inicios = {(int(m[2]), anterior.MESES_PMO[m[1]]) for linha in linhas
               if (m := anterior.RE_CASO_PMO.search(linha.upper()))
               and m[1] in anterior.MESES_PMO}
    if len(inicios) != 1:
        raise ErroProdt("Mês inicial do estudo não demonstrado de forma única no pmo.dat.")
    inicio = next(iter(inicios))
    dentro = False
    meses = {}
    for linha in linhas:
        if "CONFIGURACOES POR QUALQUER MODIFICACAO NA EXPANSAO" in linha:
            dentro = True
            continue
        if not dentro:
            continue
        if anterior.RE_SECAO.search(linha):
            break
        partes = linha.split()
        if len(partes) == 13 and re.fullmatch(r"\d{4}", partes[0]):
            if not all(p.isdigit() for p in partes[1:]):
                raise ErroProdt("Quadro de configurações contém campo mensal inválido.")
            for mes, texto in enumerate(partes[1:], 1):
                chave = (int(partes[0]), mes)
                if chave in meses:
                    raise ErroProdt("Período duplicado no quadro de configurações do pmo.dat.")
                meses[chave] = int(texto)
    periodos = sorted(m for m in meses if m >= inicio)
    if not periodos or periodos[0] != inicio:
        raise ErroProdt("Calendário de configurações do pmo.dat ausente ou sem início do estudo.")
    for a, b in zip(periodos, periodos[1:]):
        if b != (a[0] + a[1] // 12, a[1] % 12 + 1):
            raise ErroProdt("Há lacuna no calendário explícito do pmo.dat.")
    if any(meses[p] < 1 for p in periodos):
        raise ErroProdt("Configuração nula no calendário a partir do início do estudo.")
    try:
        doc = json.loads(stages.decode("utf-8-sig"))
        lista = doc["stages"]
        if not isinstance(lista, list) or not lista:
            raise ValueError("lista stages ausente/vazia")
        por_mes, ids, anteriores = {}, set(), []
        for item in lista:
            sid = _inteiro(item["id"])
            dt = date.fromisoformat(item["start_date"])
            fim = date.fromisoformat(item["end_date"])
            mes = (dt.year, dt.month)
            if sid is None or sid in ids or mes in por_mes:
                raise ValueError("IDs/períodos inválidos ou duplicados")
            if dt.day != 1 or (fim.year, fim.month, fim.day) != (
                    dt.year + dt.month // 12, dt.month % 12 + 1, 1):
                raise ValueError("estágios devem demonstrar intervalos mensais completos")
            if anteriores and dt != anteriores[-1]:
                raise ValueError("estágios fora de ordem ou sem continuidade")
            anteriores.append(fim)
            ids.add(sid)
            por_mes[mes] = sid
        if min(por_mes) != inicio:
            raise ValueError("início de stages.json difere do pmo.dat")
        if any(m not in por_mes for m in periodos):
            raise ValueError("período do pmo.dat sem estágio correspondente")
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise ErroProdt(f"Calendário não verificável: {exc}.") from exc
    return [dict(stage_id=por_mes[p], periodo=f"{p[0]:04}-{p[1]:02}",
                 configuracao_pmo=meses[p]) for p in periodos], ids


def ler_observados(conteudo, ids_cadastrados, ids_estagios, ids_cobertos):
    """Mantém nulo Arrow distinto de NaN; só a coluna nova é examinada."""
    try:
        tabela = pq.read_table(BytesIO(conteudo))
    except Exception as exc:
        raise ErroProdt(f"Não foi possível ler o parquet: {exc}") from exc
    if CAMPO not in tabela.column_names:
        return None, [dict(categoria="Indisponível", bloqueante=True,
                           mensagem=f"O parquet não possui a coluna {CAMPO}.")]
    if any(tabela.column_names.count(c) != 1 for c in ("hydro_id", "stage_id", CAMPO)):
        raise ErroProdt("Chaves/campo necessários ausentes ou nomes de colunas duplicados no parquet.")
    registros, pendencias = {}, []
    for linha, item in enumerate(tabela.select(["hydro_id", "stage_id", CAMPO]).to_pylist(), 1):
        hid, bruto_sid = _inteiro(item["hydro_id"]), item["stage_id"]
        sid = _inteiro(bruto_sid) if bruto_sid is not None else None
        contexto = dict(hydro_id=hid, stage_id=sid, linha_parquet=linha)
        if hid is None or (bruto_sid is not None and sid is None):
            _pendencia(pendencias, "Parquet inválido", "IDs inválidos na linha observada.", **contexto)
            continue
        if hid not in ids_cadastrados:
            _pendencia(pendencias, "Correspondência", "hydro_id sem cadastro em hydros.json.", **contexto)
        if sid is not None and sid not in ids_estagios:
            _pendencia(pendencias, "Calendário", "stage_id não consta em stages.json.", **contexto)
        valor = item[CAMPO]
        valido = valor is None or (isinstance(valor, Real) and not isinstance(valor, bool)
                                    and math.isfinite(valor))
        registros.setdefault((hid, sid), []).append(dict(valor=valor, linha=linha, valido=valido))
        if not valido:
            _pendencia(pendencias, "Parquet inválido", "Valor não nulo não numérico/finito; não aciona fallback.",
                       **contexto)
        if sid is not None and sid in ids_estagios and sid not in ids_cobertos:
            _pendencia(pendencias, "Fora da cobertura temporal", "Estágio sem referência impressa demonstrada; não comparado.",
                       bloqueante=False, **contexto)
    for (hid, sid), itens in registros.items():
        if len(itens) > 1:
            _pendencia(pendencias, "Duplicidade", "Chave usina/estágio duplicada; nenhum valor escolhido.",
                       hydro_id=hid, stage_id=sid)
    return registros, pendencias


def selecionar_observado(registros, hid, sid):
    especificos = registros.get((hid, sid), [])
    padroes = registros.get((hid, None), [])
    auditoria = dict(linha_parquet=None, linha_padrao_parquet=None, origem_parquet="",
                     linha_especifica_parquet=None, valor_original_especifico="", valor_original_padrao="",
                     valor_novo_modelo=None, valor_original_parquet="")
    if len(especificos) > 1 or len(padroes) > 1:
        return auditoria, "Chave específica ou padrão duplicada; nenhum valor selecionado."
    if padroes:
        auditoria["linha_padrao_parquet"] = padroes[0]["linha"]
        auditoria["valor_original_padrao"] = repr(padroes[0]["valor"])
    if especificos:
        especifico = especificos[0]
        auditoria.update(linha_especifica_parquet=especifico["linha"],
                         valor_original_especifico=repr(especifico["valor"]),
                         valor_original_parquet=repr(especifico["valor"]))
        if not especifico["valido"]:
            auditoria["linha_parquet"] = especifico["linha"]
            return auditoria, "Valor específico inválido; não substituído pelo padrão."
        if especifico["valor"] is not None:
            auditoria.update(valor_novo_modelo=especifico["valor"], linha_parquet=especifico["linha"],
                             origem_parquet="Específico por estágio")
            return auditoria, ""
    if padroes:
        padrao = padroes[0]
        if not padrao["valido"]:
            return auditoria, "Valor padrão inválido."
        if padrao["valor"] is not None:
            auditoria.update(valor_novo_modelo=padrao["valor"],
                             linha_parquet=padrao["linha"],
                             origem_parquet="Padrão após campo específico nulo" if especificos else "Padrão",
                             valor_original_parquet=repr(padrao["valor"]))
            return auditoria, ""
    return auditoria, "Sem valor explícito específico ou padrão na coluna nova."


def comparar_tabelas(prodt, depara, periodos, registros, pendencias=()):
    """Confronta o universo declarado, não só a interseção dos pares válidos."""
    problemas = list(pendencias)
    saida = []
    referencias = {(int(r.configuracao_pmo), anterior.normalizar_nome(r.nome_referencia_newave)): r
                   for r in prodt.itertuples()}
    configs = {p["configuracao_pmo"] for p in periodos}
    if any(int(c) not in configs for c in prodt.configuracao_pmo):
        _pendencia(problemas, "Calendário", "Tabela PRODT cita configuração sem período demonstrado.")
    nomes = set(depara.nome_normalizado)
    for r in prodt.itertuples():
        if anterior.normalizar_nome(r.nome_referencia_newave) not in nomes:
            _pendencia(problemas, "Correspondência", "Linha PRODT sem entidade no cadastro do pmo.dat.",
                       nome_usina=r.nome_referencia_newave, linha_pmo=r.linha_pmo)
    associados = set(int(h) for h in depara.hydro_id.dropna())
    for hid, _ in registros:
        if hid not in associados:
            _pendencia(problemas, "Correspondência", "hydro_id observado sem contraparte NEWAVE demonstrada.",
                       hydro_id=hid)
    for usina in depara.to_dict("records"):
        hid = None if pd.isna(usina["hydro_id"]) else int(usina["hydro_id"])
        contexto = dict(nome_usina=usina["nome_newave"], codigo_newave=int(usina["codigo_newave"]), hydro_id=hid)
        if usina["resultado"] == anterior.EXCLUIDA:
            _pendencia(problemas, "Exclusão justificada", usina["motivo"], bloqueante=False, **contexto)
            continue
        for periodo in periodos:
            ref = referencias.get((periodo["configuracao_pmo"], usina["nome_normalizado"]))
            linha = dict(**contexto, **periodo, unidade=UNIDADE, campo_parquet=CAMPO,
                         resultado="Não verificável", motivo="", valor_newave=None,
                         nome_original_pmo=ref.nome_referencia_newave if ref is not None else usina["nome_newave"],
                         nome_original_novo_modelo=usina.get("nome_cobre"), linha_pmo=None,
                         prodt_original_pmo=None)
            if ref is not None:
                linha.update(valor_newave=ref.valor_newave, linha_pmo=int(ref.linha_pmo),
                             prodt_original_pmo=ref.prodt_original_pmo)
            motivo = ""
            if usina["resultado"] != "Associado":
                motivo = usina["motivo"]
            elif hid is not None:
                observado, motivo = selecionar_observado(registros, hid, periodo["stage_id"])
                linha.update(observado)
            if ref is None:
                motivo = (motivo + " | " if motivo else "") + "PRODT ausente para a usina/configuração."
            linha["motivo"] = motivo
            if motivo:
                _pendencia(problemas, "Par não verificável", motivo, **contexto,
                           stage_id=periodo["stage_id"], linha_pmo=linha["linha_pmo"],
                           linha_parquet=linha.get("linha_parquet"))
            saida.append(linha)
    return saida, problemas


def executar_comparacao(pmo_bytes, hydros_bytes, stages_bytes, parquet_bytes, *, tolerancia=0.0001):
    if isinstance(tolerancia, bool) or not isinstance(tolerancia, Real) or not math.isfinite(tolerancia) or tolerancia < 0:
        raise ErroProdt("A tolerância deve ser numérica, finita e não negativa.")
    fontes = dict(zip(ALVOS, (pmo_bytes, hydros_bytes, stages_bytes, parquet_bytes)))
    proveniencia = pd.DataFrame([dict(arquivo=n, sha256=sha256(b).hexdigest()) for n, b in fontes.items()])
    # Disponibilidade do campo não depende da versão nem das demais colunas numéricas.
    try:
        nomes = pq.read_schema(BytesIO(parquet_bytes)).names
    except Exception as exc:
        raise ErroProdt(f"Não foi possível ler o schema do parquet: {exc}") from exc
    if CAMPO not in nomes:
        pendencias = [dict(categoria="Indisponível", bloqueante=True,
                           mensagem=f"O parquet não possui a coluna {CAMPO}.")]
        return ResultadoProdt(_tabela([], COLUNAS), _tabela(pendencias, COLUNAS_COBERTURA),
                              proveniencia=proveniencia, disponivel=False)
    linhas = anterior.decodificar_texto(pmo_bytes).splitlines()
    prodt = ler_prodt(pmo_bytes)
    periodos, ids_estagios = ler_calendario(pmo_bytes, stages_bytes)
    pmo, avisos = anterior._universo_pmo(linhas)
    hydros = anterior._ler_hydros(hydros_bytes)
    depara = anterior.montar_depara(pmo, hydros)
    registros, pendencias = ler_observados(parquet_bytes, set(hydros.id_cobre.astype(int)),
                                          ids_estagios, {p["stage_id"] for p in periodos})
    associados = set(depara.hydro_id.dropna().astype(int))
    for item in hydros.itertuples():
        if int(item.id_cobre) not in associados:
            _pendencia(pendencias, "Correspondência", "Usina de hydros.json sem contraparte NEWAVE demonstrada.",
                       hydro_id=int(item.id_cobre), nome_usina=item.nome_cobre)
    pares, pendencias = comparar_tabelas(prodt, depara, periodos, registros, pendencias)
    for par in pares:
        par["tolerancia"] = float(tolerancia)
        if par["motivo"]:
            continue
        diferenca = par["valor_novo_modelo"] - par["valor_newave"]
        percentual = 100.0 * (diferenca / abs(par["valor_newave"])) if par["valor_newave"] != 0 else None
        if not math.isfinite(diferenca):
            par["motivo"] = "Diferença fora do intervalo numérico suportado."
            _pendencia(pendencias, "Comparação", par["motivo"], hydro_id=par["hydro_id"], stage_id=par["stage_id"])
            continue
        if percentual is not None and not math.isfinite(percentual):
            percentual = None
            _pendencia(pendencias, "Percentual informativo", "Percentual fora do intervalo numérico; critério absoluto preservado.",
                       bloqueante=False, hydro_id=par["hydro_id"], stage_id=par["stage_id"])
        par.update(diferenca_assinada=diferenca, diferenca_absoluta=abs(diferenca),
                   diferenca_percentual=percentual,
                   resultado="Coincidente" if abs(diferenca) <= tolerancia else "Divergente")
    repetidas = tuple(f"PRODT idêntica repetida na configuração {c}; considerada uma vez."
                     for c in prodt.loc[prodt.tabela_repetida, "configuracao_pmo"].unique())
    return ResultadoProdt(_tabela(pares, COLUNAS), _tabela(pendencias, COLUNAS_COBERTURA),
                          depara, proveniencia, tuple(avisos) + repetidas)


def assinatura(conteudos, tolerancia):
    digest = sha256(VERSAO.encode())
    for conteudo in conteudos:
        digest.update(len(conteudo).to_bytes(8, "big"))
        digest.update(conteudo)
    digest.update(repr(float(tolerancia)).encode())
    return digest.hexdigest()


def filtrar_comparacao(tabela, busca="", resultado="Todos", intervalo=None):
    from app_unificada.filtros import filtrar_estagios
    exibida = filtrar_estagios(tabela, "stage_id", intervalo)
    if busca.strip():
        colunas = ("nome_usina", "codigo_newave", "hydro_id")
        mascara = exibida[list(colunas)].astype(str).apply(
            lambda c: c.str.contains(busca.strip(), case=False, regex=False)).any(axis=1)
        exibida = exibida.loc[mascara]
    if resultado != "Todos":
        exibida = exibida.loc[exibida.resultado.eq(resultado)]
    return exibida.copy()


def metodologia_html():
    return html_metodologia("Produtividade própria para energia armazenada — PRODT", METODOLOGIA)


def mostrar_comparacao_prodt():
    """Chamada sob escopo próprio; não compartilha cache com os outros testes."""
    from app_unificada.apresentacao import st
    from app_unificada.integracao import caso_atual, estado, widget, padrao
    from app_unificada.filtros import intervalo_estagios

    st.divider()
    st.subheader("Produtividade própria para energia armazenada — PRODT")
    st.write(METODOLOGIA.split("\n\n")[0])
    with st.expander("Metodologia da comparação PRODT", expanded=False):
        for paragrafo in METODOLOGIA.split("\n\n")[1:]:
            st.write(paragrafo)
        widget(st.download_button, "Baixar metodologia da comparação PRODT", metodologia_html(),
               "metodologia_aba09_prodt.html", "text/html", key="metodologia")
    caso = caso_atual()
    arquivos = [caso.obter(nome) for nome in ALVOS]
    faltantes = [nome for nome, arquivo in zip(ALVOS, arquivos) if arquivo is None]
    tolerancia = float(widget(st.number_input, "Tolerância PRODT [MW/(m³/s)]", min_value=0.0,
                             value=padrao('produtividade_tolerancia'), step=0.0001, format="%.10f", key="tolerancia"))
    conteudos = [a.conteudo for a in arquivos] if not faltantes else []
    sig = assinatura(conteudos, tolerancia) if conteudos else None
    clicou = widget(st.button, "Executar comparação PRODT", type="primary", key="executar",
                    disabled=bool(faltantes), preservar_rotulo=True)
    if clicou:
        estado.pop("cache", None)
        estado.pop("erro", None)
        try:
            with st.spinner("Extraindo PRODT e comparando os valores explícitos do parquet..."):
                r = executar_comparacao(*conteudos, tolerancia=tolerancia)
            estado["cache"] = dict(assinatura=sig, resultado=r)
        except Exception as exc:
            estado["erro"] = str(exc)
    if faltantes:
        st.write("Comparação PRODT indisponível: " + "; ".join(caso.motivo(n) for n in faltantes)
                 + ". As validações existentes permanecem independentes.")
        return
    if estado.get("erro"):
        st.error("Não foi possível concluir a comparação PRODT: " + estado["erro"])
    cache = estado.get("cache")
    if not cache or cache["assinatura"] != sig:
        st.write("Execute a comparação PRODT para processar os arquivos e a tolerância atuais.")
        return
    r = cache["resultado"]
    if not r.disponivel:
        st.write("Comparação PRODT indisponível: o parquet não contém a nova coluna. Nenhuma aprovação foi atribuída.")
    else:
        for coluna, (nome, valor) in zip(st.columns(4), r.metricas.items()):
            coluna.metric(nome, valor)
        if r.conclusao == "Aprovado":
            st.success("APROVADO: comparações PRODT dentro da tolerância e cobertura completa do escopo declarado.")
        elif r.conclusao == "Reprovado":
            st.error("REPROVADO: há divergências numéricas na comparação PRODT. Consulte também a cobertura.")
        else:
            st.warning("NÃO CONCLUÍDO: faltam evidências ou pares para aprovação completa da comparação PRODT.")
    for aviso in r.avisos:
        st.write(aviso)
    with st.expander("Cobertura, correspondência e proveniência — PRODT", expanded=False):
        st.dataframe(r.cobertura, hide_index=True, width="stretch")
        st.dataframe(r.depara, hide_index=True, width="stretch")
        st.dataframe(r.proveniencia, hide_index=True, width="stretch")
    tabela = r.comparacao
    if not tabela.empty:
        busca = widget(st.text_input, "Filtrar usina, código NEWAVE ou ID — PRODT", key="busca")
        status = widget(st.selectbox, "Resultado — PRODT", ["Todos", *sorted(tabela.resultado.unique())], key="status")
        intervalo = intervalo_estagios(tabela.stage_id, key="intervalo_estagios")
        tabela = filtrar_comparacao(tabela, busca, status, intervalo)
        st.write(f"{len(tabela)} de {len(r.comparacao)} registros exibidos. Valores em {UNIDADE}.")
        rotulos = dict(nome_usina="Usina", stage_id="Estágio", periodo="Período", unidade="Unidade",
                       valor_newave="PRODT — NEWAVE", valor_novo_modelo="Produtividade própria — Novo Modelo",
                       diferenca_absoluta="Diferença absoluta", resultado="Resultado", tolerancia="Tolerância")
        st.dataframe(tabela.rename(columns=rotulos), hide_index=True, width="stretch",
                     column_order=[rotulos.get(c, c) for c in tabela.columns],
                     column_config={rotulos[c]: st.column_config.NumberColumn(rotulos[c], format="%.10f")
                                    for c in ("valor_newave", "valor_novo_modelo", "diferenca_absoluta", "tolerancia")})
    for label, df, nome in (("Exportar comparação PRODT exibida", tabela, "exibida"),
                            ("Exportar comparação PRODT completa", r.comparacao, "completa"),
                            ("Exportar cobertura e pendências PRODT", r.cobertura, "cobertura"),
                            ("Exportar proveniência PRODT", r.proveniencia, "proveniencia")):
        widget(st.download_button, label, anterior.gerar_csv(df), f"aba09_prodt_{nome}.csv",
               "text/csv", key="csv_" + nome)
