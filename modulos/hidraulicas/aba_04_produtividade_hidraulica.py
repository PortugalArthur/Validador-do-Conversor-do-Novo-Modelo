"""Aba 4 — validação de produtividade hidráulica NEWAVE × Novo Modelo.

Usa PDTMED como referência NEWAVE e PRODT quando a usina não possui PDTMED.
Valores numéricos são classificados pela tolerância escolhida na interface.
"""

from __future__ import annotations

from app_unificada.integracao import entrada_compartilhada, arquivos_compartilhados, estado, widget
from app_unificada.filtros import intervalo_estagios, filtrar_estagios
import hashlib
import io
import json
import math
import re
from dataclasses import dataclass
from typing import Any

import pandas as pd
from pandas.api.types import is_bool_dtype, is_numeric_dtype

from .aba_01_usinas_hidraulicas import (
    STATUS_CONSIDERADOS,
    ErroLeitura,
    decodificar_texto,
    ler_configuracao_pmo,
    ler_dados_hidraulicos_pmo,
    ler_hydros_json,
    ler_usinas_com_expansao,
    normalizar_nome,
)


COINCIDENTE = "Coincidente"
DIVERGENTE = "Divergente"
EXCLUIDA = "Não comparável — exclusão justificada"
AMBIGUO = "Ambíguo"
NAO_COMPARAVEL = "Não comparável"
AUSENTE_COBRE = "Ausente no Novo Modelo"
ESTRUTURAL = "Inconsistência estrutural"
ESPECIFICA = "Específico por estágio"
PADRAO = "Padrão para todos os estágios"
CAMPO_PRODUTIVIDADE = "equivalent_productivity_mw_per_m3s"
COLUNAS_PARQUET = ("hydro_id", "stage_id", CAMPO_PRODUTIVIDADE)
NUMERO = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[EeDd][+-]?\d+)?"
RE_SECAO = re.compile(r"\*{3}[^*]+\*{3}")
RE_CONFIG = re.compile(r"^\s*CONFIGURACAO\s*:\s*(\d+)\s*$", re.I)
RE_CABECALHO = re.compile(
    r"^\s*USINA\s+PRODTM\s+PDTMIN\s+PDTMED\s+PDTMAX\s*$", re.I
)
RE_CABECALHO_PRODT = re.compile(r"^\s*USINA\s+PRODT\s*$", re.I)
RE_LINHA = re.compile(
    rf"^\s*(?P<nome>\S.*?)\s+(?P<prodtm>{NUMERO})\s+"
    rf"(?P<pdtmin>{NUMERO})\s+(?P<pdtmed>{NUMERO})\s+"
    rf"(?P<pdtmax>{NUMERO})\s*$"
)
RE_LINHA_PRODT = re.compile(
    rf"^\s*(?P<nome>\S.*?)\s+(?P<prodt>{NUMERO})\s*$"
)
RE_DELIMITADOR = re.compile(r"^\s*[Xx+|]?[-Xx+|]{3,}\s*$")
RE_CASO_PMO = re.compile(r"CASO\s*:\s*PMO\s*-\s*([A-ZÇ]+)\s*-\s*(\d{4})", re.I)
MESES_PMO = {
    "JANEIRO": 1, "FEVEREIRO": 2, "MARCO": 3, "MARÇO": 3, "ABRIL": 4,
    "MAIO": 5, "JUNHO": 6, "JULHO": 7, "AGOSTO": 8, "SETEMBRO": 9,
    "OUTUBRO": 10, "NOVEMBRO": 11, "DEZEMBRO": 12,
}


class ErroAba04(ValueError):
    """Arquivo ou estrutura que impede uma comparação segura."""


@dataclass(frozen=True)
class LeituraPdtmed:
    tabela: pd.DataFrame
    configuracoes: tuple[int, ...]
    avisos: tuple[str, ...]
    prodt: pd.DataFrame


@dataclass(frozen=True)
class ResultadoAba04:
    comparacao: pd.DataFrame
    depara: pd.DataFrame
    fallback_prodt: pd.DataFrame
    configuracoes: tuple[int, ...]
    configuracao_inicial: int
    total_linhas_parquet: int
    avisos: tuple[str, ...]

    @property
    def metricas(self) -> dict[str, int]:
        df = self.comparacao
        return {
            "Configurações": len(self.configuracoes),
            "Usinas comparadas": int(df.loc[df["resultado"].isin([COINCIDENTE, DIVERGENTE]), "codigo_newave"].nunique()),
            "Comparações": int(df["resultado"].isin([COINCIDENTE, DIVERGENTE]).sum()),
            "Coincidentes": int((df["resultado"] == COINCIDENTE).sum()),
            "Divergências": int((df["resultado"] == DIVERGENTE).sum()),
            "Usinas divergentes": int(df.loc[df["resultado"] == DIVERGENTE, "codigo_newave"].nunique()),
            "Não comparáveis": int((~df["resultado"].isin([COINCIDENTE, DIVERGENTE])).sum()),
        }


def configuracao_para_stage_id(configuracao: int, configuracao_inicial: int = 1) -> int:
    """Converte a configuração PMO no estágio Novo Modelo relativo ao início do estudo."""
    if isinstance(configuracao, bool) or not isinstance(configuracao, int) or configuracao < 1:
        raise ErroAba04("A CONFIGURACAO do PMO deve ser um inteiro positivo.")
    if (
        isinstance(configuracao_inicial, bool)
        or not isinstance(configuracao_inicial, int)
        or configuracao_inicial < 1
    ):
        raise ErroAba04("A configuração inicial do PMO deve ser um inteiro positivo.")
    if configuracao < configuracao_inicial:
        raise ErroAba04(
            f"A CONFIGURACAO {configuracao} é anterior à configuração inicial "
            f"{configuracao_inicial} do calendário do PMO."
        )
    return configuracao - configuracao_inicial


