"""Aba 1 — capacidades de intercâmbio entre subsistemas.

Lê os valores finais impressos no pmo.dat e os compara com os limites
efetivos do Novo Modelo, reconstruídos a partir de buses.json, lines.json e
line_bounds.parquet.

Também verifica a consistência do pós-estudo com as bases e os fatores
mensais reconstruídos do último ano de estudo do próprio Novo Modelo.
"""

from __future__ import annotations

from app_unificada.integracao import entrada_compartilhada, arquivos_compartilhados, estado, widget
import json
import math
import re
import unicodedata
from dataclasses import dataclass
from io import BytesIO
from typing import Any, BinaryIO

import pandas as pd

from .pos_estudo import ResultadoPosEstudo, validar_pos_estudo

TITULO_SECAO = "CAPACIDADES DE INTERCAMBIO ENTRE OS SUBSISTEMAS"
FIM_SECAO = "DADOS DE CARGA ADICIONAL DE ENERGIA"
EPSILON_NUMERICO = 1e-9
VERSAO_METODOLOGIA = "intercambios_pos_estudo_v2"

RE_CABECALHO = re.compile(
    r"SISTEMA\s+(?P<sistema_a>\d+)\s*:\s*(?P<nome_a>.*?)\s+"
    r"SISTEMA\s+(?P<sistema_b>\d+)\s*:\s*(?P<nome_b>.*?)\s+"
    r"PATAMAR\s*:\s*(?P<patamar>\d+)",
    re.IGNORECASE,
)
RE_DADOS = re.compile(
    r"^\s*(?:(?P<ano>\d{4})\s+)?"
    r"(?P<origem>\d+)\s*->\s*(?P<destino>\d+)\s+"
    r"(?P<valores>.+?)\s*$"
)
RE_MES_INICIAL = re.compile(
    r"MES INICIAL DO PERIODO DE ESTUDO\s+(?P<mes>\d{1,2})",
    re.IGNORECASE,
)
RE_ANO_INICIAL = re.compile(
    r"ANO INICIAL DO PERIODO DE ESTUDO\s+(?P<ano>\d{4})",
    re.IGNORECASE,
)
RE_NUM_ANOS_ESTUDO = re.compile(
    r"NUMERO DE ANOS DO HORIZONTE DE ESTUDO\s+(?P<anos>\d+)",
    re.IGNORECASE,
)
RE_NUM_ANOS_POS = re.compile(
    r"NUMERO DE ANOS QUE SUCEDEM O HORIZONTE DE ESTUDO\s+(?P<anos>\d+)",
    re.IGNORECASE,
)


class ErroLeitura(ValueError):
    """Erro de estrutura ou conteúdo em um arquivo de entrada."""


@dataclass(frozen=True)
class HorizontePmo:
    inicio_estudo: pd.Timestamp
    fim_estudo: pd.Timestamp
    meses_estudo: int
    meses_pos: int
    total_estagios: int
    fim_horizonte: pd.Timestamp


@dataclass(frozen=True)
class ResultadoValidacao:
    tabela: pd.DataFrame
    de_para_buses: pd.DataFrame
    de_para_lines: pd.DataFrame
    total: int
    iguais: int
    divergentes: int
    nao_comparados: int
    tolerancia_mw: float
    aprovada: bool
    pos_estudo: ResultadoPosEstudo | None = None

    @property
    def aprovada_integral(self):
        """Mantém `aprovada` para o estudo e explicita o resultado combinado."""
        return (self.aprovada and self.pos_estudo is not None
                and (not self.pos_estudo.aplicavel or self.pos_estudo.aprovada))


def _conteudo_bytes(fonte: bytes | BinaryIO) -> bytes:
    if isinstance(fonte, bytes):
        return fonte
    if hasattr(fonte, "seek"):
        fonte.seek(0)
    conteudo = fonte.read()
    if not isinstance(conteudo, bytes):
        raise ErroLeitura("O arquivo deve ser fornecido em modo binário.")
    return conteudo


def decodificar_texto(fonte: bytes | BinaryIO) -> str:
    conteudo = _conteudo_bytes(fonte)
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return conteudo.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ErroLeitura("Não foi possível identificar a codificação do pmo.dat.")


def normalizar_nome(valor: Any) -> str:
    texto = unicodedata.normalize("NFKD", str(valor).strip().upper())
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return " ".join(texto.split())


