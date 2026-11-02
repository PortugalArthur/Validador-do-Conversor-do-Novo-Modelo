"""Aba 5 — alterações hidráulicas por estágio e validação do TURBMAX NEWAVE.

As sete grandezas são calculadas diretamente das entradas NEWAVE e comparadas
ao Novo Modelo. Para ``max_turbined_m3s``, o lado NEWAVE usa a cota média integrada
entre VMIN e 65% do volume útil para regulação mensal e a cota única no VREF
para regulação diária/semanal. O Novo Modelo vem de ``hydros.json`` com as
substituições por estágio de ``hydro_bounds.parquet``.
A comparação é realizada por usina e estágio. A oitava grandeza,
``max_generation_mw``, tem motor independente de potência disponível, sem alterar
os cálculos das sete grandezas anteriores.
"""

from __future__ import annotations

from app_unificada.metodologias import texto_metodologia, html_metodologia
from app_unificada.integracao import entrada_compartilhada, arquivos_compartilhados, estado, widget, padrao
import hashlib
import io
import json
import math
import re
import tempfile
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

import pandas as pd

from .correspondencia_usinas import (
    ErroCorrespondencia, inteiro_valido, ler_documento, ler_identidades,
    referencias_orfas, resolver_correspondencia,
)
from .potencia_maxima_por_estagio import (
    GRANDEZA as GRANDEZA_POTENCIA, ROTULO as ROTULO_POTENCIA,
    TOLERANCIA as TOLERANCIA_POTENCIA, NAO_VERIFICAVEL, validar_potencia,
)


GRANDEZAS = (
    "min_storage_hm3",
    "max_storage_hm3",
    "min_turbined_m3s",
    "max_turbined_m3s",
    "min_outflow_m3s",
    "water_withdrawal_m3s",
    "min_generation_mw",
)

GRANDEZA_TURBMAX_NEWAVE = "max_turbined_m3s"
GRANDEZAS_COMPARADAS = (*GRANDEZAS, GRANDEZA_POTENCIA)
TIPO_COMPARACAO_NEWAVE_COBRE = "COMPARACAO_NEWAVE_COBRE"
TIPO_VALIDACAO_TURBMAX_NEWAVE = "VALIDACAO_TURBMAX_NEWAVE"

ROTULOS_GRANDEZAS = {
    "min_storage_hm3": "Volume mínimo (hm³)",
    "max_storage_hm3": "Volume máximo (hm³)",
    "min_turbined_m3s": "Turbinamento mínimo (m³/s)",
    "max_turbined_m3s": "TURBMAX — metodologia do NEWAVE (m³/s)",
    "min_outflow_m3s": "Vazão defluente mínima (m³/s)",
    "water_withdrawal_m3s": "Retirada/adição de água (m³/s)",
    "min_generation_mw": "Geração hidráulica mínima (MW)",
    GRANDEZA_POTENCIA: ROTULO_POTENCIA,
}

TOLERANCIAS_PADRAO = {
    "min_storage_hm3": 1e-4,
    "max_storage_hm3": 1e-4,
    "min_turbined_m3s": 1e-4,
    "max_turbined_m3s": 1e-4,
    "min_outflow_m3s": 1e-4,
    "water_withdrawal_m3s": 1e-6,
    "min_generation_mw": 1e-4,
}

BIG_M = 99990.0
POST_STUDY_YEAR = 9999
KTURB_POR_TIPO = {0: 0.5, 1: 0.5, 2: 0.2, 3: 0.5}
TIPOS_TEMPORAIS = frozenset(
    {"VAZMINT", "VMAXT", "VMINT", "CFUGA", "CMONT", "TURBMINT", "TURBMAXT"}
)
TIPOS_PERMANENTES = frozenset({"VAZMIN", "VOLMIN", "VOLMAX", "NUMCNJ", "NUMMAQ"})

STATUS_IGUAL = "IGUAL"
STATUS_DIVERGENTE = "DIVERGENTE"
VERSAO_RESULTADO = "potencia-disponivel-teif-ip-20261028-v5"


class ErroAba05(Exception):
    """Erro de fonte ou de estrutura que impede a validação da Aba 5."""


@dataclass(frozen=True)
class Horizonte:
    ano_inicio: int
    mes_inicio: int
    meses_estudo: int
    total_estagios: int
    anos_pos: int

    @property
    def ultimo_estagio_estudo(self) -> int:
        return self.meses_estudo - 1


@dataclass(frozen=True)
class DeckNewave:
    dger: Any
    confhd: pd.DataFrame
    cadastro_original: pd.DataFrame
    cadastro: pd.DataFrame
    modif: Any | None
    exph: pd.DataFrame | None
    dsvagua: pd.DataFrame | None
    ghmin: pd.DataFrame | None
    volref_saz: dict[int, dict[int, float]]
    horizonte: Horizonte
    arquivos_usados: tuple[str, ...]
    auditoria_modif: pd.DataFrame
    diagnosticos: pd.DataFrame
    tamanho_registro_hidr: int | None


@dataclass(frozen=True)
class ResultadoAba05:
    comparacao: pd.DataFrame
    newave: pd.DataFrame
    cobre: pd.DataFrame
    depara: pd.DataFrame
    exclusoes: pd.DataFrame
    auditoria_modif: pd.DataFrame
    diagnosticos: pd.DataFrame
    arquivos_usados: pd.DataFrame
    resumo_deck: dict[str, Any]
    cobertura: pd.DataFrame = field(default_factory=pd.DataFrame)
    completa: bool = True
    veredito: str = ""
    veredito_sete_grandezas: str = ""
    auditoria_potencia: pd.DataFrame = field(default_factory=pd.DataFrame)
    cobertura_potencia: pd.DataFrame = field(default_factory=pd.DataFrame)


# ---------------------------------------------------------------------------
# Infraestrutura de arquivos
# ---------------------------------------------------------------------------


def gerar_csv(df: pd.DataFrame) -> bytes:
    """Exporta valores decimais legíveis no Excel, independentemente do locale."""
    exportacao = df.copy()

    def decimal_para_excel(valor: Any, casas: int) -> str:
        if pd.isna(valor):
            return ""
        # O apóstrofo é o prefixo de texto do Excel: impede que uma instalação
        # configurada com ponto decimal interprete a vírgula como separador de milhar.
        return "'" + f"{float(valor):.{casas}f}".replace(".", ",")

    for coluna in exportacao.select_dtypes(include=["floating"]).columns:
        casas = 6 if coluna == "tolerancia" else 2
        exportacao[coluna] = exportacao[coluna].map(
            lambda valor: decimal_para_excel(valor, casas)
        )

    return exportacao.to_csv(index=False, sep=";", encoding="utf-8-sig").encode("utf-8-sig")


def formatar_dataframe_ptbr(df: pd.DataFrame) -> pd.DataFrame:
    """Formata apenas a cópia exibida: vírgula decimal e nenhum milhar."""
    exibicao = df.copy()

    def formatar(valor: Any, casas: int) -> str:
        if pd.isna(valor):
            return ""
        texto = f"{float(valor):.{casas}f}"
        if texto == "-0":
            texto = "0"
        return texto.replace(".", ",")

    for coluna in exibicao.select_dtypes(include=["floating"]).columns:
        casas = 6 if coluna == "tolerancia" else 2
        exibicao[coluna] = exibicao[coluna].map(lambda valor: formatar(valor, casas))
    return exibicao


def _nome_base(nome: str) -> str:
    return Path(nome.replace("\\", "/")).name.upper()


def expandir_arquivos(arquivos: dict[str, bytes]) -> dict[str, bytes]:
    """Expande ZIPs em memória e rejeita colisões de nomes-base."""
    resultado: dict[str, bytes] = {}
    origens: dict[str, str] = {}

    def adicionar(nome: str, conteudo: bytes, origem: str) -> None:
        chave = _nome_base(nome)
        if chave == "PMO.DAT":
            return
        if chave in resultado and resultado[chave] != conteudo:
            raise ErroAba05(
                f"Há dois arquivos diferentes com o nome-base {chave}: "
                f"{origens[chave]} e {origem}."
            )
        resultado[chave] = conteudo
        origens[chave] = origem

    for nome, conteudo in arquivos.items():
        if nome.lower().endswith(".zip"):
            try:
                with zipfile.ZipFile(io.BytesIO(conteudo)) as pacote:
                    for item in pacote.infolist():
                        if not item.is_dir():
                            adicionar(item.filename, pacote.read(item), f"{nome}:{item.filename}")
            except zipfile.BadZipFile as exc:
                raise ErroAba05(f"O arquivo {nome} não é um ZIP válido.") from exc
        else:
            adicionar(nome, conteudo, nome)
    return resultado


def arquivos_de_diretorio(diretorio: str | Path) -> dict[str, bytes]:
    raiz = Path(diretorio)
    if not raiz.is_dir():
        raise ErroAba05(f"Diretório NEWAVE não encontrado: {raiz}")
    # PMO é excluído já na leitura, não apenas ignorado depois.
    return {
        str(caminho.relative_to(raiz)): caminho.read_bytes()
        for caminho in raiz.rglob("*")
        if caminho.is_file() and caminho.name.upper() != "PMO.DAT"
    }


def ler_arquivos_dat(arquivos: dict[str, bytes]) -> dict[str, str]:
    conteudo = arquivos.get("ARQUIVOS.DAT")
    if conteudo is None:
        return {}
    texto = conteudo.decode("latin-1", errors="replace")
    mapa: dict[str, str] = {}
    chaves = {
        "DADOS GERAIS": "DGER",
        "CONFIGURACAO HIDRAULICA": "CONFHD",
        "ALTERACAO DADOS USINAS HIDRO": "MODIF",
        "DADOS DE EXPANSAO HIDRAULICA": "EXPH",
        "ARQUIVO DSVAGUA": "DSVAGUA",
        "ARQUIVO GER. HIDR. MIN": "GHMIN",
        "ARQ. C/ VOLUME REF. SAZONAL": "VOLREF_SAZ",
    }
    for linha in texto.splitlines():
        if ":" not in linha:
            continue
        descricao, nome = linha.split(":", 1)
        chave = chaves.get(descricao.strip().upper())
        if chave:
            base = _nome_base(nome.strip())
            if base != "PMO.DAT":
                mapa[chave] = base
    return mapa


def _localizar(
    arquivos: dict[str, bytes],
    mapa: dict[str, str],
    chave: str,
    *nomes: str,
    obrigatorio: bool = False,
) -> tuple[str | None, bytes | None]:
    candidatos = [mapa[chave]] if chave in mapa else []
    candidatos.extend(nomes)
    for nome in candidatos:
        base = _nome_base(nome)
        if base == "PMO.DAT":
            continue
        if base in arquivos:
            return base, arquivos[base]
    if obrigatorio:
        raise ErroAba05(
            f"Arquivo NEWAVE obrigatório ausente para {chave}: "
            + ", ".join(candidatos)
        )
    return None, None


def _gravar_temporario(raiz: Path, nome: str, conteudo: bytes) -> Path:
    caminho = raiz / nome
    caminho.write_bytes(conteudo)
    return caminho


# ---------------------------------------------------------------------------
# Horizonte, universo e MODIF
# ---------------------------------------------------------------------------


def construir_horizonte(dger: Any) -> Horizonte:
    ano = int(dger.ano_inicio_estudo)
    mes = int(dger.mes_inicio_estudo)
    anos = int(dger.num_anos_estudo or 1)
    anos_pos = int(dger.num_anos_pos_estudo or 0)
    meses_estudo = (13 - mes) + (anos - 1) * 12
    return Horizonte(ano, mes, meses_estudo, meses_estudo + 12 * anos_pos, anos_pos)