def ler_pdtmed(linhas: list[str]) -> LeituraPdtmed:
    """Lê PDTMED e PRODT apenas dentro da seção PRODUTIBILIDADE.

    PDTMED é a fonte prioritária; a tabela PRODT é guardada para preencher somente
    as usinas ausentes da tabela PDTMED da mesma configuração.
    """
    dentro = False
    encontrou_secao = False
    configuracao: int | None = None
    bloco_tem_pdtmed = False
    bloco_tem_prodt = False
    tipo_tabela: str | None = None
    inicio_tabela = 0
    atuais: list[dict[str, Any]] = []
    tabelas_pdtmed: dict[int, list[dict[str, Any]]] = {}
    tabelas_prodt: dict[int, list[dict[str, Any]]] = {}
    avisos: list[str] = []

    def fechar_tabela() -> None:
        nonlocal tipo_tabela, atuais, bloco_tem_pdtmed, bloco_tem_prodt
        if tipo_tabela is None:
            return
        if not atuais:
            raise ErroAba04(
                f"Tabela {tipo_tabela} vazia na linha {inicio_tabela}, configuração {configuracao}."
            )
        assert configuracao is not None
        nomes = [normalizar_nome(r["nome_referencia_newave"]) for r in atuais]
        if len(nomes) != len(set(nomes)):
            duplicados = sorted({nome for nome in nomes if nomes.count(nome) > 1})
            raise ErroAba04(
                f"Nome repetido na tabela {tipo_tabela} da configuração {configuracao}: {', '.join(duplicados)}. "
                "Não é possível distinguir essas linhas com segurança."
            )
        destino = tabelas_pdtmed if tipo_tabela == "PDTMED" else tabelas_prodt
        anterior = destino.get(configuracao)
        if anterior is not None:
            def conteudo(registros: list[dict[str, Any]]) -> dict[str, float]:
                return {
                    normalizar_nome(r["nome_referencia_newave"]): r["valor_newave_mw_por_m3s"]
                    for r in registros
                }
            if conteudo(anterior) != conteudo(atuais):
                raise ErroAba04(
                    f"CONFIGURACAO {configuracao} duplicada com conteúdo {tipo_tabela} incompatível."
                )
            avisos.append(
                f"Tabela {tipo_tabela} idêntica repetida na configuração {configuracao}; considerada uma única vez."
            )
        else:
            destino[configuracao] = atuais
        if tipo_tabela == "PDTMED":
            bloco_tem_pdtmed = True
        else:
            bloco_tem_prodt = True
        tipo_tabela = None
        atuais = []

    for numero_linha, linha in enumerate(linhas, 1):
        if not dentro:
            if "***PRODUTIBILIDADE***" in linha.upper():
                dentro = encontrou_secao = True
            continue
        if RE_SECAO.search(linha):
            fechar_tabela()
            break
        match = RE_CONFIG.fullmatch(linha)
        if match:
            fechar_tabela()
            if configuracao is not None and not (bloco_tem_pdtmed or bloco_tem_prodt):
                raise ErroAba04(f"CONFIGURACAO {configuracao} sem tabelas PDTMED/PRODT.")
            configuracao = int(match.group(1))
            configuracao_para_stage_id(configuracao)
            bloco_tem_pdtmed = False
            bloco_tem_prodt = False
            continue
        if linha.strip().upper().startswith("CONFIGURACAO"):
            raise ErroAba04(f"Não foi possível identificar CONFIGURACAO na linha {numero_linha}: {linha.strip()}")
        if RE_CABECALHO.fullmatch(linha):
            fechar_tabela()
            if configuracao is None:
                raise ErroAba04(f"Tabela PDTMED sem CONFIGURACAO associada na linha {numero_linha}.")
            tipo_tabela = "PDTMED"
            inicio_tabela = numero_linha
            continue
        if RE_CABECALHO_PRODT.fullmatch(linha):
            fechar_tabela()
            if configuracao is None:
                raise ErroAba04(f"Tabela PRODT sem CONFIGURACAO associada na linha {numero_linha}.")
            tipo_tabela = "PRODT"
            inicio_tabela = numero_linha
            continue
        if tipo_tabela is None or not linha.strip():
            continue
        if RE_DELIMITADOR.fullmatch(linha):
            if atuais:
                fechar_tabela()
            continue
        match = (RE_LINHA if tipo_tabela == "PDTMED" else RE_LINHA_PRODT).fullmatch(linha)
        if match is None:
            raise ErroAba04(
                f"Linha {tipo_tabela} malformada na linha {numero_linha}, configuração {configuracao}: {linha.strip()}"
            )
        campo_valor = "pdtmed" if tipo_tabela == "PDTMED" else "prodt"
        valor = float(match.group(campo_valor).replace("D", "E").replace("d", "e"))
        if not math.isfinite(valor):
            raise ErroAba04(f"Valor numérico não finito na tabela {tipo_tabela}, linha {numero_linha}.")
        registro = {
            "configuracao_pmo": configuracao,
            "nome_referencia_newave": match.group("nome").strip(),
            "valor_newave_mw_por_m3s": valor,
            "origem_valor_newave": tipo_tabela,
            "linha_pmo": numero_linha,
        }
        if tipo_tabela == "PDTMED":
            for campo in ("prodtm", "pdtmin", "pdtmed", "pdtmax"):
                registro[f"{campo}_mw_por_m3s"] = float(
                    match.group(campo).replace("D", "E").replace("d", "e")
                )
        else:
            registro["prodt_mw_por_m3s"] = valor
        atuais.append(registro)
    fechar_tabela()
    if not encontrou_secao:
        raise ErroAba04("Seção ***PRODUTIBILIDADE*** não encontrada no pmo.dat.")
    if configuracao is None:
        raise ErroAba04("Nenhuma CONFIGURACAO encontrada na seção PRODUTIBILIDADE.")
    if not tabelas_pdtmed and not tabelas_prodt:
        raise ErroAba04("Nenhuma tabela PDTMED/PRODT encontrada na seção PRODUTIBILIDADE.")
    if not (bloco_tem_pdtmed or bloco_tem_prodt):
        raise ErroAba04(f"CONFIGURACAO {configuracao} sem tabelas PDTMED/PRODT.")
    configs_pdtmed = set(tabelas_pdtmed)
    configs_prodt = set(tabelas_prodt)
    colunas = [
        "configuracao_pmo", "nome_referencia_newave", "valor_newave_mw_por_m3s",
        "origem_valor_newave", "linha_pmo", "prodtm_mw_por_m3s",
        "pdtmin_mw_por_m3s", "pdtmed_mw_por_m3s", "pdtmax_mw_por_m3s",
        "prodt_mw_por_m3s",
    ]
    tabela = pd.DataFrame([r for registros in tabelas_pdtmed.values() for r in registros], columns=colunas)
    prodt = pd.DataFrame([r for registros in tabelas_prodt.values() for r in registros], columns=colunas)
    return LeituraPdtmed(
        tabela, tuple(sorted(configs_pdtmed | configs_prodt)), tuple(avisos), prodt
    )


