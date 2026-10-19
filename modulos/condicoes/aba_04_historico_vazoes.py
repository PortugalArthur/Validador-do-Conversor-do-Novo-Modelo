"""Aba 4 — histórico de vazões do NEWAVE × histórico do Novo Modelo."""

from __future__ import annotations

from app_unificada.integracao import entrada_compartilhada, arquivos_compartilhados, estado, widget
import hashlib
import re
import struct
from dataclasses import dataclass
from datetime import date
from io import BytesIO, StringIO
from typing import Any

import numpy as np
import pandas as pd

from .aba_03_vazoes_passadas import (
    CONFORME,
    DIVERGENTE,
    ErroLeitura,
    _construir_mapeamento,
    _numero_finito,
    adicionar_meses,
    decodificar_texto,
    ler_configuracao_pmo,
    ler_hydros,
)


AUSENTE_COBRE = "REGISTRO AUSENTE NO Novo Modelo"
POSTO_FORA_DO_ARQUIVO = "POSTO FORA DO VAZOES.DAT"
MONTANTE_INVALIDO = "MONTANTE SEM POSTO/Vazão"
COLUNAS_COBRE = ["hydro_id", "start_date", "end_date", "value_m3s"]
RE_ANO_HISTORICO = re.compile(
    r"ANO\s+INICIAL\s+HIST\.\s*(?P<ano>\d{4})(?:\s+(?P<desconto>\d+))?",
    re.IGNORECASE,
)
RE_MES_ESTUDO = re.compile(
    r"MES\s+INICIO\s+DO\s+ESTUDO\s+(?P<mes>\d{1,2})", re.IGNORECASE
)
RE_ANO_ESTUDO = re.compile(
    r"ANO\s+INICIO\s+DO\s+ESTUDO\s+(?P<ano>\d{4})", re.IGNORECASE
)


@dataclass(frozen=True)
class ConfiguracaoTemporal:
    ano_inicial_arquivo: int
    anos_desconsiderados: int
    mes_inicio_estudo: int
    ano_inicio_estudo: int

    @property
    def inicio_utilizado(self) -> date:
        return date(self.ano_inicial_arquivo + self.anos_desconsiderados, 1, 1)

    @property
    def fim_utilizado(self) -> date:
        return adicionar_meses(
            date(self.ano_inicio_estudo, self.mes_inicio_estudo, 1), -1
        )


@dataclass(frozen=True)
class ResultadoValidacaoHistorico:
    comparacao: pd.DataFrame
    resumo_usinas: pd.DataFrame
    resumo_postos: pd.DataFrame
    mapeamento: pd.DataFrame
    registros_extras: pd.DataFrame
    postos_nao_utilizados: pd.DataFrame
    total_usinas: int
    numero_postos_arquivo: int
    meses_no_binario: int
    meses_utilizados: int
    meses_iniciais_desconsiderados: int
    meses_futuros_ignorados: int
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
    inicio_historico: date
    fim_historico: date
    byte_order: str
    aprovada: bool


def ler_configuracao_temporal_dger(conteudo: bytes) -> ConfiguracaoTemporal:
    """Obtém a origem do histórico e o mês anterior ao início do estudo."""
    texto = decodificar_texto(conteudo, "DGER.DAT")
    historico = RE_ANO_HISTORICO.search(texto)
    mes_estudo = RE_MES_ESTUDO.search(texto)
    ano_estudo = RE_ANO_ESTUDO.search(texto)
    ausentes = []
    if historico is None:
        ausentes.append("ANO INICIAL HIST.")
    if mes_estudo is None:
        ausentes.append("MES INICIO DO ESTUDO")
    if ano_estudo is None:
        ausentes.append("ANO INICIO DO ESTUDO")
    if ausentes:
        raise ErroLeitura(
            "Não foi possível localizar no DGER.DAT: " + ", ".join(ausentes) + "."
        )
    assert historico and mes_estudo and ano_estudo
    ano_inicial = int(historico.group("ano"))
    desconto = int(historico.group("desconto") or 0)
    mes = int(mes_estudo.group("mes"))
    ano = int(ano_estudo.group("ano"))
    if not 1 <= mes <= 12:
        raise ErroLeitura(f"Mês inicial do estudo inválido no DGER.DAT: {mes}.")
    config = ConfiguracaoTemporal(ano_inicial, desconto, mes, ano)
    if config.fim_utilizado < config.inicio_utilizado:
        raise ErroLeitura(
            "O período histórico calculado a partir do DGER.DAT é vazio."
        )
    return config


