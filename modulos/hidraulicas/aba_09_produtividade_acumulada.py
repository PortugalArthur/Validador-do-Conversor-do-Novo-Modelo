"""Aba 9 — comparação direta da PDTARM com rho_acum per_stage."""

from __future__ import annotations

from app_unificada.integracao import entrada_compartilhada, arquivos_compartilhados, estado, widget
import hashlib
import json
import math
import re
from dataclasses import dataclass
from typing import Any

import pandas as pd

from .aba_01_usinas_hidraulicas import ErroLeitura, decodificar_texto, normalizar_nome
from .aba_04_produtividade_hidraulica import (
    AUSENTE_COBRE,
    MESES_PMO,
    RE_CASO_PMO,
    _ler_hydros,
    _universo_pmo,
    _validar_calendario_pmo,
    montar_depara,
)


IGUAL = "Igual"
DIVERGENTE = "Divergente"
NAO_COMPARAVEL = "Não comparável"
NUMERO = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[EeDd][+-]?\d+)?"
RE_CONFIG = re.compile(r"^\s*CONFIGURACAO\s*:\s*(\d+)\s*$", re.I)
RE_CABECALHO = re.compile(
    r"^\s*RESERVATORIO\s+PDTARM\s+PDAMED\s+PDTCON\s+PDCMIN\s+PDCMED\s+PDCMAX\s+PDVMIN\s+PDVMED\s+PDVMAX\s*$",
    re.I,
)
RE_LINHA = re.compile(
    rf"^\s*(?P<nome>\S.*?)\s+(?P<pdtarm>{NUMERO})(?:\s+{NUMERO}){{8}}\s*$"
)
RE_RHO = re.compile(r"^rho_acum_h(?P<hydro_id>\d+)$")


class ErroAba09(ValueError):
    """Entrada incompatível com a comparação da Aba 9."""


def classificar_diferenca(diferenca: float, tolerancia: float) -> str:
    """Diverge somente quando o erro absoluto ultrapassa a tolerância."""
    return DIVERGENTE if abs(diferenca) > tolerancia else IGUAL


@dataclass(frozen=True)
class ResultadoAba09:
    comparacao: pd.DataFrame
    inconsistencias: pd.DataFrame
    usinas_ausentes_cobre: pd.DataFrame
    configuracoes: tuple[int, ...]
    parametros_per_stage: int

    @property
    def metricas(self) -> dict[str, int]:
        df = self.comparacao
        comparaveis = df["resultado"].isin([IGUAL, DIVERGENTE])
        return {
            "Usinas comparadas": int(df.loc[comparaveis, "hydro_id"].nunique()),
            "Comparações": int(comparaveis.sum()),
            "Iguais": int((df["resultado"] == IGUAL).sum()),
            "Divergentes": int((df["resultado"] == DIVERGENTE).sum()),
            "Problemas estruturais": len(self.inconsistencias),
        }


def ler_pdtarm(linhas: list[str]) -> pd.DataFrame:
    """Lê somente PDTARM das tabelas acumuladas de reservatórios por configuração."""
    configuracao: int | None = None
    em_tabela = False
    registros: list[dict[str, Any]] = []
    chaves: set[tuple[int, str]] = set()
    for numero_linha, linha in enumerate(linhas, 1):
        m_config = RE_CONFIG.fullmatch(linha)
        if m_config:
            configuracao = int(m_config.group(1))
            em_tabela = False
            continue
        if RE_CABECALHO.fullmatch(linha):
            if configuracao is None:
                raise ErroAba09(f"Tabela PDTARM sem configuração na linha {numero_linha}.")
            em_tabela = True
            continue
        if not em_tabela:
            continue
        m = RE_LINHA.fullmatch(linha)
        if m is None:
            # Cabeçalho e delimitador antecedem os dados; somente encerramos depois
            # de ao menos um registro da configuração corrente.
            if any(r["configuracao_pmo"] == configuracao for r in registros):
                em_tabela = False
            continue
        nome = m.group("nome").strip()
        chave = (configuracao, normalizar_nome(nome))
        if chave in chaves:
            raise ErroAba09(f"PDTARM duplicada para {nome}, configuração {configuracao}.")
        valor = float(m.group("pdtarm").replace("D", "E").replace("d", "e"))
        if not math.isfinite(valor):
            raise ErroAba09(f"PDTARM não finita na linha {numero_linha}.")
        chaves.add(chave)
        registros.append({
            "configuracao_pmo": configuracao,
            "nome_referencia_pmo": nome,
            "nome_normalizado": normalizar_nome(nome),
            "pdtarm_pmo_mw_por_m3s": valor,
            "linha_pmo": numero_linha,
        })
    if not registros:
        raise ErroAba09("Nenhuma tabela PDTARM foi encontrada no pmo.dat.")
    return pd.DataFrame(registros)