def montar_referencia_newave(leitura: LeituraPdtmed) -> pd.DataFrame:
    """Seleciona PDTMED quando disponível e PRODT apenas como fallback."""
    pdtmed = leitura.tabela.copy()
    chaves_pdtmed = set(
        zip(
            pdtmed["configuracao_pmo"].astype(int),
            pdtmed["nome_referencia_newave"].map(normalizar_nome),
        )
    )
    prodt = leitura.prodt.copy()
    usar_prodt = [
        (int(row.configuracao_pmo), normalizar_nome(row.nome_referencia_newave)) not in chaves_pdtmed
        for row in prodt.itertuples(index=False)
    ]
    referencia = pd.concat([pdtmed, prodt.loc[usar_prodt]], ignore_index=True)
    return referencia.sort_values(
        ["configuracao_pmo", "nome_referencia_newave"], ignore_index=True
    )


def _universo_pmo(linhas: list[str]) -> tuple[pd.DataFrame, tuple[str, ...]]:
    """Menor consolidação de ler_pmo da Aba 1, usando o texto já decodificado.

    As funções puras, os status e a regra estrutural de fictícias são os mesmos
    da Aba 1. Esta adaptação evita decodificar o PMO novamente e não altera a Aba 1.
    """
    configuracao, _ = ler_configuracao_pmo(linhas)
    dados = ler_dados_hidraulicos_pmo(linhas)
    configuracao["nome_normalizado"] = configuracao["nome_usina"].map(normalizar_nome)
    try:
        pmo = configuracao.merge(dados, on=["nome_normalizado", "posto"], how="left", validate="one_to_one")
    except pd.errors.MergeError as exc:
        raise ErroAba04("Cadastro PMO ambíguo por nome e posto; não é possível determinar o universo de usinas.") from exc
    sem_dados = pmo["produtibilidade_especifica"].isna()
    if sem_dados.any():
        raise ErroAba04("Dados hidráulicos do PMO ausentes para: " + ", ".join(pmo.loc[sem_dados, "nome_usina"]) + ".")
    existentes = pmo[pmo["status_newave"].isin({"EX", "EE"})]
    postos_com_geracao = set(existentes.loc[existentes["produtibilidade_especifica"] > 0.0, "posto"].astype(int))
    pmo["eh_ficticia"] = (
        pmo["status_newave"].isin({"EX", "EE"})
        & (pmo["produtibilidade_especifica"] == 0.0)
        & pmo["posto"].isin(postos_com_geracao)
    )
    expansoes = ler_usinas_com_expansao(linhas)
    sem_cronograma = pmo[pmo["status_newave"].isin({"EE", "NE"}) & ~pmo["nome_normalizado"].isin(expansoes)]
    avisos = () if sem_cronograma.empty else (
        "Usinas EE/NE sem cronograma de expansão localizado no PMO: " + ", ".join(sem_cronograma["nome_usina"]) + ".",
    )
    return pmo, avisos


def _validar_calendario_pmo(linhas: list[str]) -> dict[int, tuple[int, ...]]:
    """Monta a relação configuração PMO → estágios mensais do Novo Modelo.

    O quadro é impresso por ano-calendário, mas o estágio 0 é o mês inicial do
    estudo indicado no cabeçalho ``CASO : PMO``. Configurações repetidas após o
    início são aplicadas a todos os meses correspondentes.
    """
    dentro = False
    calendario: list[tuple[int, int, int]] = []
    for linha in linhas:
        if "CONFIGURACOES POR QUALQUER MODIFICACAO NA EXPANSAO" in linha:
            dentro = True
            continue
        if not dentro:
            continue
        if RE_SECAO.search(linha):
            break
        partes = linha.split()
        if len(partes) == 13 and re.fullmatch(r"\d{4}", partes[0]) and all(p.isdigit() for p in partes[1:]):
            ano = int(partes[0])
            calendario.extend((ano, mes, int(config)) for mes, config in enumerate(partes[1:], 1))
    if not calendario:
        return {}

    inicio: tuple[int, int] | None = None
    for linha in linhas:
        match = RE_CASO_PMO.search(linha.upper())
        if match and match.group(1) in MESES_PMO:
            inicio = (int(match.group(2)), MESES_PMO[match.group(1)])
            break
    if inicio is None:
        primeiro = next((i for i, (_, _, config) in enumerate(calendario) if config > 0), None)
        if primeiro is None:
            return {}
        calendario = calendario[primeiro:]
    else:
        try:
            primeiro = next(i for i, periodo in enumerate(calendario) if periodo[:2] == inicio)
        except StopIteration as exc:
            raise ErroAba04(
                "O mês inicial informado no cabeçalho do PMO não foi localizado no calendário de configurações."
            ) from exc
        calendario = calendario[primeiro:]

    valores = [config for _, _, config in calendario]
    if any(config < 1 for config in valores):
        raise ErroAba04("O calendário do PMO possui configuração nula após o início do estudo.")
    if any(atual not in (anterior, anterior + 1) for anterior, atual in zip(valores, valores[1:])):
        raise ErroAba04(
            "O calendário do PMO não apresenta uma configuração sequencial por mês. "
            "Não é possível determinar com segurança a relação entre CONFIGURACAO e stage_id deste deck."
        )
    por_configuracao: dict[int, list[int]] = {}
    for stage_id, config in enumerate(valores):
        por_configuracao.setdefault(config, []).append(stage_id)
    return {config: tuple(stages) for config, stages in por_configuracao.items()}


