"""Aba 3 — restrições elétricas especiais e internas aos REEs.

Usa o pmo.dat como eco do que o NEWAVE efetivamente interpretou e compara
expressões e limites com generic_constraints.json e
generic_constraint_bounds.parquet.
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
    ler_horizonte_pmo,
    ler_lines_json,
    normalizar_nome,
)


TITULO_ESPECIAIS = "***RESTRICOES ELETRICAS ESPECIAIS***"
TITULO_REE = "***DADOS RESTRICAO ELETRICA***"
FIM_REE = "***DADOS EXPANSAO HIDROELETRICA***"
LIMITE_INFINITO = 1.0e20
NUMERO = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?"
RE_LINHA_ESPECIAL = re.compile(
    r"^\s*(?P<codigo>\d+)\s+(?P<mes>\d{2})/(?P<ano>\d{4})\s+"
    r"(?P<patamar>\d+)\s+(?P<restante>.+?)\s*$"
)
RE_TERMO_HIDRO_PMO = re.compile(
    rf"^\s*(?P<codigo>\d+)\s+(?P<nome>.+?)\s+(?P<coef>{NUMERO})\s+ger_usih\s*$",
    re.IGNORECASE,
)
RE_TERMO_INTERCAMBIO_PMO = re.compile(
    rf"^\s*(?P<origem>\d+)\s*->\s*(?P<destino>\d+)\s+"
    rf"(?P<coef>{NUMERO})\s+ener_interc\s*$",
    re.IGNORECASE,
)
RE_NOME_RE = re.compile(r"RE_(?P<codigo>\d+)", re.IGNORECASE)
RE_TERMO_COBRE = re.compile(
    rf"(?P<sinal>[+-]?)\s*(?:(?P<coef>{NUMERO})\s*\*\s*)?"
    rf"(?:hydro_generation\((?P<hydro_id>\d+)\)|"
    rf"line_(?P<sentido>direct|reverse)\((?P<line_id>\d+)\))",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class DadosRestricoesPmo:
    limites: pd.DataFrame
    termos: pd.DataFrame


@dataclass(frozen=True)
class ResultadoRestricoesEletricas:
    resumo: pd.DataFrame
    expressoes: pd.DataFrame
    limites: pd.DataFrame
    termos: pd.DataFrame
    total_restricoes: int
    restricoes_coincidentes: int
    restricoes_divergentes: int
    limites_comparados: int
    limites_coincidentes: int
    limites_divergentes: int
    limites_ausentes_cobre: int
    limites_adicionais_cobre: int
    tolerancia_mw: float
    aprovada: bool


def _numero(texto: str) -> float:
    try:
        return float(texto.replace(",", "."))
    except ValueError as exc:
        raise ErroLeitura(f"Valor numérico inválido no PMO: {texto!r}.") from exc


def _lado_limitado(valor: float) -> bool:
    return math.isfinite(valor) and abs(valor) < LIMITE_INFINITO


def _limites_especiais(
    linhas: list[str], inicio: int, fim: int
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    limites: list[dict[str, Any]] = []
    termos: list[dict[str, Any]] = []
    contexto: tuple[int, pd.Timestamp, int] | None = None

    for indice in range(inicio + 1, fim):
        linha = linhas[indice]
        cabecalho = RE_LINHA_ESPECIAL.match(linha)
        if cabecalho:
            numeros = re.findall(NUMERO, cabecalho.group("restante"))
            if len(numeros) < 4:
                raise ErroLeitura(
                    f"A linha {indice + 1} da restrição elétrica especial não "
                    "contém os quatro limites esperados."
                )
            inferior_mw, superior_mw = map(_numero, numeros[-4:-2])
            codigo = int(cabecalho.group("codigo"))
            data = pd.Timestamp(
                year=int(cabecalho.group("ano")),
                month=int(cabecalho.group("mes")),
                day=1,
            )
            patamar = int(cabecalho.group("patamar"))
            contexto = (codigo, data, patamar)
            if _lado_limitado(inferior_mw):
                limites.append(
                    {
                        "codigo_restricao": codigo,
                        "data": data,
                        "patamar_newave": patamar,
                        "lado": "INFERIOR",
                        "limite_newave_mw": inferior_mw,
                        "origem_pmo": "RESTRICAO_ELETRICA_ESPECIAL",
                        "linha_pmo": indice + 1,
                    }
                )
            if _lado_limitado(superior_mw):
                limites.append(
                    {
                        "codigo_restricao": codigo,
                        "data": data,
                        "patamar_newave": patamar,
                        "lado": "SUPERIOR",
                        "limite_newave_mw": superior_mw,
                        "origem_pmo": "RESTRICAO_ELETRICA_ESPECIAL",
                        "linha_pmo": indice + 1,
                    }
                )
            continue

        if contexto is None:
            continue
        hidro = RE_TERMO_HIDRO_PMO.match(linha)
        if hidro:
            termos.append(
                {
                    "codigo_restricao": contexto[0],
                    "origem_pmo": "RESTRICAO_ELETRICA_ESPECIAL",
                    "tipo_termo": "HIDRO",
                    "codigo_usina_newave": int(hidro.group("codigo")),
                    "nome_usina_pmo": hidro.group("nome").strip(),
                    "sistema_origem": pd.NA,
                    "sistema_destino": pd.NA,
                    "coeficiente_pmo": _numero(hidro.group("coef")),
                    "linha_pmo": indice + 1,
                }
            )
            continue
        intercambio = RE_TERMO_INTERCAMBIO_PMO.match(linha)
        if intercambio:
            termos.append(
                {
                    "codigo_restricao": contexto[0],
                    "origem_pmo": "RESTRICAO_ELETRICA_ESPECIAL",
                    "tipo_termo": "INTERCAMBIO",
                    "codigo_usina_newave": pd.NA,
                    "nome_usina_pmo": pd.NA,
                    "sistema_origem": int(intercambio.group("origem")),
                    "sistema_destino": int(intercambio.group("destino")),
                    "coeficiente_pmo": _numero(intercambio.group("coef")),
                    "linha_pmo": indice + 1,
                }
            )

    return limites, termos


def _nomes_participantes(linha: str) -> list[str]:
    conteudo = linha.split(":", 1)[1] if ":" in linha else ""
    return [parte.strip() for parte in re.split(r"\s{2,}", conteudo.strip()) if parte.strip()]


def _limites_re_dat(
    linhas: list[str], inicio: int, fim: int
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    limites: list[dict[str, Any]] = []
    participantes: dict[int, list[tuple[int, str]]] = {}
    codigo_atual: int | None = None
    patamar_atual: int | None = None
    codigos_pendentes: list[int] = []

    for indice in range(inicio + 1, fim):
        linha = linhas[indice]
        re_numero = re.search(r"RE\s+No\s*:\s*(\d+)", linha, re.IGNORECASE)
        if re_numero:
            codigo_atual = int(re_numero.group(1))
            patamar_atual = None
            codigos_pendentes = []
            participantes.setdefault(codigo_atual, [])
            continue
        if codigo_atual is None:
            continue
        if "NUMERO:" in linha.upper():
            codigos_pendentes = [int(valor) for valor in re.findall(r"\d+", linha.split(":", 1)[1])]
            continue
        if "NOME" in linha.upper() and ":" in linha:
            nomes = _nomes_participantes(linha)
            if codigos_pendentes and len(nomes) != len(codigos_pendentes):
                raise ErroLeitura(
                    f"Não foi possível relacionar os participantes da RE {codigo_atual} "
                    f"na linha {indice + 1}."
                )
            participantes[codigo_atual].extend(zip(codigos_pendentes, nomes))
            codigos_pendentes = []
            continue
        re_patamar = re.search(r"PATAMAR\s*:\s*(\d+)", linha, re.IGNORECASE)
        if re_patamar:
            patamar_atual = int(re_patamar.group(1))
            continue
        re_ano = re.match(r"^\s(?P<ano>\d{4})(?:\s|$)", linha)
        if re_ano is None or patamar_atual is None:
            continue
        ano = int(re_ano.group("ano"))
        linha_longa = linha.ljust(137)
        for mes in range(1, 13):
            inicio_campo = 6 + (mes - 1) * 11
            token = linha_longa[inicio_campo : inicio_campo + 10].strip()
            if not token:
                continue
            limites.append(
                {
                    "codigo_restricao": codigo_atual,
                    "data": pd.Timestamp(year=ano, month=mes, day=1),
                    "patamar_newave": patamar_atual,
                    "lado": "SUPERIOR",
                    "limite_newave_mw": _numero(token),
                    "origem_pmo": "RE_DAT",
                    "linha_pmo": indice + 1,
                }
            )

    termos: list[dict[str, Any]] = []
    for codigo, usinas in participantes.items():
        for codigo_usina, nome in usinas:
            termos.append(
                {
                    "codigo_restricao": codigo,
                    "origem_pmo": "RE_DAT",
                    "tipo_termo": "HIDRO",
                    "codigo_usina_newave": codigo_usina,
                    "nome_usina_pmo": nome,
                    "sistema_origem": pd.NA,
                    "sistema_destino": pd.NA,
                    "coeficiente_pmo": 1.0,
                    "linha_pmo": pd.NA,
                }
            )
    return limites, termos


def ler_restricoes_eletricas_pmo(fonte: bytes | BinaryIO) -> DadosRestricoesPmo:
    """Lê as duas seções elétricas do pmo.dat sem completar lacunas."""
    linhas = decodificar_texto(fonte).splitlines()
    inicio_especiais = next(
        (i for i, linha in enumerate(linhas) if TITULO_ESPECIAIS in linha), None
    )
    inicio_ree = next((i for i, linha in enumerate(linhas) if TITULO_REE in linha), None)
    if inicio_especiais is None and inicio_ree is None:
        raise ErroLeitura("O PMO não contém seções de restrições elétricas.")

    limites: list[dict[str, Any]] = []
    termos: list[dict[str, Any]] = []
    if inicio_especiais is not None:
        # Depois das quatro linhas do cabeçalho, o primeiro separador em "X-"
        # encerra a tabela. Limitar a busca à própria seção evita confundir
        # linhas numéricas de relatórios posteriores com registros elétricos.
        fim_especiais = next(
            (
                i
                for i in range(inicio_especiais + 5, len(linhas))
                if linhas[i].lstrip().startswith("X-")
            ),
            len(linhas),
        )
        lim, ter = _limites_especiais(linhas, inicio_especiais, fim_especiais)
        limites.extend(lim)
        termos.extend(ter)

    if inicio_ree is not None:
        fim_ree = next(
            (i for i in range(inicio_ree + 1, len(linhas)) if FIM_REE in linhas[i]),
            len(linhas),
        )
        lim, ter = _limites_re_dat(linhas, inicio_ree, fim_ree)
        limites.extend(lim)
        termos.extend(ter)

    df_limites = pd.DataFrame(limites)
    df_termos = pd.DataFrame(termos)
    if df_limites.empty:
        raise ErroLeitura("Nenhum limite de restrição elétrica foi lido do PMO.")
    if df_termos.empty:
        raise ErroLeitura("Nenhum termo de restrição elétrica foi lido do PMO.")

    chave_limite = ["codigo_restricao", "data", "patamar_newave", "lado"]
    duplicados = df_limites.duplicated(chave_limite, keep=False)
    if duplicados.any():
        exemplos = df_limites.loc[duplicados, chave_limite].drop_duplicates().head(5)
        raise ErroLeitura(
            "O PMO possui limites elétricos repetidos para a mesma chave: "
            + exemplos.to_dict("records").__repr__()
        )

    chave_termo = [
        "codigo_restricao",
        "origem_pmo",
        "tipo_termo",
        "codigo_usina_newave",
        "nome_usina_pmo",
        "sistema_origem",
        "sistema_destino",
        "coeficiente_pmo",
    ]
    df_termos = df_termos.drop_duplicates(chave_termo).reset_index(drop=True)
    return DadosRestricoesPmo(
        limites=df_limites.sort_values(chave_limite).reset_index(drop=True),
        termos=df_termos.sort_values(
            ["codigo_restricao", "origem_pmo", "tipo_termo"], na_position="last"
        ).reset_index(drop=True),
    )


def ler_hydros_json(fonte: bytes | BinaryIO) -> pd.DataFrame:
    try:
        dados = json.loads(_conteudo_bytes(fonte).decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ErroLeitura("hydros.json inválido.") from exc
    hydros = dados.get("hydros") if isinstance(dados, dict) else None
    if not isinstance(hydros, list):
        raise ErroLeitura("hydros.json não contém a lista 'hydros'.")
    registros = []
    for hydro in hydros:
        if not isinstance(hydro, dict) or "id" not in hydro or "name" not in hydro:
            raise ErroLeitura("hydros.json contém usina sem 'id' ou 'name'.")
        registros.append(
            {
                "hydro_id": int(hydro["id"]),
                "nome_hydro_cobre": str(hydro["name"]),
                "nome_normalizado": normalizar_nome(hydro["name"]),
            }
        )
    tabela = pd.DataFrame(registros)
    if tabela.empty or tabela["hydro_id"].duplicated().any():
        raise ErroLeitura("hydros.json está vazio ou possui IDs repetidos.")
    return tabela.sort_values("hydro_id").reset_index(drop=True)


def ler_restricoes_json(fonte: bytes | BinaryIO) -> pd.DataFrame:
    try:
        dados = json.loads(_conteudo_bytes(fonte).decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ErroLeitura("generic_constraints.json inválido.") from exc
    restricoes = dados.get("constraints") if isinstance(dados, dict) else None
    if not isinstance(restricoes, list):
        raise ErroLeitura("generic_constraints.json não contém 'constraints'.")
    registros = []
    for item in restricoes:
        if not isinstance(item, dict):
            raise ErroLeitura("Restrição genérica inválida no JSON.")
        nome = str(item.get("name", "")).strip()
        correspondencia = RE_NOME_RE.fullmatch(nome)
        if correspondencia is None:
            continue
        if "id" not in item or "expression" not in item:
            raise ErroLeitura(f"A restrição {nome} não possui id ou expression.")
        registros.append(
            {
                "codigo_restricao": int(correspondencia.group("codigo")),
                "constraint_id": int(item["id"]),
                "nome_constraint": nome,
                "expressao_cobre": str(item["expression"]),
                "slack_enabled": bool(item.get("slack", {}).get("enabled", False)),
                "slack_penalty": item.get("slack", {}).get("penalty"),
            }
        )
    tabela = pd.DataFrame(registros)
    if tabela.empty:
        raise ErroLeitura("Nenhuma restrição elétrica RE_<código> foi encontrada no JSON.")
    if tabela["constraint_id"].duplicated().any():
        raise ErroLeitura("Há constraint_id elétrico repetido no JSON.")
    return tabela.sort_values(["codigo_restricao", "constraint_id"]).reset_index(drop=True)


def ler_bounds_parquet(fonte: bytes | BinaryIO) -> pd.DataFrame:
    try:
        tabela = pd.read_parquet(BytesIO(_conteudo_bytes(fonte)))
    except Exception as exc:
        raise ErroLeitura("Não foi possível ler generic_constraint_bounds.parquet.") from exc
    obrigatorias = {
        "constraint_id",
        "stage_id",
        "block_id",
        "bound_lower",
        "bound_upper",
    }
    ausentes = obrigatorias - set(tabela.columns)
    if ausentes:
        raise ErroLeitura(
            "generic_constraint_bounds.parquet não contém as colunas: "
            + ", ".join(sorted(ausentes))
        )
    tabela = tabela[list(obrigatorias)].copy()
    for coluna in ("constraint_id", "stage_id"):
        if tabela[coluna].isna().any():
            raise ErroLeitura(f"O parquet possui {coluna} nulo.")
        tabela[coluna] = tabela[coluna].astype(int)
    return tabela


def _mapear_hydro(nome: str, hydros: pd.DataFrame) -> tuple[int, str]:
    normalizado = normalizar_nome(nome)
    exatos = hydros.loc[hydros["nome_normalizado"] == normalizado]
    if len(exatos) == 1:
        item = exatos.iloc[0]
        return int(item["hydro_id"]), str(item["nome_hydro_cobre"])
    aproximados = hydros.loc[
        hydros["nome_normalizado"].map(
            lambda candidato: candidato.startswith(normalizado)
            or normalizado.startswith(candidato)
        )
    ]
    if len(aproximados) != 1:
        raise ErroLeitura(
            f"Não foi possível mapear unicamente a usina {nome!r} do PMO em hydros.json."
        )
    item = aproximados.iloc[0]
    return int(item["hydro_id"]), str(item["nome_hydro_cobre"])


def _mapa_linhas(lines: pd.DataFrame) -> dict[tuple[int, int], tuple[int, int, int]]:
    mapa: dict[tuple[int, int], tuple[int, int, int]] = {}
    for item in lines.itertuples(index=False):
        correspondencia = re.fullmatch(r"\s*(\d+)_(\d+)\s*", str(item.nome_linha_cobre))
        if correspondencia is None:
            raise ErroLeitura(
                f"O nome da linha {item.nome_linha_cobre!r} não identifica os sistemas NEWAVE."
            )
        a, b = int(correspondencia.group(1)), int(correspondencia.group(2))
        chave = tuple(sorted((a, b)))
        if chave in mapa:
            raise ErroLeitura(f"Mais de uma linha Novo Modelo representa os sistemas {chave}.")
        mapa[chave] = (int(item.line_id), a, b)
    return mapa


def _assinatura_cobre(expressao: str) -> tuple[tuple[str, int, float], ...]:
    termos: list[tuple[str, int, float]] = []
    posicao = 0
    for correspondencia in RE_TERMO_COBRE.finditer(expressao):
        separador = expressao[posicao : correspondencia.start()].strip()
        if separador not in ("", "+", "-"):
            raise ErroLeitura(f"Expressão elétrica não reconhecida: {expressao!r}.")
        coeficiente = float(correspondencia.group("coef") or 1.0)
        if correspondencia.group("sinal") == "-" or separador == "-":
            coeficiente *= -1.0
        if correspondencia.group("hydro_id") is not None:
            tipo = "hydro_generation"
            identificador = int(correspondencia.group("hydro_id"))
        else:
            tipo = f"line_{correspondencia.group('sentido').lower()}"
            identificador = int(correspondencia.group("line_id"))
        termos.append((tipo, identificador, round(coeficiente, 9)))
        posicao = correspondencia.end()
    if not termos or expressao[posicao:].strip():
        raise ErroLeitura(f"Expressão elétrica não reconhecida: {expressao!r}.")
    return tuple(sorted(termos))


def _comparar_expressoes(
    termos_pmo: pd.DataFrame,
    hydros: pd.DataFrame,
    lines: pd.DataFrame,
    restricoes: pd.DataFrame,
    tolerancia_coeficiente: float = 0.005,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    mapa_linhas = _mapa_linhas(lines)
    rastreamento: list[dict[str, Any]] = []
    for item in termos_pmo.itertuples(index=False):
        registro = item._asdict()
        if item.tipo_termo == "HIDRO":
            hydro_id, nome_cobre = _mapear_hydro(str(item.nome_usina_pmo), hydros)
            registro.update(
                {
                    "tipo_cobre": "hydro_generation",
                    "id_cobre": hydro_id,
                    "nome_entidade_cobre": nome_cobre,
                    "termo_cobre_esperado": f"hydro_generation({hydro_id})",
                }
            )
        else:
            origem, destino = int(item.sistema_origem), int(item.sistema_destino)
            chave = tuple(sorted((origem, destino)))
            if chave not in mapa_linhas:
                raise ErroLeitura(
                    f"O intercâmbio {origem}→{destino} do PMO não existe em lines.json."
                )
            line_id, a, b = mapa_linhas[chave]
            sentido = "direct" if (origem, destino) == (a, b) else "reverse"
            registro.update(
                {
                    "tipo_cobre": f"line_{sentido}",
                    "id_cobre": line_id,
                    "nome_entidade_cobre": f"{a}_{b}",
                    "termo_cobre_esperado": f"line_{sentido}({line_id})",
                }
            )
        rastreamento.append(registro)
    df_termos = pd.DataFrame(rastreamento)

    restricoes_por_codigo = {
        codigo: grupo.copy()
        for codigo, grupo in restricoes.groupby("codigo_restricao", sort=True)
    }
    comparacoes: list[dict[str, Any]] = []
    grupos_pmo = df_termos.groupby(["codigo_restricao", "origem_pmo"], sort=True)
    for (codigo, origem), grupo in grupos_pmo:
        esperada = tuple(
            sorted(
                (
                    str(item.tipo_cobre),
                    int(item.id_cobre),
                    round(float(item.coeficiente_pmo), 9),
                )
                for item in grupo.itertuples(index=False)
            )
        )
        expressao_esperada = " + ".join(
            (
                ("" if math.isclose(float(item.coeficiente_pmo), 1.0) else f"{float(item.coeficiente_pmo):g} * ")
                + str(item.termo_cobre_esperado)
            )
            for item in grupo.itertuples(index=False)
        )
        if int(codigo) not in restricoes_por_codigo:
            comparacoes.append(
                {
                    "codigo_restricao": int(codigo),
                    "origem_pmo": origem,
                    "constraint_ids": pd.NA,
                    "expressao_esperada": expressao_esperada,
                    "expressao_cobre": pd.NA,
                    "resultado": "AUSENTE_COBRE",
                    "diagnostico": "A restrição apresentada pelo NEWAVE não existe no Novo Modelo.",
                }
            )
            continue
        grupo_cobre = restricoes_por_codigo[int(codigo)]
        assinaturas = []
        erros = []
        for expressao in grupo_cobre["expressao_cobre"]:
            try:
                assinaturas.append(_assinatura_cobre(str(expressao)))
            except ErroLeitura as exc:
                erros.append(str(exc))
        iguais = not erros and all(
            len(assinatura) == len(esperada)
            and all(
                atual[:2] == previsto[:2]
                and abs(atual[2] - previsto[2]) <= tolerancia_coeficiente
                for atual, previsto in zip(assinatura, esperada)
            )
            for assinatura in assinaturas
        )
        comparacoes.append(
            {
                "codigo_restricao": int(codigo),
                "origem_pmo": origem,
                "constraint_ids": ", ".join(map(str, grupo_cobre["constraint_id"])),
                "expressao_esperada": expressao_esperada,
                "expressao_cobre": " | ".join(grupo_cobre["expressao_cobre"].astype(str)),
                "resultado": "COINCIDENTE" if iguais else "DIVERGENTE",
                "diagnostico": (
                    "A composição e os coeficientes coincidem."
                    if iguais
                    else ("; ".join(erros) or "A composição ou os coeficientes são diferentes.")
                ),
            }
        )

    codigos_pmo = set(df_termos["codigo_restricao"].astype(int))
    for codigo, grupo in restricoes.groupby("codigo_restricao", sort=True):
        if int(codigo) in codigos_pmo:
            continue
        comparacoes.append(
            {
                "codigo_restricao": int(codigo),
                "origem_pmo": pd.NA,
                "constraint_ids": ", ".join(map(str, grupo["constraint_id"])),
                "expressao_esperada": pd.NA,
                "expressao_cobre": " | ".join(grupo["expressao_cobre"].astype(str)),
                "resultado": "ADICIONAL_COBRE",
                "diagnostico": "A restrição existe no Novo Modelo, mas não foi apresentada pelo NEWAVE.",
            }
        )
    return (
        pd.DataFrame(comparacoes).sort_values(
            ["codigo_restricao", "origem_pmo"], na_position="last"
        ).reset_index(drop=True),
        df_termos,
    )


def _limites_cobre_longos(
    restricoes: pd.DataFrame,
    bounds: pd.DataFrame,
    inicio_estudo: pd.Timestamp,
    patamares: list[int],
) -> pd.DataFrame:
    tabela = bounds.merge(
        restricoes[["codigo_restricao", "constraint_id", "nome_constraint"]],
        on="constraint_id",
        how="inner",
        validate="many_to_one",
    )
    registros: list[dict[str, Any]] = []
    for item in tabela.itertuples(index=False):
        blocos = [int(item.block_id)] if pd.notna(item.block_id) else [p - 1 for p in patamares]
        data = inicio_estudo + pd.DateOffset(months=int(item.stage_id))
        for block_id in blocos:
            base = {
                "codigo_restricao": int(item.codigo_restricao),
                "data": pd.Timestamp(data),
                "patamar_newave": block_id + 1,
                "stage_id": int(item.stage_id),
                "block_id": block_id,
                "constraint_id": int(item.constraint_id),
                "nome_constraint": item.nome_constraint,
            }
            if pd.notna(item.bound_lower):
                registros.append(
                    {**base, "lado": "INFERIOR", "limite_cobre_mw": float(item.bound_lower)}
                )
            if pd.notna(item.bound_upper):
                registros.append(
                    {**base, "lado": "SUPERIOR", "limite_cobre_mw": float(item.bound_upper)}
                )
    resultado = pd.DataFrame(registros)
    if resultado.empty:
        return pd.DataFrame(
            columns=[
                "codigo_restricao", "data", "patamar_newave", "stage_id", "block_id",
                "constraint_id", "nome_constraint", "lado", "limite_cobre_mw",
            ]
        )
    chave = ["codigo_restricao", "data", "patamar_newave", "lado"]
    duplicados = resultado.duplicated(chave, keep=False)
    if duplicados.any():
        raise ErroLeitura(
            "O Novo Modelo possui mais de um limite elétrico para a mesma restrição, "
            "data, patamar e lado."
        )
    return resultado.sort_values(chave).reset_index(drop=True)


def _comparar_limites(
    limites_pmo: pd.DataFrame,
    limites_cobre: pd.DataFrame,
    tolerancia_mw: float,
) -> pd.DataFrame:
    chave = ["codigo_restricao", "data", "patamar_newave", "lado"]
    colunas_pmo = chave + ["limite_newave_mw", "origem_pmo", "linha_pmo"]
    colunas_cobre = chave + [
        "stage_id", "block_id", "constraint_id", "nome_constraint", "limite_cobre_mw"
    ]
    tabela = limites_pmo[colunas_pmo].merge(
        limites_cobre[colunas_cobre],
        on=chave,
        how="outer",
        indicator=True,
        validate="one_to_one",
    )
    tabela["presente_newave"] = tabela["_merge"].ne("right_only")
    tabela["presente_cobre"] = tabela["_merge"].ne("left_only")
    tabela["diferenca_mw"] = tabela["limite_cobre_mw"] - tabela["limite_newave_mw"]
    tabela["diferenca_absoluta_mw"] = tabela["diferenca_mw"].abs()

    def classificar(item: pd.Series) -> tuple[str, str]:
        if item["_merge"] == "right_only":
            return (
                "LIMITE_ADICIONAL_COBRE",
                "O Novo Modelo mantém a restrição ativa em um período sem limite correspondente no NEWAVE.",
            )
        if item["_merge"] == "left_only":
            return (
                "LIMITE_AUSENTE_COBRE",
                "O NEWAVE apresenta um limite que não existe no Novo Modelo.",
            )
        if float(item["diferenca_absoluta_mw"]) <= tolerancia_mw + EPSILON_NUMERICO:
            return "COINCIDENTE", "Os limites coincidem dentro da tolerância."
        return "DIVERGENTE", "Os limites numéricos são diferentes."

    classificacoes = tabela.apply(classificar, axis=1)
    tabela["resultado"] = [valor[0] for valor in classificacoes]
    tabela["diagnostico"] = [valor[1] for valor in classificacoes]
    tabela["data"] = pd.to_datetime(tabela["data"])
    return tabela.drop(columns="_merge").sort_values(
        ["codigo_restricao", "data", "patamar_newave", "lado"], na_position="last"
    ).reset_index(drop=True)


def _montar_resumo(
    expressoes: pd.DataFrame, limites: pd.DataFrame
) -> pd.DataFrame:
    codigos = sorted(
        set(expressoes["codigo_restricao"].astype(int))
        | set(limites["codigo_restricao"].astype(int))
    )
    registros = []
    for codigo in codigos:
        expr = expressoes.loc[expressoes["codigo_restricao"] == codigo]
        lim = limites.loc[limites["codigo_restricao"] == codigo]
        expr_ok = not expr.empty and expr["resultado"].eq("COINCIDENTE").all()
        iguais = int(lim["resultado"].eq("COINCIDENTE").sum())
        diferentes = int(lim["resultado"].eq("DIVERGENTE").sum())
        ausentes = int(lim["resultado"].eq("LIMITE_AUSENTE_COBRE").sum())
        adicionais = int(lim["resultado"].eq("LIMITE_ADICIONAL_COBRE").sum())
        extras = lim.loc[lim["resultado"].eq("LIMITE_ADICIONAL_COBRE"), "data"]
        problemas = []
        if not expr_ok:
            problemas.append("expressão divergente ou sem par")
        if diferentes:
            problemas.append(f"{diferentes} limite(s) com valor diferente")
        if ausentes:
            problemas.append(f"{ausentes} limite(s) ausente(s) no Novo Modelo")
        if adicionais:
            problemas.append(
                f"{adicionais} limite(s) adicional(is) fora da vigência do NEWAVE"
            )
        registros.append(
            {
                "codigo_restricao": codigo,
                "nome_constraint": f"RE_{codigo}",
                "resultado_expressao": "COINCIDENTE" if expr_ok else "DIVERGENTE",
                "limites_coincidentes": iguais,
                "limites_divergentes": diferentes,
                "limites_ausentes_cobre": ausentes,
                "limites_adicionais_cobre": adicionais,
                "primeiro_periodo_adicional": extras.min() if not extras.empty else pd.NA,
                "ultimo_periodo_adicional": extras.max() if not extras.empty else pd.NA,
                "resultado": "COINCIDENTE" if not problemas else "DIVERGENTE",
                "diagnostico": "; ".join(problemas) if problemas else "Expressão e limites coincidem.",
            }
        )
    return pd.DataFrame(registros)


def validar_restricoes_eletricas(
    pmo: bytes | BinaryIO,
    hydros_json: bytes | BinaryIO,
    lines_json: bytes | BinaryIO,
    generic_constraints_json: bytes | BinaryIO,
    generic_constraint_bounds: bytes | BinaryIO,
    tolerancia_mw: float = 0.5,
) -> ResultadoRestricoesEletricas:
    """Compara a representação elétrica efetiva do PMO com o deck Novo Modelo."""
    if not math.isfinite(tolerancia_mw) or tolerancia_mw < 0:
        raise ErroLeitura("A tolerância deve ser finita e não negativa.")
    pmo_bytes = _conteudo_bytes(pmo)
    dados_pmo = ler_restricoes_eletricas_pmo(pmo_bytes)
    horizonte = ler_horizonte_pmo(pmo_bytes)
    inicio_estudo = horizonte.inicio_estudo
    hydros = ler_hydros_json(hydros_json)
    lines = ler_lines_json(lines_json)
    restricoes = ler_restricoes_json(generic_constraints_json)
    bounds = ler_bounds_parquet(generic_constraint_bounds)
    expressoes, termos = _comparar_expressoes(
        dados_pmo.termos, hydros, lines, restricoes
    )
    patamares = sorted(dados_pmo.limites["patamar_newave"].astype(int).unique())
    limites_cobre = _limites_cobre_longos(
        restricoes, bounds, inicio_estudo, patamares
    )
    limites = _comparar_limites(
        dados_pmo.limites, limites_cobre, float(tolerancia_mw)
    )
    resumo = _montar_resumo(expressoes, limites)
    limites_comparados = int(
        limites["resultado"].isin(["COINCIDENTE", "DIVERGENTE"]).sum()
    )
    restricoes_divergentes = int(resumo["resultado"].eq("DIVERGENTE").sum())
    return ResultadoRestricoesEletricas(
        resumo=resumo,
        expressoes=expressoes,
        limites=limites,
        termos=termos,
        total_restricoes=len(resumo),
        restricoes_coincidentes=int(resumo["resultado"].eq("COINCIDENTE").sum()),
        restricoes_divergentes=restricoes_divergentes,
        limites_comparados=limites_comparados,
        limites_coincidentes=int(limites["resultado"].eq("COINCIDENTE").sum()),
        limites_divergentes=int(limites["resultado"].eq("DIVERGENTE").sum()),
        limites_ausentes_cobre=int(
            limites["resultado"].eq("LIMITE_AUSENTE_COBRE").sum()
        ),
        limites_adicionais_cobre=int(
            limites["resultado"].eq("LIMITE_ADICIONAL_COBRE").sum()
        ),
        tolerancia_mw=float(tolerancia_mw),
        aprovada=restricoes_divergentes == 0,
    )


def _csv(tabela: pd.DataFrame) -> bytes:
    return tabela.to_csv(index=False, sep=";", decimal=",").encode("utf-8-sig")


def mostrar_aba() -> None:
    from app_unificada.apresentacao import st

    st.subheader("Restrições elétricas")
    st.markdown(
        """
        Compara as restrições elétricas efetivamente apresentadas pelo NEWAVE no
        `pmo.dat` com as expressões e os limites do deck Novo Modelo convertido.
        """
    )
    with st.expander("Metodologia"):
        st.markdown(
            """
            O PMO é usado como referência porque registra o resultado da leitura
            feita pelo próprio NEWAVE. A seção **RESTRIÇÕES ELÉTRICAS ESPECIAIS**
            fornece fórmulas, coeficientes, períodos, patamares e limites em MW.
            A seção **DADOS RESTRIÇÃO ELÉTRICA** fornece os limites posteriores
            associados aos conjuntos do `RE.DAT`.

            As expressões são relacionadas pelo nome `RE_<código>`, sem depender
            do `constraint_id`. Usinas são mapeadas por `hydros.json` e
            intercâmbios por `lines.json`. Patamar 1–3 corresponde ao `block_id`
            0–2. Limites de magnitude infinita no PMO representam ausência de
            limite e não geram registros esperados.

            A composição das expressões é conferida por variável e entidade.
            Os coeficientes usam tolerância absoluta fixa de **0,005**, separada
            da tolerância em MW escolhida para os limites. Assim, coeficientes
            diferentes podem ser considerados coincidentes quando sua diferença
            absoluta não supera 0,005; o ajuste dos limites em MW não muda esse
            critério.

            A comparação não completa meses vazios. Se o Novo Modelo apresentar um
            limite em uma data e patamar sem limite no PMO, o resultado será
            **LIMITE_ADICIONAL_COBRE**, independentemente do valor. Essa regra
            identifica prolongamentos além da vigência exibida pelo NEWAVE.
            """
        )

    c1, c2 = st.columns(2)
    pmo_file = entrada_compartilhada('pmo.dat')
    hydros_file = entrada_compartilhada('system/hydros.json')
    c3, c4 = st.columns(2)
    lines_file = entrada_compartilhada('system/lines.json')
    constraints_file = entrada_compartilhada('constraints/generic_constraints.json')
    bounds_file = entrada_compartilhada('constraints/generic_constraint_bounds.parquet')
    tolerancia = widget(st.number_input, 
        "Tolerância absoluta dos limites (MW)",
        min_value=0.0,
        value=0.5,
        step=0.1,
        format="%.6f",
        key="aba3_tolerancia",
    )
    arquivos = (pmo_file, hydros_file, lines_file, constraints_file, bounds_file)
    if not all(arquivos):
        st.info("Envie os cinco arquivos para iniciar a validação das restrições elétricas.")
        return

    assinatura = tuple(arquivo.getvalue() for arquivo in arquivos) + (float(tolerancia),)
    if widget(st.button, "Executar validação elétrica", type="primary", key="aba3_executar"):
        estado["aba3_assinatura"] = hash(assinatura)
        try:
            estado["aba3_resultado"] = validar_restricoes_eletricas(*assinatura)
            estado.pop("aba3_erro", None)
        except ErroLeitura as exc:
            estado["aba3_erro"] = str(exc)
            estado.pop("aba3_resultado", None)
        except Exception as exc:
            estado["aba3_erro"] = f"Erro inesperado: {exc}"
            estado.pop("aba3_resultado", None)

    if estado.get("aba3_assinatura") != hash(assinatura):
        st.info("Clique em Executar validação elétrica para processar estes arquivos.")
        return
    if "aba3_erro" in estado:
        st.error(estado["aba3_erro"])
        return
    resultado: ResultadoRestricoesEletricas | None = estado.get("aba3_resultado")
    if resultado is None:
        return

    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Restrições", resultado.total_restricoes)
    m2.metric("Coincidentes", resultado.restricoes_coincidentes)
    m3.metric("Limites comparados", resultado.limites_comparados)
    m4.metric("Limites divergentes", resultado.limites_divergentes)
    m5.metric("Limites adicionais", resultado.limites_adicionais_cobre)
    if resultado.aprovada:
        st.success("COINCIDENTE: expressões, vigências e limites correspondem ao PMO.")
    else:
        st.error(
            f"DIVERGENTE: {resultado.restricoes_divergentes} restrição(ões), "
            f"{resultado.limites_divergentes} valor(es) diferente(s), "
            f"{resultado.limites_ausentes_cobre} limite(s) ausente(s) e "
            f"{resultado.limites_adicionais_cobre} limite(s) adicional(is) no Novo Modelo."
        )

    aba_resumo, aba_expressoes, aba_limites, aba_rastreamento = st.tabs(
        ["Resumo", "Expressões", "Limites por período", "Rastreamento"]
    )
    with aba_resumo:
        st.dataframe(resultado.resumo, hide_index=True, use_container_width=True)
        widget(st.download_button, 
            "Baixar resumo (CSV)", _csv(resultado.resumo),
            "restricoes_eletricas_resumo.csv", "text/csv", key="aba3_csv_resumo"
        )
    with aba_expressoes:
        st.dataframe(resultado.expressoes, hide_index=True, use_container_width=True)
        widget(st.download_button, 
            "Baixar expressões (CSV)", _csv(resultado.expressoes),
            "restricoes_eletricas_expressoes.csv", "text/csv", key="aba3_csv_expressoes"
        )
    with aba_limites:
        f1, f2 = st.columns(2)
        codigos = widget(f1.multiselect, 
            "Filtrar restrições",
            sorted(resultado.limites["codigo_restricao"].dropna().unique()),
            key="aba3_filtro_codigo",
        )
        situacoes = widget(f2.multiselect, 
            "Filtrar resultados",
            sorted(resultado.limites["resultado"].dropna().unique()),
            key="aba3_filtro_resultado",
        )
        exibicao = resultado.limites
        if codigos:
            exibicao = exibicao.loc[exibicao["codigo_restricao"].isin(codigos)]
        if situacoes:
            exibicao = exibicao.loc[exibicao["resultado"].isin(situacoes)]
        st.dataframe(exibicao, hide_index=True, use_container_width=True)
        widget(st.download_button, 
            "Baixar limites completos (CSV)", _csv(resultado.limites),
            "restricoes_eletricas_limites.csv", "text/csv", key="aba3_csv_limites"
        )
    with aba_rastreamento:
        st.dataframe(resultado.termos, hide_index=True, use_container_width=True)
        widget(st.download_button, 
            "Baixar rastreamento (CSV)", _csv(resultado.termos),
            "restricoes_eletricas_rastreamento.csv", "text/csv", key="aba3_csv_termos"
        )