def _ler_horizonte_texto(texto: str) -> HorizontePmo:
    mes = RE_MES_INICIAL.search(texto)
    ano = RE_ANO_INICIAL.search(texto)
    numero_anos = RE_NUM_ANOS_ESTUDO.search(texto)
    numero_anos_pos = RE_NUM_ANOS_POS.search(texto)
    if (
        mes is None
        or ano is None
        or numero_anos is None
        or numero_anos_pos is None
    ):
        raise ErroLeitura(
            "Não foi possível localizar o início e a duração dos períodos de "
            "estudo e pós-estudo no pmo.dat."
        )

    mes_inicial = int(mes.group("mes"))
    ano_inicial = int(ano.group("ano"))
    anos_estudo = int(numero_anos.group("anos"))
    anos_pos = int(numero_anos_pos.group("anos"))
    if not 1 <= mes_inicial <= 12:
        raise ErroLeitura(f"Mês inicial do estudo inválido: {mes_inicial}.")
    if anos_estudo < 1:
        raise ErroLeitura(f"Número de anos do estudo inválido: {anos_estudo}.")
    if anos_pos < 0:
        raise ErroLeitura(f"Número de anos do pós-estudo inválido: {anos_pos}.")

    inicio = pd.Timestamp(ano_inicial, mes_inicial, 1)
    fim = pd.Timestamp(ano_inicial + anos_estudo - 1, 12, 1)
    meses_estudo = (13 - mes_inicial) + (anos_estudo - 1) * 12
    meses_pos = anos_pos * 12
    total_estagios = meses_estudo + meses_pos
    fim_horizonte = inicio + pd.DateOffset(months=total_estagios - 1)
    return HorizontePmo(
        inicio,
        fim,
        meses_estudo,
        meses_pos,
        total_estagios,
        pd.Timestamp(fim_horizonte),
    )


def ler_horizonte_pmo(fonte: bytes | BinaryIO) -> HorizontePmo:
    """Lê o horizonte civil do estudo declarado no cabeçalho do PMO."""
    return _ler_horizonte_texto(decodificar_texto(fonte))