def _expandir_referencia_por_calendario(
    referencia: pd.DataFrame, calendario: dict[int, tuple[int, ...]]
) -> pd.DataFrame:
    """Replica os valores PMO pelos estágios mensais em que a configuração vigora."""
    if not calendario:
        return referencia.copy()
    partes: list[pd.DataFrame] = []
    for configuracao, grupo in referencia.groupby("configuracao_pmo", sort=False):
        stages = calendario.get(int(configuracao))
        if not stages:
            raise ErroAba04(
                f"CONFIGURACAO {configuracao} da produtividade não consta no calendário do PMO a partir do mês inicial do estudo."
            )
        for stage_id in stages:
            parte = grupo.copy()
            parte["stage_id_calendario"] = stage_id
            partes.append(parte)
    return pd.concat(partes, ignore_index=True)


def _ler_hydros(conteudo: bytes) -> pd.DataFrame:
    try:
        objeto = json.loads(conteudo.decode("utf-8-sig"))
        lista = objeto.get("hydros") if isinstance(objeto, dict) else None
        if not isinstance(lista, list) or not lista:
            raise ErroAba04("hydros.json não possui uma lista 'hydros' não vazia.")
        for posicao, item in enumerate(lista, 1):
            if not isinstance(item, dict):
                raise ErroAba04(f"Registro {posicao} inválido em hydros.json.")
            hid = item.get("id")
            if isinstance(hid, bool) or not isinstance(hid, int) or hid < 0:
                raise ErroAba04(f"ID inválido no registro {posicao} de hydros.json; esperado inteiro não negativo.")
            if not isinstance(item.get("name"), str) or not item["name"].strip():
                raise ErroAba04(f"Nome ausente ou inválido no registro {posicao} de hydros.json.")
        tabela, _ = ler_hydros_json(conteudo)
        return tabela
    except (UnicodeDecodeError, json.JSONDecodeError, ErroLeitura) as exc:
        raise ErroAba04(f"Não foi possível ler hydros.json: {exc}") from exc


def montar_depara(pmo: pd.DataFrame, hydros: pd.DataFrame) -> pd.DataFrame:
    """Associa PMO e Novo Modelo por nome normalizado quando a identidade é inequívoca.

    A posição das usinas pode variar entre decks e não define o ``hydro_id``. O nome
    é usado somente quando aparece uma única vez em cada cadastro; ambiguidades e
    ausências permanecem explícitas e nunca selecionam uma linha do parquet.
    """
    nomes_ambiguos = set(pmo.loc[pmo["nome_normalizado"].duplicated(False), "nome_normalizado"])
    nomes_cobre_ambiguos = set(hydros.loc[hydros["nome_normalizado"].duplicated(False), "nome_normalizado"])
    por_nome_cobre = hydros.set_index("nome_normalizado")
    registros = []
    for row in pmo.to_dict("records"):
        codigo = int(row["codigo_newave"])
        esperado = None
        hydro_id = None
        nome_cobre = None
        if bool(row["eh_ficticia"]):
            status, motivo = EXCLUIDA, "Usina fictícia excluída pela regra estrutural da Aba 1."
        elif row["status_newave"] not in STATUS_CONSIDERADOS:
            status, motivo = EXCLUIDA, "Usina não considerada pelo NEWAVE (NC)."
        elif row["nome_normalizado"] in nomes_ambiguos:
            status, motivo = AMBIGUO, "Mais de um código NEWAVE possui este nome normalizado no PMO."
        elif row["nome_normalizado"] in nomes_cobre_ambiguos:
            status, motivo = AMBIGUO, "Nome cadastral repetido em hydros.json; identidade do de-para não confirmada."
        elif row["nome_normalizado"] not in por_nome_cobre.index:
            status, motivo = AUSENTE_COBRE, "Nome da usina do PMO ausente em hydros.json."
        else:
            encontrado = por_nome_cobre.loc[row["nome_normalizado"]]
            nome_cobre = str(encontrado["nome_cobre"])
            hydro_id = esperado = int(encontrado["id_cobre"])
            status, motivo = "Associado", "Nome único confirmado nos cadastros PMO e Novo Modelo."
        registros.append({
            "codigo_newave": codigo,
            "nome_newave": row["nome_usina"],
            "nome_normalizado": row["nome_normalizado"],
            "posto": row["posto"],
            "status_newave": row["status_newave"],
            "eh_ficticia": row["eh_ficticia"],
            "hydro_id_esperado": esperado,
            "hydro_id": hydro_id,
            "nome_cobre": nome_cobre,
            "resultado": status,
            "motivo": motivo,
        })
    df = pd.DataFrame(registros).sort_values("codigo_newave", ignore_index=True)
    for coluna in ("codigo_newave", "hydro_id", "hydro_id_esperado"):
        df[coluna] = df[coluna].astype("Int64")
    return df


def ler_produtividade_parquet(conteudo: bytes) -> pd.DataFrame:
    try:
        df = pd.read_parquet(io.BytesIO(conteudo))
    except Exception as exc:
        raise ErroAba04(f"Não foi possível ler hydro_energy_productivity.parquet: {exc}") from exc
    ausentes = set(COLUNAS_PARQUET) - set(df.columns)
    if ausentes:
        raise ErroAba04("Colunas obrigatórias ausentes no parquet: " + ", ".join(sorted(ausentes)) + ".")
    if df.empty:
        raise ErroAba04("O parquet de produtividade não possui registros.")
    for coluna in COLUNAS_PARQUET:
        # Um campo stage_id do tipo Arrow null também representa somente padrões.
        if coluna == "stage_id" and df[coluna].isna().all():
            continue
        if is_bool_dtype(df[coluna]) or not is_numeric_dtype(df[coluna]):
            raise ErroAba04(f"Coluna {coluna} do parquet possui tipo inválido; esperado numérico.")
        nao_nulos = df[coluna].dropna()
        if not nao_nulos.map(math.isfinite).all():
            raise ErroAba04(f"Coluna {coluna} do parquet contém valor não finito.")
        if coluna in ("hydro_id", "stage_id") and ((nao_nulos < 0) | (nao_nulos % 1 != 0)).any():
            raise ErroAba04(f"Coluna {coluna} do parquet deve conter inteiros não negativos.")
    if df["hydro_id"].isna().any() or df[CAMPO_PRODUTIVIDADE].isna().any():
        raise ErroAba04("hydro_id e equivalent_productivity_mw_per_m3s não podem ser nulos no parquet.")
    df = df[list(COLUNAS_PARQUET)].copy()
    try:
        df["hydro_id"] = df["hydro_id"].astype("Int64")
        df["stage_id"] = df["stage_id"].astype("Int64")
    except (ValueError, TypeError, OverflowError) as exc:
        raise ErroAba04("IDs do parquet fora do intervalo de inteiros suportado.") from exc
    return df