def construir_calendario(horizonte: Horizonte) -> pd.DataFrame:
    datas = []
    for estagio in range(horizonte.total_estagios):
        deslocamento = horizonte.mes_inicio - 1 + estagio
        ano = horizonte.ano_inicio + deslocamento // 12
        mes = deslocamento % 12 + 1
        datas.append(
            {
                "stage_id": estagio,
                "data": pd.Timestamp(ano, mes, 1),
                "ano": ano,
                "mes": mes,
                "periodo": f"{mes:02d}/{ano:04d}",
                "pos_estudo": estagio >= horizonte.meses_estudo,
            }
        )
    return pd.DataFrame(datas)


def identificar_ficticias(confhd: pd.DataFrame, cadastro: pd.DataFrame) -> set[int]:
    existentes = confhd[confhd["usina_existente"].astype(str).str.strip().isin(["EX", "EE"])]
    rho: dict[int, float] = {}
    postos: dict[int, int] = {}
    for _, row in existentes.iterrows():
        codigo = int(row["codigo_usina"])
        if codigo not in cadastro.index:
            continue
        rho[codigo] = float(cadastro.loc[codigo, "produtibilidade_especifica"])
        postos[codigo] = int(row["posto"])
    postos_geradores = {postos[c] for c, valor in rho.items() if valor > 0.0}
    return {c for c, valor in rho.items() if valor == 0.0 and postos[c] in postos_geradores}


def identificar_enchimento(confhd: pd.DataFrame, exph: pd.DataFrame | None) -> set[int]:
    if exph is None or exph.empty:
        return set()
    ne = set(
        confhd.loc[confhd["usina_existente"] == "NE", "codigo_usina"].astype(int)
    )
    com_enchimento = set(
        exph.loc[exph["data_inicio_enchimento"].notna(), "codigo_usina"].astype(int)
    )
    return ne & com_enchimento


def identificar_usinas_materializadas(
    confhd: pd.DataFrame, cadastro: pd.DataFrame, exph: pd.DataFrame | None
) -> tuple[pd.DataFrame, pd.DataFrame, set[int]]:
    ficticias = identificar_ficticias(confhd, cadastro)
    enchimento = identificar_enchimento(confhd, exph)
    ativos: list[dict[str, Any]] = []
    excluidos: list[dict[str, Any]] = []
    for _, row in confhd.iterrows():
        codigo = int(row["codigo_usina"])
        status = str(row["usina_existente"]).strip()
        if status in {"EX", "EE"} and codigo not in ficticias:
            ativos.append(row.to_dict())
        elif codigo in enchimento:
            ativos.append(row.to_dict())
        else:
            motivo = "FICTICIA_ESTRUTURAL" if codigo in ficticias else f"STATUS_{status}"
            excluidos.append(
                {
                    "codigo_usina": codigo,
                    "nome_usina": str(row["nome_usina"]).strip(),
                    "status_confhd": status,
                    "motivo": motivo,
                }
            )
    ativos_df = pd.DataFrame(ativos, columns=confhd.columns).sort_values("codigo_usina").reset_index(drop=True)
    return ativos_df, pd.DataFrame(excluidos, columns=["codigo_usina", "nome_usina", "status_confhd", "motivo"]), ficticias


def _valor_registro(rec: Any, tipo: str) -> tuple[float | None, str | None]:
    if tipo in {"VAZMIN", "VAZMINT"}:
        return float(rec.vazao), None
    if tipo in {"VOLMIN", "VOLMAX", "VMINT", "VMAXT"}:
        return float(rec.volume), getattr(rec, "unidade", None)
    if tipo in {"TURBMINT", "TURBMAXT"}:
        return float(rec.turbinamento), None
    if tipo in {"CFUGA", "CMONT"}:
        return float(rec.nivel), None
    if tipo == "NUMCNJ":
        return float(rec.numero), None
    if tipo == "NUMMAQ":
        return float(rec.numero_maquinas), str(int(rec.conjunto))
    return None, None


def aplicar_modificacoes_permanentes(
    cadastro: pd.DataFrame, modif: Any | None, *, conteudo_modif: bytes | None = None
) -> tuple[pd.DataFrame, pd.DataFrame]:
    resultado = cadastro.copy()
    auditoria: list[dict[str, Any]] = []
    if modif is None and conteudo_modif is None:
        return resultado, pd.DataFrame()
    usinas = modif.usina() if modif is not None else []
    if usinas is not None and not isinstance(usinas, list):
        usinas = [usinas]
    for usina in usinas or []:
        codigo = int(usina.codigo)
        for ordem, rec in enumerate(modif.modificacoes_usina(codigo) or []):
            tipo = type(rec).__name__.upper()
            # A leitura textual abaixo é a fonte única destes dois comandos,
            # inclusive em versões do leitor que os retornam como DefaultRegister.
            bruto = getattr(rec, "data", None)
            token = bruto.split()[0].upper() if isinstance(bruto, str) and bruto.split() else tipo
            if conteudo_modif is not None and token in {"POTEFE", "VOLCOTA"}:
                continue
            valor, unidade = _valor_registro(rec, tipo)
            data_inicio = getattr(rec, "data_inicio", None)
            suportado = tipo in TIPOS_PERMANENTES or tipo in TIPOS_TEMPORAIS
            aplicado = False
            detalhe = ""
            if codigo not in resultado.index:
                detalhe = "Código ausente do HIDR.DAT"
            elif tipo == "VAZMIN":
                resultado.loc[codigo, "vazao_minima_historica"] = valor
                aplicado = True
            elif tipo == "VOLMIN":
                resultado.loc[codigo, "volume_minimo"] = valor
                aplicado = True
            elif tipo == "VOLMAX":
                resultado.loc[codigo, "volume_maximo"] = valor
                aplicado = True
            elif tipo == "NUMCNJ":
                resultado.loc[codigo, "numero_conjuntos_maquinas"] = int(valor or 0)
                aplicado = True
            elif tipo == "NUMMAQ":
                conjunto = int(unidade or 0)
                resultado.loc[codigo, f"maquinas_conjunto_{conjunto}"] = int(valor or 0)
                aplicado = True
            elif tipo in TIPOS_TEMPORAIS:
                detalhe = "Alteração temporal; aplicada na série por estágio"
            else:
                detalhe = "Tipo não aplicado pelo Novo Modelo 0.15.0"
            auditoria.append(
                {
                    "codigo_usina": codigo,
                    "ordem_no_bloco": ordem,
                    "tipo": tipo,
                    "data_inicio": data_inicio,
                    "valor": valor,
                    "unidade_ou_conjunto": unidade,
                    "suportado": suportado,
                    "aplicado_permanente": aplicado,
                    "detalhe": detalhe,
                }
            )
    if conteudo_modif is not None:
        resultado, extras = aplicar_modif_turbmax_textual(resultado, conteudo_modif)
        auditoria.extend(extras)
    return resultado, pd.DataFrame(auditoria)


def aplicar_modif_turbmax_textual(
    cadastro: pd.DataFrame, conteudo: bytes
) -> tuple[pd.DataFrame, list[dict[str, Any]]]:
    """Aplica POTEFE/VOLCOTA pelas entradas, sem depender de suporte do inewave.

    Preserva o HIDR original, a ordem dos comandos e zeros explícitos. Registros
    malformados interrompem a validação em vez de manter uma referência incompleta.
    """
    resultado = cadastro.copy(deep=True)
    auditoria: list[dict[str, Any]] = []
    codigo: int | None = None
    numero = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[EeDd][+-]?\d+)?")
    for linha, bruto in enumerate(conteudo.decode("latin-1").splitlines(), 1):
        partes = bruto.split()
        if not partes:
            continue
        tipo = partes[0].upper()
        if tipo == "USINA":
            try:
                codigo = int(partes[1])
                if codigo < 0:
                    raise ValueError()
            except (ValueError, IndexError) as exc:
                raise ErroAba05(f"MODIF.DAT linha {linha}: código USINA inválido.") from exc
            continue
        if tipo not in {"POTEFE", "VOLCOTA"}:
            continue
        prefixo = f"MODIF.DAT linha {linha}: {tipo}"
        if codigo is None:
            raise ErroAba05(f"{prefixo} sem bloco USINA.")
        quantidade = 2 if tipo == "POTEFE" else 5
        if len(partes) != quantidade + 1 or any(numero.fullmatch(p) is None for p in partes[1:]):
            raise ErroAba05(f"{prefixo} exige exatamente {quantidade} campos numéricos.")
        valores = [float(p.replace("D", "E").replace("d", "e")) for p in partes[1:]]
        if not all(math.isfinite(v) for v in valores):
            raise ErroAba05(f"{prefixo} contém valor não finito.")
        conjunto = None
        if tipo == "POTEFE":
            potencia, grupo = valores
            if potencia < 0 or grupo != int(grupo) or not 1 <= grupo <= 5:
                raise ErroAba05(f"{prefixo}: potência negativa ou conjunto inválido (esperado 1 a 5).")
            conjunto = int(grupo)
            campos = [f"potencia_nominal_conjunto_{conjunto}"]
            novos = [potencia]
        else:
            campos = [f"a{i}_volume_cota" for i in range(5)]
            novos = valores
        aplicado = codigo in resultado.index
        anteriores: list[float] = []
        if aplicado:
            if any(c not in resultado.columns or pd.isna(resultado.loc[codigo, c]) for c in campos):
                raise ErroAba05(f"{prefixo}: parâmetros ausentes no HIDR.DAT para a usina {codigo}.")
            anteriores = [float(resultado.loc[codigo, c]) for c in campos]
            for campo, valor in zip(campos, novos, strict=True):
                if resultado[campo].dtype.kind in "iu":
                    resultado[campo] = resultado[campo].astype(float)
                resultado.loc[codigo, campo] = valor
        auditoria.append({
            "codigo_usina": codigo, "ordem_no_bloco": None, "tipo": tipo,
            "data_inicio": None, "valor": novos[0] if tipo == "POTEFE" else json.dumps(novos),
            "unidade_ou_conjunto": str(conjunto) if conjunto is not None else None,
            "suportado": True, "aplicado_permanente": aplicado,
            "detalhe": "Aplicado à referência de TURBMAX" if aplicado else "Código ausente do HIDR.DAT",
            "linha_modif": linha, "texto_bruto": bruto,
            "campos_alterados": ", ".join(campos), "valores_anteriores": json.dumps(anteriores),
        })
    return resultado, auditoria


def extrair_alteracoes_temporais(
    modif: Any | None, codigos: set[int]
) -> dict[int, list[dict[str, Any]]]:
    resultado: dict[int, list[dict[str, Any]]] = {}
    if modif is None:
        return resultado
    for usina in modif.usina() or []:
        codigo = int(usina.codigo)
        if codigo not in codigos:
            continue
        for ordem, rec in enumerate(modif.modificacoes_usina(codigo)):
            tipo = type(rec).__name__.upper()
            if tipo not in TIPOS_TEMPORAIS:
                continue
            valor, unidade = _valor_registro(rec, tipo)
            dt = rec.data_inicio
            resultado.setdefault(codigo, []).append(
                {
                    "tipo": tipo,
                    "ano": int(dt.year),
                    "mes": int(dt.month),
                    "valor": float(valor),
                    "unidade": unidade,
                    "ordem": ordem,
                }
            )
    return resultado


