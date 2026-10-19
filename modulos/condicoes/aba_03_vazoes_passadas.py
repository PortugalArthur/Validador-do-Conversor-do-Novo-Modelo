"""Aba 3 — vazões passadas por posto NEWAVE × observações Novo Modelo."""

from __future__ import annotations

from app_unificada.integracao import entrada_compartilhada, arquivos_compartilhados, estado, widget
import hashlib
import json
import math
import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from io import StringIO
from typing import Any

import pandas as pd


STATUS_CONSIDERADOS = {"EX", "EE", "NE"}
STATUS_VALIDOS = STATUS_CONSIDERADOS | {"NC"}
RE_CONFIGURACAO = re.compile(
    r"^\s*(?P<codigo>\d+)\s+"
    r"(?P<nome>.+?)\s+"
    r"(?P<posto>\d+)\s+"
    r"(?P<jusante>\d+)\s+"
    r"(?P<ree>\S+)\s+"
    r"(?P<volume_inicial>[+-]?\d+(?:\.\d+)?)\s+"
    r"(?P<status>EX|EE|NE|NC)\s+"
    r"(?P<altera>SIM|NAO)\s+"
    r"(?P<inicio_historico>\d{4})\s+"
    r"(?P<fim_historico>\d{4})\s+"
    r"(?P<tec>\d+)\s*$"
)
RE_TOTAL_USINAS = re.compile(r"TOTAL\s+DE\s+USINAS\s+(?P<total>\d+)")
RE_PLANEJAMENTO = re.compile(
    r"MESPLAN\s*=\s*(?P<mes>\d{1,2})\s+ANOPLAN\s*=\s*(?P<ano>\d{4})",
    re.IGNORECASE,
)

CONFORME = "CONFORME"
DIVERGENTE = "DIVERGENTE"
AUSENTE_COBRE = "OBSERVAÇÃO AUSENTE NO Novo Modelo"
USINA_NAO_MAPEADA = "USINA NÃO MAPEADA NO PMO"
MAPEAMENTO_AMBIGUO = "MAPEAMENTO AMBÍGUO NO PMO"
POSTO_AUSENTE = "POSTO AUSENTE NO VAZPAST"
MONTANTE_INVALIDO = "MONTANTE SEM POSTO/Vazão"


class ErroLeitura(ValueError):
    """Erro de entrada apresentado de forma amigável na interface."""


@dataclass(frozen=True)
class ResultadoValidacao:
    comparacao: pd.DataFrame
    resumo_usinas: pd.DataFrame
    vazoes_naturais: pd.DataFrame
    mapeamento: pd.DataFrame
    observacoes_extras: pd.DataFrame
    postos_nao_utilizados: pd.DataFrame
    total_usinas: int
    total_postos_vazpast: int
    total_postos_utilizados: int
    total_registros_esperados: int
    total_comparados: int
    total_conformes: int
    total_divergentes: int
    total_ausentes: int
    total_problemas_estruturais: int
    total_extras: int
    total_incrementais_negativas: int
    tolerancia_m3s: float
    maior_diferenca_m3s: float | None
    mes_planejamento: int
    ano_planejamento: int
    aprovada: bool


def decodificar_texto(conteudo: bytes, nome: str) -> str:
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return conteudo.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ErroLeitura(f"Não foi possível identificar a codificação de {nome}.")


def normalizar_nome(valor: Any) -> str:
    texto = unicodedata.normalize("NFKD", str(valor).strip().upper())
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    texto = re.sub(r"[^A-Z0-9]+", " ", texto)
    return " ".join(texto.split())


def _eh_ficticia(nome: str) -> bool:
    normalizado = normalizar_nome(nome)
    return normalizado == "FICT" or normalizado.startswith("FICT ")


def _numero_finito(valor: Any, contexto: str) -> float:
    if isinstance(valor, bool):
        raise ErroLeitura(f"{contexto} deve ser numérico.")
    try:
        numero = float(valor)
    except (TypeError, ValueError) as exc:
        raise ErroLeitura(f"{contexto} deve ser numérico.") from exc
    if not math.isfinite(numero):
        raise ErroLeitura(f"{contexto} deve ser finito.")
    return numero


def _inteiro(valor: Any, contexto: str) -> int:
    numero = _numero_finito(valor, contexto)
    if not numero.is_integer():
        raise ErroLeitura(f"{contexto} deve ser inteiro.")
    return int(numero)