def _pontuar_anos_postos(conteudo: bytes, byte_order: str) -> int:
    pontuacao = 0
    for deslocamento in range(0, len(conteudo), 20):
        _, inicio, fim = struct.unpack_from(f"{byte_order}12sii", conteudo, deslocamento)
        if inicio == 0 and fim == 0:
            pontuacao += 1
        elif 1800 <= inicio <= 2500 and 1800 <= fim <= 2500 and inicio <= fim:
            pontuacao += 1
    return pontuacao


def ler_postos(conteudo: bytes) -> tuple[pd.DataFrame, int, str]:
    """Lê os registros fixos de 20 bytes do POSTOS.DAT."""
    if len(conteudo) % 20 != 0:
        raise ErroLeitura(
            "POSTOS.DAT possui tamanho incompatível com registros de 20 bytes."
        )
    numero_postos = len(conteudo) // 20
    if numero_postos not in {320, 600}:
        raise ErroLeitura(
            "POSTOS.DAT deve possuir 320 ou 600 registros; "
            f"foram identificados {numero_postos}."
        )
    pontos_little = _pontuar_anos_postos(conteudo, "<")
    pontos_big = _pontuar_anos_postos(conteudo, ">")
    byte_order = ">" if pontos_big > pontos_little else "<"
    if max(pontos_little, pontos_big) < int(numero_postos * 0.9):
        raise ErroLeitura(
            "Não foi possível reconhecer os anos gravados no POSTOS.DAT."
        )

    registros: list[dict[str, Any]] = []
    for indice in range(numero_postos):
        nome_bytes, ano_inicial, ano_final = struct.unpack_from(
            f"{byte_order}12sii", conteudo, indice * 20
        )
        nome = nome_bytes.decode("cp1252", errors="replace").rstrip("\x00 ")
        registros.append(
            {
                "posto": indice + 1,
                "nome_posto": nome or None,
                "ano_inicial_cadastro": ano_inicial or None,
                "ano_final_cadastro": ano_final or None,
            }
        )
    tabela = pd.DataFrame(registros)
    for coluna in ("posto", "ano_inicial_cadastro", "ano_final_cadastro"):
        tabela[coluna] = tabela[coluna].astype("Int64")
    return tabela, numero_postos, byte_order


def ler_vazoes_binarias(
    conteudo: bytes, numero_postos: int, byte_order: str
) -> np.ndarray:
    """Converte o VAZOES.DAT em uma matriz [mês, posto]."""
    bytes_por_registro = numero_postos * 4
    if not conteudo:
        raise ErroLeitura("VAZOES.DAT está vazio.")
    if len(conteudo) % bytes_por_registro != 0:
        raise ErroLeitura(
            "O tamanho do VAZOES.DAT não é múltiplo de "
            f"{bytes_por_registro} bytes ({numero_postos} postos × 4 bytes)."
        )
    meses = len(conteudo) // bytes_por_registro
    if meses % 12 != 0:
        raise ErroLeitura(
            f"VAZOES.DAT contém {meses} registros mensais, valor não divisível por 12."
        )
    valores = np.frombuffer(conteudo, dtype=f"{byte_order}i4").reshape(
        meses, numero_postos
    )
    plausiveis = (valores >= 0) & (valores <= 1_000_000)
    if float(plausiveis.mean()) < 0.99:
        raise ErroLeitura(
            "Os valores do VAZOES.DAT não são plausíveis para vazões naturais. "
            "Verifique se o binário e o POSTOS.DAT pertencem ao mesmo deck."
        )
    return valores.astype(np.float64, copy=False)