def funcao_degrau(
    registros: Iterable[tuple[int, int, float]],
    transformar: Callable[[float], float],
    *,
    sazonalizar: bool,
    horizonte: Horizonte,
) -> dict[int, float]:
    mudancas = sorted(
        (
            max(0, (ano - horizonte.ano_inicio) * 12 + mes - horizonte.mes_inicio),
            valor,
        )
        for ano, mes, valor in registros
    )
    if not mudancas:
        return {}
    resultado: dict[int, float] = {}
    atual: float | None = None
    indice = 0
    for estagio in range(mudancas[0][0], horizonte.meses_estudo):
        while indice < len(mudancas) and mudancas[indice][0] <= estagio:
            bruto = mudancas[indice][1]
            atual = None if abs(bruto) >= BIG_M else transformar(bruto)
            indice += 1
        if atual is not None:
            resultado[estagio] = atual
    if horizonte.total_estagios <= horizonte.meses_estudo:
        return resultado
    if sazonalizar:
        padrao: dict[int, float] = {}
        for estagio in range(max(0, horizonte.meses_estudo - 12), horizonte.meses_estudo):
            if estagio in resultado:
                mes = (horizonte.mes_inicio - 1 + estagio) % 12 + 1
                padrao[mes] = resultado[estagio]
        for estagio in range(horizonte.meses_estudo, horizonte.total_estagios):
            mes = (horizonte.mes_inicio - 1 + estagio) % 12 + 1
            if mes in padrao:
                resultado[estagio] = padrao[mes]
    elif horizonte.ultimo_estagio_estudo in resultado:
        ultimo = resultado[horizonte.ultimo_estagio_estudo]
        for estagio in range(horizonte.meses_estudo, horizonte.total_estagios):
            resultado[estagio] = ultimo
    return resultado


# ---------------------------------------------------------------------------
# Leitura integral dos insumos necessários do deck
# ---------------------------------------------------------------------------


def ler_deck_newave(arquivos_brutos: dict[str, bytes]) -> DeckNewave:
    try:
        from inewave.newave import Confhd, Dger, Dsvagua, Exph, Ghmin, Hidr, Modif, VolrefSaz
    except ImportError as exc:
        raise ErroAba05("A dependência inewave 1.15.1 não está instalada.") from exc

    arquivos = expandir_arquivos(arquivos_brutos)
    mapa = ler_arquivos_dat(arquivos)
    localizados: dict[str, tuple[str | None, bytes | None]] = {
        "DGER": _localizar(arquivos, mapa, "DGER", "DGER.DAT", obrigatorio=True),
        "CONFHD": _localizar(arquivos, mapa, "CONFHD", "CONFHD.DAT", obrigatorio=True),
        # HIDR não é listado em ARQUIVOS.DAT nos decks usuais.
        "HIDR": _localizar(arquivos, mapa, "HIDR", "HIDR.DAT", obrigatorio=True),
        "MODIF": _localizar(arquivos, mapa, "MODIF", "MODIF.DAT"),
        "EXPH": _localizar(arquivos, mapa, "EXPH", "EXPH.DAT"),
        "DSVAGUA": _localizar(arquivos, mapa, "DSVAGUA", "DSVAGUA.DAT"),
        "GHMIN": _localizar(arquivos, mapa, "GHMIN", "GHMIN.DAT"),
        "VOLREF_SAZ": _localizar(
            arquivos, mapa, "VOLREF_SAZ", "VOLREF_SAZ.DAT", "VOLREFSAZ.DAT"
        ),
    }
    diagnosticos: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="validador_aba05_") as tmp:
        raiz = Path(tmp)

        def ler(chave: str, classe: Any) -> Any | None:
            nome, conteudo = localizados[chave]
            if conteudo is None:
                return None
            try:
                return classe.read(str(_gravar_temporario(raiz, nome or f"{chave}.DAT", conteudo)))
            except Exception as exc:
                raise ErroAba05(f"Falha ao ler {nome}: {exc}") from exc

        dger = ler("DGER", Dger)
        confhd_obj = ler("CONFHD", Confhd)
        hidr_obj = ler("HIDR", Hidr)
        modif = ler("MODIF", Modif)
        exph_obj = ler("EXPH", Exph)
        dsv_obj = ler("DSVAGUA", Dsvagua)
        ghmin_obj = ler("GHMIN", Ghmin)
        volref_obj = ler("VOLREF_SAZ", VolrefSaz)

    confhd = confhd_obj.usinas.copy()
    cadastro_original = hidr_obj.cadastro.copy()
    cadastro, auditoria = aplicar_modificacoes_permanentes(
        cadastro_original, modif, conteudo_modif=localizados["MODIF"][1]
    )
    exph = None if exph_obj is None else exph_obj.expansoes.copy()
    dsvagua = None if dsv_obj is None else dsv_obj.desvios.copy()
    ghmin = None if ghmin_obj is None else ghmin_obj.geracoes.copy()
    volref: dict[int, dict[int, float]] = {}
    if volref_obj is not None and volref_obj.volumes is not None:
        for _, row in volref_obj.volumes.iterrows():
            volref.setdefault(int(row["codigo_usina"]), {})[int(row["mes"])] = float(
                row["valor"]
            )
        # Uma linha inteiramente nula é sentinela de ausência de sazonalização.
        volref = {
            codigo: meses
            for codigo, meses in volref.items()
            if any(valor > 0.0 for valor in meses.values())
        }

    horizonte = construir_horizonte(dger)
    if int(getattr(dger, "num_anos_pos_sim_final", 0) or 0) != 0:
        diagnosticos.append(
            {
                "nivel": "ATENCAO",
                "codigo": "ANOS_POS_SIM_FINAL_NAO_SUPORTADO",
                "mensagem": "num_anos_pos_sim_final não integra o horizonte do Novo Modelo 0.15.0.",
            }
        )
    nao_suportados = auditoria.loc[~auditoria.get("suportado", pd.Series(dtype=bool))]
    for _, row in nao_suportados.iterrows():
        diagnosticos.append(
            {
                "nivel": "ATENCAO",
                "codigo": "MODIF_NAO_SUPORTADO",
                "mensagem": f"Usina {row['codigo_usina']}: {row['tipo']} não foi aplicado.",
            }
        )
    return DeckNewave(
        dger=dger,
        confhd=confhd,
        cadastro_original=cadastro_original,
        cadastro=cadastro,
        modif=modif,
        exph=exph,
        dsvagua=dsvagua,
        ghmin=ghmin,
        volref_saz=volref,
        horizonte=horizonte,
        arquivos_usados=tuple(sorted(nome for nome, conteudo in localizados.values() if conteudo is not None)),
        auditoria_modif=auditoria,
        diagnosticos=pd.DataFrame(diagnosticos),
        tamanho_registro_hidr=getattr(hidr_obj, "tamanho_registro", None),
    )


# ---------------------------------------------------------------------------
# Física hidráulica e séries auxiliares NEWAVE
# ---------------------------------------------------------------------------


def _avaliar_polinomio(coeficientes: Sequence[float], x: float) -> float:
    a0, a1, a2, a3, a4 = coeficientes
    return a0 + a1 * x + a2 * x**2 + a3 * x**3 + a4 * x**4


def _cota_media(coeficientes: Sequence[float], inferior: float, superior: float) -> float:
    if superior <= inferior:
        return _avaliar_polinomio(coeficientes, inferior)
    a0, a1, a2, a3, a4 = coeficientes

    def primitiva(v: float) -> float:
        return a0 * v + a1 * v**2 / 2 + a2 * v**3 / 3 + a3 * v**4 / 4 + a4 * v**5 / 5

    return (primitiva(superior) - primitiva(inferior)) / (superior - inferior)


def _aplicar_perda(queda_bruta: float, tipo: int, perda: float) -> float:
    if not math.isfinite(perda) or perda <= 0.0:
        return queda_bruta
    if tipo == 1:
        return queda_bruta * (1.0 - perda / 100.0)
    if tipo == 2:
        return queda_bruta - perda
    return queda_bruta


def _produtividade_pontual(
    cadastro: pd.Series,
    *,
    cfuga: float | None = None,
    cmont: float | None = None,
    volume_util_referencia: float | None = None,
) -> float:
    coef = [float(cadastro[f"a{i}_volume_cota"]) for i in range(5)]
    fuga = float(cadastro["canal_fuga_medio"]) if cfuga is None else cfuga
    if cmont is not None:
        queda = cmont - fuga
    elif all(c == 0.0 for c in coef):
        return 0.0
    else:
        vmin = float(cadastro["volume_minimo"])
        if volume_util_referencia is not None:
            volume = vmin + volume_util_referencia
        elif str(cadastro["tipo_regulacao"]).strip() == "M":
            vmax = float(cadastro["volume_maximo"])
            volume = vmin + 0.65 * (vmax - vmin)
        else:
            volume = float(cadastro["volume_referencia"])
        queda = _avaliar_polinomio(coef, volume) - fuga
    liquida = _aplicar_perda(
        queda, int(cadastro.get("tipo_perda", 0) or 0), float(cadastro.get("perdas", 0.0) or 0.0)
    )
    return float(cadastro.get("produtibilidade_especifica", 0.0) or 0.0) * liquida


def _disponibilidade(cadastro: pd.Series) -> float:
    teif = min(100.0, max(0.0, float(cadastro.get("teif", 0.0) or 0.0)))
    ip = min(100.0, max(0.0, float(cadastro.get("ip", 0.0) or 0.0)))
    return (1.0 - teif / 100.0) * (1.0 - ip / 100.0)