def _carregar_json(conteudo: bytes, nome: str) -> dict[str, Any]:
    try:
        dados = json.loads(conteudo.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ErroLeitura(f"Não foi possível ler {nome}: {exc}") from exc
    if not isinstance(dados, dict):
        raise ErroLeitura(f"{nome} deve possuir um objeto JSON na raiz.")
    return dados


def adicionar_meses(data: date, quantidade: int) -> date:
    indice = data.year * 12 + data.month - 1 + quantidade
    return date(indice // 12, indice % 12 + 1, 1)


def ler_configuracao_pmo(conteudo: bytes) -> pd.DataFrame:
    """Lê código, nome e posto da configuração hidráulica efetiva do PMO."""
    linhas = decodificar_texto(conteudo, "pmo.dat").splitlines()
    dentro = False
    registros: list[dict[str, Any]] = []
    total_declarado: int | None = None
    for linha in linhas:
        if (
            "NUM" in linha
            and "NOME" in linha
            and "POSTO" in linha
            and "JUSANTE" in linha
        ):
            dentro = True
            continue
        if not dentro:
            continue
        total_match = RE_TOTAL_USINAS.search(linha)
        if total_match:
            total_declarado = int(total_match.group("total"))
            break
        match = RE_CONFIGURACAO.match(linha)
        if match is None:
            continue
        item = match.groupdict()
        registros.append(
            {
                "codigo_newave": int(item["codigo"]),
                "nome_newave": item["nome"].strip(),
                "posto": int(item["posto"]),
                "codigo_jusante": int(item["jusante"]),
                "status_newave": item["status"],
            }
        )
    if not registros:
        raise ErroLeitura(
            "Não foi encontrada a tabela de configuração hidráulica no pmo.dat."
        )
    if total_declarado is None:
        raise ErroLeitura(
            "A configuração hidráulica foi localizada, mas o TOTAL DE USINAS não foi encontrado."
        )
    tabela = pd.DataFrame(registros)
    if len(tabela) != total_declarado:
        raise ErroLeitura(
            f"O PMO declara {total_declarado} usinas, mas foram lidas {len(tabela)}."
        )
    if tabela["codigo_newave"].duplicated().any():
        raise ErroLeitura("O PMO possui códigos hidráulicos repetidos.")
    if not set(tabela["status_newave"]).issubset(STATUS_VALIDOS):
        raise ErroLeitura("O PMO possui status hidráulicos desconhecidos.")
    return tabela


def ler_vazpast(conteudo: bytes) -> tuple[pd.DataFrame, int, int]:
    """Lê vazões naturais por posto/mês e atribui data e lag."""
    linhas = decodificar_texto(conteudo, "VAZPAST.DAT").splitlines()
    if len(linhas) < 4:
        raise ErroLeitura("VAZPAST.DAT não possui os três cabeçalhos obrigatórios.")
    planejamento = next((RE_PLANEJAMENTO.search(l) for l in linhas[:5] if RE_PLANEJAMENTO.search(l)), None)
    if planejamento is None:
        raise ErroLeitura("MESPLAN e ANOPLAN não foram encontrados no VAZPAST.DAT.")
    mes_plan = int(planejamento.group("mes"))
    ano_plan = int(planejamento.group("ano"))
    if not 1 <= mes_plan <= 12:
        raise ErroLeitura(f"MESPLAN inválido no VAZPAST.DAT: {mes_plan}.")

    registros: list[dict[str, Any]] = []
    postos_vistos: set[int] = set()
    for numero_linha, linha in enumerate(linhas[3:], start=4):
        if not linha.strip():
            continue
        campo_posto = linha[2:5].strip() if len(linha) >= 5 else ""
        if not campo_posto.isdigit():
            raise ErroLeitura(
                f"VAZPAST.DAT, linha {numero_linha}: número do posto inválido."
            )
        posto = int(campo_posto)
        if posto in postos_vistos:
            raise ErroLeitura(f"VAZPAST.DAT possui o posto repetido {posto}.")
        postos_vistos.add(posto)
        nome_informativo = linha[6:17].strip() if len(linha) >= 17 else ""
        tokens = linha[18:].split() if len(linha) > 18 else []
        if len(tokens) != 12:
            raise ErroLeitura(
                f"VAZPAST.DAT, posto {posto}: eram esperadas 12 vazões mensais, "
                f"mas foram encontradas {len(tokens)}."
            )
        for mes, token in enumerate(tokens, start=1):
            valor = _numero_finito(
                token.replace(",", "."),
                f"VAZPAST.DAT, posto {posto}, mês {mes}",
            )
            ano = ano_plan if mes < mes_plan else ano_plan - 1
            inicio = date(ano, mes, 1)
            fim = adicionar_meses(inicio, 1)
            lag = ((mes_plan - mes - 1) % 12) + 1
            registros.append(
                {
                    "posto": posto,
                    "nome_informativo_vazpast": nome_informativo or None,
                    "mes_calendario": mes,
                    "lag": lag,
                    "start_date": inicio.isoformat(),
                    "end_date": fim.isoformat(),
                    "vazao_natural_m3s": valor,
                }
            )
    if not registros:
        raise ErroLeitura("Nenhum posto foi lido do VAZPAST.DAT.")
    return pd.DataFrame(registros), mes_plan, ano_plan


def ler_hydros(conteudo: bytes) -> dict[int, dict[str, Any]]:
    dados = _carregar_json(conteudo, "hydros.json")
    registros = dados.get("hydros")
    if not isinstance(registros, list) or not registros:
        raise ErroLeitura("hydros.json não possui uma lista não vazia em 'hydros'.")
    por_id: dict[int, dict[str, Any]] = {}
    for posicao, registro in enumerate(registros, start=1):
        if not isinstance(registro, dict):
            raise ErroLeitura(f"Registro {posicao} inválido em hydros.json.")
        hydro_id = _inteiro(registro.get("id"), f"hydros.json, registro {posicao}, id")
        nome = registro.get("name")
        if not isinstance(nome, str) or not nome.strip():
            raise ErroLeitura(f"Nome ausente no registro {posicao} de hydros.json.")
        if hydro_id in por_id:
            raise ErroLeitura(f"hydros.json possui o hydro_id repetido {hydro_id}.")
        jusante = registro.get("downstream_id")
        if jusante is not None:
            jusante = _inteiro(jusante, f"hydros.json, hydro_id {hydro_id}, downstream_id")
        por_id[hydro_id] = {**registro, "id": hydro_id, "downstream_id": jusante}
    invalidos = sorted(
        {
            int(h["downstream_id"])
            for h in por_id.values()
            if h["downstream_id"] is not None and h["downstream_id"] not in por_id
        }
    )
    if invalidos:
        raise ErroLeitura(
            "hydros.json referencia downstream_id inexistente(s): "
            + ", ".join(map(str, invalidos))
            + "."
        )
    return por_id


def ler_observacoes_recentes(
    conteudo: bytes,
) -> dict[tuple[int, str, str], float]:
    dados = _carregar_json(conteudo, "initial_conditions.json")
    registros = dados.get("recent_observations")
    if not isinstance(registros, list):
        raise ErroLeitura(
            "initial_conditions.json: 'recent_observations' deve ser uma lista."
        )
    resultado: dict[tuple[int, str, str], float] = {}
    for posicao, registro in enumerate(registros, start=1):
        if not isinstance(registro, dict):
            raise ErroLeitura(
                f"initial_conditions.json, recent_observations, registro {posicao}: item inválido."
            )
        hydro_id = _inteiro(
            registro.get("hydro_id"),
            f"initial_conditions.json, observação {posicao}, hydro_id",
        )
        try:
            inicio = date.fromisoformat(str(registro.get("start_date")))
            fim = date.fromisoformat(str(registro.get("end_date")))
        except ValueError as exc:
            raise ErroLeitura(
                f"initial_conditions.json, observação {posicao}: data inválida."
            ) from exc
        if fim <= inicio:
            raise ErroLeitura(
                f"initial_conditions.json, observação {posicao}: end_date deve ser posterior."
            )
        valor = _numero_finito(
            registro.get("value_m3s"),
            f"initial_conditions.json, observação {posicao}, value_m3s",
        )
        chave = (hydro_id, inicio.isoformat(), fim.isoformat())
        if chave in resultado:
            raise ErroLeitura(
                "initial_conditions.json possui observação recente repetida para "
                f"hydro_id {hydro_id}, {inicio} a {fim}."
            )
        resultado[chave] = valor
    return resultado


def _construir_mapeamento(
    configuracao: pd.DataFrame,
    hydros: dict[int, dict[str, Any]],
) -> pd.DataFrame:
    consideradas = configuracao[
        configuracao["status_newave"].isin(STATUS_CONSIDERADOS)
        & ~configuracao["nome_newave"].map(_eh_ficticia)
    ].copy()
    ids_por_nome: dict[str, list[int]] = {}
    por_indice = consideradas.reset_index(drop=True)
    for indice, registro in por_indice.iterrows():
        ids_por_nome.setdefault(normalizar_nome(registro["nome_newave"]), []).append(indice)

    montantes_por_id: dict[int, list[int]] = {ident: [] for ident in hydros}
    for upstream_id, hydro in hydros.items():
        downstream_id = hydro["downstream_id"]
        if downstream_id is not None:
            montantes_por_id[downstream_id].append(upstream_id)

    linhas: list[dict[str, Any]] = []
    for hydro_id, hydro in sorted(hydros.items()):
        candidatos = ids_por_nome.get(normalizar_nome(hydro["name"]), [])
        base = {
            "hydro_id": hydro_id,
            "nome_cobre": hydro["name"],
            "downstream_id": hydro["downstream_id"],
            "codigo_newave": None,
            "nome_newave": None,
            "posto": None,
            "status_newave": None,
            "montantes_hydro_id": ", ".join(map(str, montantes_por_id[hydro_id])) or None,
            "montantes_nome": ", ".join(hydros[i]["name"] for i in montantes_por_id[hydro_id]) or None,
            "resultado_mapeamento": None,
        }
        if not candidatos:
            base["resultado_mapeamento"] = USINA_NAO_MAPEADA
        elif len(candidatos) > 1:
            base["resultado_mapeamento"] = MAPEAMENTO_AMBIGUO
        else:
            pmo = por_indice.loc[candidatos[0]]
            base.update(
                {
                    "codigo_newave": int(pmo["codigo_newave"]),
                    "nome_newave": pmo["nome_newave"],
                    "posto": int(pmo["posto"]),
                    "status_newave": pmo["status_newave"],
                    "resultado_mapeamento": "MAPEADA",
                }
            )
        linhas.append(base)
    tabela = pd.DataFrame(linhas)
    for coluna in ("hydro_id", "downstream_id", "codigo_newave", "posto"):
        tabela[coluna] = tabela[coluna].astype("Int64")
    return tabela


def validar_vazoes_passadas(
    vazpast_bytes: bytes,
    pmo_bytes: bytes,
    initial_conditions_bytes: bytes,
    hydros_bytes: bytes,
    tolerancia_m3s: float,
) -> ResultadoValidacao:
    """Reconstrói vazões incrementais e compara as janelas datadas do Novo Modelo."""
    tolerancia = _numero_finito(tolerancia_m3s, "A tolerância")
    if tolerancia < 0:
        raise ErroLeitura("A tolerância não pode ser negativa.")

    configuracao = ler_configuracao_pmo(pmo_bytes)
    vazoes_naturais, mes_plan, ano_plan = ler_vazpast(vazpast_bytes)
    hydros = ler_hydros(hydros_bytes)
    observacoes = ler_observacoes_recentes(initial_conditions_bytes)
    mapeamento = _construir_mapeamento(configuracao, hydros)

    mapa_por_id = mapeamento.set_index("hydro_id").to_dict("index")
    vazao_por_chave = {
        (int(r.posto), int(r.mes_calendario)): float(r.vazao_natural_m3s)
        for r in vazoes_naturais.itertuples()
    }
    montantes_por_id: dict[int, list[int]] = {ident: [] for ident in hydros}
    for upstream_id, hydro in hydros.items():
        downstream_id = hydro["downstream_id"]
        if downstream_id is not None:
            montantes_por_id[downstream_id].append(upstream_id)

    linhas: list[dict[str, Any]] = []
    chaves_esperadas: set[tuple[int, str, str]] = set()
    for hydro_id, hydro in sorted(hydros.items()):
        mapa = mapa_por_id[hydro_id]
        for mes in range(1, 13):
            ano = ano_plan if mes < mes_plan else ano_plan - 1
            inicio = date(ano, mes, 1)
            fim = adicionar_meses(inicio, 1)
            lag = ((mes_plan - mes - 1) % 12) + 1
            chave_obs = (hydro_id, inicio.isoformat(), fim.isoformat())
            chaves_esperadas.add(chave_obs)
            linha: dict[str, Any] = {
                "hydro_id": hydro_id,
                "nome_cobre": hydro["name"],
                "codigo_newave": mapa["codigo_newave"],
                "posto": mapa["posto"],
                "mes_calendario": mes,
                "lag": lag,
                "start_date": inicio.isoformat(),
                "end_date": fim.isoformat(),
                "vazao_natural_posto_m3s": None,
                "soma_vazoes_naturais_montante_m3s": None,
                "vazao_incremental_esperada_m3s": None,
                "vazao_incremental_cobre_m3s": observacoes.get(chave_obs),
                "diferenca_m3s": None,
                "diferenca_absoluta_m3s": None,
                "tolerancia_m3s": tolerancia,
                "montantes": mapa["montantes_nome"],
                "resultado": None,
                "observacao": None,
            }
            if mapa["resultado_mapeamento"] != "MAPEADA":
                linha["resultado"] = mapa["resultado_mapeamento"]
                linha["observacao"] = "Não foi possível obter o posto da usina no PMO."
                linhas.append(linha)
                continue

            posto = int(mapa["posto"])
            chave_natural = (posto, mes)
            if chave_natural not in vazao_por_chave:
                linha["resultado"] = POSTO_AUSENTE
                linha["observacao"] = f"Posto {posto} não encontrado no VAZPAST.DAT."
                linhas.append(linha)
                continue
            natural = vazao_por_chave[chave_natural]
            linha["vazao_natural_posto_m3s"] = natural

            soma_montantes = 0.0
            erros_montantes: list[str] = []
            for upstream_id in montantes_por_id[hydro_id]:
                mapa_upstream = mapa_por_id[upstream_id]
                if mapa_upstream["resultado_mapeamento"] != "MAPEADA":
                    erros_montantes.append(hydros[upstream_id]["name"])
                    continue
                posto_upstream = int(mapa_upstream["posto"])
                chave_upstream = (posto_upstream, mes)
                if chave_upstream not in vazao_por_chave:
                    erros_montantes.append(
                        f"{hydros[upstream_id]['name']} (posto {posto_upstream})"
                    )
                    continue
                soma_montantes += vazao_por_chave[chave_upstream]
            linha["soma_vazoes_naturais_montante_m3s"] = soma_montantes
            if erros_montantes:
                linha["resultado"] = MONTANTE_INVALIDO
                linha["observacao"] = (
                    "Não foi possível obter a vazão natural de montante: "
                    + ", ".join(erros_montantes)
                    + "."
                )
                linhas.append(linha)
                continue

            esperado = natural - soma_montantes
            linha["vazao_incremental_esperada_m3s"] = esperado
            if chave_obs not in observacoes:
                linha["resultado"] = AUSENTE_COBRE
                linha["observacao"] = "Janela esperada ausente em recent_observations."
                linhas.append(linha)
                continue
            cobre = observacoes[chave_obs]
            diferenca = cobre - esperado
            diferenca_absoluta = abs(diferenca)
            linha["diferenca_m3s"] = diferenca
            linha["diferenca_absoluta_m3s"] = diferenca_absoluta
            if diferenca_absoluta <= tolerancia:
                linha["resultado"] = CONFORME
                linha["observacao"] = "Diferença dentro da tolerância escolhida."
            else:
                linha["resultado"] = DIVERGENTE
                linha["observacao"] = "Diferença superior à tolerância escolhida."
            linhas.append(linha)

    comparacao = pd.DataFrame(linhas)
    for coluna in ("hydro_id", "codigo_newave", "posto"):
        comparacao[coluna] = comparacao[coluna].astype("Int64")

    extras: list[dict[str, Any]] = []
    for chave in sorted(set(observacoes) - chaves_esperadas):
        hydro_id, inicio, fim = chave
        extras.append(
            {
                "hydro_id": hydro_id,
                "nome_cobre": hydros.get(hydro_id, {}).get("name"),
                "start_date": inicio,
                "end_date": fim,
                "value_m3s": observacoes[chave],
                "diagnostico": (
                    "hydro_id inexistente em hydros.json"
                    if hydro_id not in hydros
                    else "intervalo fora dos 12 meses esperados pelo VAZPAST.DAT"
                ),
            }
        )
    observacoes_extras = pd.DataFrame(
        extras,
        columns=["hydro_id", "nome_cobre", "start_date", "end_date", "value_m3s", "diagnostico"],
    )

    postos_utilizados = set(
        int(v) for v in mapeamento.loc[mapeamento["resultado_mapeamento"] == "MAPEADA", "posto"].dropna()
    )
    postos_nao_utilizados = (
        vazoes_naturais[~vazoes_naturais["posto"].isin(postos_utilizados)]
        .groupby("posto", as_index=False)
        .agg(nome_informativo_vazpast=("nome_informativo_vazpast", "first"))
    )
    postos_nao_utilizados["observacao"] = (
        "Posto exigido pela configuração NEWAVE, sem usina correspondente em hydros.json."
    )

    resumo: list[dict[str, Any]] = []
    for (hydro_id, nome), grupo in comparacao.groupby(["hydro_id", "nome_cobre"], sort=True):
        diferencas = grupo["diferenca_absoluta_m3s"].dropna()
        resumo.append(
            {
                "hydro_id": hydro_id,
                "nome_cobre": nome,
                "posto": grupo["posto"].iloc[0],
                "meses_esperados": len(grupo),
                "meses_comparados": int(grupo["resultado"].isin({CONFORME, DIVERGENTE}).sum()),
                "conformes": int((grupo["resultado"] == CONFORME).sum()),
                "divergentes": int((grupo["resultado"] == DIVERGENTE).sum()),
                "problemas": int(
                    (~grupo["resultado"].isin({CONFORME, DIVERGENTE})).sum()
                ),
                "maior_diferenca_absoluta_m3s": float(diferencas.max()) if not diferencas.empty else None,
                "resultado": CONFORME if (grupo["resultado"] == CONFORME).all() else "VERIFICAR",
            }
        )
    resumo_usinas = pd.DataFrame(resumo)
    for coluna in ("hydro_id", "posto"):
        resumo_usinas[coluna] = resumo_usinas[coluna].astype("Int64")

    total_conformes = int((comparacao["resultado"] == CONFORME).sum())
    total_divergentes = int((comparacao["resultado"] == DIVERGENTE).sum())
    total_ausentes = int((comparacao["resultado"] == AUSENTE_COBRE).sum())
    estruturais = {
        USINA_NAO_MAPEADA,
        MAPEAMENTO_AMBIGUO,
        POSTO_AUSENTE,
        MONTANTE_INVALIDO,
    }
    total_estruturais = int(comparacao["resultado"].isin(estruturais).sum())
    diferencas_validas = comparacao["diferenca_absoluta_m3s"].dropna()
    maior_diferenca = (
        float(diferencas_validas.max()) if not diferencas_validas.empty else None
    )
    total_extras = len(observacoes_extras)
    aprovada = (
        total_conformes == len(comparacao)
        and len(comparacao) > 0
        and total_extras == 0
    )

    return ResultadoValidacao(
        comparacao=comparacao,
        resumo_usinas=resumo_usinas,
        vazoes_naturais=vazoes_naturais,
        mapeamento=mapeamento,
        observacoes_extras=observacoes_extras,
        postos_nao_utilizados=postos_nao_utilizados,
        total_usinas=len(hydros),
        total_postos_vazpast=int(vazoes_naturais["posto"].nunique()),
        total_postos_utilizados=len(postos_utilizados),
        total_registros_esperados=len(comparacao),
        total_comparados=total_conformes + total_divergentes,
        total_conformes=total_conformes,
        total_divergentes=total_divergentes,
        total_ausentes=total_ausentes,
        total_problemas_estruturais=total_estruturais,
        total_extras=total_extras,
        total_incrementais_negativas=int(
            (comparacao["vazao_incremental_esperada_m3s"] < 0).sum()
        ),
        tolerancia_m3s=tolerancia,
        maior_diferenca_m3s=maior_diferenca,
        mes_planejamento=mes_plan,
        ano_planejamento=ano_plan,
        aprovada=aprovada,
    )


def gerar_csv(tabela: pd.DataFrame) -> bytes:
    buffer = StringIO()
    tabela.to_csv(buffer, index=False, sep=";", decimal=",")
    return buffer.getvalue().encode("utf-8-sig")


def mostrar_aba() -> None:
    from app_unificada.apresentacao import st

    st.subheader("Vazões passadas — VAZPAST.DAT × recent_observations")
    st.markdown(
        "Esta aba verifica se as vazões naturais mensais por posto do "
        "`VAZPAST.DAT` foram convertidas corretamente em vazões incrementais "
        "por `hydro_id` no campo `recent_observations` do "
        "`initial_conditions.json`."
    )

    with st.expander("Como a comparação é executada"):
        st.markdown(
            """
O `VAZPAST.DAT` mantém as colunas no calendário de janeiro a dezembro. O
`MESPLAN` e o `ANOPLAN` determinam o ano e o LAG de cada coluna: o mês
imediatamente anterior ao início do estudo é o **LAG 1**.

Cada linha é identificada pelo **posto**, não pelo código da usina. O `pmo.dat`
relaciona usina e posto; o `hydros.json` fornece o `hydro_id` e a cascata. Para
cada usina e mês, calcula-se:

```text
vazão incremental esperada = vazão natural no posto da usina
                           − Σ vazões naturais nos postos das usinas
                               imediatamente a montante
```

A vazão incremental esperada é comparada diretamente com `value_m3s` na mesma
janela `start_date`/`end_date`. Valores incrementais negativos são aceitos: eles
podem representar um trecho com perda de água e não constituem erro por si só.
            """
        )

    c1, c2, c3, c4 = st.columns(4)
    with c1:
        arquivo_vazpast = entrada_compartilhada('VAZPAST.DAT')
    with c2:
        arquivo_pmo = entrada_compartilhada('pmo.dat')
    with c3:
        arquivo_initial = entrada_compartilhada('initial_conditions.json')
    with c4:
        arquivo_hydros = entrada_compartilhada('system/hydros.json')

    tolerancia = widget(st.number_input, 
        "Tolerância absoluta (m³/s)",
        min_value=0.0,
        value=0.01,
        step=0.01,
        format="%.6f",
        help="Maior diferença absoluta aceita entre a vazão incremental calculada e o Novo Modelo.",
        key="aba03_tolerancia",
    )

    arquivos = (arquivo_vazpast, arquivo_pmo, arquivo_initial, arquivo_hydros)
    if any(arquivo is None for arquivo in arquivos):
        st.info("Envie os quatro arquivos para iniciar a validação.")
        return

    assert arquivo_vazpast and arquivo_pmo and arquivo_initial and arquivo_hydros
    conteudos = (
        arquivo_vazpast.getvalue(),
        arquivo_pmo.getvalue(),
        arquivo_initial.getvalue(),
        arquivo_hydros.getvalue(),
    )
    hash_arquivos = hashlib.sha256()
    for marcador, conteudo in zip(
        (b"VAZPAST", b"PMO", b"INITIAL", b"HYDROS"), conteudos, strict=True
    ):
        hash_arquivos.update(marcador)
        hash_arquivos.update(b"\0")
        hash_arquivos.update(conteudo)
    hash_arquivos.update(f"{float(tolerancia):.17g}".encode("ascii"))
    assinatura = hash_arquivos.hexdigest()
    chave_cache = "aba03_vazpast_resultado_cache"

    executar = widget(st.button, "Executar validação", type="primary", key="aba03_executar")
    if executar:
        try:
            with st.spinner("Reconstruindo e comparando as vazões incrementais..."):
                calculado = validar_vazoes_passadas(
                    *conteudos, tolerancia_m3s=float(tolerancia)
                )
            estado[chave_cache] = {
                "assinatura": assinatura,
                "resultado": calculado,
            }
        except ErroLeitura as exc:
            estado.pop(chave_cache, None)
            st.error(f"Não foi possível executar a validação: {exc}")
            return
        except Exception as exc:
            estado.pop(chave_cache, None)
            st.error(f"Ocorreu um erro inesperado durante a validação: {exc}")
            return

    cache = estado.get(chave_cache)
    if not cache or cache.get("assinatura") != assinatura:
        st.info("Clique em Executar validação para comparar os arquivos enviados.")
        return
    resultado: ResultadoValidacao = cache["resultado"]

    st.caption(
        f"Planejamento identificado no VAZPAST.DAT: {resultado.mes_planejamento:02d}/"
        f"{resultado.ano_planejamento}."
    )
    metricas = st.columns(8)
    metricas[0].metric("Usinas Novo Modelo", resultado.total_usinas)
    metricas[1].metric("Postos no VAZPAST", resultado.total_postos_vazpast)
    metricas[2].metric("Registros esperados", resultado.total_registros_esperados)
    metricas[3].metric("Comparados", resultado.total_comparados)
    metricas[4].metric("Conformes", resultado.total_conformes)
    metricas[5].metric("Divergentes", resultado.total_divergentes)
    metricas[6].metric("Ausentes", resultado.total_ausentes)
    metricas[7].metric("Extras no Novo Modelo", resultado.total_extras)

    if resultado.aprovada:
        st.success(
            "Validação aprovada: todas as vazões incrementais estão dentro da "
            f"tolerância de {resultado.tolerancia_m3s:.6f} m³/s."
        )
    else:
        st.error(
            "Validação reprovada: há divergências, observações ausentes/extras ou "
            "problemas no mapeamento de usinas e postos."
        )
    if resultado.maior_diferenca_m3s is not None:
        st.caption(
            "Maior diferença absoluta entre os registros comparados: "
            f"{resultado.maior_diferenca_m3s:.12g} m³/s."
        )
    if resultado.total_incrementais_negativas:
        st.info(
            f"Foram calculadas {resultado.total_incrementais_negativas} vazões "
            "incrementais negativas. Elas permanecem válidas e foram comparadas normalmente."
        )
    if resultado.total_problemas_estruturais:
        st.error(
            f"Foram encontrados {resultado.total_problemas_estruturais} registros "
            "com problemas estruturais de mapeamento ou posto."
        )

    aba_comparacao, aba_resumo, aba_naturais, aba_mapeamento = st.tabs(
        [
            "Comparação por usina e mês",
            "Resumo por usina",
            "Vazões naturais por posto",
            "Mapeamento e diagnóstico",
        ]
    )
    with aba_comparacao:
        f1, f2 = st.columns(2)
        with f1:
            filtro = widget(st.selectbox, 
                "Mostrar",
                ["Somente problemas", "Todos os registros", "Somente conformes", "Somente divergentes"],
                key="aba03_filtro_resultado",
            )
        with f2:
            nomes = ["Todas"] + sorted(resultado.comparacao["nome_cobre"].unique().tolist())
            usina = widget(st.selectbox, "Usina", nomes, key="aba03_filtro_usina")
        exibicao = resultado.comparacao
        if filtro == "Somente problemas":
            exibicao = exibicao[exibicao["resultado"] != CONFORME]
        elif filtro == "Somente conformes":
            exibicao = exibicao[exibicao["resultado"] == CONFORME]
        elif filtro == "Somente divergentes":
            exibicao = exibicao[exibicao["resultado"] == DIVERGENTE]
        if usina != "Todas":
            exibicao = exibicao[exibicao["nome_cobre"] == usina]
        st.dataframe(
            exibicao,
            hide_index=True,
            use_container_width=True,
            column_config={
                "vazao_natural_posto_m3s": st.column_config.NumberColumn(format="%.6f"),
                "soma_vazoes_naturais_montante_m3s": st.column_config.NumberColumn(format="%.6f"),
                "vazao_incremental_esperada_m3s": st.column_config.NumberColumn(format="%.6f"),
                "vazao_incremental_cobre_m3s": st.column_config.NumberColumn(format="%.6f"),
                "diferenca_m3s": st.column_config.NumberColumn(format="%.9f"),
                "diferenca_absoluta_m3s": st.column_config.NumberColumn(format="%.9f"),
            },
        )

    with aba_resumo:
        st.dataframe(resultado.resumo_usinas, hide_index=True, use_container_width=True)

    with aba_naturais:
        st.caption(
            "Leitura direta do VAZPAST.DAT. Os meses foram associados aos anos e "
            "lags usando MESPLAN e ANOPLAN."
        )
        st.dataframe(resultado.vazoes_naturais, hide_index=True, use_container_width=True)

    with aba_mapeamento:
        st.markdown("##### Usina Novo Modelo × código NEWAVE × posto")
        st.dataframe(resultado.mapeamento, hide_index=True, use_container_width=True)
        st.markdown("##### Observações extras no Novo Modelo")
        if resultado.observacoes_extras.empty:
            st.success("Nenhuma observação extra foi encontrada.")
        else:
            st.dataframe(
                resultado.observacoes_extras, hide_index=True, use_container_width=True
            )
        st.markdown("##### Postos do VAZPAST sem usina no Novo Modelo")
        st.caption(
            "Estes postos fazem parte da configuração hidrológica do NEWAVE e não "
            "são erros de conversão por si só."
        )
        st.dataframe(
            resultado.postos_nao_utilizados, hide_index=True, use_container_width=True
        )

    st.markdown("#### Exportações")
    d1, d2, d3 = st.columns(3)
    with d1:
        widget(st.download_button, 
            "Baixar comparação completa",
            data=gerar_csv(resultado.comparacao),
            file_name="validacao_vazoes_passadas.csv",
            mime="text/csv",
            use_container_width=True,
        )
    with d2:
        widget(st.download_button, 
            "Baixar resumo por usina",
            data=gerar_csv(resultado.resumo_usinas),
            file_name="resumo_vazoes_passadas_por_usina.csv",
            mime="text/csv",
            use_container_width=True,
        )
    with d3:
        problemas = resultado.comparacao[resultado.comparacao["resultado"] != CONFORME]
        widget(st.download_button, 
            "Baixar somente problemas",
            data=gerar_csv(problemas),
            file_name="problemas_vazoes_passadas.csv",
            mime="text/csv",
            use_container_width=True,
        )