def ler_historico_cobre(conteudo: bytes) -> pd.DataFrame:
    """Lê e normaliza o esquema windowed de inflow_history.parquet."""
    try:
        tabela = pd.read_parquet(BytesIO(conteudo))
    except Exception as exc:
        raise ErroLeitura(f"Não foi possível ler inflow_history.parquet: {exc}") from exc
    ausentes = [coluna for coluna in COLUNAS_COBRE if coluna not in tabela.columns]
    if ausentes:
        raise ErroLeitura(
            "inflow_history.parquet não possui a(s) coluna(s): "
            + ", ".join(ausentes)
            + "."
        )
    tabela = tabela[COLUNAS_COBRE].copy()
    if tabela.empty:
        raise ErroLeitura("inflow_history.parquet não possui registros.")

    ids = pd.to_numeric(tabela["hydro_id"], errors="coerce")
    if ids.isna().any() or not np.isfinite(ids).all() or not (ids % 1 == 0).all():
        raise ErroLeitura("inflow_history.parquet possui hydro_id inválido.")
    tabela["hydro_id"] = ids.astype("int64")

    valores = pd.to_numeric(tabela["value_m3s"], errors="coerce")
    if valores.isna().any() or not np.isfinite(valores).all():
        raise ErroLeitura("inflow_history.parquet possui value_m3s não finito.")
    tabela["value_m3s"] = valores.astype(float)

    inicio = pd.to_datetime(tabela["start_date"], errors="coerce")
    fim = pd.to_datetime(tabela["end_date"], errors="coerce")
    if inicio.isna().any() or fim.isna().any():
        raise ErroLeitura("inflow_history.parquet possui data inválida.")
    if (fim <= inicio).any():
        raise ErroLeitura(
            "inflow_history.parquet possui end_date não posterior a start_date."
        )
    tabela["start_date"] = inicio.dt.date.astype(str)
    tabela["end_date"] = fim.dt.date.astype(str)
    chave = ["hydro_id", "start_date", "end_date"]
    if tabela.duplicated(chave).any():
        repetida = tabela.loc[tabela.duplicated(chave, keep=False), chave].iloc[0]
        raise ErroLeitura(
            "inflow_history.parquet possui janela repetida para hydro_id "
            f"{int(repetida['hydro_id'])}, {repetida['start_date']} a "
            f"{repetida['end_date']}."
        )
    return tabela


def _montantes_por_id(
    hydros: dict[int, dict[str, Any]],
) -> dict[int, list[int]]:
    resultado = {hydro_id: [] for hydro_id in hydros}
    for hydro_id, hydro in hydros.items():
        jusante = hydro["downstream_id"]
        if jusante is not None:
            resultado[jusante].append(hydro_id)
    return resultado


def _indice_mensal(origem: date, destino: date) -> int:
    return (destino.year - origem.year) * 12 + destino.month - origem.month