def _calcular_turbmax_newave_detalhado(
    cadastro: pd.Series,
    *,
    cfuga: float | None = None,
    cmont: float | None = None,
) -> dict[str, Any]:
    """Reproduz o TURBMAX do NEWAVE e expõe todas as parcelas do cálculo.

    Para regulação diária (D) ou semanal (S), a cota é avaliada no VREF,
    considerando VMIN = VMAX = VREF somente neste cálculo. Para regulação
    mensal, usa-se a cota média integrada entre ``VMIN`` e ``V65``.
    O limite da turbina e o limite do gerador são calculados
    separadamente; somente depois é aplicado o mínimo e o fator de
    disponibilidade conjunto de TEIF e IP.
    """
    conjuntos = int(cadastro.get("numero_conjuntos_maquinas", 0) or 0)
    q_efetiva_total = 0.0
    potencia_total = 0.0
    soma_altura_ponderada = 0.0
    maquinas_total = 0
    parametros_conjuntos: list[str] = []
    dados_conjuntos: list[tuple[int, float, float]] = []
    for conjunto in range(1, conjuntos + 1):
        n = int(cadastro.get(f"maquinas_conjunto_{conjunto}", 0) or 0)
        q = float(cadastro.get(f"vazao_nominal_conjunto_{conjunto}", 0.0) or 0.0)
        p = float(cadastro.get(f"potencia_nominal_conjunto_{conjunto}", 0.0) or 0.0)
        h = float(cadastro.get(f"queda_nominal_conjunto_{conjunto}", 0.0) or 0.0)
        q_efetiva_total += n * q
        potencia_total += n * p
        soma_altura_ponderada += n * h
        maquinas_total += n
        dados_conjuntos.append((n, q, h))
        parametros_conjuntos.append(f"C{conjunto}: n={n}; qef={q:g}; pef={p:g}; hef={h:g}")

    vmin = float(cadastro.get("volume_minimo", 0.0) or 0.0)
    vmax = float(cadastro.get("volume_maximo", 0.0) or 0.0)
    tipo_regulacao = str(cadastro.get("tipo_regulacao", "")).strip().upper()
    usa_vref = tipo_regulacao in {"D", "S"}
    vref = None
    if usa_vref:
        valor_vref = cadastro.get("volume_referencia")
        if valor_vref is None or pd.isna(valor_vref):
            raise ErroAba05("VREF ausente para calcular TURBMAX de usina com regulação D/S.")
        vref = float(valor_vref)
        if not math.isfinite(vref):
            raise ErroAba05("VREF inválido para calcular TURBMAX de usina com regulação D/S.")
        vmin = vmax = vref
    v65 = vmin + 0.65 * (vmax - vmin)
    coef = [float(cadastro.get(f"a{i}_volume_cota", 0.0) or 0.0) for i in range(5)]
    cota_media_65 = (
        _cota_media(coef, vmin, v65) if not all(c == 0.0 for c in coef) else math.nan
    )
    cota_montante_usada = float(cmont) if cmont is not None else cota_media_65
    canal_fuga = (
        float(cfuga)
        if cfuga is not None
        else float(cadastro.get("canal_fuga_medio", 0.0) or 0.0)
    )
    queda_bruta_65 = (
        cota_montante_usada - canal_fuga
        if math.isfinite(cota_montante_usada)
        else math.nan
    )
    tipo_perda = int(cadastro.get("tipo_perda", 0) or 0)
    perda = float(cadastro.get("perdas", 0.0) or 0.0)
    queda_liquida_65 = (
        _aplicar_perda(queda_bruta_65, tipo_perda, perda)
        if math.isfinite(queda_bruta_65)
        else math.nan
    )
    altura_efetiva = (
        soma_altura_ponderada / maquinas_total if maquinas_total > 0 else math.nan
    )
    tipo_turbina = int(cadastro.get("tipo_turbina", 0) or 0)
    expoente = KTURB_POR_TIPO.get(tipo_turbina, 0.5)
    rho = float(cadastro.get("produtibilidade_especifica", 0.0) or 0.0)
    disponibilidade = _disponibilidade(cadastro)

    dados_validos = (
        conjuntos > 0
        and maquinas_total > 0
        and rho > 0.0
        and math.isfinite(queda_liquida_65)
        and queda_liquida_65 > 0.0
        and math.isfinite(altura_efetiva)
        and altura_efetiva > 0.0
    )
    if dados_validos:
        # O engolimento é calculado conjunto a conjunto, pois cada conjunto pode
        # possuir sua própria altura efetiva. A altura média permanece exposta
        # apenas como variável de auditoria da usina.
        q_turbina_65 = sum(
            n * q * (queda_liquida_65 / h) ** expoente
            for n, q, h in dados_conjuntos
            if n > 0 and h > 0.0
        )
        limite_gerador = potencia_total / (rho * queda_liquida_65)
    else:
        q_turbina_65 = q_efetiva_total
        limite_gerador = math.inf
    limite_fisico = min(q_turbina_65, limite_gerador)
    turbmax = limite_fisico * disponibilidade

    return {
        "tipo_regulacao_turbmax": tipo_regulacao,
        "referencia_volume_turbmax": "VREF_FIXO" if usa_vref else "MEDIA_INTEGRADA_65",
        "volume_referencia_turbmax_hm3": vref,
        "volume_minimo_hm3": vmin,
        "volume_maximo_hm3": vmax,
        "volume_65_hm3": v65,
        "cota_montante_media_65_m": cota_media_65,
        "cmont_modif_m": cmont,
        "cota_montante_usada_m": cota_montante_usada,
        "cfuga_modif_m": cfuga,
        "canal_fuga_m": canal_fuga,
        "queda_bruta_65_m": queda_bruta_65,
        "tipo_perda": tipo_perda,
        "perda_hidraulica": perda,
        "queda_liquida_65_m": queda_liquida_65,
        "numero_conjuntos": conjuntos,
        "numero_maquinas": maquinas_total,
        "parametros_conjuntos": " | ".join(parametros_conjuntos),
        "vazao_efetiva_total_m3s": q_efetiva_total,
        "potencia_efetiva_total_mw": potencia_total,
        "altura_efetiva_media_m": altura_efetiva,
        "tipo_turbina": tipo_turbina,
        "expoente_turbina": expoente,
        "produtibilidade_especifica_mw_m3s_m": rho,
        "q_turbina_65_m3s": q_turbina_65,
        "limite_gerador_m3s": limite_gerador,
        "limite_determinante": "TURBINA" if q_turbina_65 <= limite_gerador else "GERADOR",
        "teif_pct": float(cadastro.get("teif", 0.0) or 0.0),
        "ip_pct": float(cadastro.get("ip", 0.0) or 0.0),
        "fator_disponibilidade": disponibilidade,
        "turbmax_calculado_m3s": turbmax,
    }


def _maximo_turbinado(cadastro: pd.Series) -> float:
    """Compatibilidade interna: devolve somente o TURBMAX NEWAVE."""
    return float(_calcular_turbmax_newave_detalhado(cadastro)["turbmax_calculado_m3s"])


def _estados_cfuga_cmont(
    alteracoes: list[dict[str, Any]], deck: DeckNewave
) -> list[tuple[float | None, float | None]]:
    """Repete estados vigentes do último ano, não registros antigos por mês.

    Compartilha a regra temporal já validada na aba 4. O DGER define a
    fronteira estudo/pós; a última alteração do MODIF não inicia sazonalização.
    Ausência de alteração continua None, e zero explícito continua zero.
    """
    from .produtividade_pelas_entradas import estados_temporais

    relevantes = [a for a in alteracoes if a["tipo"] in {"CFUGA", "CMONT"}]
    if not relevantes:
        return [(None, None)] * deck.horizonte.total_estagios
    try:
        flag = getattr(deck.dger, "sazonaliza_cfuga_cmont", 0)
        if flag is None:
            flag = 0
        if flag not in (0, 1):
            raise ValueError("DGER: sazonaliza_cfuga_cmont diferente de 0/1.")
        calendario = [d.date() for d in construir_calendario(deck.horizonte)["data"]]
        eventos = [
            {"tipo": alt["tipo"], "data": date(int(alt["ano"]), int(alt["mes"]), 1),
             "valor": float(alt["valor"]), "linha": ordem}
            for ordem, alt in enumerate(relevantes)
        ]
        if any(not math.isfinite(ev["valor"]) for ev in eventos):
            raise ValueError("CFUGA/CMONT contém valor não finito.")
        estados = estados_temporais(
            eventos, calendario, bool(flag), meses_estudo=deck.horizonte.meses_estudo
        )
    except (ValueError, TypeError, OverflowError) as exc:
        raise ErroAba05(f"Referência temporal de TURBMAX: {exc}") from exc
    return [
        (estado["CFUGA"]["valor"] if "CFUGA" in estado else None,
         estado["CMONT"]["valor"] if "CMONT" in estado else None)
        for estado in estados
    ]


def _serie_maximo_turbinado_calculado(
    cadastro: pd.Series,
    codigo: int,
    alteracoes: list[dict[str, Any]],
    deck: DeckNewave,
) -> tuple[list[float], list[str], float, list[dict[str, Any]]]:
    """Constrói a série física de TURBMAX segundo a metodologia do NEWAVE.

    Para uma configuração de máquinas constante, o cálculo físico na referência
    de volume correspondente à regulação é repetido nos estágios. Variações de expansão
    são aplicadas posteriormente, com novo cálculo para o subconjunto de máquinas
    disponível em cada estágio.
    """
    del codigo
    estados = _estados_cfuga_cmont(alteracoes, deck)
    auditoria: list[dict[str, Any]] = []
    valores: list[float] = []
    origens: list[str] = []
    for cfuga, cmont in estados:
        detalhes = _calcular_turbmax_newave_detalhado(
            cadastro, cfuga=cfuga, cmont=cmont
        )
        auditoria.append(detalhes)
        valores.append(float(detalhes["turbmax_calculado_m3s"]))
        complementos = []
        if cfuga is not None:
            complementos.append("CFUGA")
        if cmont is not None:
            complementos.append("CMONT")
        origens.append(
            ("HIDR_CALCULO_NEWAVE_VREF" if detalhes["referencia_volume_turbmax"] == "VREF_FIXO"
             else "HIDR_CALCULO_NEWAVE_65")
            + ("+MODIF_" + "+".join(complementos) if complementos else "")
        )
    valor = valores[0]
    return (
        valores,
        origens,
        valor,
        auditoria,
    )


def _ler_ghmin_por_estagio(deck: DeckNewave) -> dict[int, dict[int, float]]:
    df = deck.ghmin
    if df is None or df.empty:
        return {}
    df = df[df["patamar"] == 0]
    resultado: dict[int, dict[int, float]] = {}
    h = deck.horizonte
    for codigo, grupo in df.groupby("codigo_usina"):
        mudancas: list[tuple[int, float]] = []
        pos: dict[int, float] = {}
        for _, row in grupo.iterrows():
            dt = row["data"]
            if int(dt.year) == POST_STUDY_YEAR:
                pos[int(dt.month)] = float(row["geracao"])
            else:
                sid = max(0, (int(dt.year) - h.ano_inicio) * 12 + int(dt.month) - h.mes_inicio)
                mudancas.append((sid, float(row["geracao"])))
        mudancas.sort()
        por_estagio: dict[int, float] = {}
        if mudancas:
            atual: float | None = None
            indice = 0
            for sid in range(mudancas[0][0], h.meses_estudo):
                while indice < len(mudancas) and mudancas[indice][0] <= sid:
                    atual = mudancas[indice][1]
                    indice += 1
                if atual is not None:
                    por_estagio[sid] = atual
        ultimo_ano: dict[int, float] = {}
        for sid in range(max(0, h.meses_estudo - 12), h.meses_estudo):
            if sid in por_estagio:
                mes = (h.mes_inicio - 1 + sid) % 12 + 1
                ultimo_ano[mes] = por_estagio[sid]
        for sid in range(h.meses_estudo, h.total_estagios):
            mes = (h.mes_inicio - 1 + sid) % 12 + 1
            if mes in pos:
                por_estagio[sid] = pos[mes]
            elif mes in ultimo_ano:
                por_estagio[sid] = ultimo_ano[mes]
        if por_estagio:
            resultado[int(codigo)] = por_estagio
    return resultado