def ler_intercambios_pmo(fonte: bytes | BinaryIO) -> pd.DataFrame:
    """Extrai a seção do PMO em formato longo, um mês por registro."""
    texto = decodificar_texto(fonte)
    horizonte = _ler_horizonte_texto(texto)
    linhas = texto.splitlines()
    indices_inicio = [i for i, linha in enumerate(linhas) if TITULO_SECAO in linha]
    if not indices_inicio:
        raise ErroLeitura(
            "A seção 'CAPACIDADES DE INTERCAMBIO ENTRE OS SUBSISTEMAS' "
            "não foi encontrada no pmo.dat."
        )

    inicio = indices_inicio[0]
    fim = next(
        (i for i in range(inicio + 1, len(linhas)) if FIM_SECAO in linhas[i]),
        None,
    )
    if fim is None:
        raise ErroLeitura(
            "A seção de intercâmbios foi localizada, mas seu delimitador final "
            "não foi encontrado."
        )

    registros: list[dict[str, Any]] = []
    contexto: dict[str, Any] | None = None
    ano_atual: int | None = None
    cabecalhos = 0
    blocos_com_dados: set[tuple[int, int, int]] = set()

    for indice in range(inicio, fim):
        linha = linhas[indice]
        cabecalho = RE_CABECALHO.search(linha)
        if cabecalho:
            item = cabecalho.groupdict()
            contexto = {
                "sistema_a_pmo": int(item["sistema_a"]),
                "nome_sistema_a_pmo": item["nome_a"].strip(),
                "sistema_b_pmo": int(item["sistema_b"]),
                "nome_sistema_b_pmo": item["nome_b"].strip(),
                "patamar_newave": int(item["patamar"]),
            }
            if contexto["patamar_newave"] < 1:
                raise ErroLeitura(f"Patamar inválido na linha {indice + 1} do PMO.")
            ano_atual = None
            cabecalhos += 1
            continue

        dados = RE_DADOS.match(linha)
        if dados is None:
            continue
        if contexto is None:
            raise ErroLeitura(
                f"Linha de intercâmbio sem cabeçalho na linha {indice + 1}."
            )

        if dados.group("ano"):
            ano_atual = int(dados.group("ano"))
        if ano_atual is None:
            raise ErroLeitura(
                f"Sentido reverso sem ano de referência na linha {indice + 1}."
            )

        origem = int(dados.group("origem"))
        destino = int(dados.group("destino"))
        sistemas_cabecalho = {
            contexto["sistema_a_pmo"],
            contexto["sistema_b_pmo"],
        }
        if {origem, destino} != sistemas_cabecalho or origem == destino:
            raise ErroLeitura(
                f"O sentido {origem}->{destino} da linha {indice + 1} não "
                "corresponde aos sistemas do cabeçalho."
            )

        try:
            valores = [float(valor) for valor in dados.group("valores").split()]
        except ValueError as exc:
            raise ErroLeitura(
                f"Valor não numérico na linha {indice + 1} do PMO."
            ) from exc
        if len(valores) != 12:
            raise ErroLeitura(
                f"A linha {indice + 1} possui {len(valores)} valores; eram "
                "esperados 12."
            )

        if origem == contexto["sistema_a_pmo"]:
            nome_origem = contexto["nome_sistema_a_pmo"]
            nome_destino = contexto["nome_sistema_b_pmo"]
        else:
            nome_origem = contexto["nome_sistema_b_pmo"]
            nome_destino = contexto["nome_sistema_a_pmo"]

        chave_bloco = (
            contexto["sistema_a_pmo"],
            contexto["sistema_b_pmo"],
            contexto["patamar_newave"],
        )
        blocos_com_dados.add(chave_bloco)
        for etapa, valor in enumerate(valores, start=1):
            registros.append(
                {
                    **contexto,
                    "sistema_origem_pmo": origem,
                    "nome_origem_pmo": nome_origem,
                    "sistema_destino_pmo": destino,
                    "nome_destino_pmo": nome_destino,
                    "sentido_pmo": f"{origem}->{destino}",
                    "patamar_newave": contexto["patamar_newave"],
                    "ano": ano_atual,
                    "etapa_no_ano": etapa,
                    "data": pd.Timestamp(ano_atual, etapa, 1),
                    "capacidade_newave_mwmed": valor,
                    "linha_pmo": indice + 1,
                }
            )

    if not registros:
        raise ErroLeitura("A seção foi encontrada, mas nenhum valor foi lido.")
    if len(blocos_com_dados) != cabecalhos:
        raise ErroLeitura(
            "Foi encontrado ao menos um cabeçalho de par/patamar sem dados."
        )

    tabela = pd.DataFrame(registros)
    # As tabelas anuais do PMO mantêm janeiro até dezembro mesmo quando o
    # estudo começa em outro mês. Os meses anteriores aparecem como zero e
    # não correspondem a nenhum stage_id do Novo Modelo.
    tabela = tabela.loc[
        tabela["data"].between(horizonte.inicio_estudo, horizonte.fim_estudo)
    ].copy()
    if tabela.empty:
        raise ErroLeitura("Nenhum intercâmbio pertence ao horizonte do estudo.")

    datas = sorted(pd.Timestamp(data) for data in tabela["data"].unique())
    if len(datas) != horizonte.meses_estudo:
        raise ErroLeitura(
            f"O PMO contém {len(datas)} meses de intercâmbio no horizonte; "
            f"eram esperados {horizonte.meses_estudo}."
        )
    chave = [
        "sistema_origem_pmo",
        "sistema_destino_pmo",
        "patamar_newave",
        "ano",
        "etapa_no_ano",
    ]
    duplicadas = tabela.duplicated(chave, keep=False)
    if duplicadas.any():
        exemplos = tabela.loc[duplicadas, chave].head(5).to_dict("records")
        raise ErroLeitura(f"O PMO possui chaves de intercâmbio repetidas: {exemplos}.")

    return tabela.sort_values(chave).reset_index(drop=True)