def validar_historico_vazoes(
    vazoes_bytes: bytes,
    postos_bytes: bytes,
    dger_bytes: bytes,
    pmo_bytes: bytes,
    hydros_bytes: bytes,
    inflow_history_bytes: bytes,
    tolerancia_m3s: float,
) -> ResultadoValidacaoHistorico:
    """Reconstrói o histórico incremental e o compara ao parquet do Novo Modelo."""
    tolerancia = _numero_finito(tolerancia_m3s, "A tolerância")
    if tolerancia < 0:
        raise ErroLeitura("A tolerância não pode ser negativa.")

    postos, numero_postos, byte_order = ler_postos(postos_bytes)
    vazoes = ler_vazoes_binarias(vazoes_bytes, numero_postos, byte_order)
    temporal = ler_configuracao_temporal_dger(dger_bytes)
    configuracao = ler_configuracao_pmo(pmo_bytes)
    hydros = ler_hydros(hydros_bytes)
    cobre = ler_historico_cobre(inflow_history_bytes)
    mapeamento = _construir_mapeamento(configuracao, hydros)

    origem_arquivo = date(temporal.ano_inicial_arquivo, 1, 1)
    indice_inicial = _indice_mensal(origem_arquivo, temporal.inicio_utilizado)
    indice_final = _indice_mensal(origem_arquivo, temporal.fim_utilizado)
    if indice_inicial < 0 or indice_final >= len(vazoes):
        fim_binario = adicionar_meses(origem_arquivo, len(vazoes) - 1)
        raise ErroLeitura(
            "O VAZOES.DAT Novo Modelo de "
            f"{origem_arquivo:%m/%Y} a {fim_binario:%m/%Y}, mas o DGER.DAT "
            f"exige dados até {temporal.fim_utilizado:%m/%Y}."
        )
    indices = np.arange(indice_inicial, indice_final + 1)
    datas_inicio = [adicionar_meses(origem_arquivo, int(i)) for i in indices]
    inicios_iso = [valor.isoformat() for valor in datas_inicio]
    fins_iso = [adicionar_meses(valor, 1).isoformat() for valor in datas_inicio]
    meses_calendario = [valor.month for valor in datas_inicio]
    anos_calendario = [valor.year for valor in datas_inicio]
    meses_utilizados = len(indices)

    mapa_por_id = mapeamento.set_index("hydro_id").to_dict("index")
    montantes = _montantes_por_id(hydros)
    mapeamento = mapeamento.copy()
    mapeamento["resultado_historico"] = mapeamento["resultado_mapeamento"]
    quadros: list[pd.DataFrame] = []

    for hydro_id, hydro in sorted(hydros.items()):
        mapa = mapa_por_id[hydro_id]
        status_estrutural: str | None = None
        observacao: str | None = None
        natural: np.ndarray | None = None
        soma_montantes: np.ndarray | None = None
        esperado: np.ndarray | None = None

        if mapa["resultado_mapeamento"] != "MAPEADA":
            status_estrutural = str(mapa["resultado_mapeamento"])
            observacao = "Não foi possível obter o posto da usina no pmo.dat."
        else:
            posto = int(mapa["posto"])
            if not 1 <= posto <= numero_postos:
                status_estrutural = POSTO_FORA_DO_ARQUIVO
                observacao = (
                    f"O posto {posto} não existe no VAZOES.DAT de {numero_postos} postos."
                )
            else:
                natural = vazoes[indices, posto - 1]
                soma_montantes = np.zeros(meses_utilizados, dtype=float)
                erros_montantes: list[str] = []
                for upstream_id in montantes[hydro_id]:
                    mapa_upstream = mapa_por_id[upstream_id]
                    if mapa_upstream["resultado_mapeamento"] != "MAPEADA":
                        erros_montantes.append(hydros[upstream_id]["name"])
                        continue
                    posto_upstream = int(mapa_upstream["posto"])
                    if not 1 <= posto_upstream <= numero_postos:
                        erros_montantes.append(
                            f"{hydros[upstream_id]['name']} (posto {posto_upstream})"
                        )
                        continue
                    soma_montantes += vazoes[indices, posto_upstream - 1]
                if erros_montantes:
                    status_estrutural = MONTANTE_INVALIDO
                    observacao = (
                        "Não foi possível obter o histórico natural de montante: "
                        + ", ".join(erros_montantes)
                        + "."
                    )
                else:
                    esperado = natural - soma_montantes

        seletor = mapeamento["hydro_id"] == hydro_id
        if status_estrutural:
            mapeamento.loc[seletor, "resultado_historico"] = status_estrutural
        quadro = pd.DataFrame(
            {
                "hydro_id": np.full(meses_utilizados, hydro_id, dtype=np.int64),
                "nome_cobre": hydro["name"],
                "codigo_newave": mapa["codigo_newave"],
                "posto": mapa["posto"],
                "indice_registro_vazoes": indices + 1,
                "ano": anos_calendario,
                "mes": meses_calendario,
                "start_date": inicios_iso,
                "end_date": fins_iso,
                "vazao_natural_posto_m3s": natural,
                "soma_vazoes_naturais_montante_m3s": soma_montantes,
                "vazao_incremental_esperada_m3s": esperado,
                "montantes": mapa["montantes_nome"],
                "resultado_estrutural": status_estrutural,
                "observacao_estrutural": observacao,
            }
        )
        quadros.append(quadro)

    comparacao = pd.concat(quadros, ignore_index=True)
    cobre_para_merge = cobre.rename(
        columns={"value_m3s": "vazao_incremental_cobre_m3s"}
    ).copy()
    cobre_para_merge["presente_cobre"] = True
    chaves = ["hydro_id", "start_date", "end_date"]
    comparacao = comparacao.merge(cobre_para_merge, on=chaves, how="left")
    comparacao["presente_cobre"] = comparacao["presente_cobre"].fillna(False)
    comparacao["diferenca_m3s"] = (
        comparacao["vazao_incremental_cobre_m3s"]
        - comparacao["vazao_incremental_esperada_m3s"]
    )
    comparacao["diferenca_absoluta_m3s"] = comparacao["diferenca_m3s"].abs()
    comparacao["tolerancia_m3s"] = tolerancia
    comparacao["resultado"] = comparacao["resultado_estrutural"]
    comparacao["observacao"] = comparacao["observacao_estrutural"]

    sem_problema = comparacao["resultado_estrutural"].isna()
    ausente = sem_problema & ~comparacao["presente_cobre"]
    comparacao.loc[ausente, "resultado"] = AUSENTE_COBRE
    comparacao.loc[ausente, "observacao"] = (
        "Janela mensal esperada ausente em inflow_history.parquet."
    )
    comparavel = sem_problema & comparacao["presente_cobre"]
    conforme = comparavel & (
        comparacao["diferenca_absoluta_m3s"] <= tolerancia
    )
    divergente = comparavel & ~conforme
    comparacao.loc[conforme, "resultado"] = CONFORME
    comparacao.loc[conforme, "observacao"] = (
        "Diferença dentro da tolerância escolhida."
    )
    comparacao.loc[divergente, "resultado"] = DIVERGENTE
    comparacao.loc[divergente, "observacao"] = (
        "Diferença superior à tolerância escolhida."
    )
    comparacao = comparacao.drop(
        columns=["resultado_estrutural", "observacao_estrutural", "presente_cobre"]
    )
    for coluna in ("hydro_id", "codigo_newave", "posto", "indice_registro_vazoes"):
        comparacao[coluna] = comparacao[coluna].astype("Int64")

    chaves_esperadas = set(map(tuple, comparacao[chaves].itertuples(index=False, name=None)))
    mascara_extra = [
        chave not in chaves_esperadas
        for chave in cobre[chaves].itertuples(index=False, name=None)
    ]
    registros_extras = cobre.loc[mascara_extra].copy()
    if registros_extras.empty:
        registros_extras["nome_cobre"] = pd.Series(dtype="object")
        registros_extras["diagnostico"] = pd.Series(dtype="object")
    else:
        nomes = {hydro_id: hydro["name"] for hydro_id, hydro in hydros.items()}
        registros_extras["nome_cobre"] = registros_extras["hydro_id"].map(nomes)
        inicio_esperado = temporal.inicio_utilizado.isoformat()
        fim_esperado = adicionar_meses(temporal.fim_utilizado, 1).isoformat()
        registros_extras["diagnostico"] = registros_extras.apply(
            lambda linha: (
                "hydro_id inexistente em hydros.json"
                if int(linha["hydro_id"]) not in hydros
                else (
                    "intervalo fora do histórico utilizado pelo estudo"
                    if linha["start_date"] < inicio_esperado
                    or linha["end_date"] > fim_esperado
                    else "janela diferente do intervalo mensal esperado"
                )
            ),
            axis=1,
        )
    registros_extras = registros_extras[
        ["hydro_id", "nome_cobre", "start_date", "end_date", "value_m3s", "diagnostico"]
    ]

    resumo: list[dict[str, Any]] = []
    for (hydro_id, nome), grupo in comparacao.groupby(
        ["hydro_id", "nome_cobre"], sort=True
    ):
        diferencas = grupo["diferenca_absoluta_m3s"].dropna()
        resumo.append(
            {
                "hydro_id": hydro_id,
                "nome_cobre": nome,
                "posto": grupo["posto"].iloc[0],
                "meses_esperados": len(grupo),
                "meses_comparados": int(
                    grupo["resultado"].isin({CONFORME, DIVERGENTE}).sum()
                ),
                "conformes": int((grupo["resultado"] == CONFORME).sum()),
                "divergentes": int((grupo["resultado"] == DIVERGENTE).sum()),
                "problemas": int(
                    (~grupo["resultado"].isin({CONFORME, DIVERGENTE})).sum()
                ),
                "maior_diferenca_absoluta_m3s": (
                    float(diferencas.max()) if not diferencas.empty else None
                ),
                "resultado": (
                    CONFORME if (grupo["resultado"] == CONFORME).all() else "VERIFICAR"
                ),
            }
        )
    resumo_usinas = pd.DataFrame(resumo)
    for coluna in ("hydro_id", "posto"):
        resumo_usinas[coluna] = resumo_usinas[coluna].astype("Int64")

    postos_utilizados = set(
        int(valor)
        for valor in mapeamento.loc[
            mapeamento["resultado_historico"] == "MAPEADA", "posto"
        ].dropna()
    )
    trecho_utilizado = vazoes[indices, :]
    resumo_postos = postos.copy()
    resumo_postos["utilizado_por_usina_cobre"] = resumo_postos["posto"].isin(
        postos_utilizados
    )
    resumo_postos["primeira_vazao_m3s"] = trecho_utilizado[0, :]
    resumo_postos["ultima_vazao_m3s"] = trecho_utilizado[-1, :]
    resumo_postos["minimo_m3s"] = trecho_utilizado.min(axis=0)
    resumo_postos["maximo_m3s"] = trecho_utilizado.max(axis=0)
    resumo_postos["media_m3s"] = trecho_utilizado.mean(axis=0)
    resumo_postos["quantidade_zeros"] = (trecho_utilizado == 0).sum(axis=0)
    postos_nao_utilizados = resumo_postos[
        ~resumo_postos["utilizado_por_usina_cobre"]
        & resumo_postos["nome_posto"].notna()
    ].copy()
    postos_nao_utilizados["observacao"] = (
        "Posto cadastrado no NEWAVE sem usina correspondente em hydros.json."
    )

    total_conformes = int((comparacao["resultado"] == CONFORME).sum())
    total_divergentes = int((comparacao["resultado"] == DIVERGENTE).sum())
    total_ausentes = int((comparacao["resultado"] == AUSENTE_COBRE).sum())
    total_estruturais = len(comparacao) - total_conformes - total_divergentes - total_ausentes
    diferencas_validas = comparacao["diferenca_absoluta_m3s"].dropna()
    maior_diferenca = (
        float(diferencas_validas.max()) if not diferencas_validas.empty else None
    )
    total_extras = len(registros_extras)
    aprovada = (
        len(comparacao) > 0
        and total_conformes == len(comparacao)
        and total_extras == 0
    )
    return ResultadoValidacaoHistorico(
        comparacao=comparacao,
        resumo_usinas=resumo_usinas,
        resumo_postos=resumo_postos,
        mapeamento=mapeamento,
        registros_extras=registros_extras,
        postos_nao_utilizados=postos_nao_utilizados,
        total_usinas=len(hydros),
        numero_postos_arquivo=numero_postos,
        meses_no_binario=len(vazoes),
        meses_utilizados=meses_utilizados,
        meses_iniciais_desconsiderados=indice_inicial,
        meses_futuros_ignorados=len(vazoes) - indice_final - 1,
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
        inicio_historico=temporal.inicio_utilizado,
        fim_historico=temporal.fim_utilizado,
        byte_order="little-endian" if byte_order == "<" else "big-endian",
        aprovada=aprovada,
    )