def ler_rho_acum_per_stage(conteudo: bytes) -> tuple[pd.DataFrame, int]:
    """Lê exclusivamente valores rho_acum materializados como per_stage."""
    try:
        objeto = json.loads(conteudo.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ErroAba09(f"generic_parameters.json inválido: {exc}") from exc
    parametros = objeto.get("scalar_parameters") if isinstance(objeto, dict) else None
    if not isinstance(parametros, list):
        raise ErroAba09("generic_parameters.json não possui 'scalar_parameters'.")
    registros: list[dict[str, Any]] = []
    nomes: set[str] = set()
    quantidade = 0
    for item in parametros:
        if not isinstance(item, dict):
            continue
        m = RE_RHO.fullmatch(str(item.get("name", "")))
        if m is None or item.get("kind") != "per_stage":
            continue
        quantidade += 1
        nome = str(item["name"])
        if nome in nomes:
            raise ErroAba09(f"Parâmetro duplicado: {nome}.")
        nomes.add(nome)
        valores = item.get("values")
        if not isinstance(valores, list) or not valores:
            raise ErroAba09(f"{nome} é per_stage, mas não possui valores.")
        stages_vistos: set[int] = set()
        for posicao, par in enumerate(valores, 1):
            if not isinstance(par, list) or len(par) != 2:
                raise ErroAba09(f"Valor {posicao} inválido em {nome}.")
            stage_id, valor = par
            if isinstance(stage_id, bool) or not isinstance(stage_id, int) or stage_id < 0:
                raise ErroAba09(f"stage_id inválido em {nome}: {stage_id!r}.")
            if stage_id in stages_vistos:
                raise ErroAba09(f"stage_id {stage_id} duplicado em {nome}.")
            try:
                numero = float(valor)
            except (TypeError, ValueError) as exc:
                raise ErroAba09(f"Valor não numérico em {nome}, estágio {stage_id}.") from exc
            if not math.isfinite(numero):
                raise ErroAba09(f"Valor não finito em {nome}, estágio {stage_id}.")
            stages_vistos.add(stage_id)
            registros.append({
                "parametro_cobre": nome,
                "hydro_id": int(m.group("hydro_id")),
                "stage_id": stage_id,
                "rho_acum_cobre_mwmes_por_hm3": numero,
            })
    if not registros:
        raise ErroAba09("Nenhum rho_acum do tipo per_stage foi encontrado.")
    return pd.DataFrame(registros), quantidade


def ler_estagios(conteudo: bytes) -> pd.DataFrame:
    try:
        objeto = json.loads(conteudo.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ErroAba09(f"stages.json inválido: {exc}") from exc
    stages = objeto.get("stages") if isinstance(objeto, dict) else None
    if not isinstance(stages, list) or not stages:
        raise ErroAba09("stages.json não possui uma lista 'stages' não vazia.")
    registros = []
    ids: set[int] = set()
    for item in stages:
        sid = item.get("id")
        if isinstance(sid, bool) or not isinstance(sid, int) or sid < 0 or sid in ids:
            raise ErroAba09(f"stage_id inválido ou duplicado em stages.json: {sid!r}.")
        blocos = item.get("blocks")
        if not isinstance(blocos, list) or not blocos:
            raise ErroAba09(f"Estágio {sid} não possui blocos para obter suas horas.")
        horas = sum(float(b.get("hours")) for b in blocos)
        if not math.isfinite(horas) or horas <= 0:
            raise ErroAba09(f"Total de horas inválido no estágio {sid}.")
        ids.add(sid)
        registros.append({
            "stage_id": sid,
            "data_estagio": pd.Timestamp(item.get("start_date")).date(),
            "horas_estagio": horas,
            "fator_hm3_por_m3s": horas * 3600.0 / 1_000_000.0,
        })
    return pd.DataFrame(registros)


def identificar_associacoes_ficticias(
    universo: pd.DataFrame,
) -> dict[int, tuple[dict[str, Any], ...]]:
    """Associa fictícias às geradoras pelo posto e pelas propriedades hidráulicas.

    Uma fictícia já foi classificada estruturalmente por ``_universo_pmo``: é
    existente, possui produtividade específica zero e divide o posto com uma
    usina existente que gera. O nome da usina não participa da identificação.
    """
    associacoes: dict[int, tuple[dict[str, Any], ...]] = {}
    ficticias = universo[universo["eh_ficticia"]]
    for posto, grupo_ficticias in ficticias.groupby("posto", sort=False):
        geradoras = universo[
            universo["status_newave"].isin({"EX", "EE"})
            & (universo["produtibilidade_especifica"] > 0.0)
            & (universo["posto"] == posto)
        ]
        if len(geradoras) != 1:
            codigos = ", ".join(
                str(int(codigo)) for codigo in grupo_ficticias["codigo_newave"]
            )
            raise ErroAba09(
                f"Associação estrutural ambígua no posto {int(posto)}: "
                f"fictícia(s) {codigos} e {len(geradoras)} usina(s) geradora(s)."
            )
        codigo_real = int(geradoras.iloc[0]["codigo_newave"])
        associacoes[codigo_real] = tuple(
            grupo_ficticias.sort_values("codigo_newave").to_dict("records")
        )
    return associacoes


def mapear_stage_para_configuracao(
    calendario: dict[int, tuple[int, ...]],
) -> dict[int, int]:
    """Inverte, sem inferências posicionais, o calendário validado do PMO."""
    if not calendario:
        raise ErroAba09(
            "Não foi possível obter o calendário de configurações do PMO."
        )
    por_stage: dict[int, int] = {}
    for configuracao, stages in calendario.items():
        for stage_id in stages:
            if stage_id in por_stage:
                raise ErroAba09(
                    f"stage_id {stage_id} associado a mais de uma configuração PMO."
                )
            por_stage[int(stage_id)] = int(configuracao)
    return por_stage


def validar_datas_dos_estagios(linhas: list[str], stages: pd.DataFrame) -> None:
    """Confirma que stage 0 corresponde ao mês inicial declarado pelo PMO."""
    inicio: pd.Timestamp | None = None
    for linha in linhas:
        match = RE_CASO_PMO.search(linha.upper())
        if match and match.group(1) in MESES_PMO:
            inicio = pd.Timestamp(int(match.group(2)), MESES_PMO[match.group(1)], 1)
            break
    if inicio is None:
        raise ErroAba09("Mês inicial do estudo não identificado no cabeçalho do PMO.")
    for item in stages.to_dict("records"):
        stage_id = int(item["stage_id"])
        esperada = (inicio + pd.DateOffset(months=stage_id)).date()
        if item["data_estagio"] != esperada:
            raise ErroAba09(
                f"Data do estágio {stage_id} incompatível com o início do PMO: "
                f"esperado {esperada:%Y-%m-%d}, encontrado "
                f"{item['data_estagio']:%Y-%m-%d}."
            )


def listar_usinas_ausentes_cobre(depara: pd.DataFrame) -> pd.DataFrame:
    """Produz o aviso auditável que não participa do resultado da validação."""
    colunas = ["codigo_newave", "nome_newave", "posto", "status_newave", "motivo"]
    ausentes = depara[depara["resultado"] == AUSENTE_COBRE]
    return ausentes.reindex(columns=colunas).reset_index(drop=True)


def executar_comparacao(
    pmo_bytes: bytes,
    parametros_bytes: bytes,
    hydros_bytes: bytes,
    stages_bytes: bytes,
    tolerancia_numerica: float = 0.0001,
) -> ResultadoAba09:
    if (
        isinstance(tolerancia_numerica, bool)
        or not isinstance(tolerancia_numerica, (int, float))
        or not math.isfinite(float(tolerancia_numerica))
        or tolerancia_numerica < 0
    ):
        raise ErroAba09("A tolerância deve ser um número finito maior ou igual a zero.")
    tolerancia_numerica = float(tolerancia_numerica)
    try:
        linhas = decodificar_texto(pmo_bytes).splitlines()
        calendario = _validar_calendario_pmo(linhas)
        pdtarm = ler_pdtarm(linhas)
        universo, _ = _universo_pmo(linhas)
        depara = montar_depara(universo, _ler_hydros(hydros_bytes))
    except ErroLeitura as exc:
        raise ErroAba09(str(exc)) from exc
    rho, quantidade = ler_rho_acum_per_stage(parametros_bytes)
    stages = ler_estagios(stages_bytes)
    validar_datas_dos_estagios(linhas, stages)
    stage_para_configuracao = mapear_stage_para_configuracao(calendario)
    associacoes_ficticias = identificar_associacoes_ficticias(universo)
    usinas_ausentes_cobre = listar_usinas_ausentes_cobre(depara)
    por_hid = depara.dropna(subset=["hydro_id"]).set_index("hydro_id")
    pdt_lookup = pdtarm.set_index(["configuracao_pmo", "nome_normalizado"])
    stage_lookup = stages.set_index("stage_id")
    registros: list[dict[str, Any]] = []
    problemas: list[dict[str, Any]] = []
    for item in rho.to_dict("records"):
        hid, sid = int(item["hydro_id"]), int(item["stage_id"])
        configuracao = stage_para_configuracao.get(sid)
        base = {**item, "configuracao_pmo": configuracao, "resultado": NAO_COMPARAVEL,
                "motivo": "", "problema_estrutural": True}
        if hid not in por_hid.index:
            base["motivo"] = "hydro_id per_stage não associado com segurança ao PMO."
        elif sid not in stage_lookup.index:
            base["motivo"] = "stage_id ausente em stages.json."
        elif configuracao is None:
            base["motivo"] = "stage_id ausente no calendário de configurações do PMO."
        else:
            usina = por_hid.loc[hid]
            nome_norm = normalizar_nome(str(usina["nome_newave"]))
            chave = (configuracao, nome_norm)
            base.update(codigo_newave=int(usina["codigo_newave"]), nome_usina=usina["nome_newave"])
            if chave not in pdt_lookup.index:
                base["motivo"] = "PDTARM da usina/configuração ausente no PMO."
            else:
                nw = pdt_lookup.loc[chave]
                est = stage_lookup.loc[sid]
                pdt_usina = float(nw["pdtarm_pmo_mw_por_m3s"])
                ficticias = associacoes_ficticias.get(int(usina["codigo_newave"]), ())
                chaves_ficticias = [
                    (configuracao, str(ficticia["nome_normalizado"]))
                    for ficticia in ficticias
                ]
                ausentes_ficticias = [
                    ficticia for ficticia, chave_ficticia
                    in zip(ficticias, chaves_ficticias, strict=True)
                    if chave_ficticia not in pdt_lookup.index
                ]
                if ausentes_ficticias:
                    codigos = ", ".join(
                        str(int(ficticia["codigo_newave"]))
                        for ficticia in ausentes_ficticias
                    )
                    base["motivo"] = (
                        "PDTARM da(s) fictícia(s) estruturalmente associada(s) "
                        f"ausente no PMO: {codigos}."
                    )
                    registros.append(base)
                    problemas.append({k: base.get(k) for k in (
                        "codigo_newave", "nome_usina", "hydro_id", "configuracao_pmo",
                        "stage_id", "parametro_cobre", "motivo")})
                    continue
                valores_ficticias = [
                    float(pdt_lookup.loc[chave_ficticia, "pdtarm_pmo_mw_por_m3s"])
                    for chave_ficticia in chaves_ficticias
                ]
                pdt_ficticias = sum(valores_ficticias)
                pdt = pdt_usina + pdt_ficticias
                fator = float(est["fator_hm3_por_m3s"])
                normalizado = pdt / fator
                cobre = float(item["rho_acum_cobre_mwmes_por_hm3"])
                diferenca = cobre - normalizado
                status = classificar_diferenca(diferenca, tolerancia_numerica)
                base.update(
                    data_estagio=est["data_estagio"], horas_estagio=float(est["horas_estagio"]),
                    pdtarm_usina_real_mw_por_m3s=pdt_usina,
                    pdtarm_ficticias_mw_por_m3s=pdt_ficticias,
                    pdtarm_pmo_mw_por_m3s=pdt, fator_hm3_por_m3s=fator,
                    codigos_ficticias_associadas=", ".join(
                        str(int(ficticia["codigo_newave"])) for ficticia in ficticias
                    ),
                    nomes_ficticias_associadas=", ".join(
                        str(ficticia["nome_usina"]) for ficticia in ficticias
                    ),
                    pdtarm_newave_normalizada_mwmes_por_hm3=normalizado,
                    rho_acum_cobre_mwmes_por_hm3=cobre,
                    diferenca_assinada_mwmes_por_hm3=diferenca,
                    diferenca_absoluta_mwmes_por_hm3=abs(diferenca),
                    tolerancia_mwmes_por_hm3=tolerancia_numerica,
                    memorial_calculo=(
                        (
                            f"({pdt_usina:.10g} + "
                            + " + ".join(f"{valor:.10g}" for valor in valores_ficticias)
                            + f") = {pdt:.10g}; "
                            if valores_ficticias else ""
                        )
                        + f"{pdt:.10g} ÷ ({float(est['horas_estagio']):.10g} × 3600 ÷ 1000000) "
                        f"= {pdt:.10g} ÷ {fator:.10g} = {normalizado:.15g}"
                    ),
                    linha_pmo=int(nw["linha_pmo"]),
                    resultado=status,
                    motivo=(
                        "Diferença absoluta menor ou igual à tolerância."
                        if status == IGUAL else "Diferença absoluta maior que a tolerância."
                    ),
                    problema_estrutural=False,
                )
        registros.append(base)
        if base["problema_estrutural"]:
            problemas.append({k: base.get(k) for k in (
                "codigo_newave", "nome_usina", "hydro_id", "configuracao_pmo",
                "stage_id", "parametro_cobre", "motivo")})
    comparacao = pd.DataFrame(registros).sort_values(
        ["codigo_newave", "stage_id"], na_position="last", ignore_index=True
    )
    inconsistencias = pd.DataFrame(problemas)
    return ResultadoAba09(
        comparacao, inconsistencias, usinas_ausentes_cobre,
        tuple(sorted(comparacao["configuracao_pmo"].dropna().astype(int).unique())),
        quantidade,
    )


def gerar_csv(df: pd.DataFrame) -> bytes:
    # O marcador ``sep=;`` impede que o Excel em diferentes configurações
    # regionais trate a vírgula decimal como separador de colunas. O formato
    # fixo evita notação científica e a leitura equivocada como milhares.
    corpo = df.to_csv(
        index=False,
        sep=";",
        decimal=",",
        float_format="%.15f",
        lineterminator="\r\n",
    )
    return ("sep=;\r\n" + corpo).encode("utf-8-sig")


def _assinatura(*conteudos: bytes, tolerancia_numerica: float) -> str:
    digest = hashlib.sha256(b"aba09-rho-acum-pdtarm-v2")
    for conteudo in conteudos:
        digest.update(len(conteudo).to_bytes(8, "big"))
        digest.update(conteudo)
    digest.update(repr(float(tolerancia_numerica)).encode("ascii"))
    return digest.hexdigest()


def mostrar_aba() -> None:
    from app_unificada.apresentacao import st

    st.subheader("Produtividade acumulada das usinas do VminOP")
    with st.expander("Fonte, unidade e única conversão aplicada"):
        st.write(
            """
            A referência NEWAVE é PDTARM, produtividade acumulada usada no
            cálculo da energia armazenada, lida diretamente do pmo.dat em
            MW/(m³/s). O valor Novo Modelo é lido diretamente de rho_acum_h{id} em
            generic_parameters.json, na configuração per_stage.

            Apenas o NEWAVE é convertido para a unidade do Novo Modelo:

            PDTARM normalizada = PDTARM PMO ÷ (horas do estágio × 3.600 ÷ 1.000.000)

            As horas são a soma dos blocos do estágio em stages.json. Nenhuma
            produtividade é recalculada. Os valores não são arredondados; somente o
            status considera a tolerância absoluta escolhida pelo usuário. O PMO
            imprime PDTARM com quatro casas decimais.

            Quando uma usina geradora divide o posto com usina(s) existente(s) de
            produtividade específica zero, a referência é a soma da PDTARM da
            geradora com a(s) PDTARM da(s) fictícia(s). Essa associação é estrutural:
            nenhum nome é usado para identificar fictícias.
            """
        )
    colunas = st.columns(4)
    pmo = entrada_compartilhada('pmo.dat')
    params = entrada_compartilhada('constraints/generic_parameters.json')
    hydros = entrada_compartilhada('system/hydros.json')
    stages = entrada_compartilhada('stages.json')
    arquivos = (pmo, params, hydros, stages)
    with st.expander("Tolerância da comparação", expanded=False):
        st.write(
            "Uma diferença absoluta menor ou igual à tolerância é classificada como Igual."
        )
        tolerancia = widget(st.number_input, 
            "Produtividade acumulada — MWmês/hm³",
            min_value=0.0, value=0.0001, step=0.0001, format="%.10f",
            key="aba09_tolerancia",
        )
    presentes = all(x is not None for x in arquivos)
    conteudos = tuple(x.getvalue() for x in arquivos) if presentes else ()
    assinatura = (
        _assinatura(*conteudos, tolerancia_numerica=float(tolerancia))
        if presentes else None
    )
    executar = widget(st.button, "Executar validação da Aba 9", type="primary", disabled=not presentes, key="aba09_executar")
    if executar:
        try:
            with st.spinner("Lendo PDTARM e rho_acum per_stage..."):
                resultado = executar_comparacao(
                    *conteudos, tolerancia_numerica=float(tolerancia)
                )
            estado["aba09_cache"] = {"assinatura": assinatura, "resultado": resultado}
        except Exception as exc:
            estado.pop("aba09_cache", None)
            st.error(f"Não foi possível executar a validação: {exc}")
            return
    if not presentes:
        st.caption("Envie os quatro arquivos para habilitar a validação.")
        return
    cache = estado.get("aba09_cache")
    if not cache:
        st.info("Clique em Executar validação da Aba 9 para comparar os arquivos.")
        return
    if cache["assinatura"] != assinatura:
        st.warning("Os arquivos ou a tolerância mudaram. Execute novamente a validação.")
        return
    resultado: ResultadoAba09 = cache["resultado"]
    if not resultado.usinas_ausentes_cobre.empty:
        total_ausentes = len(resultado.usinas_ausentes_cobre)
        st.warning(
            f"Aviso: {total_ausentes} usina(s) não fictícia(s) esperada(s) não "
            "está(ão) presente(s) no deck Novo Modelo. Essa ausência já é verificada "
            "na Aba 1 e, sozinha, não reprova a validação da Aba 9."
        )
        with st.expander("Usinas ausentes no deck Novo Modelo", expanded=False):
            st.dataframe(
                resultado.usinas_ausentes_cobre.rename(columns={
                    "codigo_newave": "Código NEWAVE",
                    "nome_newave": "Usina NEWAVE",
                    "posto": "Posto",
                    "status_newave": "Situação NEWAVE",
                    "motivo": "Motivo",
                }),
                hide_index=True,
                use_container_width=True,
            )
    for coluna, (rotulo, valor) in zip(st.columns(5), resultado.metricas.items(), strict=True):
        coluna.metric(rotulo, valor)
    if resultado.metricas["Divergentes"] or resultado.metricas["Problemas estruturais"]:
        st.error(
            f"Foram encontradas {resultado.metricas['Divergentes']} divergência(s) e "
            f"{resultado.metricas['Problemas estruturais']} problema(s) estrutural(is)."
        )
    else:
        st.success("Todas as produtividades acumuladas comparáveis são iguais.")
    f1, f3 = st.columns([2, 1])
    busca = widget(f1.text_input, "Filtrar por código, usina ou hydro_id", key="aba09_busca")
    somente_div = widget(f3.checkbox, "Somente divergentes", key="aba09_div")
    from app_unificada.filtros import intervalo_estagios, filtrar_estagios
    intervalo = intervalo_estagios(resultado.comparacao.stage_id, key="aba09_estagios")
    tabela = filtrar_estagios(resultado.comparacao, "stage_id", intervalo)
    if busca.strip():
        mascara = pd.Series(False, index=tabela.index)
        for coluna in ("codigo_newave", "nome_usina", "hydro_id"):
            mascara |= tabela[coluna].astype(str).str.contains(busca.strip(), case=False, regex=False, na=False)
        tabela = tabela[mascara]
    if somente_div:
        tabela = tabela[tabela["resultado"] == DIVERGENTE]
    visiveis = [
        "codigo_newave", "nome_usina", "hydro_id", "parametro_cobre",
        "configuracao_pmo", "stage_id", "data_estagio", "horas_estagio",
        "pdtarm_usina_real_mw_por_m3s", "pdtarm_ficticias_mw_por_m3s",
        "pdtarm_pmo_mw_por_m3s", "codigos_ficticias_associadas",
        "nomes_ficticias_associadas", "fator_hm3_por_m3s",
        "pdtarm_newave_normalizada_mwmes_por_hm3",
        "rho_acum_cobre_mwmes_por_hm3", "diferenca_assinada_mwmes_por_hm3",
        "diferenca_absoluta_mwmes_por_hm3", "resultado", "memorial_calculo",
        "tolerancia_mwmes_por_hm3",
    ]
    exibicao = tabela.reindex(columns=visiveis).rename(columns={
        "codigo_newave": "Código NEWAVE", "nome_usina": "Usina",
        "hydro_id": "hydro_id", "parametro_cobre": "Parâmetro Novo Modelo",
        "configuracao_pmo": "Configuração PMO", "stage_id": "Estágio Novo Modelo",
        "data_estagio": "Data", "horas_estagio": "Horas do estágio",
        "pdtarm_usina_real_mw_por_m3s": "PDTARM da usina real [MW/(m³/s)]",
        "pdtarm_ficticias_mw_por_m3s": "PDTARM da(s) fictícia(s) [MW/(m³/s)]",
        "pdtarm_pmo_mw_por_m3s": "PDTARM total usada [MW/(m³/s)]",
        "codigos_ficticias_associadas": "Código(s) NEWAVE da(s) fictícia(s)",
        "nomes_ficticias_associadas": "Fictícia(s) associada(s)",
        "fator_hm3_por_m3s": "Fator [hm³/(m³/s)]",
        "pdtarm_newave_normalizada_mwmes_por_hm3": "NEWAVE normalizado [MWmês/hm³]",
        "rho_acum_cobre_mwmes_por_hm3": "Novo Modelo rho_acum [MWmês/hm³]",
        "diferenca_assinada_mwmes_por_hm3": "Diferença [MWmês/hm³]",
        "diferenca_absoluta_mwmes_por_hm3": "Diferença absoluta [MWmês/hm³]",
        "tolerancia_mwmes_por_hm3": "Tolerância [MWmês/hm³]",
        "resultado": "Status", "memorial_calculo": "Memorial de cálculo",
    })
    st.caption(f"{len(tabela):,} de {len(resultado.comparacao):,} registros exibidos.")
    st.dataframe(exibicao, hide_index=True, use_container_width=True, height=580)
    widget(st.download_button, "Exportar comparação exibida em CSV", gerar_csv(exibicao),
                       "aba_09_produtividade_acumulada.csv", "text/csv", key="aba09_csv")
    if not resultado.inconsistencias.empty:
        with st.expander("Inconsistências estruturais"):
            st.dataframe(resultado.inconsistencias, hide_index=True, use_container_width=True)