def ler_buses_json(fonte: bytes | BinaryIO) -> pd.DataFrame:
    try:
        dados = json.loads(_conteudo_bytes(fonte).decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ErroLeitura("buses.json inválido.") from exc
    buses = dados.get("buses") if isinstance(dados, dict) else None
    if not isinstance(buses, list):
        raise ErroLeitura("buses.json não contém a lista 'buses'.")

    registros = []
    for bus in buses:
        if not isinstance(bus, dict) or "id" not in bus or "name" not in bus:
            raise ErroLeitura("buses.json contém uma barra sem 'id' ou 'name'.")
        registros.append({"bus_id": int(bus["id"]), "nome_bus_cobre": str(bus["name"])})
    tabela = pd.DataFrame(registros)
    if tabela.empty or tabela["bus_id"].duplicated().any():
        raise ErroLeitura("buses.json está vazio ou possui IDs repetidos.")
    return tabela.sort_values("bus_id").reset_index(drop=True)


def ler_lines_json(fonte: bytes | BinaryIO) -> pd.DataFrame:
    try:
        dados = json.loads(_conteudo_bytes(fonte).decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ErroLeitura("lines.json inválido.") from exc
    lines = dados.get("lines") if isinstance(dados, dict) else None
    if not isinstance(lines, list):
        raise ErroLeitura("lines.json não contém a lista 'lines'.")

    registros = []
    for line in lines:
        campos = {"id", "source_bus_id", "target_bus_id"}
        if not isinstance(line, dict) or not campos.issubset(line):
            raise ErroLeitura("lines.json contém uma linha sem os IDs obrigatórios.")
        origem = int(line["source_bus_id"])
        destino = int(line["target_bus_id"])
        registros.append(
            {
                "line_id": int(line["id"]),
                "nome_linha_cobre": str(line.get("name", "")),
                "source_bus_id": origem,
                "target_bus_id": destino,
                "par_bus": tuple(sorted((origem, destino))),
            }
        )
    tabela = pd.DataFrame(registros)
    if tabela.empty:
        raise ErroLeitura("lines.json não contém linhas.")
    if tabela["line_id"].duplicated().any():
        raise ErroLeitura("lines.json possui line_id repetido.")
    if tabela["par_bus"].duplicated().any():
        raise ErroLeitura("lines.json possui mais de uma linha para o mesmo par de barras.")
    return tabela.sort_values("line_id").reset_index(drop=True)


def ler_line_bounds_parquet(fonte: bytes | BinaryIO) -> pd.DataFrame:
    try:
        tabela = pd.read_parquet(BytesIO(_conteudo_bytes(fonte)))
    except Exception as exc:
        raise ErroLeitura("Não foi possível ler line_bounds.parquet.") from exc
    obrigatorias = {"line_id", "stage_id", "block_id", "direct_mw", "reverse_mw"}
    ausentes = obrigatorias - set(tabela.columns)
    if ausentes:
        raise ErroLeitura(
            "line_bounds.parquet não contém as colunas: " + ", ".join(sorted(ausentes))
        )
    tabela = tabela[list(obrigatorias)].copy()
    if tabela.empty:
        raise ErroLeitura("line_bounds.parquet está vazio.")
    for coluna in ("line_id", "stage_id"):
        if tabela[coluna].isna().any():
            raise ErroLeitura(f"line_bounds.parquet possui {coluna} nulo.")
        tabela[coluna] = tabela[coluna].astype(int)
    tabela["block_key"] = tabela["block_id"].map(
        lambda valor: "BASE" if pd.isna(valor) else str(int(valor))
    )
    chave = ["line_id", "stage_id", "block_key"]
    if tabela.duplicated(chave).any():
        raise ErroLeitura("line_bounds.parquet possui chaves repetidas.")
    return tabela.sort_values(chave).reset_index(drop=True)


def _mapear_buses(pmo: pd.DataFrame, buses: pd.DataFrame) -> tuple[dict[int, int], pd.DataFrame]:
    origens = pmo[["sistema_origem_pmo", "nome_origem_pmo"]].rename(
        columns={"sistema_origem_pmo": "sistema_pmo", "nome_origem_pmo": "nome_pmo"}
    )
    destinos = pmo[["sistema_destino_pmo", "nome_destino_pmo"]].rename(
        columns={"sistema_destino_pmo": "sistema_pmo", "nome_destino_pmo": "nome_pmo"}
    )
    sistemas = pd.concat([origens, destinos], ignore_index=True).drop_duplicates()
    conflitos = sistemas.groupby("sistema_pmo")["nome_pmo"].nunique()
    if (conflitos > 1).any():
        raise ErroLeitura("Um número de sistema do PMO está associado a mais de um nome.")

    buses_por_id = buses.set_index("bus_id")
    registros = []
    mapa: dict[int, int] = {}
    for item in sistemas.sort_values("sistema_pmo").itertuples(index=False):
        sistema = int(item.sistema_pmo)
        bus_id = sistema - 1
        if bus_id not in buses_por_id.index:
            raise ErroLeitura(
                f"O sistema {sistema} ({item.nome_pmo}) não possui o bus_id "
                f"esperado {bus_id} em buses.json."
            )
        nome_cobre = str(buses_por_id.loc[bus_id, "nome_bus_cobre"])
        nomes_iguais = normalizar_nome(item.nome_pmo) == normalizar_nome(nome_cobre)
        if not nomes_iguais:
            raise ErroLeitura(
                f"Incompatibilidade no de-para: sistema PMO {sistema} "
                f"'{item.nome_pmo}' × bus_id {bus_id} '{nome_cobre}'."
            )
        mapa[sistema] = bus_id
        registros.append(
            {
                "sistema_pmo": sistema,
                "nome_pmo": item.nome_pmo,
                "bus_id": bus_id,
                "nome_bus_cobre": nome_cobre,
                "resultado": "IGUAL",
            }
        )
    return mapa, pd.DataFrame(registros)


def _mapear_estagios(pmo: pd.DataFrame) -> dict[pd.Timestamp, int]:
    datas = sorted(pd.Timestamp(data) for data in pmo["data"].unique())
    if not datas:
        raise ErroLeitura("O PMO não contém períodos para mapear aos estágios.")
    for anterior, atual in zip(datas, datas[1:]):
        esperado = anterior + pd.offsets.MonthBegin(1)
        if atual != esperado:
            raise ErroLeitura(
                f"A sequência mensal do PMO não é contínua entre {anterior:%m/%Y} "
                f"e {atual:%m/%Y}."
            )
    return {data: stage_id for stage_id, data in enumerate(datas)}


def _resolver_limite(
    especificos: pd.DataFrame,
    gerais: pd.DataFrame,
    line_id: int,
    stage_id: int,
    block_id: int,
) -> tuple[pd.Series | None, str, int | None]:
    """Escolhe o registro, nunca outro estágio nem um fallback por campo nulo."""
    chave = (line_id, stage_id, str(block_id))
    if chave in especificos.index:
        return especificos.loc[chave], "block_id_explicito", block_id
    chave_geral = (line_id, stage_id)
    if chave_geral in gerais.index:
        return gerais.loc[chave_geral], "block_id_nulo_mesmo_estagio", None
    return None, "sem_limite_aplicavel", None


def _assinatura(conteudos: tuple[bytes, ...], tolerancia_mw: float) -> int:
    """Invalida resultados da regra antiga sem limpar estados de outras abas."""
    return hash((*conteudos, float(tolerancia_mw), VERSAO_METODOLOGIA))


def validar_intercambios(
    pmo_fonte: bytes | BinaryIO,
    buses_fonte: bytes | BinaryIO,
    lines_fonte: bytes | BinaryIO,
    bounds_fonte: bytes | BinaryIO,
    tolerancia_mw: float = 0.5,
) -> ResultadoValidacao:
    """Compara o estudo com o PMO e valida a consistência interna do pós-estudo."""
    if not math.isfinite(tolerancia_mw) or tolerancia_mw < 0:
        raise ErroLeitura("A tolerância deve ser finita e não negativa.")

    pmo = ler_intercambios_pmo(pmo_fonte)
    buses = ler_buses_json(buses_fonte)
    lines = ler_lines_json(lines_fonte)
    bounds = ler_line_bounds_parquet(bounds_fonte)

    mapa_buses, de_para_buses = _mapear_buses(pmo, buses)
    ids_buses = set(buses["bus_id"].astype(int))
    endpoints = set(lines["source_bus_id"].astype(int)) | set(
        lines["target_bus_id"].astype(int)
    )
    inexistentes = sorted(endpoints - ids_buses)
    if inexistentes:
        raise ErroLeitura(f"lines.json referencia bus_id inexistente: {inexistentes}.")

    line_por_par = {row.par_bus: row for row in lines.itertuples(index=False)}
    mapa_estagios = _mapear_estagios(pmo)
    override = bounds[bounds["block_key"] != "BASE"].set_index(
        ["line_id", "stage_id", "block_key"]
    )
    gerais = bounds[bounds["block_key"] == "BASE"].set_index(
        ["line_id", "stage_id"]
    )

    detalhes: list[dict[str, Any]] = []
    linhas_usadas: dict[int, dict[str, Any]] = {}
    for registro in pmo.to_dict("records"):
        bus_origem = mapa_buses[int(registro["sistema_origem_pmo"])]
        bus_destino = mapa_buses[int(registro["sistema_destino_pmo"])]
        par = tuple(sorted((bus_origem, bus_destino)))
        linha = line_por_par.get(par)
        stage_id = mapa_estagios[pd.Timestamp(registro["data"])]
        block_id = int(registro["patamar_newave"]) - 1
        detalhe = {
            **registro,
            "bus_origem_id": bus_origem,
            "bus_destino_id": bus_destino,
            "line_id": None,
            "source_bus_id": None,
            "target_bus_id": None,
            "stage_id": stage_id,
            "block_id": block_id,
            "campo_cobre": None,
            "origem_limite_cobre": "sem_limite_aplicavel",
            "capacidade_cobre_mw": None,
            "diferenca_mw": None,
            "diferenca_absoluta_mw": None,
            "tolerancia_mw": tolerancia_mw,
            "resultado": "NAO_COMPARADO",
            "observacao": "",
            "block_id_fonte_cobre": None,
        }

        if linha is None:
            detalhe["observacao"] = "LINHA_COBRE_AUSENTE"
            detalhes.append(detalhe)
            continue

        line_id = int(linha.line_id)
        source = int(linha.source_bus_id)
        target = int(linha.target_bus_id)
        linhas_usadas[line_id] = {
            "line_id": line_id,
            "nome_linha_cobre": linha.nome_linha_cobre,
            "source_bus_id": source,
            "target_bus_id": target,
        }
        campo = (
            "direct_mw"
            if bus_origem == source and bus_destino == target
            else "reverse_mw"
        )
        limite, origem, bloco_fonte = _resolver_limite(
            override, gerais, line_id, stage_id, block_id
        )
        detalhe.update(
            line_id=line_id, source_bus_id=source, target_bus_id=target,
            campo_cobre=campo, origem_limite_cobre=origem,
            block_id_fonte_cobre=bloco_fonte,
        )
        if limite is None:
            detalhe["observacao"] = "LIMITE_COBRE_AUSENTE_NO_ESTAGIO_PATAMAR"
            detalhes.append(detalhe)
            continue

        valor_cobre = limite[campo]
        if pd.isna(valor_cobre):
            detalhe["observacao"] = "VALOR_COBRE_AUSENTE"
            detalhes.append(detalhe)
            continue
        try:
            if pd.api.types.is_bool(valor_cobre):
                raise ValueError("Capacidade booleana")
            valor_cobre = float(valor_cobre)
            if not math.isfinite(valor_cobre):
                raise ValueError("Capacidade não finita")
        except (TypeError, ValueError, OverflowError):
            detalhe["observacao"] = "VALOR_COBRE_INVALIDO"
            detalhes.append(detalhe)
            continue
        valor_newave = float(registro["capacidade_newave_mwmed"])
        if not math.isfinite(valor_newave):
            detalhe["observacao"] = "VALOR_NEWAVE_INVALIDO"
            detalhes.append(detalhe)
            continue
        diferenca = valor_newave - valor_cobre
        diferenca_abs = abs(diferenca)
        detalhe.update(
            {
                "capacidade_cobre_mw": valor_cobre,
                "diferenca_mw": diferenca,
                "diferenca_absoluta_mw": diferenca_abs,
                "resultado": (
                    "IGUAL"
                    if diferenca_abs <= tolerancia_mw + EPSILON_NUMERICO
                    else "DIVERGENTE"
                ),
            }
        )
        detalhes.append(detalhe)

    if not detalhes:
        raise ErroLeitura("Nenhuma capacidade do PMO disponível para comparação.")
    tabela = pd.DataFrame(detalhes)
    for coluna in ("line_id", "source_bus_id", "target_bus_id", "block_id_fonte_cobre"):
        tabela[coluna] = tabela[coluna].astype("Int64")
    tabela = tabela.sort_values(
        ["line_id", "stage_id", "block_id", "bus_origem_id"],
        na_position="last",
    ).reset_index(drop=True)
    contagem = tabela["resultado"].value_counts()
    iguais = int(contagem.get("IGUAL", 0))
    divergentes = int(contagem.get("DIVERGENTE", 0))
    nao_comparados = int(contagem.get("NAO_COMPARADO", 0))
    colunas_de_para_lines = [
        "line_id",
        "nome_linha_cobre",
        "source_bus_id",
        "target_bus_id",
    ]
    de_para_lines = pd.DataFrame(
        linhas_usadas.values(), columns=colunas_de_para_lines
    ).sort_values("line_id")
    pos_estudo = validar_pos_estudo(
        ler_horizonte_pmo(pmo_fonte), lines, buses,
        sorted(int(p) - 1 for p in pmo.patamar_newave.unique()),
        override, gerais, _resolver_limite, tolerancia_mw, EPSILON_NUMERICO,
    )

    return ResultadoValidacao(
        tabela=tabela,
        de_para_buses=de_para_buses,
        de_para_lines=de_para_lines.reset_index(drop=True),
        total=len(tabela),
        iguais=iguais,
        divergentes=divergentes,
        nao_comparados=nao_comparados,
        tolerancia_mw=tolerancia_mw,
        aprovada=len(tabela) == len(pmo) and divergentes == 0 and nao_comparados == 0,
        pos_estudo=pos_estudo,
    )


def _mostrar_pos_estudo(resultado: ResultadoValidacao) -> None:
    from app_unificada.apresentacao import st

    st.subheader("Pós-estudo: consistência do Novo Modelo")
    pos = resultado.pos_estudo
    if pos is None:
        st.warning("Execute novamente para validar o pós-estudo com a regra atual.")
        return
    if not pos.aplicavel:
        st.info("O PMO declara zero anos de pós-estudo. Esta verificação não se aplica.")
        return
    st.caption(
        f"Referência: dados do próprio Novo Modelo no último ano de estudo ({pos.ano_referencia}). "
        "A capacidade-base deve manter dezembro desse ano. Os limites por patamar devem "
        "aplicar a essa base os fatores do mês correspondente do último ano. "
        "Esta é uma verificação de consistência interna, separada da comparação com o PMO."
    )
    for coluna, (nome, valor) in zip(st.columns(4), [
        ("Verificações pós-estudo", pos.total), ("Iguais no pós-estudo", pos.iguais),
        ("Divergentes no pós-estudo", pos.divergentes),
        ("Não comparadas no pós-estudo", pos.nao_comparados),
    ]):
        coluna.metric(nome, valor)
    if pos.aprovada:
        st.success("Pós-estudo aprovado: capacidade-base e limites por patamar seguem a regra do último ano de estudo.")
    else:
        st.error(f"Pós-estudo reprovado ou incompleto: {pos.divergentes} divergência(s) e {pos.nao_comparados} verificação(ões) não comparada(s).")
    st.caption("Resultado integral da aba: " + ("aprovado." if resultado.aprovada_integral else "não aprovado. Confira os resultados do estudo e do pós-estudo."))
    f1, f2, f3 = st.columns(3)
    tipos = widget(f1.multiselect, "Verificação no pós-estudo", sorted(pos.tabela.tipo_verificacao.unique()),
                   default=sorted(pos.tabela.tipo_verificacao.unique()), key="aba1_pos_tipos")
    estados = widget(f2.multiselect, "Resultado no pós-estudo", sorted(pos.tabela.resultado.unique()),
                     default=sorted(pos.tabela.resultado.unique()), key="aba1_pos_resultados")
    anos = widget(f3.multiselect, "Ano do pós-estudo", sorted(pos.tabela.ano.unique()),
                  default=sorted(pos.tabela.ano.unique()), key="aba1_pos_anos")
    filtrada = pos.tabela[pos.tabela.tipo_verificacao.isin(tipos)
                         & pos.tabela.resultado.isin(estados) & pos.tabela.ano.isin(anos)]
    st.dataframe(filtrada, hide_index=True, use_container_width=True)
    widget(st.download_button, "Baixar validação completa do pós-estudo em CSV",
           data=pos.tabela.to_csv(index=False, sep=";", decimal=",", float_format="%.17g").encode("utf-8-sig"),
           file_name="validacao_intercambios_pos_estudo.csv", mime="text/csv", key="aba1_pos_csv")


def mostrar_aba() -> None:
    from app_unificada.apresentacao import st

    st.subheader("Intercâmbios entre subsistemas")
    st.markdown(
        """
        Compara as capacidades finais impressas no bloco
        **CAPACIDADES DE INTERCAMBIO ENTRE OS SUBSISTEMAS (MWmedio)** do
        `pmo.dat` com os limites efetivos do Novo Modelo, nos dois sentidos e por
        patamar.

        **Rastreamento:** sistema PMO → `bus_id` → `line_id` →
        `direct_mw`/`reverse_mw`.
        """
    )
    with st.expander("Metodologia e diferenças esperadas"):
        st.markdown(
            """
            - `buses.json` comprova o de-para dos subsistemas.
            - `lines.json` identifica o par de barras e a orientação da linha.
            - `line_bounds.parquet` fornece o limite por estágio e bloco.
            - O limite específico do patamar tem prioridade. Na ausência desse
              registro, usa-se o limite com `block_id` nulo da mesma linha e
              do mesmo estágio para os patamares sem declaração específica.
            - Ausências de linha, limite ou valor são contabilizadas como
              não comparadas, sem preenchimento com zero ou com outro estágio.
            - O PMO imprime números inteiros, enquanto o Novo Modelo preserva casas
              decimais. A tolerância padrão de 0,5 MW representa apenas esse
              arredondamento de impressão.
            - No pós-estudo, verifica-se a consistência com o último ano do próprio
              Novo Modelo: base de dezembro e fatores mensais por patamar.
              Referências insuficientes são apontadas como não comparadas.
            """
        )

    c1, c2 = st.columns(2)
    pmo_file = entrada_compartilhada('pmo.dat')
    buses_file = entrada_compartilhada('system/buses.json')
    c3, c4 = st.columns(2)
    lines_file = entrada_compartilhada('system/lines.json')
    bounds_file = entrada_compartilhada('constraints/line_bounds.parquet')
    tolerancia = widget(st.number_input, 
        "Tolerância absoluta (MW)",
        min_value=0.0,
        value=0.5,
        step=0.1,
        format="%.6f",
        help="O PMO deste deck imprime capacidades sem casas decimais.",
    )

    if not all((pmo_file, buses_file, lines_file, bounds_file)):
        st.info("Envie os quatro arquivos para iniciar a validação.")
        return

    executar = widget(st.button, "Executar validação", type="primary", key="aba1_executar")
    conteudos = tuple(
        arquivo.getvalue() for arquivo in (pmo_file, buses_file, lines_file, bounds_file)
    )
    assinatura = _assinatura(conteudos, tolerancia)
    if executar:
        estado["aba1_assinatura"] = assinatura
        try:
            estado["aba1_resultado"] = validar_intercambios(
                *conteudos, tolerancia_mw=tolerancia
            )
            estado.pop("aba1_erro", None)
        except ErroLeitura as exc:
            estado["aba1_erro"] = str(exc)
            estado.pop("aba1_resultado", None)
        except Exception as exc:
            estado["aba1_erro"] = f"Erro inesperado: {exc}"
            estado.pop("aba1_resultado", None)

    if estado.get("aba1_assinatura") != assinatura:
        st.info("Clique em Executar validação para processar estes arquivos.")
        return
    if "aba1_erro" in estado:
        st.error(estado["aba1_erro"])
        return
    resultado: ResultadoValidacao | None = estado.get("aba1_resultado")
    if resultado is None:
        return

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Comparações", resultado.total)
    m2.metric("Iguais", resultado.iguais)
    m3.metric("Divergentes", resultado.divergentes)
    m4.metric("Não comparados", resultado.nao_comparados)
    if resultado.aprovada:
        st.success(
            f"Período de estudo IGUAL: todas as {resultado.total} capacidades do PMO foram "
            f"comparadas e estão dentro da "
            f"tolerância de {resultado.tolerancia_mw:g} MW."
        )
    else:
        st.error(
            f"Período de estudo com {resultado.divergentes} divergência(s) e "
            f"{resultado.nao_comparados} registro(s) não comparado(s)."
        )

    with st.expander("De-para estrutural", expanded=False):
        st.markdown("**Sistemas PMO → barras Novo Modelo**")
        st.dataframe(resultado.de_para_buses, hide_index=True, use_container_width=True)
        st.markdown("**Pares de barras → linhas Novo Modelo**")
        st.dataframe(resultado.de_para_lines, hide_index=True, use_container_width=True)

    tabela = resultado.tabela
    f1, f2, f3, f4 = st.columns(4)
    opcoes_resultado = sorted(tabela["resultado"].unique())
    status = widget(f1.multiselect, "Resultado", opcoes_resultado, default=opcoes_resultado)
    pares = sorted(tabela["sentido_pmo"].unique())
    sentidos = widget(f2.multiselect, "Sentido", pares, default=pares)
    patamares = sorted(tabela["patamar_newave"].unique())
    pats = widget(f3.multiselect, "Patamar", patamares, default=patamares)
    anos = sorted(tabela["ano"].unique())
    anos_sel = widget(f4.multiselect, "Ano", anos, default=anos)
    filtrada = tabela[
        tabela["resultado"].isin(status)
        & tabela["sentido_pmo"].isin(sentidos)
        & tabela["patamar_newave"].isin(pats)
        & tabela["ano"].isin(anos_sel)
    ]

    colunas = [
        "sentido_pmo",
        "nome_origem_pmo",
        "nome_destino_pmo",
        "ano",
        "etapa_no_ano",
        "patamar_newave",
        "bus_origem_id",
        "bus_destino_id",
        "line_id",
        "stage_id",
        "block_id",
        "block_id_fonte_cobre",
        "campo_cobre",
        "origem_limite_cobre",
        "capacidade_newave_mwmed",
        "capacidade_cobre_mw",
        "diferenca_mw",
        "diferenca_absoluta_mw",
        "tolerancia_mw",
        "resultado",
        "observacao",
    ]
    st.markdown("#### Comparação detalhada")
    st.dataframe(filtrada[colunas], hide_index=True, use_container_width=True)
    widget(st.download_button, 
        "Baixar comparação completa em CSV",
        data=tabela[colunas].to_csv(index=False, sep=";", decimal=",").encode("utf-8-sig"),
        file_name="validacao_intercambios_subsistemas.csv",
        mime="text/csv",
    )
    _mostrar_pos_estudo(resultado)