def gerar_csv(tabela: pd.DataFrame) -> bytes:
    buffer = StringIO()
    tabela.to_csv(buffer, index=False, sep=";", decimal=",")
    return buffer.getvalue().encode("utf-8-sig")


def mostrar_aba() -> None:
    from app_unificada.apresentacao import st

    st.subheader("Histórico de vazões — VAZOES.DAT × inflow_history.parquet")
    st.markdown(
        "Esta aba verifica se o histórico de vazões naturais mensais por posto "
        "do `VAZOES.DAT` foi convertido corretamente para o histórico de vazões "
        "incrementais por `hydro_id` do `inflow_history.parquet`."
    )
    with st.expander("Como a comparação é executada"):
        st.markdown(
            """
O `VAZOES.DAT` é um arquivo binário sem cabeçalho. Cada registro representa um
mês e contém uma vazão natural inteira, em m³/s, para cada um dos 320 ou 600
postos. O `POSTOS.DAT` determina a quantidade e a identidade posicional dos
postos. O `DGER.DAT` fornece o ano inicial do histórico, os anos eventualmente
desconsiderados e o mês/ano inicial do estudo.

Somente o histórico efetivamente utilizado, até o **mês anterior ao início do
estudo**, é comparado. Assim, meses futuros zerados que completem o último ano
do binário não são confundidos com observações.

O `pmo.dat` relaciona as usinas aos postos e o `hydros.json` relaciona as usinas
aos `hydro_id` e à cascata. Como o NEWAVE armazena vazões **naturais** e o Novo Modelo
armazena vazões **incrementais**, para cada usina e mês calcula-se:

```text
vazão incremental esperada = vazão natural no posto da usina
                           − Σ vazões naturais nos postos das usinas
                               imediatamente a montante
```

O resultado é comparado diretamente com `value_m3s` na mesma janela mensal
`start_date`/`end_date` do `inflow_history.parquet`. Vazões incrementais
negativas são preservadas e comparadas normalmente; elas não são erro por si só.
            """
        )

    linha_1 = st.columns(3)
    with linha_1[0]:
        arquivo_vazoes = entrada_compartilhada('VAZOES.DAT')
    with linha_1[1]:
        arquivo_postos = entrada_compartilhada('POSTOS.DAT')
    with linha_1[2]:
        arquivo_dger = entrada_compartilhada('DGER.DAT')
    linha_2 = st.columns(3)
    with linha_2[0]:
        arquivo_pmo = entrada_compartilhada('pmo.dat')
    with linha_2[1]:
        arquivo_hydros = entrada_compartilhada('system/hydros.json')
    with linha_2[2]:
        arquivo_inflow = entrada_compartilhada('scenarios/inflow_history.parquet')

    tolerancia = widget(st.number_input, 
        "Tolerância absoluta (m³/s)",
        min_value=0.0,
        value=0.01,
        step=0.01,
        format="%.6f",
        help="Maior diferença absoluta aceita entre a vazão incremental calculada e o Novo Modelo.",
        key="aba04_tolerancia",
    )
    arquivos = (
        arquivo_vazoes,
        arquivo_postos,
        arquivo_dger,
        arquivo_pmo,
        arquivo_hydros,
        arquivo_inflow,
    )
    if any(arquivo is None for arquivo in arquivos):
        st.info("Envie os seis arquivos para iniciar a validação.")
        return
    conteudos = tuple(arquivo.getvalue() for arquivo in arquivos if arquivo is not None)
    hash_arquivos = hashlib.sha256()
    for marcador, conteudo in zip(
        (b"VAZOES", b"POSTOS", b"DGER", b"PMO", b"HYDROS", b"INFLOW"),
        conteudos,
        strict=True,
    ):
        hash_arquivos.update(marcador)
        hash_arquivos.update(b"\0")
        hash_arquivos.update(conteudo)
    hash_arquivos.update(f"{float(tolerancia):.17g}".encode("ascii"))
    assinatura = hash_arquivos.hexdigest()
    chave_cache = "aba04_historico_resultado_cache"

    executar = widget(st.button, "Executar validação", type="primary", key="aba04_executar")
    if executar:
        try:
            with st.spinner("Lendo o binário e comparando o histórico mensal..."):
                calculado = validar_historico_vazoes(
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
    resultado: ResultadoValidacaoHistorico = cache["resultado"]

    st.caption(
        f"Histórico utilizado: {resultado.inicio_historico:%m/%Y} a "
        f"{resultado.fim_historico:%m/%Y}; {resultado.numero_postos_arquivo} "
        f"postos; codificação {resultado.byte_order}."
    )
    metricas_1 = st.columns(8)
    metricas_1[0].metric("Usinas Novo Modelo", resultado.total_usinas)
    metricas_1[1].metric("Meses utilizados", resultado.meses_utilizados)
    metricas_1[2].metric("Registros esperados", resultado.total_registros_esperados)
    metricas_1[3].metric("Comparados", resultado.total_comparados)
    metricas_1[4].metric("Conformes", resultado.total_conformes)
    metricas_1[5].metric("Divergentes", resultado.total_divergentes)
    metricas_1[6].metric("Ausentes", resultado.total_ausentes)
    metricas_1[7].metric("Extras no Novo Modelo", resultado.total_extras)
    if resultado.aprovada:
        st.success(
            "Validação aprovada: todo o histórico incremental está dentro da "
            f"tolerância de {resultado.tolerancia_m3s:.6f} m³/s."
        )
    else:
        st.error(
            "Validação reprovada: há divergências, registros ausentes/extras ou "
            "problemas no mapeamento de usinas e postos."
        )
    if resultado.maior_diferenca_m3s is not None:
        st.caption(
            "Maior diferença absoluta entre os registros comparados: "
            f"{resultado.maior_diferenca_m3s:.12g} m³/s."
        )
    if resultado.meses_futuros_ignorados:
        st.info(
            f"Foram ignorados {resultado.meses_futuros_ignorados} registros mensais "
            "posteriores ao mês anterior ao início do estudo."
        )
    if resultado.meses_iniciais_desconsiderados:
        st.info(
            f"O DGER.DAT determinou a desconsideração dos primeiros "
            f"{resultado.meses_iniciais_desconsiderados} meses do binário."
        )
    if resultado.total_incrementais_negativas:
        st.info(
            f"Foram calculadas {resultado.total_incrementais_negativas} vazões "
            "incrementais negativas; elas foram comparadas normalmente."
        )
    if resultado.total_problemas_estruturais:
        st.error(
            f"Foram encontrados {resultado.total_problemas_estruturais} registros "
            "com problemas estruturais de mapeamento ou posto."
        )

    aba_comparacao, aba_resumo, aba_postos, aba_diagnostico = st.tabs(
        [
            "Comparação por usina e mês",
            "Resumo por usina",
            "Resumo por posto",
            "Mapeamento e diagnóstico",
        ]
    )
    with aba_comparacao:
        f1, f2 = st.columns(2)
        with f1:
            filtro = widget(st.selectbox, 
                "Mostrar",
                [
                    "Somente problemas",
                    "Todos os registros",
                    "Somente conformes",
                    "Somente divergentes",
                ],
                key="aba04_filtro_resultado",
            )
        with f2:
            nomes = ["Todas"] + sorted(
                resultado.comparacao["nome_cobre"].unique().tolist()
            )
            usina = widget(st.selectbox, "Usina", nomes, key="aba04_filtro_usina")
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
    with aba_postos:
        st.caption(
            "Resumo da leitura direta do VAZOES.DAT no período efetivamente utilizado."
        )
        st.dataframe(resultado.resumo_postos, hide_index=True, use_container_width=True)
    with aba_diagnostico:
        st.markdown("##### Usina Novo Modelo × código NEWAVE × posto")
        st.dataframe(resultado.mapeamento, hide_index=True, use_container_width=True)
        st.markdown("##### Registros extras no Novo Modelo")
        if resultado.registros_extras.empty:
            st.success("Nenhum registro extra foi encontrado.")
        else:
            st.dataframe(
                resultado.registros_extras, hide_index=True, use_container_width=True
            )
        st.markdown("##### Postos cadastrados sem usina no Novo Modelo")
        st.caption(
            "Esses postos podem fazer parte da base hidrológica do NEWAVE sem "
            "representar, por si só, um erro de conversão."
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
            file_name="validacao_historico_vazoes.csv",
            mime="text/csv",
            use_container_width=True,
        )
    with d2:
        widget(st.download_button, 
            "Baixar resumo por usina",
            data=gerar_csv(resultado.resumo_usinas),
            file_name="resumo_historico_vazoes_por_usina.csv",
            mime="text/csv",
            use_container_width=True,
        )
    with d3:
        problemas = resultado.comparacao[
            resultado.comparacao["resultado"] != CONFORME
        ]
        widget(st.download_button, 
            "Baixar somente problemas",
            data=gerar_csv(problemas),
            file_name="problemas_historico_vazoes.csv",
            mime="text/csv",
            use_container_width=True,
        )