def comparar_tabelas(
    referencia_newave: pd.DataFrame,
    depara: pd.DataFrame,
    produtividade: pd.DataFrame,
    tolerancia_numerica: float,
    configuracao_inicial: int = 1,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Resolve nomes no PMO e classifica a diferença absoluta pela tolerância."""
    if isinstance(tolerancia_numerica, bool) or not isinstance(
        tolerancia_numerica, (int, float)
    ) or not math.isfinite(float(tolerancia_numerica)) or tolerancia_numerica < 0:
        raise ErroAba04("A tolerância numérica deve ser finita e maior ou igual a zero.")
    tolerancia_numerica = float(tolerancia_numerica)
    por_nome = {nome: grupo for nome, grupo in depara.groupby("nome_normalizado")}
    por_chave: dict[tuple[int, int | None], list[float]] = {}
    inconsistencias: list[dict[str, Any]] = []
    for row in produtividade.to_dict("records"):
        stage_id = None if pd.isna(row["stage_id"]) else int(row["stage_id"])
        chave = (int(row["hydro_id"]), stage_id)
        por_chave.setdefault(chave, []).append(float(row[CAMPO_PRODUTIVIDADE]))
    for (hid, sid), valores in por_chave.items():
        if len(valores) > 1:
            inconsistencias.append({
                "categoria": "Chave duplicada no parquet", "hydro_id": hid, "stage_id": sid,
                "motivo": f"{len(valores)} linhas para a mesma chave; nenhum valor selecionado.",
            })
    ids_parquet = {hid for hid, _ in por_chave}
    registros: list[dict[str, Any]] = []
    for item in referencia_newave.to_dict("records"):
        config = int(item["configuracao_pmo"])
        stage_id = (
            int(item["stage_id_calendario"])
            if "stage_id_calendario" in item
            else configuracao_para_stage_id(config, configuracao_inicial)
        )
        registro = {
            "codigo_newave": None, "nome_newave": item["nome_referencia_newave"], "hydro_id": None,
            "configuracao_pmo": config, "stage_id": stage_id,
            "origem_valor_newave": item["origem_valor_newave"],
            "produtividade_newave_mw_por_m3s": float(item["valor_newave_mw_por_m3s"]),
            "produtividade_cobre_mw_por_m3s": None, "origem_produtividade_cobre": None,
            "diferenca_assinada_mw_por_m3s": None, "diferenca_absoluta_mw_por_m3s": None,
            "diferenca_percentual": None, "tolerancia_numerica_mw_por_m3s": tolerancia_numerica,
            "resultado": NAO_COMPARAVEL,
            "motivo": "", "problema_estrutural": True,
            "nome_referencia_pmo": item["nome_referencia_newave"], "linha_pmo": item["linha_pmo"],
        }
        grupo = por_nome.get(normalizar_nome(item["nome_referencia_newave"]))
        if grupo is None:
            registro["motivo"] = (
                f"Nome {item['origem_valor_newave']} não encontrado na configuração do próprio PMO."
            )
        elif len(grupo) > 1:
            registro["resultado"] = AMBIGUO
            registro["motivo"] = (
                f"Nome {item['origem_valor_newave']} corresponde a múltiplos códigos NEWAVE: "
                + ", ".join(grupo["codigo_newave"].astype(str)) + "."
            )
        else:
            usina = grupo.iloc[0]
            registro.update(codigo_newave=int(usina["codigo_newave"]), nome_newave=usina["nome_newave"])
            if usina["resultado"] != "Associado":
                registro.update(resultado=usina["resultado"], motivo=usina["motivo"], problema_estrutural=usina["resultado"] != EXCLUIDA)
            else:
                hid = int(usina["hydro_id"])
                registro["hydro_id"] = hid
                especificos = por_chave.get((hid, stage_id), [])
                padrao = por_chave.get((hid, None), [])
                if len(especificos) > 1 or len(padrao) > 1:
                    registro.update(resultado=ESTRUTURAL, motivo="Chave específica ou linha padrão duplicada no parquet.")
                elif not especificos and not padrao:
                    motivo = "hydro_id ausente no parquet." if hid not in ids_parquet else "Sem produtividade específica para este estágio e sem linha padrão."
                    registro.update(resultado=AUSENTE_COBRE, motivo=motivo)
                else:
                    valor = especificos[0] if especificos else padrao[0]
                    newave = registro["produtividade_newave_mw_por_m3s"]
                    diferenca = valor - newave
                    percentual = 100.0 * (diferenca / abs(newave)) if newave != 0.0 else None
                    if not math.isfinite(diferenca) or (percentual is not None and not math.isfinite(percentual)):
                        registro.update(resultado=ESTRUTURAL, motivo="Diferença fora do intervalo numérico suportado.")
                    else:
                        resultado_numerico = (
                            COINCIDENTE
                            if abs(diferenca) <= tolerancia_numerica
                            else DIVERGENTE
                        )
                        registro.update(
                            produtividade_cobre_mw_por_m3s=valor,
                            origem_produtividade_cobre=ESPECIFICA if especificos else PADRAO,
                            diferenca_assinada_mw_por_m3s=diferenca,
                            diferenca_absoluta_mw_por_m3s=abs(diferenca),
                            diferenca_percentual=percentual,
                            resultado=resultado_numerico,
                            problema_estrutural=False,
                            motivo=(
                                "Diferença absoluta menor ou igual à tolerância."
                                if resultado_numerico == COINCIDENTE
                                else "Diferença absoluta maior que a tolerância."
                            ),
                        )
        registros.append(registro)
        if registro["problema_estrutural"]:
            inconsistencias.append({
                "categoria": registro["resultado"], "codigo_newave": registro["codigo_newave"],
                "nome_newave": registro["nome_newave"], "hydro_id": registro["hydro_id"],
                "configuracao_pmo": config, "stage_id": stage_id,
                "linha_pmo": registro["linha_pmo"], "motivo": registro["motivo"],
            })
    df = pd.DataFrame(registros)
    for coluna in ("codigo_newave", "hydro_id", "configuracao_pmo", "stage_id", "linha_pmo"):
        df[coluna] = df[coluna].astype("Int64")
    for coluna in ("produtividade_cobre_mw_por_m3s", "diferenca_assinada_mw_por_m3s", "diferenca_absoluta_mw_por_m3s", "diferenca_percentual"):
        df[coluna] = pd.to_numeric(df[coluna], errors="raise")
    df = df.sort_values(["codigo_newave", "configuracao_pmo", "nome_referencia_pmo"], na_position="last", ignore_index=True)
    cols = ["categoria", "codigo_newave", "nome_newave", "hydro_id", "configuracao_pmo", "stage_id", "linha_pmo", "motivo"]
    problemas = pd.DataFrame(inconsistencias, columns=cols)
    for coluna in ("codigo_newave", "hydro_id", "configuracao_pmo", "stage_id", "linha_pmo"):
        problemas[coluna] = problemas[coluna].astype("Int64")
    return df, problemas


def executar_comparacao(
    pmo_bytes: bytes,
    parquet_bytes: bytes,
    hydros_bytes: bytes,
    tolerancia_numerica: float = 0.0001,
) -> ResultadoAba04:
    """Decodifica o PMO uma única vez e produz todas as tabelas antes dos filtros."""
    try:
        linhas = decodificar_texto(pmo_bytes).splitlines()
        leitura = ler_pdtmed(linhas)
        calendario = _validar_calendario_pmo(linhas)
        configuracao_inicial = next(iter(calendario), 1)
        pmo, avisos = _universo_pmo(linhas)
        hydros = _ler_hydros(hydros_bytes)
        depara = montar_depara(pmo, hydros)
        produtividade = ler_produtividade_parquet(parquet_bytes)
        referencia_newave = _expandir_referencia_por_calendario(
            montar_referencia_newave(leitura), calendario
        )
        comparacao, _ = comparar_tabelas(
            referencia_newave, depara, produtividade, tolerancia_numerica, configuracao_inicial
        )
        comparacao = comparacao.loc[~comparacao["problema_estrutural"]].copy()
        comparacao = comparacao.drop(columns="problema_estrutural").reset_index(drop=True)
    except ErroLeitura as exc:
        raise ErroAba04(str(exc)) from exc
    fallback_prodt = comparacao.loc[
        comparacao["origem_valor_newave"] == "PRODT",
        ["codigo_newave", "nome_newave", "hydro_id", "configuracao_pmo", "stage_id", "resultado"],
    ].copy()
    fallback_prodt["situacao"] = "PDTMED não disponível; PRODT utilizado"
    return ResultadoAba04(comparacao, depara, fallback_prodt, leitura.configuracoes, configuracao_inicial,
                         len(produtividade), avisos + leitura.avisos)


def gerar_csv(df: pd.DataFrame) -> bytes:
    return df.to_csv(index=False, sep=";", decimal=",", lineterminator="\n").encode("utf-8-sig")


def _assinatura_arquivos(
    *conteudos: bytes, tolerancia_numerica: float | None = None
) -> str:
    digest = hashlib.sha256(b"aba04-pdtmed-prodt-v2")
    for conteudo in conteudos:
        digest.update(len(conteudo).to_bytes(8, "big"))
        digest.update(conteudo)
    if tolerancia_numerica is not None:
        digest.update(repr(float(tolerancia_numerica)).encode("ascii"))
    return digest.hexdigest()


def filtrar_tabela(df: pd.DataFrame, texto: str = "", configuracoes: tuple[int, ...] = (),
                   resultado: str = "Todos", somente_problemas: bool = False) -> pd.DataFrame:
    mascara = pd.Series(True, index=df.index)
    if texto.strip():
        busca = pd.Series(False, index=df.index)
        for coluna in ("codigo_newave", "nome_newave", "hydro_id"):
            busca |= df[coluna].astype(str).str.contains(texto.strip(), case=False, regex=False, na=False)
        mascara &= busca
    if configuracoes:
        mascara &= df["configuracao_pmo"].isin(configuracoes)
    if resultado != "Todos":
        mascara &= df["resultado"] == resultado
    if somente_problemas:
        mascara &= df["resultado"] == DIVERGENTE
    return df.loc[mascara].copy()


def gerar_relatorio_metodologia_html() -> bytes:
    """Relatório autocontido sobre fontes, fallback e critério numérico."""
    html = """<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Metodologia — validação de produtividade NEWAVE × Novo Modelo</title>
<style>
body{font-family:Arial,sans-serif;max-width:980px;margin:32px auto;padding:0 24px;color:#172033;line-height:1.6}
h1,h2{color:#075985}h1{border-bottom:3px solid #38bdf8;padding-bottom:12px}
code,pre{background:#f1f5f9;padding:3px 5px}pre{padding:16px;white-space:pre-wrap}
table{border-collapse:collapse;width:100%;margin:16px 0}td,th{border:1px solid #cbd5e1;padding:10px;text-align:left}
th{background:#e0f2fe}.nota{background:#ecfeff;padding:16px;border-left:4px solid #0891b2}
@media print{body{max-width:none;margin:0}}
</style></head><body>
<h1>Validação de produtividade NEWAVE × Novo Modelo</h1>
<p class="nota">Toda grandeza numérica é validada pela tolerância configurada. Diferença absoluta
maior que a tolerância é Divergente; diferença menor ou igual é Coincidente.</p>
<h2>1. Valor de referência NEWAVE</h2>
<p>O próprio pmo.dat define: <strong>PDTMED - PROD. ASSOCIADA A ALTURA CORRESPONDENTE A 65% DO V.U.</strong></p>
<h3>Disponibilidade de PDTMED e representação a fio d’água</h3>
<p>No <code>pmo.dat</code>, a disponibilidade de PDTMED depende da forma de representação hidráulica
da usina no NEWAVE. Para usinas com reservatório e variação relevante de armazenamento, o modelo
calcula produtividades associadas a diferentes níveis, incluindo PDTMED, correspondente à altura
de queda associada a 65% do volume útil.</p>
<p>Para usinas representadas a fio d’água, com <code>VMIN = VMAX = VREF</code>, não há uma faixa
de armazenamento útil para definir essa referência intermediária da mesma forma. Nessa representação,
é utilizada uma produtividade equivalente representativa da usina, disponibilizada como PRODT.</p>
<h3>Seleção da grandeza na comparação</h3>
<p>Dentro de cada <code>CONFIGURACAO</code> da seção <code>***PRODUTIBILIDADE***</code>,
a prioridade é a coluna PDTMED da tabela <code>USINA PRODTM PDTMIN PDTMED PDTMAX</code>.
Se uma usina não aparece nessa tabela, a aba usa seu PRODT da tabela <code>USINA PRODT</code>
da mesma configuração. PDTMED igual a zero é um valor existente e não aciona o fallback.</p>
<pre>se existe PDTMED(usina, configuração): usar PDTMED
senão: usar PRODT(usina, configuração)</pre>
<p>A coluna “origem_valor_newave” registra PDTMED ou PRODT em cada comparação.</p>
<h2>2. Produtividade equivalente no Novo Modelo</h2>
<p>A fonte é <code>equivalent_productivity_mw_per_m3s</code> de
<code>hydro_energy_productivity.parquet</code>. A chave técnica é <code>hydro_id + stage_id</code>.</p>
<h2>3. Fontes e associação das usinas</h2>
<table><tr><th>Arquivo</th><th>Uso</th></tr>
<tr><td>pmo.dat</td><td>Cadastro hidráulico e tabelas PDTMED/PRODT por configuração.</td></tr>
<tr><td>hydros.json</td><td>Identificação do hydro_id pelo nome cadastral único no Novo Modelo.</td></tr>
<tr><td>hydro_energy_productivity.parquet</td><td>Produtividade por hydro_id e stage_id.</td></tr></table>
<ol><li>Decodificar o pmo.dat uma única vez e ler cadastro, PDTMED e PRODT.</li>
<li>Selecionar PDTMED ou o fallback PRODT por usina/configuração, preservando a linha de origem.</li>
<li>Normalizar caixa e espaços do nome para localizar o registro no mesmo pmo.dat e obter o código NEWAVE.</li>
<li>Aplicar os status EX, EE e NE e excluir as fictícias estruturais segundo a regra da Aba 1.</li>
<li>Associar a usina ao hydro_id quando seu nome normalizado é único no pmo.dat e no hydros.json. A posição das linhas
e o código NEWAVE não determinam o hydro_id.</li></ol>
<h2>4. Configuração e estágio</h2>
<pre>stage_id 0 = mês/ano inicial do estudo indicado no cabeçalho do pmo.dat</pre>
<p>A aba recorta o calendário no mês inicial do estudo e associa cada configuração aos estágios mensais em que
ela vigora. Configurações repetidas são aplicadas a todos os meses correspondentes; regressões, saltos ou meses
iniciais ausentes são informados como inconsistência do calendário.</p>
<h2>5. Valor específico e padrão</h2>
<ol><li>Procurar a chave exata <code>hydro_id + stage_id</code>.</li>
<li>Na ausência dela, utilizar uma única linha de <code>hydro_id + stage_id nulo</code>.</li>
<li>Registrar a origem como “Específico por estágio” ou “Padrão para todos os estágios”.</li></ol>
<p>Um padrão pode ser reutilizado em vários estágios. Um valor específico tem precedência sobre o padrão.</p>
<h2>6. Diferenças e resultados</h2>
<pre>diferença assinada = Novo Modelo − NEWAVE
diferença absoluta = |Novo Modelo − NEWAVE|
diferença percentual = 100 × (Novo Modelo − NEWAVE) / |NEWAVE|</pre>
<pre>diferença absoluta ≤ tolerância: Coincidente
diferença absoluta &gt; tolerância: Divergente</pre>
<p>Se o valor NEWAVE for zero, o percentual fica vazio. A divergência numérica reprova a validação.</p>
<table><tr><th>Resultado</th><th>Interpretação</th></tr>
<tr><td>Coincidente</td><td>Diferença absoluta menor ou igual à tolerância.</td></tr>
<tr><td>Divergente</td><td>Diferença absoluta maior que a tolerância.</td></tr>
<tr><td>Não comparável — exclusão justificada</td><td>Usina excluída pela regra da Aba 1; não é erro de conversão.</td></tr></table>
</body></html>"""
    return html.encode("utf-8")


def _mostrar_comparacao_pmo() -> None:
    """Renderiza a quarta aba seguindo o fluxo visual das demais validações."""
    from app_unificada.apresentacao import st

    st.subheader("Validação da produtividade NEWAVE × Novo Modelo")
    st.write(
        "A referência NEWAVE é a PDTMED do pmo.dat. Quando uma usina não "
        "possui PDTMED na configuração, a validação usa o PRODT da mesma usina "
        "e configuração. O valor é comparado, por código NEWAVE, hydro_id e "
        "estágio, com equivalent_productivity_mw_per_m3s do parquet. A coluna "
        "de origem informa se foi usado PDTMED ou PRODT."
    )
    widget(st.download_button, 
        "Baixar relatório completo da metodologia",
        data=gerar_relatorio_metodologia_html(),
        file_name="metodologia_aba_04_produtividade.html",
        mime="text/html",
        key="aba04_pdtmed_metodologia",
        help="O relatório pode ser aberto no navegador e impresso ou salvo como PDF.",
    )

    cols = st.columns(3)
    with cols[0]:
        arquivo_pmo = entrada_compartilhada('pmo.dat')
    with cols[1]:
        arquivo_parquet = entrada_compartilhada('system/hydro_energy_productivity.parquet')
    with cols[2]:
        arquivo_hydros = entrada_compartilhada('system/hydros.json')

    with st.expander("Tolerâncias da comparação", expanded=False):
        st.write(
            "Uma diferença absoluta menor ou igual à tolerância é considerada coincidente."
        )
        tolerancia = widget(st.number_input, 
            "Produtividade — MW/(m³/s)", min_value=0.0, value=0.0001,
            step=0.0001, format="%.10f", key="aba04_pdtmed_tolerancia",
        )

    arquivos_presentes = all(
        arquivo is not None
        for arquivo in (arquivo_pmo, arquivo_parquet, arquivo_hydros)
    )
    conteudos = (
        tuple(
            arquivo.getvalue()
            for arquivo in (arquivo_pmo, arquivo_parquet, arquivo_hydros)
        )
        if arquivos_presentes else ()
    )
    assinatura = (
        _assinatura_arquivos(
            *conteudos, tolerancia_numerica=float(tolerancia)
        )
        if arquivos_presentes else None
    )
    chave_cache = "aba04_pdtmed_cache"
    executar = widget(st.button, 
        "Executar validação da Aba 4", type="primary",
        disabled=not arquivos_presentes, key="aba04_pdtmed_executar",
    )
    if executar:
        try:
            with st.spinner(
                "Lendo as produtividades NEWAVE e comparando com o Novo Modelo..."
            ):
                resultado_calculado = executar_comparacao(
                    *conteudos, tolerancia_numerica=float(tolerancia)
                )
            estado[chave_cache] = {
                "assinatura": assinatura, "resultado": resultado_calculado,
            }
        except ErroAba04 as exc:
            estado.pop(chave_cache, None)
            st.error(f"Não foi possível executar a validação: {exc}")
            return
        except Exception as exc:
            estado.pop(chave_cache, None)
            st.error(f"Erro inesperado durante a validação da Aba 4: {exc}")
            return

    if not arquivos_presentes:
        st.caption(
            "Envie o pmo.dat, o hydro_energy_productivity.parquet e o hydros.json."
        )
        return
    cache = estado.get(chave_cache)
    if not cache:
        st.info("Clique em Executar validação da Aba 4 para comparar os arquivos.")
        return
    if cache.get("assinatura") != assinatura:
        st.warning(
            "Os arquivos ou a tolerância mudaram. Execute novamente a validação."
        )
        return
    resultado: ResultadoAba04 = cache["resultado"]

    for aviso in resultado.avisos:
        st.warning(aviso)
    metricas = [
        (rotulo, valor) for rotulo, valor in resultado.metricas.items()
        if rotulo != "Não comparáveis"
    ]
    for inicio in range(0, len(metricas), 4):
        linha_metricas = metricas[inicio:inicio + 4]
        for coluna, (rotulo, valor) in zip(
            st.columns(len(linha_metricas)), linha_metricas, strict=True
        ):
            coluna.metric(rotulo, valor)

    divergencias = int((resultado.comparacao["resultado"] == DIVERGENTE).sum())
    if resultado.metricas["Comparações"] == 0:
        st.info("Nenhuma comparação numérica foi realizada.")
    elif divergencias == 0:
        st.success("APROVADO: todas as comparações atendem ao critério numérico.")
    else:
        st.error(f"REPROVADO: {divergencias} divergência(s) numérica(s).")

    st.divider()
    busca_col, resultado_col = st.columns([2, 1])
    with busca_col:
        busca = widget(st.text_input, 
            "Filtrar por código NEWAVE, nome ou hydro_id", key="aba04_pdtmed_busca"
        )
    with resultado_col:
        status = widget(st.selectbox, 
            "Resultado",
            ["Todos", *sorted(resultado.comparacao["resultado"].unique())],
            key="aba04_pdtmed_status",
        )
    somente_problemas = widget(st.checkbox, 
        "Somente divergências", key="aba04_pdtmed_so_problemas"
    )
    intervalo = intervalo_estagios(resultado.comparacao["stage_id"], key="aba04_pdtmed_estagios")
    tabela = filtrar_estagios(filtrar_tabela(
        resultado.comparacao, busca, (), status, somente_problemas
    ), "stage_id", intervalo).drop(columns=[
        "origem_produtividade_cobre",
        "diferenca_assinada_mw_por_m3s",
        "motivo",
        "nome_referencia_pmo",
        "linha_pmo",
    ])
    st.write(
        f"{len(tabela):,} de {len(resultado.comparacao):,} registros exibidos. "
        "Valores em MW/(m³/s); percentual vazio quando o valor NEWAVE é zero."
    )
    colunas_numericas = (
        "produtividade_newave_mw_por_m3s",
        "produtividade_cobre_mw_por_m3s",
        "diferenca_absoluta_mw_por_m3s",
        "diferenca_percentual",
        "tolerancia_numerica_mw_por_m3s",
    )
    st.dataframe(
        tabela, hide_index=True, use_container_width=True,
        column_config={
            coluna: st.column_config.NumberColumn(coluna, format="%.6f")
            for coluna in colunas_numericas
        },
    )
    widget(st.download_button, 
        "Exportar comparação exibida em CSV", gerar_csv(tabela),
        "aba_04_produtividade_newave_vs_cobre.csv", "text/csv",
        key="aba04_pdtmed_csv",
    )


def mostrar_aba() -> None:
    """Mantém o teste PMO e acrescenta uma execução independente ao final."""
    from app_unificada.integracao import caso_atual, escopo
    from .validacao_produtividade_novo_modelo import mostrar_validacao_entradas

    _mostrar_comparacao_pmo()
    with escopo(caso_atual(), "hidraulicas", "aba04_entradas"):
        mostrar_validacao_entradas()