def _ler_desvios_por_estagio(
    deck: DeckNewave,
    depara_codigo_id: dict[int, int],
    ficticias: set[int],
    codigos_esperados: set[int] | None = None,
) -> dict[tuple[int, int], float]:
    if (
        deck.dsvagua is None
        or deck.dsvagua.empty
        or int(getattr(deck.dger, "outros_usos_da_agua", 1) or 0) == 0
    ):
        return {}
    jusante = {
        int(row["codigo_usina"]): int(row["codigo_usina_jusante"] or 0)
        for _, row in deck.confhd.iterrows()
    }

    def resolver(codigo: int) -> int | None:
        visitados: set[int] = set()
        atual = codigo
        while atual and atual not in visitados:
            visitados.add(atual)
            if atual in ficticias:
                return None
            if atual in depara_codigo_id:
                return depara_codigo_id[atual]
            if codigos_esperados and atual in codigos_esperados:
                return None  # Não transferir água de usina sem identidade segura.
            atual = jusante.get(atual, 0)
        return None

    h = deck.horizonte
    acumulado: dict[tuple[int, int], float] = {}
    agrupado = deck.dsvagua.groupby(["codigo_usina", "data"], as_index=False)["valor"].sum()
    for _, row in agrupado.iterrows():
        hydro_id = resolver(int(row["codigo_usina"]))
        if hydro_id is None:
            continue
        dt = row["data"]
        sid = (int(dt.year) - h.ano_inicio) * 12 + int(dt.month) - h.mes_inicio
        if 0 <= sid < h.meses_estudo:
            chave = (hydro_id, sid)
            acumulado[chave] = acumulado.get(chave, 0.0) - float(row["valor"])
    por_usina: dict[int, dict[tuple[int, int], float]] = {}
    for (hid, sid), valor in acumulado.items():
        desloc = h.mes_inicio - 1 + sid
        por_usina.setdefault(hid, {})[(h.ano_inicio + desloc // 12, desloc % 12 + 1)] = valor
    for hid, datas in por_usina.items():
        ultimo_ano = max(ano for ano, _ in datas)
        padrao = {mes: valor for (ano, mes), valor in datas.items() if ano == ultimo_ano}
        for sid in range(h.meses_estudo, h.total_estagios):
            mes = (h.mes_inicio - 1 + sid) % 12 + 1
            if mes in padrao:
                acumulado[(hid, sid)] = padrao[mes]
    return acumulado


@dataclass(frozen=True)
class ProgramacaoExpansao:
    nova: bool
    entrada: int
    unidades: tuple[tuple[int, int, int], ...]  # conjunto, número da máquina, estágio
    iniciais: dict[int, int]

    def maquinas(self, estagio: int, ultimo_estagio_estudo: int) -> dict[int, int]:
        # O pós-estudo conserva a configuração do último estágio do estudo.
        sid = min(estagio, ultimo_estagio_estudo)
        online = {} if self.nova else self.iniciais.copy()
        for conjunto, _, data in self.unidades:
            if max(data, self.entrada) <= sid:
                online[conjunto] = online.get(conjunto, 0) + 1
        return online


def _programacao_expansao(codigo: int, deck: DeckNewave) -> ProgramacaoExpansao | None:
    if deck.exph is None or deck.exph.empty:
        return None
    linhas = deck.exph[deck.exph["codigo_usina"] == codigo]
    if linhas.empty:
        return None
    status = str(deck.confhd.set_index("codigo_usina").loc[codigo, "usina_existente"]).strip()
    nova = status == "NE"
    reg = deck.cadastro.loc[codigo]
    try:
        conjuntos = inteiro_valido(reg.get("numero_conjuntos_maquinas", 0), "NUMCNJ")
        iniciais = {g: inteiro_valido(reg.get(f"maquinas_conjunto_{g}", 0), "NUMMAQ")
                    for g in range(1, conjuntos + 1)}
    except ErroCorrespondencia as exc:
        raise ErroAba05(f"Usina {codigo}: {exc}") from exc
    enchimento = linhas[linhas["data_inicio_enchimento"].notna()]
    entrada = 0  # Entradas históricas estão disponíveis no primeiro estágio.
    if nova:
        if enchimento.empty:
            raise ErroAba05(f"Usina NE {codigo}: EXPH sem início de enchimento.")
        primeira = enchimento.iloc[0]
        inicio = primeira["data_inicio_enchimento"]
        duracao = inteiro_valido(primeira["duracao_enchimento"], "duração do enchimento")
        inicio_bruto = (int(inicio.year) - deck.horizonte.ano_inicio) * 12 + int(inicio.month) - deck.horizonte.mes_inicio
        entrada = max(max(0, inicio_bruto), inicio_bruto + duracao)
    unidades = []
    identidades = set()
    for _, row in linhas[linhas["data_entrada_operacao"].notna()].iterrows():
        dt = row["data_entrada_operacao"]
        sid = (int(dt.year) - deck.horizonte.ano_inicio) * 12 + int(dt.month) - deck.horizonte.mes_inicio
        try:
            conjunto = inteiro_valido(row["conjunto_maquina_entrada"], "conjunto EXPH")
            maquina = inteiro_valido(row["maquina_entrada"], "máquina EXPH")
        except ErroCorrespondencia as exc:
            raise ErroAba05(f"Usina {codigo}: {exc}") from exc
        if not 1 <= conjunto <= conjuntos or maquina < 1:
            raise ErroAba05(f"Usina {codigo}: conjunto/máquina EXPH fora do cadastro.")
        identidade = (conjunto, maquina)
        if identidade in identidades:
            raise ErroAba05(f"Usina {codigo}: máquina EXPH duplicada {identidade}; não somar registros.")
        identidades.add(identidade)
        if not nova and maquina <= iniciais[conjunto]:
            if sid <= 0:
                continue  # Entrada histórica já contada na configuração inicial.
            raise ErroAba05(f"Usina {codigo}: máquina {identidade} do EXPH já consta na configuração inicial.")
        unidades.append((conjunto, maquina, sid))
    return ProgramacaoExpansao(nova, entrada, tuple(unidades), iniciais)


def _contar_maquinas_online(
    unidades: list[tuple[int, int]], entrada: int, estagio: int
) -> dict[int, int]:
    return dict(Counter(conjunto for conjunto, sid in unidades if max(sid, entrada) <= estagio))


# ---------------------------------------------------------------------------
# Construção independente do lado NEWAVE
# ---------------------------------------------------------------------------


def construir_series_newave(
    deck: DeckNewave,
    depara: pd.DataFrame | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    selecionadas, exclusoes, ficticias = identificar_usinas_materializadas(
        deck.confhd, deck.cadastro, deck.exph
    )
    if depara is None or "hydro_id" not in depara:
        raise ErroAba05("Correspondência explícita com hydros.json é necessária; IDs não são inferidos pela posição.")
    ativos = depara.copy()
    if ativos.empty:
        calendario = construir_calendario(deck.horizonte)
        colunas = ["hydro_id", "codigo_usina", "nome_usina_newave", *calendario.columns]
        colunas += [c for g in GRANDEZAS for c in (g, f"base__{g}", f"temporal__{g}", f"origem__{g}")]
        vazio = pd.DataFrame(columns=list(dict.fromkeys(colunas)))
        return vazio, ativos.rename(columns={"nome_usina": "nome_usina_newave", "usina_existente": "status_confhd"}), exclusoes
    codigos = set(ativos["codigo_usina"].astype(int))
    codigo_para_id = dict(
        zip(ativos["codigo_usina"].astype(int), ativos["hydro_id"].astype(int), strict=True)
    )
    alteracoes = extrair_alteracoes_temporais(deck.modif, codigos)
    ghmin = _ler_ghmin_por_estagio(deck)
    desvios = _ler_desvios_por_estagio(deck, codigo_para_id, ficticias,
                                     set(selecionadas["codigo_usina"].astype(int)))
    calendario = construir_calendario(deck.horizonte)
    permanentes_por_codigo: dict[int, set[str]] = {}
    if not deck.auditoria_modif.empty:
        aplicadas = deck.auditoria_modif[deck.auditoria_modif["aplicado_permanente"]]
        for codigo, grupo in aplicadas.groupby("codigo_usina"):
            permanentes_por_codigo[int(codigo)] = set(grupo["tipo"].astype(str))

    linhas: list[dict[str, Any]] = []
    for _, planta in ativos.iterrows():
        codigo = int(planta["codigo_usina"])
        hydro_id = int(planta["hydro_id"])
        if codigo not in deck.cadastro.index:
            raise ErroAba05(f"Usina {codigo} do CONFHD.DAT ausente do HIDR.DAT.")
        reg = deck.cadastro.loc[codigo]
        alts = alteracoes.get(codigo, [])
        permanentes = permanentes_por_codigo.get(codigo, set())

        vmin_cadastro = float(reg["volume_minimo"])
        vmax_cadastro = float(reg["volume_maximo"])
        tipo_reg = str(reg.get("tipo_regulacao", "")).strip().upper()
        vmin_base = vmin_cadastro
        vmax_base = vmax_cadastro
        origem_vmin_base = "MODIF_VOLMIN" if "VOLMIN" in permanentes else "HIDR"
        origem_vmax_base = "MODIF_VOLMAX" if "VOLMAX" in permanentes else "HIDR"
        if tipo_reg in {"D", "S"}:
            vref = reg.get("volume_referencia")
            if vref is None or pd.isna(vref) or not math.isfinite(float(vref)):
                raise ErroAba05(f"Usina {codigo}: VREF ausente ou inválido para regulação D/S.")
            # Apenas o lado NEWAVE usa os limites efetivos no volume de referência.
            # O cadastro original e os valores lidos do Novo Modelo são preservados.
            vmin_base = vmax_base = float(vref)
            origem_vmin_base = origem_vmax_base = f"HIDR_REGULACAO_{tipo_reg}"

        qmin_base = float(reg.get("vazao_minima_historica", 0.0) or 0.0)
        origem_qmin = "MODIF_VAZMIN" if "VAZMIN" in permanentes else "HIDR"
        (
            max_turb_calc,
            origens_max_turb,
            max_turb_base,
            auditoria_turbmax,
        ) = _serie_maximo_turbinado_calculado(reg, codigo, alts, deck)

        por_tipo = {
            tipo: [a for a in alts if a["tipo"] == tipo] for tipo in TIPOS_TEMPORAIS
        }
        # D/S não possuem faixa de armazenamento mensal: VMINT/VMAXT não
        # reabrem os limites efetivos fixados em VREF.
        util = 0.0 if tipo_reg in {"D", "S"} else vmax_cadastro - vmin_cadastro

        def registros(tipo: str) -> list[tuple[int, int, float]]:
            return [(a["ano"], a["mes"], a["valor"]) for a in por_tipo[tipo]]

        pct_hm3 = lambda pct: vmin_cadastro + pct / 100.0 * util
        serie_vmint = (
            funcao_degrau(
                registros("VMINT"),
                pct_hm3,
                sazonalizar=int(getattr(deck.dger, "sazonaliza_vmint", 0) or 0) == 1,
                horizonte=deck.horizonte,
            )
            if util > 0.0
            else {}
        )
        serie_vmaxt = (
            funcao_degrau(
                registros("VMAXT"),
                pct_hm3,
                sazonalizar=int(getattr(deck.dger, "sazonaliza_vmaxt", 0) or 0) == 1,
                horizonte=deck.horizonte,
            )
            if util > 0.0
            else {}
        )
        identidade = lambda valor: valor
        serie_turbmin = funcao_degrau(
            registros("TURBMINT"), identidade, sazonalizar=False, horizonte=deck.horizonte
        )
        serie_turbmax = funcao_degrau(
            registros("TURBMAXT"), identidade, sazonalizar=False, horizonte=deck.horizonte
        )
        serie_vazmin = funcao_degrau(
            registros("VAZMINT"), identidade, sazonalizar=False, horizonte=deck.horizonte
        )
        serie_ghmin = ghmin.get(codigo, {})
        programacao = _programacao_expansao(codigo, deck)

        for _, est in calendario.iterrows():
            sid = int(est["stage_id"])
            valores = {
                "min_storage_hm3": vmin_base,
                "max_storage_hm3": vmax_base,
                "min_turbined_m3s": 0.0,
                "max_turbined_m3s": max_turb_calc[sid],
                "min_outflow_m3s": qmin_base,
                "water_withdrawal_m3s": desvios.get((hydro_id, sid), 0.0),
                "min_generation_mw": 0.0,
            }
            bases = {
                "min_storage_hm3": vmin_base,
                "max_storage_hm3": vmax_base,
                "min_turbined_m3s": 0.0,
                "max_turbined_m3s": max_turb_base,
                "min_outflow_m3s": qmin_base,
                "water_withdrawal_m3s": 0.0,
                "min_generation_mw": 0.0,
            }
            temporais: dict[str, float | None] = {g: None for g in GRANDEZAS}
            origens = {
                "min_storage_hm3": origem_vmin_base,
                "max_storage_hm3": origem_vmax_base,
                "min_turbined_m3s": "BASE_ZERO",
                "max_turbined_m3s": origens_max_turb[sid],
                "min_outflow_m3s": origem_qmin,
                "water_withdrawal_m3s": (
                    "DSVAGUA" if (hydro_id, sid) in desvios else "BASE_ZERO"
                ),
                "min_generation_mw": "BASE_ZERO",
            }
            mapas = (
                ("min_storage_hm3", serie_vmint, "MODIF_VMINT"),
                ("max_storage_hm3", serie_vmaxt, "MODIF_VMAXT"),
                ("min_turbined_m3s", serie_turbmin, "MODIF_TURBMINT"),
                ("min_outflow_m3s", serie_vazmin, "MODIF_VAZMINT"),
                ("min_generation_mw", serie_ghmin, "GHMIN_POS" if sid >= deck.horizonte.meses_estudo else "GHMIN"),
            )
            for grandeza, serie, origem in mapas:
                if sid in serie:
                    valor_temporal = serie[sid]
                    valores[grandeza] = valor_temporal
                    temporais[grandeza] = valor_temporal
                    origens[grandeza] = origem

            # TURBMAXT é a alteração temporal explícita do limite máximo.
            turbmaxt_declarado = serie_turbmax.get(sid)

            # A expansão altera a configuração de máquinas e exige novo cálculo.
            if isinstance(programacao, ProgramacaoExpansao):
                online = programacao.maquinas(sid, deck.horizonte.ultimo_estagio_estudo)
                reduzido = reg.copy()
                for conjunto in range(1, int(reg.get("numero_conjuntos_maquinas", 0) or 0) + 1):
                    reduzido[f"maquinas_conjunto_{conjunto}"] = int(online.get(conjunto, 0))
                detalhe_estagio = auditoria_turbmax[sid]
                detalhe_rampa = _calcular_turbmax_newave_detalhado(
                    reduzido,
                    cfuga=detalhe_estagio.get("cfuga_modif_m"),
                    cmont=detalhe_estagio.get("cmont_modif_m"),
                )
                valor_rampa = float(detalhe_rampa["turbmax_calculado_m3s"])
                valores["max_turbined_m3s"] = valor_rampa
                mudou = any(online.get(g, 0) != reg.get(f"maquinas_conjunto_{g}", 0)
                            for g in range(1, int(reg.get("numero_conjuntos_maquinas", 0) or 0) + 1))
                if mudou:
                    temporais["max_turbined_m3s"] = valor_rampa
                    origens["max_turbined_m3s"] += "+EXPH"
                for g in range(1, int(reg.get("numero_conjuntos_maquinas", 0) or 0) + 1):
                    detalhe_rampa[f"maquinas_disponiveis_conjunto_{g}"] = online.get(g, 0)
                detalhe_rampa["origem_configuracao_maquinas"] = "EXPH" if mudou else "HIDR_MODIF"
                auditoria_turbmax[sid] = detalhe_rampa
                completo = max((max(d, programacao.entrada) for _, _, d in programacao.unidades), default=programacao.entrada)
                if programacao.nova and sid < min(completo, deck.horizonte.meses_estudo):
                    valores["min_generation_mw"] = 0.0
                    temporais["min_generation_mw"] = 0.0
                    origens["min_generation_mw"] = "EXPH_PRE_OPERACAO"

            # A alteração explícita de MODIF é aplicada por último ao limite
            # final do estágio. O cálculo físico permanece disponível na
            # auditoria para explicar a origem do valor-base.
            if turbmaxt_declarado is not None:
                valores["max_turbined_m3s"] = float(turbmaxt_declarado)
                temporais["max_turbined_m3s"] = float(turbmaxt_declarado)
                origens["max_turbined_m3s"] = "MODIF_TURBMAXT"

            linha: dict[str, Any] = {
                "hydro_id": hydro_id,
                "codigo_usina": codigo,
                "nome_usina_newave": str(planta["nome_usina"]).strip(),
                "stage_id": sid,
                "data": est["data"],
                "periodo": est["periodo"],
                "pos_estudo": bool(est["pos_estudo"]),
                "turbmaxt_modif_m3s": turbmaxt_declarado,
            }
            linha.update(auditoria_turbmax[sid])
            for grandeza in GRANDEZAS:
                linha[grandeza] = float(valores[grandeza])
                linha[f"base__{grandeza}"] = float(bases[grandeza])
                linha[f"temporal__{grandeza}"] = temporais[grandeza]
                linha[f"origem__{grandeza}"] = origens[grandeza]
            linhas.append(linha)
    depara = ativos[
        ["codigo_usina", "hydro_id", "nome_usina", "usina_existente", "posto"]
    ].rename(columns={"nome_usina": "nome_usina_newave", "usina_existente": "status_confhd"})
    return pd.DataFrame(linhas), depara, exclusoes


# ---------------------------------------------------------------------------
# Construção independente do lado Novo Modelo
# ---------------------------------------------------------------------------


def _json_bytes(conteudo: bytes | str | Path) -> dict[str, Any]:
    try:
        return ler_documento(conteudo)
    except (ErroCorrespondencia, OSError, UnicodeError) as exc:
        raise ErroAba05(str(exc)) from exc


def ler_bases_hidraulicas_cobre(conteudo: bytes | str | Path) -> pd.DataFrame:
    try:
        ler_identidades(conteudo)
    except ErroCorrespondencia as exc:
        raise ErroAba05(str(exc)) from exc
    documento = _json_bytes(conteudo)
    hydros = documento.get("hydros")
    if not isinstance(hydros, list) or not hydros:
        raise ErroAba05("hydros.json não contém uma lista não vazia em 'hydros'.")
    linhas: list[dict[str, Any]] = []
    for hydro in hydros:
        reservatorio = hydro.get("reservoir") or {}
        geracao = hydro.get("generation") or {}
        defluencia = hydro.get("outflow") or {}
        linhas.append(
            {
                "hydro_id": inteiro_valido(hydro["id"]),
                "nome_usina_cobre": str(hydro.get("name", "")).strip(),
                "min_storage_hm3": reservatorio.get("min_storage_hm3"),
                "max_storage_hm3": reservatorio.get("max_storage_hm3"),
                "min_turbined_m3s": geracao.get("min_turbined_m3s"),
                "max_turbined_m3s": geracao.get("max_turbined_m3s"),
                "min_outflow_m3s": defluencia.get("min_outflow_m3s"),
                "water_withdrawal_m3s": 0.0,
                "min_generation_mw": geracao.get("min_generation_mw"),
            }
        )
    bases = pd.DataFrame(linhas)
    if bases["hydro_id"].duplicated().any():
        raise ErroAba05("hydros.json contém IDs de usina duplicados.")
    faltantes = [g for g in GRANDEZAS if bases[g].isna().any()]
    if faltantes:
        raise ErroAba05("Valores-base ausentes em hydros.json: " + ", ".join(faltantes))
    return bases.sort_values("hydro_id").reset_index(drop=True)


def ler_hydro_bounds(conteudo: bytes | str | Path) -> pd.DataFrame:
    try:
        if isinstance(conteudo, bytes):
            tabela = pd.read_parquet(io.BytesIO(conteudo))
        else:
            tabela = pd.read_parquet(conteudo)
    except Exception as exc:
        raise ErroAba05(f"Não foi possível ler hydro_bounds.parquet: {exc}") from exc
    obrigatorias = {"hydro_id", "stage_id", *GRANDEZAS}
    ausentes = sorted(obrigatorias - set(tabela.columns))
    if ausentes:
        raise ErroAba05("Colunas ausentes em hydro_bounds.parquet: " + ", ".join(ausentes))
    if tabela.duplicated(["hydro_id", "stage_id"]).any():
        raise ErroAba05("hydro_bounds.parquet contém pares (hydro_id, stage_id) duplicados.")
    try:
        tabela["hydro_id"] = tabela.hydro_id.map(inteiro_valido)
        tabela["stage_id"] = tabela.stage_id.map(lambda x: inteiro_valido(x, "stage_id"))
    except ErroCorrespondencia as exc:
        raise ErroAba05(str(exc)) from exc
    return tabela[["hydro_id", "stage_id", *GRANDEZAS]].copy()


def construir_series_cobre(
    hydros: bytes | str | Path, hydro_bounds: bytes | str | Path
) -> pd.DataFrame:
    bases = ler_bases_hidraulicas_cobre(hydros)
    limites = ler_hydro_bounds(hydro_bounds)
    if limites.empty:
        raise ErroAba05("hydro_bounds.parquet está vazio; não é possível inferir os estágios.")
    total_estagios = int(limites["stage_id"].max()) + 1
    if int(limites["stage_id"].min()) < 0:
        raise ErroAba05("hydro_bounds.parquet contém stage_id negativo.")
    grade = bases.assign(_chave=1).merge(
        pd.DataFrame({"stage_id": range(total_estagios), "_chave": 1}), on="_chave"
    ).drop(columns="_chave")
    renomear = {g: f"override__{g}" for g in GRANDEZAS}
    limites = limites.rename(columns=renomear)
    resultado = grade.merge(limites, on=["hydro_id", "stage_id"], how="left", validate="one_to_one")
    for grandeza in GRANDEZAS:
        resultado[f"base__{grandeza}"] = resultado[grandeza].astype(float)
        override = resultado[f"override__{grandeza}"]
        resultado[grandeza] = override.combine_first(resultado[grandeza]).astype(float)
        resultado[f"origem__{grandeza}"] = override.notna().map(
            {True: "HYDRO_BOUNDS", False: "HYDROS_JSON"}
        )
    return resultado.sort_values(["hydro_id", "stage_id"]).reset_index(drop=True)


# ---------------------------------------------------------------------------
# Comparação e validações estruturais
# ---------------------------------------------------------------------------


def _limitar_turbmaxt_ao_teto_declarado(bloco: pd.DataFrame) -> pd.DataFrame:
    """Aplica o domínio declarado no JSON; nunca usa o alvo lido do parquet.

    temporal_newave preserva o TURBMAXT bruto, base_cobre preserva o teto
    declarado e base_newave mantém o cálculo físico independente.
    """
    bloco = bloco.copy()
    declarados = bloco["origem_newave"].eq("MODIF_TURBMAXT") & bloco["temporal_newave"].notna()
    for indice in bloco.index[declarados]:
        if pd.isna(bloco.at[indice, "base_cobre"]):
            continue  # Preserva o diagnóstico existente de ausência/correspondência.
        original = float(bloco.at[indice, "temporal_newave"])
        teto = float(bloco.at[indice, "base_cobre"])
        if not math.isfinite(teto) or teto < 0.0:
            raise ErroAba05("Teto declarado de turbinamento inválido em hydros.json; TURBMAXT não foi limitado.")
        if original > teto:
            bloco.at[indice, "valor_newave"] = teto
            bloco.at[indice, "origem_newave"] = "MODIF_TURBMAXT_LIMITADO_AO_TETO_DECLARADO"
            bloco.at[indice, "referencia_lado_calculado"] = "TURBMAXT limitado ao teto declarado do Novo Modelo"
            bloco.at[indice, "observacao"] = (
                f"TURBMAXT limitado ao teto declarado em hydros.json: "
                f"{original:.17g} → {teto:.17g} m³/s."
            )
    return bloco


def normalizar_comparacao_longa(
    newave: pd.DataFrame,
    cobre: pd.DataFrame,
    tolerancias: dict[str, float] | None = None,
) -> pd.DataFrame:
    tolerancias = {**TOLERANCIAS_PADRAO, **(tolerancias or {})}
    chaves_newave = [
        "hydro_id", "codigo_usina", "nome_usina_newave", "stage_id", "data", "periodo", "pos_estudo"
    ]
    blocos: list[pd.DataFrame] = []
    for grandeza in GRANDEZAS:
        n = newave[
            [*chaves_newave, grandeza, f"base__{grandeza}", f"temporal__{grandeza}", f"origem__{grandeza}"]
        ].rename(
            columns={
                grandeza: "valor_newave",
                f"base__{grandeza}": "base_newave",
                f"temporal__{grandeza}": "temporal_newave",
                f"origem__{grandeza}": "origem_newave",
            }
        )
        c = cobre[
            ["hydro_id", "stage_id", "nome_usina_cobre", grandeza, f"base__{grandeza}", f"override__{grandeza}", f"origem__{grandeza}"]
        ].rename(
            columns={
                grandeza: "valor_cobre",
                f"base__{grandeza}": "base_cobre",
                f"override__{grandeza}": "temporal_cobre",
                f"origem__{grandeza}": "origem_cobre",
            }
        )
        bloco = n.merge(c, on=["hydro_id", "stage_id"], how="outer", validate="one_to_one")
        bloco.insert(0, "grandeza", grandeza)
        if grandeza == GRANDEZA_TURBMAX_NEWAVE:
            bloco.insert(1, "tipo_analise", TIPO_VALIDACAO_TURBMAX_NEWAVE)
            bloco.insert(2, "referencia_lado_calculado", "Metodologia de cálculo do NEWAVE")
        else:
            bloco.insert(1, "tipo_analise", TIPO_COMPARACAO_NEWAVE_COBRE)
            bloco.insert(2, "referencia_lado_calculado", "Valor calculado a partir das entradas NEWAVE")
        bloco["observacao"] = ""
        if grandeza == GRANDEZA_TURBMAX_NEWAVE:
            bloco = _limitar_turbmaxt_ao_teto_declarado(bloco)
        bloco["tolerancia"] = float(tolerancias[grandeza])
        bloco["diferenca"] = bloco["valor_newave"] - bloco["valor_cobre"]
        bloco["diferenca_absoluta"] = bloco["diferenca"].abs()

        def status(row: pd.Series) -> str:
            if pd.isna(row["valor_newave"]) or pd.isna(row["valor_cobre"]):
                return STATUS_DIVERGENTE
            if row["diferenca_absoluta"] <= row["tolerancia"]:
                return STATUS_IGUAL
            return STATUS_DIVERGENTE

        bloco["status"] = bloco.apply(status, axis=1)
        blocos.append(bloco)
    return pd.concat(blocos, ignore_index=True).sort_values(
        ["grandeza", "hydro_id", "stage_id"]
    ).reset_index(drop=True)


def validar_aba_05(
    arquivos_newave: dict[str, bytes],
    hydros_json: bytes | str | Path,
    hydro_bounds_parquet: bytes | str | Path,
    tolerancias: dict[str, float] | None = None,
    *, fontes_potencia: dict[str, Any] | None = None,
) -> ResultadoAba05:
    deck = ler_deck_newave(arquivos_newave)
    selecionadas, _, _ = identificar_usinas_materializadas(deck.confhd, deck.cadastro, deck.exph)
    try:
        associacao = resolver_correspondencia(selecionadas, hydros_json)
    except (ErroCorrespondencia, OSError, UnicodeError) as exc:
        raise ErroAba05(str(exc)) from exc
    newave, depara, exclusoes = construir_series_newave(deck, associacao.depara)
    cobre = construir_series_cobre(hydros_json, hydro_bounds_parquet)
    orfas = referencias_orfas(ler_hydro_bounds(hydro_bounds_parquet), associacao.identidades,
                            "hydro_bounds.parquet")
    if deck.horizonte.total_estagios != cobre["stage_id"].nunique():
        raise ErroAba05(
            "Horizontes incompatíveis: "
            f"NEWAVE={deck.horizonte.total_estagios} estágios e "
            f"Novo Modelo={cobre['stage_id'].nunique()} estágios."
        )
    nomes_cobre = cobre[["hydro_id", "nome_usina_cobre"]].drop_duplicates()
    depara = depara.merge(nomes_cobre, on="hydro_id", how="left", validate="one_to_one")
    comparacao = normalizar_comparacao_longa(newave, cobre[cobre.hydro_id.isin(depara.hydro_id)], tolerancias)
    expansao_pendente = []
    for _, row in selecionadas[selecionadas.usina_existente.astype(str).str.strip() == "EE"].iterrows():
        linhas = (deck.exph[deck.exph.codigo_usina == row.codigo_usina]
                  if deck.exph is not None and not deck.exph.empty else pd.DataFrame())
        if linhas.empty or not linhas.data_entrada_operacao.notna().any():
            expansao_pendente.append({"categoria": "EXPANSAO_NAO_RECONSTRUIDA", "codigo_newave": row.codigo_usina,
                                      "mensagem": "Usina EE sem programação de máquinas no EXPH; expansão não reconstruída."})
    diagnosticos = pd.concat([deck.diagnosticos, orfas, pd.DataFrame(expansao_pendente)], ignore_index=True)
    completa = associacao.completa and orfas.empty and not expansao_pendente
    veredito = ("Inconclusiva — correspondência incompleta" if not associacao.completa or not orfas.empty
                else "Inconclusiva — expansão não reconstruída" if expansao_pendente
                else "Aprovada" if not comparacao.empty and comparacao.status.eq(STATUS_IGUAL).all()
                else "Reprovada")
    veredito_sete = veredito
    # Fontes e cadastro exclusivos da potência: os sete motores acima permanecem intactos.
    fontes = expandir_arquivos(arquivos_newave)
    mapa = ler_arquivos_dat(fontes)
    _, modif_bytes = _localizar(fontes, mapa, "MODIF", "MODIF.DAT")
    _, exph_bytes = _localizar(fontes, mapa, "EXPH", "EXPH.DAT")
    metadados = dict(fontes_potencia or {})
    metadados.setdefault("modif_nao_utilizado", "MODIF" in mapa and not mapa["MODIF"].strip())
    erros_potencia = dict(metadados.get("erros_fontes") or {})
    for papel, chave, conteudo in (("MODIF.DAT", "MODIF", modif_bytes), ("EXPH.DAT", "EXPH", exph_bytes)):
        if mapa.get(chave) and conteudo is None:
            erros_potencia[papel] = f"{papel} declarado no ARQUIVOS.DAT, mas não encontrado."
    metadados["erros_fontes"] = erros_potencia
    tol_potencia = (tolerancias or {}).get(GRANDEZA_POTENCIA, TOLERANCIA_POTENCIA)
    if isinstance(tol_potencia, bool) or not isinstance(tol_potencia, (int, float)) or not math.isfinite(tol_potencia) or tol_potencia < 0:
        raise ErroAba05("A tolerância da potência deve ser um número finito e não negativo.")
    potencia = validar_potencia(
        deck, depara, construir_calendario(deck.horizonte), hydros_json, hydro_bounds_parquet,
        tol_potencia, modif_bytes=modif_bytes, exph_bytes=exph_bytes, **metadados,
    )
    if not potencia.comparacao.empty:
        comparacao = pd.concat([comparacao, potencia.comparacao.reindex(columns=comparacao.columns)], ignore_index=True)
        comparacao = comparacao.sort_values(["grandeza", "hydro_id", "stage_id"]).reset_index(drop=True)
    diagnosticos = pd.concat([diagnosticos, potencia.problemas], ignore_index=True)
    completa = bool(completa and potencia.completa)
    if potencia.falha:
        veredito = "Reprovada"
    elif veredito_sete.startswith("Inconclusiva"):
        veredito = veredito_sete
    elif veredito_sete == "Reprovada":
        veredito = veredito_sete
    elif not completa:
        veredito = "Inconclusiva — potência não integralmente verificável"
    else:
        veredito = "Aprovada" if not comparacao.empty else "Inconclusiva — nenhuma comparação"
    return ResultadoAba05(
        comparacao=comparacao,
        newave=newave,
        cobre=cobre,
        depara=depara,
        exclusoes=exclusoes,
        auditoria_modif=deck.auditoria_modif,
        diagnosticos=diagnosticos,
        cobertura=associacao.cobertura,
        completa=completa,
        veredito=veredito,
        veredito_sete_grandezas=veredito_sete,
        auditoria_potencia=potencia.auditoria,
        cobertura_potencia=potencia.comparacao,
        arquivos_usados=pd.DataFrame(
            {"arquivo_newave_usado": list(deck.arquivos_usados)}
        ),
        resumo_deck={
            "formato_hidr_bytes": deck.tamanho_registro_hidr,
            "inicio": f"{deck.horizonte.mes_inicio:02d}/{deck.horizonte.ano_inicio:04d}",
            "meses_estudo": deck.horizonte.meses_estudo,
            "total_estagios": deck.horizonte.total_estagios,
            "usinas_confhd": len(deck.confhd),
            "usinas_materializadas": newave["hydro_id"].nunique(),
            "usinas_newave_esperadas": len(selecionadas),
            "correspondencia_completa": associacao.completa,
            "registros_modif_por_tipo": (
                deck.auditoria_modif["tipo"].value_counts().sort_index().to_dict()
                if not deck.auditoria_modif.empty
                else {}
            ),
        },
    )


# ---------------------------------------------------------------------------
# Interface Streamlit
# ---------------------------------------------------------------------------


def _bytes_uploads(uploads: list[Any] | None) -> dict[str, bytes]:
    return {arquivo.name: arquivo.getvalue() for arquivo in uploads or []}


def _assinatura_arquivos(*grupos: dict[str, bytes]) -> str:
    resumo = hashlib.sha256()
    for grupo in grupos:
        for nome in sorted(grupo):
            resumo.update(nome.encode("utf-8"))
            resumo.update(grupo[nome])
    return resumo.hexdigest()


def _resumo_por_grandeza(comparacao: pd.DataFrame) -> pd.DataFrame:
    linhas = []
    for grandeza, grupo in comparacao.groupby("grandeza", sort=False):
        contagem = grupo["status"].value_counts()
        total = len(grupo)
        aceitos = int(contagem.get(STATUS_IGUAL, 0))
        linhas.append(
            {
                "grandeza": grandeza,
                "descrição": ROTULOS_GRANDEZAS[grandeza],
                "tipo_de_análise": grupo["tipo_analise"].iloc[0],
                "células": total,
                "iguais": aceitos,
                "divergentes": int(contagem.get(STATUS_DIVERGENTE, 0)),
                "acerto_percentual": 100.0 * aceitos / total if total else 0.0,
            }
        )
    return pd.DataFrame(linhas)


def _preparar_resultados_para_apresentacao(df: pd.DataFrame) -> pd.DataFrame:
    """Mantém nomes genéricos e inequívocos para cálculo e referência."""
    return df.copy()


def gerar_relatorio_metodologia_html() -> bytes:
    """Fontes, cálculos, unidades e prioridade dos valores comparados."""
    return html_metodologia("Alterações hidráulicas por estágio", texto_metodologia("hidraulicas.alteracoes"))


def mostrar_aba() -> None:
    """Renderiza a quinta aba do validador."""
    from app_unificada.apresentacao import st

    st.subheader("Alterações hidráulicas por estágio")
    widget(st.download_button, 
        "Baixar metodologia",
        data=gerar_relatorio_metodologia_html(),
        file_name="metodologia_aba_05_alteracoes_hidraulicas.html",
        mime="text/html",
        key="aba05_relatorio_metodologia",
        help="O relatório pode ser aberto no navegador e impresso ou salvo como PDF.",
    )

    coluna_nw, coluna_json, coluna_parquet = st.columns(3)
    with coluna_nw:
        uploads_newave = arquivos_compartilhados('newave')
    with coluna_json:
        upload_hydros = entrada_compartilhada('system/hydros.json')
    with coluna_parquet:
        upload_bounds = entrada_compartilhada('constraints/hydro_bounds.parquet')

    with st.expander("Tolerâncias por grandeza", expanded=False):
        tolerancias: dict[str, float] = {}
        colunas = st.columns(2)
        for indice, grandeza in enumerate(GRANDEZAS_COMPARADAS):
            with colunas[indice % 2]:
                tolerancias[grandeza] = widget(st.number_input, 
                    ROTULOS_GRANDEZAS[grandeza],
                    min_value=0.0,
                    value=padrao(f"aba05_tol_{grandeza}"),
                    format="%.10f",
                    key=f"aba05_tol_{grandeza}",
                )

    arquivos_nw = _bytes_uploads(uploads_newave)
    arquivo_json = upload_hydros.getvalue() if upload_hydros is not None else None
    arquivo_parquet = upload_bounds.getvalue() if upload_bounds is not None else None
    executar = widget(st.button, 
        "Executar validação da Aba 5",
        type="primary",
        disabled=not arquivos_nw or arquivo_json is None or arquivo_parquet is None,
        key="aba05_executar",
    )
    if executar:
        try:
            from app_unificada.integracao import caso_atual
            caso = caso_atual()
            metadados_potencia = {
                "modif_nao_utilizado": "MODIF.DAT" in caso.mapa and not caso.mapa["MODIF.DAT"].strip(),
                "erros_fontes": {p: caso.erros[p] for p in ("MODIF.DAT", "EXPH.DAT", "ARQUIVOS.DAT") if p in caso.erros},
            }
            for papel in ("MODIF.DAT", "EXPH.DAT"):
                if caso.mapa.get(papel) and caso.obter(papel) is None:
                    metadados_potencia["erros_fontes"][papel] = caso.motivo(papel)
            with st.spinner("Comparando as grandezas hidráulicas e a potência disponível por estágio..."):
                resultado = validar_aba_05(
                    arquivos_nw,
                    arquivo_json,
                    arquivo_parquet,
                    tolerancias,
                    fontes_potencia=metadados_potencia,
                )
            estado["aba05_resultado"] = resultado
            estado["aba05_versao_resultado"] = VERSAO_RESULTADO
            estado["aba05_assinatura"] = _assinatura_arquivos(
                arquivos_nw,
                {
                    "hydros.json": arquivo_json,
                    "hydro_bounds.parquet": arquivo_parquet,
                },
            )
        except ErroAba05 as exc:
            st.error(str(exc))
            estado.pop("aba05_resultado", None)
            return
        except Exception as exc:
            st.exception(exc)
            estado.pop("aba05_resultado", None)
            return

    resultado: ResultadoAba05 | None = estado.get("aba05_resultado")
    if resultado is not None and estado.get("aba05_versao_resultado") != VERSAO_RESULTADO:
        estado.pop("aba05_resultado", None)
        estado.pop("aba05_assinatura", None)
        resultado = None
    if resultado is None:
        st.caption("Envie o deck NEWAVE e os dois arquivos Novo Modelo.")
        return
    if arquivos_nw and arquivo_json is not None and arquivo_parquet is not None:
        assinatura = _assinatura_arquivos(
            arquivos_nw,
            {
                "hydros.json": arquivo_json,
                "hydro_bounds.parquet": arquivo_parquet,
            },
        )
        if assinatura != estado.get("aba05_assinatura"):
            st.warning("Os arquivos selecionados mudaram. Execute novamente a validação.")
            estado.pop("aba05_resultado", None)
            return

    comparacao = resultado.comparacao
    resultados_apresentacao = _preparar_resultados_para_apresentacao(comparacao)
    resumo = _resumo_por_grandeza(comparacao)
    divergencias = comparacao[comparacao["status"] == STATUS_DIVERGENTE]
    divergencias_apresentacao = _preparar_resultados_para_apresentacao(divergencias)
    if resultado.veredito == "Reprovada":
        st.error(f"REPROVADO: foram encontradas {len(divergencias)} divergências ou falhas de saída.")
    elif not resultado.completa:
        st.warning(resultado.veredito + ". Os pares identificados permanecem disponíveis para análise.")
    elif divergencias.empty and not comparacao.empty:
        st.success("APROVADO: todas as comparações atendem ao critério numérico.")
    else:
        st.error(f"REPROVADO: foram encontradas {len(divergencias)} divergências.")

    metricas = st.columns(4)
    contagem = comparacao["status"].value_counts()
    valores_metricas = (
        ("Células", len(comparacao)),
        ("Iguais", int(contagem.get(STATUS_IGUAL, 0))),
        ("Divergentes", int(contagem.get(STATUS_DIVERGENTE, 0))),
        ("Usinas divergentes", divergencias["hydro_id"].nunique()),
    )
    for coluna, (rotulo, valor) in zip(metricas, valores_metricas, strict=True):
        coluna.metric(rotulo, valor)

    st.divider()
    f1, f2, f3, f4 = st.columns([2, 2, 1, 1])
    with f1:
        grandezas = widget(st.multiselect, 
            "Grandezas",
            GRANDEZAS_COMPARADAS,
            default=list(GRANDEZAS_COMPARADAS),
            format_func=lambda g: ROTULOS_GRANDEZAS[g],
            key="aba05_filtro_grandeza",
        )
    with f2:
        busca = widget(st.text_input, "Código, nome ou hydro_id", key="aba05_busca")
    with f3:
        status_escolhidos = widget(st.multiselect, 
            "Status",
            [STATUS_IGUAL, STATUS_DIVERGENTE, NAO_VERIFICAVEL],
            default=[STATUS_IGUAL, STATUS_DIVERGENTE, NAO_VERIFICAVEL],
            key="aba05_status",
        )
    with f4:
        somente_divergencias = widget(st.checkbox, "Somente divergências", key="aba05_so_div")

    calendario_exibicao = comparacao if not comparacao.empty else resultado.cobre
    from app_unificada.filtros import intervalo_estagios, filtrar_estagios
    intervalo = intervalo_estagios(calendario_exibicao["stage_id"], key="aba05_estagios")
    filtrada = comparacao[
        comparacao["grandeza"].isin(grandezas)
        & comparacao["status"].isin(status_escolhidos)
    ].copy()
    filtrada = filtrar_estagios(filtrada, "stage_id", intervalo)
    if somente_divergencias:
        filtrada = filtrada[filtrada["status"] == STATUS_DIVERGENTE]
    if busca:
        alvo = re.escape(busca.upper())
        mascara = pd.Series(False, index=filtrada.index)
        for coluna in ("codigo_usina", "hydro_id", "nome_usina_newave", "nome_usina_cobre"):
            mascara |= filtrada[coluna].astype(str).str.upper().str.contains(alvo, na=False)
        filtrada = filtrada[mascara]
    filtrada_apresentacao = _preparar_resultados_para_apresentacao(filtrada)

    abas = st.tabs(
        ["Resumo", "Resultados", "Auditoria do cálculo NEWAVE", "Auditoria Novo Modelo", "De-para e exclusões", "Diagnósticos"]
    )
    with abas[0]:
        st.dataframe(
            formatar_dataframe_ptbr(resumo), use_container_width=True, hide_index=True
        )
        widget(st.download_button, 
            "Exportar resultados completos",
            gerar_csv(resultados_apresentacao),
            "resultados_grandezas_hidraulicas_temporais_completos.csv",
            "text/csv",
        )
        widget(st.download_button, 
            "Exportar divergências",
            gerar_csv(divergencias_apresentacao),
            "divergencias_grandezas_hidraulicas_temporais.csv",
            "text/csv",
        )
    with abas[1]:
        st.dataframe(
            formatar_dataframe_ptbr(filtrada_apresentacao), use_container_width=True, hide_index=True
        )
    with abas[2]:
        colunas_auditoria = [
            "codigo_usina", "hydro_id", "nome_usina_newave", "stage_id", "periodo",
            "tipo_regulacao_turbmax", "referencia_volume_turbmax", "volume_referencia_turbmax_hm3",
            "volume_minimo_hm3", "volume_maximo_hm3", "volume_65_hm3",
            "cota_montante_media_65_m", "cmont_modif_m", "cota_montante_usada_m",
            "cfuga_modif_m", "canal_fuga_m", "queda_bruta_65_m",
            "tipo_perda", "perda_hidraulica", "queda_liquida_65_m",
            "parametros_conjuntos", "vazao_efetiva_total_m3s",
            "potencia_efetiva_total_mw", "altura_efetiva_media_m", "tipo_turbina",
            "expoente_turbina", "produtibilidade_especifica_mw_m3s_m",
            "q_turbina_65_m3s", "limite_gerador_m3s", "limite_determinante",
            "teif_pct", "ip_pct", "fator_disponibilidade", "turbmaxt_modif_m3s",
            "turbmax_calculado_m3s", "max_turbined_m3s",
            "origem__max_turbined_m3s", "turbmax_cobre_m3s",
            "diferenca", "status",
        ]
        colunas_auditoria += [c for c in resultado.newave.columns
                              if c.startswith("maquinas_disponiveis_conjunto_") or c == "origem_configuracao_maquinas"]
        referencia_cobre = resultado.cobre[
            ["hydro_id", "stage_id", GRANDEZA_TURBMAX_NEWAVE]
        ].rename(columns={GRANDEZA_TURBMAX_NEWAVE: "turbmax_cobre_m3s"})
        auditoria_turbmax = resultado.newave.merge(
            referencia_cobre,
            on=["hydro_id", "stage_id"],
            how="left",
            validate="one_to_one",
        )
        situacao_turbmax = comparacao[
            comparacao["grandeza"].eq(GRANDEZA_TURBMAX_NEWAVE)
        ][["hydro_id", "stage_id", "diferenca", "status"]]
        auditoria_turbmax = auditoria_turbmax.merge(
            situacao_turbmax,
            on=["hydro_id", "stage_id"],
            how="left",
            validate="one_to_one",
        )
        auditoria_turbmax = auditoria_turbmax.reindex(columns=colunas_auditoria)
        st.markdown("**TURBMAX: entradas NEWAVE → cálculo a 65% → valor Novo Modelo → resultado**")
        st.dataframe(
            formatar_dataframe_ptbr(auditoria_turbmax[colunas_auditoria]),
            use_container_width=True,
            hide_index=True,
        )
        widget(st.download_button, 
            "Exportar auditoria completa do TURBMAX NEWAVE",
            gerar_csv(auditoria_turbmax[colunas_auditoria]),
            "auditoria_turbmax_newave.csv",
            "text/csv",
        )
        widget(st.download_button, 
            "Exportar auditoria MODIF",
            gerar_csv(resultado.auditoria_modif),
            "auditoria_modificacoes_newave.csv",
            "text/csv",
        )
        st.markdown("**Potência nominal total: cadastro NEWAVE, máquinas em operação e valor convertido**")
        st.dataframe(formatar_dataframe_ptbr(resultado.auditoria_potencia), use_container_width=True, hide_index=True)
        widget(st.download_button, "Exportar auditoria da potência máxima por estágio",
            gerar_csv(resultado.auditoria_potencia), "auditoria_potencia_maxima_estagios.csv", "text/csv", key="aba05_auditoria_potencia")
    with abas[3]:
        st.dataframe(
            formatar_dataframe_ptbr(
                filtrada[
                    ["grandeza", "hydro_id", "nome_usina_cobre", "stage_id", "periodo", "base_cobre", "temporal_cobre", "valor_cobre", "origem_cobre"]
                ]
            ),
            use_container_width=True,
            hide_index=True,
        )
        widget(st.download_button, 
            "Exportar série Novo Modelo",
            gerar_csv(resultado.cobre.merge(
                resultado.cobertura_potencia[["hydro_id", "stage_id", "valor_cobre"]].rename(columns={"valor_cobre": GRANDEZA_POTENCIA}),
                on=["hydro_id", "stage_id"], how="left", validate="one_to_one"
            ) if not resultado.cobertura_potencia.empty else resultado.cobre),
            "dataframe_cobre_temporal.csv",
            "text/csv",
        )
    with abas[4]:
        st.markdown("**De-para por código técnico e ID**")
        st.dataframe(resultado.depara, use_container_width=True, hide_index=True)
        st.markdown("**Registros não materializados**")
        st.dataframe(resultado.exclusoes, use_container_width=True, hide_index=True)
        widget(st.download_button, 
            "Exportar de-para",
            gerar_csv(resultado.depara),
            "auditoria_de_para_hidraulicas.csv",
            "text/csv",
        )
        st.markdown("**Cobertura da correspondência entre as usinas**")
        st.dataframe(resultado.cobertura, use_container_width=True, hide_index=True)
        widget(st.download_button, "Exportar cobertura da correspondência", gerar_csv(resultado.cobertura),
               "cobertura_correspondencia_hidraulicas.csv", "text/csv", key="aba05_cobertura")
    with abas[5]:
        st.json(resultado.resumo_deck)
        st.json({
            "resultado_das_sete_grandezas_anteriores": resultado.veredito_sete_grandezas,
            "resultado_consolidado_com_potencia": resultado.veredito,
            "pares_potencia": len(resultado.cobertura_potencia),
            "pares_potencia_nao_verificaveis": int(comparacao[
                comparacao.grandeza.eq(GRANDEZA_POTENCIA)
            ].status.eq(NAO_VERIFICAVEL).sum()),
        })
        st.dataframe(resultado.arquivos_usados, use_container_width=True, hide_index=True)
        if resultado.diagnosticos.empty:
            st.success(
                "Nenhum diagnóstico adicional foi registrado para as fontes de entrada."
            )
        else:
            st.dataframe(resultado.diagnosticos, use_container_width=True, hide_index=True)
        widget(st.download_button, 
            "Exportar diagnósticos",
            gerar_csv(resultado.diagnosticos),
            "erros_fontes_newave.csv",
            "text/csv",
        )
