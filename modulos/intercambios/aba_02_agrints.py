"""Aba 2 — agrupamentos de intercâmbio (AGRINT).

Valida tanto a composição direcional de cada grupo quanto seus limites por
estágio e patamar, rastreando PMO → buses/lines → generic constraints/bounds.
"""

from __future__ import annotations

from app_unificada.integracao import entrada_compartilhada, arquivos_compartilhados, estado, widget
import json
import math
import re
from dataclasses import dataclass
from io import BytesIO
from typing import Any, BinaryIO

import pandas as pd

from .aba_01_intercambios_subsistemas import (
    EPSILON_NUMERICO,
    ErroLeitura,
    _conteudo_bytes,
    decodificar_texto,
    ler_buses_json,
    ler_horizonte_pmo,
    ler_lines_json,
    normalizar_nome,
)


TITULO_COMPOSICAO = "AGRUPAMENTOS DE INTERCAMBIOS"
TITULO_LIMITES = "LIMITES DOS AGRUPAMENTOS DE INTERCAMBIO"
FIM_LIMITES = "DADOS HIDROELETRICAS"
RE_LINHA_COMPOSICAO = re.compile(
    r"^\s*\|\s*(?P<grupo>\d*)\s*\|\s*(?P<origem>[^|]+?)\s*\|"
    r"\s*(?P<destino>[^|]+?)\s*\|\s*(?P<coef>[+-]?[\d.,]+)\s*\|"
)
RE_CABECALHO_LIMITE = re.compile(
    r"GRUPO\s*:\s*(?P<grupo>\d+)\s*,\s*PATAMAR\s*:\s*(?P<patamar>\d+)",
    re.IGNORECASE,
)
RE_LINHA_LIMITE = re.compile(r"^\s*(?P<periodo>\d{4}|POS)\s+(?P<valores>.+?)\s*$")
RE_NOME_AGRINT = re.compile(r"AGRINT_(?P<grupo>\d+)", re.IGNORECASE)
NUMERO = r"(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?"
RE_TERMO_LINHA = re.compile(
    rf"(?P<sinal>[+-]?)\s*(?:(?P<coef>{NUMERO})\s*\*\s*)?"
    r"line_(?P<sentido>direct|reverse)\((?P<line_id>\d+)\)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class DadosAgrintsPmo:
    composicao: pd.DataFrame
    limites: pd.DataFrame


@dataclass(frozen=True)
class ResultadoAgrints:
    composicao: pd.DataFrame
    termos: pd.DataFrame
    limites: pd.DataFrame
    total_composicoes: int
    composicoes_iguais: int
    composicoes_divergentes: int
    total_limites: int
    limites_iguais: int
    limites_divergentes: int
    nao_comparados: int
    ausencias_esperadas: int
    tolerancia_mw: float
    aprovada: bool


def _numero_pmo(texto: str) -> float:
    try:
        return float(texto.replace(",", "."))
    except ValueError as exc:
        raise ErroLeitura(f"Valor numérico inválido no PMO: {texto!r}.") from exc


def ler_agrints_pmo(fonte: bytes | BinaryIO) -> DadosAgrintsPmo:
    """Lê composição e limites AGRINT do pmo.dat."""
    linhas = decodificar_texto(fonte).splitlines()
    inicio_composicao = next(
        (i for i, linha in enumerate(linhas) if TITULO_COMPOSICAO in linha), None
    )
    if inicio_composicao is None:
        raise ErroLeitura(f"A seção '{TITULO_COMPOSICAO}' não foi encontrada.")

    inicio_limites = next(
        (
            i
            for i in range(inicio_composicao + 1, len(linhas))
            if TITULO_LIMITES in linhas[i]
        ),
        None,
    )
    if inicio_limites is None:
        raise ErroLeitura(f"A seção '{TITULO_LIMITES}' não foi encontrada.")

    composicao: list[dict[str, Any]] = []
    grupo_atual: int | None = None
    ordem_por_grupo: dict[int, int] = {}
    for indice in range(inicio_composicao + 1, inicio_limites):
        correspondencia = RE_LINHA_COMPOSICAO.match(linhas[indice])
        if correspondencia is None:
            continue
        grupo_texto = correspondencia.group("grupo")
        if grupo_texto:
            grupo_atual = int(grupo_texto)
        if grupo_atual is None:
            raise ErroLeitura(
                f"Termo AGRINT sem número de grupo na linha {indice + 1}."
            )
        ordem_por_grupo[grupo_atual] = ordem_por_grupo.get(grupo_atual, 0) + 1
        composicao.append(
            {
                "grupo_agrint": grupo_atual,
                "ordem_termo": ordem_por_grupo[grupo_atual],
                "origem_pmo": correspondencia.group("origem").strip(),
                "destino_pmo": correspondencia.group("destino").strip(),
                "coeficiente_pmo": _numero_pmo(correspondencia.group("coef")),
                "linha_pmo": indice + 1,
            }
        )
    if not composicao:
        raise ErroLeitura("Nenhum termo da composição AGRINT foi lido do PMO.")

    fim_limites = next(
        (
            i
            for i in range(inicio_limites + 1, len(linhas))
            if FIM_LIMITES in linhas[i]
        ),
        len(linhas),
    )
    limites: list[dict[str, Any]] = []
    contexto: tuple[int, int] | None = None
    cabecalhos: set[tuple[int, int]] = set()
    cabecalhos_com_dados: set[tuple[int, int]] = set()
    for indice in range(inicio_limites, fim_limites):
        cabecalho = RE_CABECALHO_LIMITE.search(linhas[indice])
        if cabecalho:
            contexto = (int(cabecalho.group("grupo")), int(cabecalho.group("patamar")))
            if contexto[1] < 1:
                raise ErroLeitura(f"Patamar inválido na linha {indice + 1}.")
            if contexto in cabecalhos:
                raise ErroLeitura(f"Bloco AGRINT repetido no PMO: {contexto}.")
            cabecalhos.add(contexto)
            continue
        dado = RE_LINHA_LIMITE.match(linhas[indice])
        if dado is None:
            continue
        if contexto is None:
            continue
        tokens = dado.group("valores").split()
        if len(tokens) != 12:
            raise ErroLeitura(
                f"A linha {indice + 1} do limite AGRINT possui {len(tokens)} "
                "valores; eram esperados 12."
            )
        periodo = dado.group("periodo").upper()
        cabecalhos_com_dados.add(contexto)
        for mes, token in enumerate(tokens, start=1):
            valor = _numero_pmo(token)
            limites.append(
                {
                    "grupo_agrint": contexto[0],
                    "patamar_newave": contexto[1],
                    "periodo_pmo": periodo,
                    "ano": int(periodo) if periodo != "POS" else pd.NA,
                    "etapa_no_ano": mes,
                    "limite_newave_mwmed": valor,
                    "ativo_newave": not math.isclose(valor, -1.0, abs_tol=EPSILON_NUMERICO),
                    "linha_pmo": indice + 1,
                }
            )
    if not limites:
        raise ErroLeitura("Nenhum limite AGRINT foi lido do PMO.")
    sem_dados = cabecalhos - cabecalhos_com_dados
    if sem_dados:
        raise ErroLeitura(f"Blocos AGRINT sem dados no PMO: {sorted(sem_dados)}.")

    df_composicao = pd.DataFrame(composicao)
    df_limites = pd.DataFrame(limites)
    chave = ["grupo_agrint", "patamar_newave", "periodo_pmo", "etapa_no_ano"]
    if df_limites.duplicated(chave).any():
        raise ErroLeitura("O PMO possui chaves de limites AGRINT repetidas.")
    grupos_composicao = set(df_composicao["grupo_agrint"])
    grupos_limites = set(df_limites["grupo_agrint"])
    if grupos_composicao != grupos_limites:
        raise ErroLeitura(
            "Os grupos das seções de composição e limites do PMO não coincidem: "
            f"composição={sorted(grupos_composicao)}, limites={sorted(grupos_limites)}."
        )
    return DadosAgrintsPmo(
        df_composicao.sort_values(["grupo_agrint", "ordem_termo"]).reset_index(drop=True),
        df_limites.sort_values(chave).reset_index(drop=True),
    )


def ler_generic_constraints_json(fonte: bytes | BinaryIO) -> pd.DataFrame:
    try:
        dados = json.loads(_conteudo_bytes(fonte).decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ErroLeitura("generic_constraints.json inválido.") from exc
    restricoes = dados.get("constraints") if isinstance(dados, dict) else None
    if not isinstance(restricoes, list):
        raise ErroLeitura("generic_constraints.json não contém 'constraints'.")
    registros: list[dict[str, Any]] = []
    for item in restricoes:
        if not isinstance(item, dict):
            raise ErroLeitura("Restrição genérica inválida no JSON.")
        nome = str(item.get("name", ""))
        correspondencia = RE_NOME_AGRINT.fullmatch(nome.strip())
        if correspondencia is None:
            continue
        campos = {"id", "expression", "slack"}
        if not campos.issubset(item) or not isinstance(item["slack"], dict):
            raise ErroLeitura(f"A restrição {nome} não possui os campos obrigatórios.")
        registros.append(
            {
                "grupo_agrint": int(correspondencia.group("grupo")),
                "constraint_id": int(item["id"]),
                "nome_constraint": nome,
                "descricao": str(item.get("description", "")),
                "expressao_cobre": str(item["expression"]),
                "slack_enabled": bool(item["slack"].get("enabled")),
            }
        )
    tabela = pd.DataFrame(registros)
    if tabela.empty:
        raise ErroLeitura("Nenhuma restrição AGRINT foi encontrada no JSON.")
    if tabela["grupo_agrint"].duplicated().any():
        raise ErroLeitura("Há mais de uma restrição JSON para o mesmo grupo AGRINT.")
    if tabela["constraint_id"].duplicated().any():
        raise ErroLeitura("Há constraint_id AGRINT repetido no JSON.")
    return tabela.sort_values("grupo_agrint").reset_index(drop=True)


def ler_generic_constraint_bounds_parquet(fonte: bytes | BinaryIO) -> pd.DataFrame:
    try:
        tabela = pd.read_parquet(BytesIO(_conteudo_bytes(fonte)))
    except Exception as exc:
        raise ErroLeitura("Não foi possível ler generic_constraint_bounds.parquet.") from exc
    obrigatorias = {
        "constraint_id", "stage_id", "block_id", "bound_lower", "bound_upper"
    }
    ausentes = obrigatorias - set(tabela.columns)
    if ausentes:
        raise ErroLeitura(
            "generic_constraint_bounds.parquet não contém as colunas: "
            + ", ".join(sorted(ausentes))
        )
    tabela = tabela[list(obrigatorias)].copy()
    if tabela.empty:
        raise ErroLeitura("generic_constraint_bounds.parquet está vazio.")
    # Regra do programa: block_id nulo não participa nem dos relatórios.
    tabela = tabela.loc[tabela["block_id"].notna()].copy()
    for coluna in ("constraint_id", "stage_id", "block_id"):
        if tabela[coluna].isna().any():
            raise ErroLeitura(f"O parquet possui {coluna} nulo após o filtro.")
        tabela[coluna] = tabela[coluna].astype(int)
    chave = ["constraint_id", "stage_id", "block_id"]
    if tabela.duplicated(chave).any():
        raise ErroLeitura("O parquet possui chaves explícitas repetidas.")
    return tabela.sort_values(chave).reset_index(drop=True)


def _assinatura_expressao(expressao: str) -> tuple[tuple[str, int, float], ...]:
    termos: list[tuple[str, int, float]] = []
    posicao = 0
    for correspondencia in RE_TERMO_LINHA.finditer(expressao):
        separador = expressao[posicao:correspondencia.start()].strip()
        if separador not in ("", "+"):
            raise ErroLeitura(f"Expressão AGRINT não reconhecida: {expressao!r}.")
        coef = float(correspondencia.group("coef") or 1.0)
        if correspondencia.group("sinal") == "-":
            coef *= -1
        termos.append(
            (
                correspondencia.group("sentido").lower(),
                int(correspondencia.group("line_id")),
                round(coef, 12),
            )
        )
        posicao = correspondencia.end()
    if not termos or expressao[posicao:].strip():
        raise ErroLeitura(f"Expressão AGRINT não reconhecida: {expressao!r}.")
    return tuple(sorted(termos))


def _validar_composicao(
    composicao_pmo: pd.DataFrame,
    buses: pd.DataFrame,
    lines: pd.DataFrame,
    restricoes: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    buses = buses.copy()
    buses["nome_normalizado"] = buses["nome_bus_cobre"].map(normalizar_nome)
    if buses["nome_normalizado"].duplicated().any():
        raise ErroLeitura("buses.json possui nomes normalizados repetidos.")
    bus_por_nome = buses.set_index("nome_normalizado")["bus_id"].to_dict()
    linha_por_par = {
        tuple(item.par_bus): item
        for item in lines.itertuples(index=False)
    }

    termos: list[dict[str, Any]] = []
    for item in composicao_pmo.itertuples(index=False):
        origem_norm = normalizar_nome(item.origem_pmo)
        destino_norm = normalizar_nome(item.destino_pmo)
        if origem_norm not in bus_por_nome or destino_norm not in bus_por_nome:
            raise ErroLeitura(
                f"Não foi possível mapear {item.origem_pmo} → {item.destino_pmo} "
                "usando buses.json."
            )
        origem_id = int(bus_por_nome[origem_norm])
        destino_id = int(bus_por_nome[destino_norm])
        par = tuple(sorted((origem_id, destino_id)))
        if par not in linha_por_par:
            raise ErroLeitura(
                f"Não há linha Novo Modelo para as barras {origem_id} e {destino_id}."
            )
        linha = linha_por_par[par]
        if origem_id == int(linha.source_bus_id) and destino_id == int(linha.target_bus_id):
            sentido = "direct"
        elif origem_id == int(linha.target_bus_id) and destino_id == int(linha.source_bus_id):
            sentido = "reverse"
        else:
            raise ErroLeitura(f"Orientação inconsistente em lines.json para o par {par}.")
        line_id = int(linha.line_id)
        termos.append(
            {
                **item._asdict(),
                "source_bus_id": origem_id,
                "target_bus_id": destino_id,
                "line_id": line_id,
                "sentido_cobre": sentido,
                "termo_esperado": f"line_{sentido}({line_id})",
            }
        )
    df_termos = pd.DataFrame(termos)

    grupos = sorted(set(df_termos["grupo_agrint"]) | set(restricoes["grupo_agrint"]))
    comparacoes: list[dict[str, Any]] = []
    restricoes_por_grupo = restricoes.set_index("grupo_agrint")
    for grupo in grupos:
        esperados = df_termos.loc[df_termos["grupo_agrint"] == grupo]
        assinatura_esperada = tuple(
            sorted(
                (
                    str(item.sentido_cobre),
                    int(item.line_id),
                    round(float(item.coeficiente_pmo), 12),
                )
                for item in esperados.itertuples(index=False)
            )
        )
        expressao_esperada = " + ".join(
            (
                ("" if math.isclose(float(item.coeficiente_pmo), 1.0) else f"{item.coeficiente_pmo:g} * ")
                + str(item.termo_esperado)
            )
            for item in esperados.itertuples(index=False)
        )
        if grupo not in restricoes_por_grupo.index:
            comparacoes.append(
                {
                    "grupo_agrint": grupo,
                    "constraint_id": pd.NA,
                    "expressao_esperada": expressao_esperada,
                    "expressao_cobre": pd.NA,
                    "slack_enabled": pd.NA,
                    "resultado_expressao": "AUSENTE_COBRE",
                    "resultado_slack": "NAO_COMPARADO",
                    "resultado": "AUSENTE_COBRE",
                }
            )
            continue
        restricao = restricoes_por_grupo.loc[grupo]
        assinatura_cobre = _assinatura_expressao(str(restricao["expressao_cobre"]))
        expressao_igual = assinatura_esperada == assinatura_cobre
        slack_igual = not bool(restricao["slack_enabled"])
        comparacoes.append(
            {
                "grupo_agrint": grupo,
                "constraint_id": int(restricao["constraint_id"]),
                "expressao_esperada": expressao_esperada,
                "expressao_cobre": restricao["expressao_cobre"],
                "slack_enabled": bool(restricao["slack_enabled"]),
                "resultado_expressao": "IGUAL" if expressao_igual else "DIVERGENTE",
                "resultado_slack": "IGUAL" if slack_igual else "DIVERGENTE",
                "resultado": "IGUAL" if expressao_igual and slack_igual else "DIVERGENTE",
            }
        )
    return pd.DataFrame(comparacoes), df_termos


def _expandir_limites_pmo(
    limites: pd.DataFrame,
    total_estagios: int,
    inicio_estudo: pd.Timestamp,
    fim_estudo: pd.Timestamp,
    meses_estudo: int,
) -> pd.DataFrame:
    if limites["ano"].dropna().empty:
        raise ErroLeitura("O PMO não possui anos numéricos nos limites AGRINT.")
    if total_estagios < meses_estudo:
        raise ErroLeitura(
            f"O Novo Modelo termina no estágio {total_estagios - 1}, antes dos "
            f"{meses_estudo} meses explícitos do PMO."
        )
    numericos = limites.loc[limites["periodo_pmo"] != "POS"].copy()
    numericos["data"] = pd.to_datetime(
        {
            "year": numericos["ano"].astype(int),
            "month": numericos["etapa_no_ano"].astype(int),
            "day": 1,
        }
    )
    # O PMO imprime os doze meses do primeiro ano civil. Quando o estudo
    # começa depois de janeiro, os meses anteriores ficam fora do horizonte.
    numericos = numericos.loc[
        numericos["data"].between(inicio_estudo, fim_estudo)
    ].copy()
    numericos["stage_id"] = (
        (numericos["ano"].astype(int) - inicio_estudo.year) * 12
        + numericos["etapa_no_ano"] - inicio_estudo.month
    )
    pos = limites.loc[limites["periodo_pmo"] == "POS"].copy()
    chave_pos = pos.set_index(["grupo_agrint", "patamar_newave", "etapa_no_ano"])
    esperados_pos: list[dict[str, Any]] = []
    for grupo in sorted(limites["grupo_agrint"].unique()):
        for patamar in sorted(limites["patamar_newave"].unique()):
            for stage_id in range(meses_estudo, total_estagios):
                data = inicio_estudo + pd.DateOffset(months=stage_id)
                mes = int(data.month)
                chave = (grupo, patamar, mes)
                if chave not in chave_pos.index:
                    raise ErroLeitura(f"Valor POS ausente no PMO para a chave {chave}.")
                item = chave_pos.loc[chave]
                if isinstance(item, pd.DataFrame):
                    raise ErroLeitura(f"Valor POS repetido no PMO para a chave {chave}.")
                registro = item.to_dict()
                registro["grupo_agrint"] = grupo
                registro["patamar_newave"] = patamar
                registro["etapa_no_ano"] = mes
                registro["stage_id"] = stage_id
                registro["ano"] = int(data.year)
                registro["data"] = pd.Timestamp(data)
                registro["periodo_pmo"] = "POS"
                esperados_pos.append(registro)
    expandido = pd.concat(
        [numericos, pd.DataFrame(esperados_pos)], ignore_index=True, sort=False
    )
    expandido["block_id"] = expandido["patamar_newave"].astype(int) - 1
    return expandido


def _validar_limites(
    limites_pmo: pd.DataFrame,
    restricoes: pd.DataFrame,
    bounds: pd.DataFrame,
    tolerancia_mw: float,
    inicio_estudo: pd.Timestamp,
    fim_estudo: pd.Timestamp,
    meses_estudo: int,
) -> pd.DataFrame:
    ids = set(int(valor) for valor in restricoes["constraint_id"])
    bounds_agrint = bounds.loc[bounds["constraint_id"].isin(ids)].copy()
    if bounds_agrint.empty:
        raise ErroLeitura("O parquet não possui limites explícitos para AGRINT.")
    total_estagios = int(bounds_agrint["stage_id"].max()) + 1
    esperado = _expandir_limites_pmo(
        limites_pmo,
        total_estagios,
        inicio_estudo,
        fim_estudo,
        meses_estudo,
    )
    de_para = restricoes[["grupo_agrint", "constraint_id", "nome_constraint"]]
    cobre = bounds_agrint.merge(de_para, on="constraint_id", how="left", validate="many_to_one")
    chave = ["grupo_agrint", "stage_id", "block_id"]
    colunas_pmo = chave + [
        "patamar_newave", "periodo_pmo", "ano", "etapa_no_ano",
        "limite_newave_mwmed", "ativo_newave", "linha_pmo",
    ]
    colunas_cobre = chave + [
        "constraint_id", "nome_constraint", "bound_lower", "bound_upper"
    ]
    tabela = esperado[colunas_pmo].merge(
        cobre[colunas_cobre], on=chave, how="outer", indicator=True, validate="one_to_one"
    )
    tabela["diferenca_mw"] = tabela["bound_upper"] - tabela["limite_newave_mwmed"]
    tabela["diferenca_absoluta_mw"] = tabela["diferenca_mw"].abs()

    def classificar(item: pd.Series) -> str:
        if item["_merge"] == "right_only":
            return "INESPERADO_COBRE"
        ativo = bool(item["ativo_newave"])
        if item["_merge"] == "left_only":
            return "AUSENTE_COBRE" if ativo else "AUSENCIA_ESPERADA"
        if not ativo:
            return "INESPERADO_COBRE"
        if pd.notna(item["bound_lower"]):
            return "DIVERGENTE_LIMITE_INFERIOR"
        if pd.isna(item["bound_upper"]):
            return "DIVERGENTE_LIMITE_SUPERIOR_NULO"
        if float(item["diferenca_absoluta_mw"]) <= tolerancia_mw + EPSILON_NUMERICO:
            return "IGUAL"
        return "DIVERGENTE"

    tabela["resultado"] = tabela.apply(classificar, axis=1)
    tabela = tabela.drop(columns="_merge")
    return tabela.sort_values(chave, na_position="last").reset_index(drop=True)


def validar_agrints(
    pmo: bytes | BinaryIO,
    buses_json: bytes | BinaryIO,
    lines_json: bytes | BinaryIO,
    generic_constraints_json: bytes | BinaryIO,
    generic_constraint_bounds: bytes | BinaryIO,
    tolerancia_mw: float = 0.5,
) -> ResultadoAgrints:
    if tolerancia_mw < 0:
        raise ErroLeitura("A tolerância não pode ser negativa.")
    pmo_bytes = _conteudo_bytes(pmo)
    horizonte = ler_horizonte_pmo(pmo_bytes)
    dados_pmo = ler_agrints_pmo(pmo_bytes)
    buses = ler_buses_json(buses_json)
    lines = ler_lines_json(lines_json)
    restricoes = ler_generic_constraints_json(generic_constraints_json)
    bounds = ler_generic_constraint_bounds_parquet(generic_constraint_bounds)
    composicao, termos = _validar_composicao(
        dados_pmo.composicao, buses, lines, restricoes
    )
    limites = _validar_limites(
        dados_pmo.limites,
        restricoes,
        bounds,
        float(tolerancia_mw),
        horizonte.inicio_estudo,
        horizonte.fim_estudo,
        horizonte.meses_estudo,
    )
    total_limites = int(limites["resultado"].eq("IGUAL").sum() + limites["resultado"].str.startswith("DIVERGENTE").sum())
    limites_divergentes = int(limites["resultado"].str.startswith("DIVERGENTE").sum())
    nao_comparados = int(limites["resultado"].isin(["AUSENTE_COBRE", "INESPERADO_COBRE"]).sum())
    composicoes_divergentes = int(composicao["resultado"].ne("IGUAL").sum())
    aprovada = composicoes_divergentes == 0 and limites_divergentes == 0 and nao_comparados == 0
    return ResultadoAgrints(
        composicao=composicao,
        termos=termos,
        limites=limites,
        total_composicoes=len(composicao),
        composicoes_iguais=int(composicao["resultado"].eq("IGUAL").sum()),
        composicoes_divergentes=composicoes_divergentes,
        total_limites=total_limites,
        limites_iguais=int(limites["resultado"].eq("IGUAL").sum()),
        limites_divergentes=limites_divergentes,
        nao_comparados=nao_comparados,
        ausencias_esperadas=int(limites["resultado"].eq("AUSENCIA_ESPERADA").sum()),
        tolerancia_mw=float(tolerancia_mw),
        aprovada=aprovada,
    )


def _csv(tabela: pd.DataFrame) -> bytes:
    return tabela.to_csv(index=False, sep=";", decimal=",").encode("utf-8-sig")


def mostrar_aba() -> None:
    from app_unificada.apresentacao import st

    st.subheader("Agrupamentos de intercâmbio (AGRINT)")
    st.markdown(
        """
        Valida duas etapas da conversão: a **composição direcional** dos grupos
        e seus **limites em MWmedio por estágio e patamar**.

        **Rastreamento da composição:** nomes PMO → `bus_id` → `line_id` e
        sentido → `expression`.  
        **Rastreamento dos limites:** grupo PMO → `AGRINT_<grupo>` →
        `constraint_id` → `bound_upper`.
        """
    )
    with st.expander("Metodologia e diferenças esperadas"):
        st.markdown(
            """
            - O `pmo.dat` fornece a composição, os coeficientes e os limites.
            - `buses.json` e `lines.json` comprovam o sentido de cada termo.
            - A ordem textual dos termos da expressão não altera o resultado.
            - `generic_constraints.json` identifica dinamicamente o grupo e o ID.
            - Patamar NEWAVE 1–3 corresponde ao `block_id` 0–2.
            - `-1` no PMO significa período inativo; espera-se ausência no Novo Modelo.
            - Registros com `block_id` nulo são omitidos por completo.
            - No pós-estudo, o limite de referência vem da linha `POS` do
              `pmo.dat`, para o mesmo grupo, mês do calendário e patamar.
              Esse perfil mensal é repetido nos anos de pós-estudo cobertos
              pela comparação; não é substituído pelo último ano numérico.
              Uma referência `POS` ausente ou duplicada impede concluir a
              validação, sem inventar um limite.
            - A tolerância padrão de 0,5 MW contempla o arredondamento dos
              valores impressos sem casas decimais no `pmo.dat`.
            """
        )

    c1, c2 = st.columns(2)
    pmo_file = entrada_compartilhada('pmo.dat')
    buses_file = entrada_compartilhada('system/buses.json')
    c3, c4 = st.columns(2)
    lines_file = entrada_compartilhada('system/lines.json')
    constraints_file = entrada_compartilhada('constraints/generic_constraints.json')
    bounds_file = entrada_compartilhada('constraints/generic_constraint_bounds.parquet')
    tolerancia = widget(st.number_input, 
        "Tolerância absoluta AGRINT (MW)",
        min_value=0.0,
        value=0.5,
        step=0.1,
        format="%.6f",
        key="aba2_tolerancia",
    )
    arquivos = (pmo_file, buses_file, lines_file, constraints_file, bounds_file)
    if not all(arquivos):
        st.info("Envie os cinco arquivos para iniciar a validação dos AGRINT.")
        return

    assinatura = tuple(arquivo.getvalue() for arquivo in arquivos) + (float(tolerancia),)
    if widget(st.button, "Executar validação AGRINT", type="primary", key="aba2_executar"):
        estado["aba2_assinatura"] = hash(assinatura)
        try:
            estado["aba2_resultado"] = validar_agrints(*assinatura)
            estado.pop("aba2_erro", None)
        except ErroLeitura as exc:
            estado["aba2_erro"] = str(exc)
            estado.pop("aba2_resultado", None)
        except Exception as exc:
            estado["aba2_erro"] = f"Erro inesperado: {exc}"
            estado.pop("aba2_resultado", None)

    if estado.get("aba2_assinatura") != hash(assinatura):
        st.info("Clique em Executar validação AGRINT para processar estes arquivos.")
        return
    if "aba2_erro" in estado:
        st.error(estado["aba2_erro"])
        return
    resultado: ResultadoAgrints | None = estado.get("aba2_resultado")
    if resultado is None:
        return

    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Grupos", resultado.total_composicoes)
    m2.metric("Composições iguais", resultado.composicoes_iguais)
    m3.metric("Limites comparados", resultado.total_limites)
    m4.metric("Limites iguais", resultado.limites_iguais)
    m5.metric("Ausências esperadas", resultado.ausencias_esperadas)
    if resultado.aprovada:
        st.success(
            f"IGUAL: {resultado.composicoes_iguais} composições e "
            f"{resultado.limites_iguais} limites coincidem."
        )
    else:
        st.error(
            f"DIVERGENTE: {resultado.composicoes_divergentes} composição(ões), "
            f"{resultado.limites_divergentes} limite(s) e "
            f"{resultado.nao_comparados} registro(s) sem par."
        )

    st.markdown("#### 1. Composição dos grupos")
    st.dataframe(resultado.composicao, hide_index=True, use_container_width=True)
    with st.expander("Rastreamento de cada termo PMO → linha Novo Modelo"):
        st.dataframe(resultado.termos, hide_index=True, use_container_width=True)

    st.markdown("#### 2. Limites por estágio e patamar")
    f1, f2 = st.columns(2)
    grupos = widget(f1.multiselect, 
        "Filtrar grupos", sorted(resultado.limites["grupo_agrint"].dropna().unique()), key="aba2_filtro_grupo"
    )
    situacoes = widget(f2.multiselect, 
        "Filtrar resultados", sorted(resultado.limites["resultado"].unique()), key="aba2_filtro_resultado"
    )
    exibicao = resultado.limites
    if grupos:
        exibicao = exibicao.loc[exibicao["grupo_agrint"].isin(grupos)]
    if situacoes:
        exibicao = exibicao.loc[exibicao["resultado"].isin(situacoes)]
    st.dataframe(exibicao, hide_index=True, use_container_width=True)

    d1, d2 = st.columns(2)
    widget(d1.download_button, 
        "Baixar composição (CSV)", _csv(resultado.composicao),
        "agrints_composicao.csv", "text/csv", key="aba2_csv_composicao"
    )
    widget(d2.download_button, 
        "Baixar limites (CSV)", _csv(resultado.limites),
        "agrints_limites.csv", "text/csv", key="aba2_csv_limites"
    )
