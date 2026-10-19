"""Aba 6 — geometria hidráulica reconstruída de HIDR.DAT e MODIF.DAT.

O módulo mantém leitura, cálculo e comparação independentes da interface. A
identificação das usinas reutiliza a regra consolidada da Aba 5; os registros
geométricos permanentes do MODIF são interpretados diretamente do texto para
que comandos não tipados pelo ``inewave`` também sejam auditados e aplicados.
"""

from __future__ import annotations

from app_unificada.integracao import entrada_compartilhada, arquivos_compartilhados, estado, widget
import hashlib
import io
import math
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

import numpy as np
import pandas as pd

from .aba_05_alteracoes import (
    expandir_arquivos as expandir_arquivos_base,
    identificar_usinas_materializadas,
    ler_arquivos_dat,
)
from .correspondencia_usinas import (
    ErroCorrespondencia, inteiro_valido, ler_identidades, referencias_orfas, resolver_correspondencia,
)


STATUS_COINCIDENTE = "Coincidente"
STATUS_DIVERGENTE = "Divergente"
STATUS_AUSENTE = "Ausente no Novo Modelo"
STATUS_EXCEDENTE = "Excedente no Novo Modelo"
STATUS_NAO_COMPARAVEL = "Não comparável"
VERSAO_RESULTADO = "identidade-expansao-20261006"

TIPOS_GEOMETRICOS = frozenset({"VOLMIN", "VOLMAX", "VOLCOTA", "COTAREA"})
COEF_VOLUME_COTA = tuple(f"a{i}_volume_cota" for i in range(5))
COEF_COTA_AREA = tuple(f"a{i}_cota_area" for i in range(5))
NUMERO = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?"
RE_USINA = re.compile(r"^\s*USINA\s+(?P<codigo>\d+)(?:\s+.*)?$", re.IGNORECASE)
RE_PRIMEIRO_TOKEN = re.compile(r"^\s*(?P<token>\S+)")
COLUNAS_PARQUET = ("hydro_id", "volume_hm3", "height_m", "area_km2")
GRANDEZAS = ("volume_hm3", "height_m", "area_km2")
ROTULOS_GRANDEZAS = {
    "volume_hm3": "Volume (hm³)",
    "height_m": "Cota (m)",
    "area_km2": "Área (km²)",
}

METODOLOGIA_ABA_06 = """### Metodologia da Aba 6 — geometria hidráulica

**1. Arquivos e usinas consideradas.** O lado NEWAVE usa `HIDR.DAT`,
`CONFHD.DAT` e `MODIF.DAT`, além de `EXPH.DAT` quando aplicável. A seleção de
usinas considera as EX/EE não fictícias e as NE com enchimento em `EXPH.DAT`.
O lado Novo Modelo lê
`system/hydro_geometry.parquet`; seus valores não são recalculados. O cadastro
`system/hydros.json` fornece nomes e IDs reais para a correspondência única.

**2. Cadastro geométrico efetivo.** O cadastro inicial vem do `HIDR.DAT`.
O validador lê diretamente no texto do `MODIF.DAT` os comandos permanentes
`VOLMIN`, `VOLMAX`, `VOLCOTA` e `COTAREA` e os aplica na ordem em que aparecem.
Quando um comando do mesmo tipo se repete para uma usina, prevalece o último.
O código NEWAVE é associado ao ID real por nomes normalizados únicos, sem
presumir ordem ou IDs sequenciais. Ausências e ambiguidades ficam na cobertura,
sem comparação entre usinas diferentes e sem aprovação integral do subconjunto.

**3. Reconstrução dos pontos.** Para cada usina com dados válidos, a grade tem
100 volumes igualmente espaçados entre VMIN e VMAX efetivos, incluindo os
extremos. Se VMIN = VMAX, há um único ponto. Em cada volume `V`, calcula-se
`cota = max(0, a0 + a1·V + a2·V² + a3·V³ + a4·V⁴)` e, nessa cota,
`área = max(0, b0 + b1·cota + b2·cota² + b3·cota³ + b4·cota⁴)`.
Se todos os coeficientes volume–cota forem zero, a curva esperada não tem
pontos. Cadastros inválidos ou resultados não finitos são registrados como
inconsistências.

**4. Leitura e alinhamento do Novo Modelo.** O parquet fornece diretamente
`hydro_id`, `volume_hm3`, `height_m` e `area_km2`. Para cada usina, os registros
são ordenados pelo volume e recebem `point_id` sequencial. Os pontos esperados
e os pontos Novo Modelo são associados pelo par `hydro_id` + `point_id`.

**5. Comparação numérica.** Volume, cota e área são comparados separadamente.
Um valor é **Coincidente** quando
`|valor Novo Modelo − valor esperado| ≤ tolerância absoluta + tolerância relativa × |valor esperado|`.
Pontos sem par são classificados como **Ausente no Novo Modelo** ou
**Excedente no Novo Modelo**. A verificação estrutural também confere a quantidade
de pontos e os volumes extremos de cada usina.

**6. Resultado e auditoria.** A validação é aprovada somente quando as usinas
comparáveis coincidem e não existem inconsistências de fonte ou cálculo.
A memória de cálculo mostra os coeficientes, os pontos reconstruídos e a
origem das alterações. Se uma divergência coincide com a curva original do
`HIDR.DAT`, o diagnóstico indica que uma alteração do `MODIF.DAT` pode não
ter sido considerada; isso é uma hipótese de investigação, não uma causa
comprovada automaticamente.

**Importante:** o lado NEWAVE desta aba é uma reconstrução dos arquivos de
entrada, não uma leitura de uma saída calculada pelo executável NEWAVE.
"""


class ErroAba06(Exception):
    """Erro de entrada que impede uma validação confiável da Aba 6."""


@dataclass(frozen=True)
class AlteracaoGeometrica:
    codigo_newave: int
    tipo: str
    valores: tuple[float, ...]
    linha: int
    texto_bruto: str
    sufixo: str = ""


@dataclass(frozen=True)
class DeckGeometria:
    cadastro_original: pd.DataFrame
    cadastro_efetivo: pd.DataFrame
    depara: pd.DataFrame
    exclusoes: pd.DataFrame
    alteracoes: pd.DataFrame
    inconsistencias: pd.DataFrame
    arquivos_usados: tuple[str, ...]
    cobertura: pd.DataFrame = field(default_factory=pd.DataFrame)
    completa: bool = True


@dataclass(frozen=True)
class ResultadoAba06:
    resultado_geral: pd.DataFrame
    comparacao: pd.DataFrame
    divergencias: pd.DataFrame
    memoria_calculo: pd.DataFrame
    alteracoes: pd.DataFrame
    estrutura: pd.DataFrame
    depara: pd.DataFrame
    inconsistencias: pd.DataFrame
    arquivos_usados: pd.DataFrame
    total_usinas_esperadas: int
    total_usinas_encontradas: int
    total_pontos_esperados: int
    total_pontos_encontrados: int
    total_alteracoes: int
    total_pontos_divergentes: int
    total_usinas_divergentes: int
    veredito: str
    cobertura: pd.DataFrame = field(default_factory=pd.DataFrame)
    completa: bool = True


def gerar_csv(df: pd.DataFrame) -> bytes:
    """Exporta CSV no padrão das abas atuais, preservando a precisão numérica."""
    return df.to_csv(
        index=False,
        sep=";",
        decimal=",",
        encoding="utf-8-sig",
        lineterminator="\n",
    ).encode("utf-8-sig")


def _nome_base(nome: str) -> str:
    return Path(nome.replace("\\", "/")).name.upper()


def expandir_arquivos(arquivos: dict[str, bytes]) -> dict[str, bytes]:
    """Expande os uploads em memória usando a infraestrutura segura da Aba 5."""
    try:
        return expandir_arquivos_base(arquivos)
    except Exception as exc:
        raise ErroAba06(str(exc)) from exc


def _localizar(
    arquivos: dict[str, bytes],
    mapa: dict[str, str],
    chave: str,
    *nomes: str,
    obrigatorio: bool = False,
) -> tuple[str | None, bytes | None]:
    candidatos = []
    if chave in mapa:
        candidatos.append(mapa[chave])
    candidatos.extend(nomes)
    for nome in candidatos:
        base = _nome_base(nome)
        if base in arquivos:
            return base, arquivos[base]
    if obrigatorio:
        raise ErroAba06(
            f"Arquivo obrigatório não encontrado para {chave}: "
            + ", ".join(candidatos)
            + ". Envie o deck completo ou o arquivo indicado."
        )
    return None, None


def _decodificar_texto(conteudo: bytes) -> str:
    for codificacao in ("utf-8-sig", "latin-1"):
        try:
            return conteudo.decode(codificacao)
        except UnicodeDecodeError:
            continue
    raise ErroAba06("MODIF.DAT não pôde ser decodificado como UTF-8 ou Latin-1.")


def _sufixo_valido(sufixo: str) -> bool:
    """Aceita somente unidades ou comentários claramente separados dos números."""
    if not sufixo:
        return True
    if sufixo[0] in "&#!;":
        return True
    token = r"(?:'[^']*'|\"[^\"]*\"|[A-Za-zÀ-ÿ%³/_-]+)"
    comentario = r"(?:\s+[&#!;].*)?"
    return re.fullmatch(rf"{token}(?:\s+{token})*{comentario}", sufixo) is not None


def _ler_numeros_exatos(
    restante: str, quantidade: int, *, linha: int, tipo: str
) -> tuple[tuple[float, ...], str]:
    valores: list[float] = []
    posicao = 0
    padrao = re.compile(rf"\s*(?P<numero>{NUMERO})(?=\s|$)")
    for _ in range(quantidade):
        match = padrao.match(restante, posicao)
        if match is None:
            raise ErroAba06(
                f"MODIF.DAT linha {linha}: {tipo} exige exatamente "
                f"{quantidade} valor(es) numérico(s). Texto: {restante.strip()!r}."
            )
        valor = float(match.group("numero"))
        if not math.isfinite(valor):
            raise ErroAba06(
                f"MODIF.DAT linha {linha}: {tipo} contém valor não finito."
            )
        valores.append(valor)
        posicao = match.end()
    sufixo = restante[posicao:].strip()
    if re.match(rf"^{NUMERO}(?:\s|$)", sufixo) or not _sufixo_valido(sufixo):
        raise ErroAba06(
            f"MODIF.DAT linha {linha}: {tipo} possui conteúdo excedente ou "
            f"malformado após os {quantidade} valor(es): {sufixo!r}."
        )
    return tuple(valores), sufixo


def parsear_modif_geometrico(conteudo: bytes | str) -> list[AlteracaoGeometrica]:
    """Lê somente alterações geométricas permanentes, em ordem e com rigor.

    ``COTAREA`` é a grafia NEWAVE admitida para substituir os cinco
    coeficientes cota–área. Registros desconhecidos permanecem fora do escopo.
    """
    texto = _decodificar_texto(conteudo) if isinstance(conteudo, bytes) else conteudo
    atual: int | None = None
    alteracoes: list[AlteracaoGeometrica] = []
    for numero_linha, bruto in enumerate(texto.splitlines(), start=1):
        limpa = bruto.strip()
        if not limpa or limpa.startswith(("&", "#", "!")):
            continue
        primeiro = RE_PRIMEIRO_TOKEN.match(bruto)
        if primeiro is None:
            continue
        token = primeiro.group("token").upper()
        if token == "USINA":
            match = RE_USINA.fullmatch(bruto)
            if match is None:
                raise ErroAba06(
                    f"MODIF.DAT linha {numero_linha}: bloco USINA malformado: {bruto!r}."
                )
            atual = int(match.group("codigo"))
            continue
        if token not in TIPOS_GEOMETRICOS:
            continue
        if atual is None:
            raise ErroAba06(
                f"MODIF.DAT linha {numero_linha}: {token} aparece antes de um bloco USINA."
            )
        restante = bruto[primeiro.end() :]
        quantidade = 1 if token in {"VOLMIN", "VOLMAX"} else 5
        valores, sufixo = _ler_numeros_exatos(
            restante, quantidade, linha=numero_linha, tipo=token
        )
        alteracoes.append(
            AlteracaoGeometrica(
                codigo_newave=atual,
                tipo=token,
                valores=valores,
                linha=numero_linha,
                texto_bruto=bruto,
                sufixo=sufixo,
            )
        )
    return alteracoes


def _valor_auditoria(valores: Sequence[float]) -> float | str:
    if len(valores) == 1:
        return float(valores[0])
    return " | ".join(format(float(valor), ".17g") for valor in valores)


def montar_cadastro_efetivo(
    cadastro_original: pd.DataFrame,
    depara: pd.DataFrame,
    alteracoes: Sequence[AlteracaoGeometrica],
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Aplica as alterações em ordem e preserva original, efetivo e origem."""
    exigidas = {
        "nome_usina",
        "volume_minimo",
        "volume_maximo",
        *COEF_VOLUME_COTA,
        *COEF_COTA_AREA,
    }
    faltantes = exigidas - set(cadastro_original.columns)
    if faltantes:
        raise ErroAba06(
            "HIDR.DAT não expõe os campos geométricos necessários: "
            + ", ".join(sorted(faltantes))
            + ". Verifique a versão do inewave."
        )

    efetivo = cadastro_original.copy(deep=True)
    origens: dict[tuple[int, str], str] = {}
    tipos_por_codigo: dict[int, list[str]] = {}
    auditoria: list[dict[str, Any]] = []
    problemas: list[dict[str, Any]] = []
    mapa_id = dict(
        zip(
            depara["codigo_newave"].astype(int),
            depara["hydro_id"].astype(int),
            strict=True,
        )
    )

    for alteracao in alteracoes:
        codigo = alteracao.codigo_newave
        hydro_id = mapa_id.get(codigo, pd.NA)
        origem = f"MODIF.DAT linha {alteracao.linha}"
        if codigo not in efetivo.index:
            auditoria.append(
                {
                    "codigo_newave": codigo,
                    "hydro_id": hydro_id,
                    "tipo": alteracao.tipo,
                    "linha": alteracao.linha,
                    "valor_anterior": pd.NA,
                    "valor_novo": _valor_auditoria(alteracao.valores),
                    "origem": origem,
                    "aplicada": False,
                    "detalhe": "Código ausente do cadastro HIDR.DAT",
                    "texto_bruto": alteracao.texto_bruto,
                }
            )
            problemas.append(
                {
                    "categoria": "Alteração sem cadastro",
                    "codigo_newave": codigo,
                    "hydro_id": hydro_id,
                    "status": STATUS_NAO_COMPARAVEL,
                    "mensagem": (
                        f"MODIF.DAT linha {alteracao.linha}: {alteracao.tipo} refere-se "
                        "a código ausente do HIDR.DAT."
                    ),
                }
            )
            continue

        if alteracao.tipo == "VOLMIN":
            colunas = ("volume_minimo",)
            grupo = "volume_minimo"
        elif alteracao.tipo == "VOLMAX":
            colunas = ("volume_maximo",)
            grupo = "volume_maximo"
        elif alteracao.tipo == "VOLCOTA":
            colunas = COEF_VOLUME_COTA
            grupo = "volume_cota"
        else:
            colunas = COEF_COTA_AREA
            grupo = "cota_area"
        anteriores = tuple(float(efetivo.loc[codigo, coluna]) for coluna in colunas)
        for coluna, valor in zip(colunas, alteracao.valores, strict=True):
            efetivo.loc[codigo, coluna] = valor
        origens[(codigo, grupo)] = origem
        tipos_por_codigo.setdefault(codigo, []).append(alteracao.tipo)
        auditoria.append(
            {
                "codigo_newave": codigo,
                "hydro_id": hydro_id,
                "tipo": alteracao.tipo,
                "linha": alteracao.linha,
                "valor_anterior": _valor_auditoria(anteriores),
                "valor_novo": _valor_auditoria(alteracao.valores),
                "origem": origem,
                "aplicada": True,
                "detalhe": "Aplicada em ordem; o último registro válido prevalece",
                "texto_bruto": alteracao.texto_bruto,
            }
        )

    registros: list[dict[str, Any]] = []
    for _, planta in depara.sort_values("hydro_id").iterrows():
        codigo = int(planta["codigo_newave"])
        if codigo not in efetivo.index:
            problemas.append(
                {
                    "categoria": "Cadastro ausente",
                    "codigo_newave": codigo,
                    "hydro_id": int(planta["hydro_id"]),
                    "status": STATUS_NAO_COMPARAVEL,
                    "mensagem": "Usina admitida pelo CONFHD.DAT ausente do HIDR.DAT.",
                }
            )
            continue
        original = cadastro_original.loc[codigo]
        atual = efetivo.loc[codigo]
        registro: dict[str, Any] = {
            "codigo_newave": codigo,
            "nome_usina": str(planta["nome_usina"]).strip(),
            "hydro_id": int(planta["hydro_id"]),
            "vmin_original": float(original["volume_minimo"]),
            "vmax_original": float(original["volume_maximo"]),
            "vmin_efetivo": float(atual["volume_minimo"]),
            "vmax_efetivo": float(atual["volume_maximo"]),
            "origem_volume_minimo": origens.get((codigo, "volume_minimo"), "HIDR.DAT"),
            "origem_volume_maximo": origens.get((codigo, "volume_maximo"), "HIDR.DAT"),
            "origem_volume_cota": origens.get((codigo, "volume_cota"), "HIDR.DAT"),
            "origem_cota_area": origens.get((codigo, "cota_area"), "HIDR.DAT"),
            "tipos_alteracao": " | ".join(tipos_por_codigo.get(codigo, [])),
            "alterada_modif": codigo in tipos_por_codigo,
        }
        for coluna in (*COEF_VOLUME_COTA, *COEF_COTA_AREA):
            registro[f"{coluna}_original"] = float(original[coluna])
            registro[f"{coluna}_efetivo"] = float(atual[coluna])
        registros.append(registro)

    colunas_auditoria = [
        "codigo_newave",
        "hydro_id",
        "tipo",
        "linha",
        "valor_anterior",
        "valor_novo",
        "origem",
        "aplicada",
        "detalhe",
        "texto_bruto",
    ]
    colunas_problemas = [
        "categoria",
        "codigo_newave",
        "hydro_id",
        "status",
        "mensagem",
    ]
    tabela_registros = pd.DataFrame(registros)
    if not registros:
        tabela_registros = pd.DataFrame(columns=[
            "codigo_newave", "nome_usina", "hydro_id", "vmin_original", "vmax_original",
            "vmin_efetivo", "vmax_efetivo", "alterada_modif", "tipos_alteracao",
            *[f"{c}_{s}" for c in (*COEF_VOLUME_COTA, *COEF_COTA_AREA) for s in ("original", "efetivo")],
        ])
    return (
        tabela_registros.sort_values("hydro_id").reset_index(drop=True),
        pd.DataFrame(auditoria, columns=colunas_auditoria),
        pd.DataFrame(problemas, columns=colunas_problemas),
    )


def ler_deck_newave(arquivos_brutos: dict[str, bytes], hydros_json=None) -> DeckGeometria:
    """Lê o universo NEWAVE e aplica somente as alterações geométricas."""
    try:
        from inewave.newave import Confhd, Exph, Hidr
    except ImportError as exc:
        raise ErroAba06("A dependência inewave 1.15.1 não está instalada.") from exc

    arquivos = expandir_arquivos(arquivos_brutos)
    mapa = ler_arquivos_dat(arquivos)
    nome_hidr, bytes_hidr = _localizar(
        arquivos, mapa, "HIDR", "HIDR.DAT", obrigatorio=True
    )
    nome_confhd, bytes_confhd = _localizar(
        arquivos, mapa, "CONFHD", "CONFHD.DAT", obrigatorio=True
    )
    nome_modif, bytes_modif = _localizar(
        arquivos, mapa, "MODIF", "MODIF.DAT", obrigatorio=True
    )
    nome_exph, bytes_exph = _localizar(arquivos, mapa, "EXPH", "EXPH.DAT")

    with tempfile.TemporaryDirectory(prefix="validador_aba06_newave_") as temporario:
        raiz = Path(temporario)
        try:
            caminho_hidr = raiz / "HIDR.DAT"
            caminho_confhd = raiz / "CONFHD.DAT"
            caminho_hidr.write_bytes(bytes_hidr)
            caminho_confhd.write_bytes(bytes_confhd)
            hidr_obj = Hidr.read(str(caminho_hidr))
            confhd_obj = Confhd.read(str(caminho_confhd))
            exph_obj = None
            if bytes_exph is not None:
                caminho_exph = raiz / "EXPH.DAT"
                caminho_exph.write_bytes(bytes_exph)
                exph_obj = Exph.read(str(caminho_exph))
        except Exception as exc:
            raise ErroAba06(
                "Falha ao ler HIDR.DAT, CONFHD.DAT ou EXPH.DAT com inewave: "
                f"{exc}. Verifique a integridade e a versão do deck."
            ) from exc

    cadastro_original = hidr_obj.cadastro.copy(deep=True)
    confhd = confhd_obj.usinas.copy()
    exph = exph_obj.expansoes.copy() if exph_obj is not None else None
    ativos, exclusoes, _ = identificar_usinas_materializadas(
        confhd, cadastro_original, exph
    )
    try:
        associacao = resolver_correspondencia(ativos, hydros_json)
    except (ErroCorrespondencia, OSError, UnicodeError) as exc:
        raise ErroAba06(str(exc)) from exc
    depara = associacao.depara.rename(columns={"codigo_usina": "codigo_newave"})[
        ["codigo_newave", "nome_usina", "hydro_id", "usina_existente", "posto"]
    ].copy()
    alteracoes_lidas = parsear_modif_geometrico(bytes_modif)
    cadastro_efetivo, auditoria, inconsistencias = montar_cadastro_efetivo(
        cadastro_original, depara, alteracoes_lidas
    )
    usados = tuple(
        nome
        for nome in (nome_hidr, nome_confhd, nome_modif, nome_exph)
        if nome is not None
    )
    return DeckGeometria(
        cadastro_original=cadastro_original,
        cadastro_efetivo=cadastro_efetivo,
        depara=depara,
        exclusoes=exclusoes,
        alteracoes=auditoria,
        inconsistencias=inconsistencias,
        arquivos_usados=usados,
        cobertura=associacao.cobertura,
        completa=associacao.completa,
    )


def avaliar_polinomio(coeficientes: Sequence[float], valores: np.ndarray) -> np.ndarray:
    """Avalia coeficientes em ordem crescente de potência, sem arredondar."""
    with np.errstate(over="ignore", invalid="ignore"):
        return np.polynomial.polynomial.polyval(valores, np.asarray(coeficientes))


def _coeficientes(linha: pd.Series, nomes: Sequence[str], sufixo: str) -> tuple[float, ...]:
    return tuple(float(linha[f"{nome}_{sufixo}"]) for nome in nomes)


def gerar_geometria_esperada(
    cadastro_efetivo: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, dict[int, pd.DataFrame]]:
    """Gera as curvas efetivas, a memória e a grade original de diagnóstico."""
    linhas: list[dict[str, Any]] = []
    estrutura_base: list[dict[str, Any]] = []
    problemas: list[dict[str, Any]] = []
    originais: dict[int, pd.DataFrame] = {}

    for _, planta in cadastro_efetivo.sort_values("hydro_id").iterrows():
        codigo = int(planta["codigo_newave"])
        hydro_id = int(planta["hydro_id"])
        nome = str(planta["nome_usina"])
        vmin = float(planta["vmin_efetivo"])
        vmax = float(planta["vmax_efetivo"])
        coef_h = _coeficientes(planta, COEF_VOLUME_COTA, "efetivo")
        coef_a = _coeficientes(planta, COEF_COTA_AREA, "efetivo")
        coef_h_original = _coeficientes(planta, COEF_VOLUME_COTA, "original")
        coef_a_original = _coeficientes(planta, COEF_COTA_AREA, "original")
        erro = ""
        aviso = ""
        if not all(math.isfinite(v) for v in (vmin, vmax, *coef_h, *coef_a)):
            erro = "VMIN, VMAX ou coeficiente geométrico não finito"
        elif vmin > vmax:
            erro = f"VMIN efetivo ({vmin}) é maior que VMAX efetivo ({vmax})"
        elif all(valor == 0.0 for valor in coef_h):
            aviso = "Polinômio volume–cota efetivo nulo; nenhuma linha esperada"

        if erro:
            problemas.append(
                {
                    "categoria": "Cadastro geométrico inválido",
                    "codigo_newave": codigo,
                    "hydro_id": hydro_id,
                    "status": STATUS_NAO_COMPARAVEL,
                    "mensagem": f"HIDR.DAT/MODIF.DAT — usina {codigo}: {erro}.",
                }
            )
            volumes = np.asarray([], dtype=float)
        elif aviso:
            volumes = np.asarray([], dtype=float)
        elif vmin == vmax:
            volumes = np.asarray([vmin], dtype=float)
        else:
            volumes = np.linspace(vmin, vmax, 100)

        vmin_orig = float(planta["vmin_original"])
        vmax_orig = float(planta["vmax_original"])
        if (
            math.isfinite(vmin_orig)
            and math.isfinite(vmax_orig)
            and vmin_orig <= vmax_orig
            and not all(valor == 0.0 for valor in coef_h_original)
        ):
            volumes_orig = (
                np.asarray([vmin_orig])
                if vmin_orig == vmax_orig
                else np.linspace(vmin_orig, vmax_orig, 100)
            )
            alturas_orig = np.maximum(
                avaliar_polinomio(coef_h_original, volumes_orig), 0.0
            )
            areas_orig = np.maximum(
                avaliar_polinomio(coef_a_original, alturas_orig), 0.0
            )
            originais[hydro_id] = pd.DataFrame(
                {
                    "point_id": np.arange(len(volumes_orig), dtype=int),
                    "volume_original_hm3": volumes_orig,
                    "height_original_m": alturas_orig,
                    "area_original_km2": areas_orig,
                }
            )

        estrutura_base.append(
            {
                "codigo_newave": codigo,
                "nome_usina": nome,
                "hydro_id": hydro_id,
                "pontos_esperados": len(volumes),
                "vmin_original": vmin_orig,
                "vmax_original": vmax_orig,
                "vmin_efetivo": vmin,
                "vmax_efetivo": vmax,
                "alterada_modif": bool(planta["alterada_modif"]),
                "tipos_alteracao": planta["tipos_alteracao"],
                "aviso_esperado": aviso,
                "erro_cadastro": erro,
            }
        )
        if len(volumes) == 0:
            continue

        alturas = np.maximum(avaliar_polinomio(coef_h, volumes), 0.0)
        areas = np.maximum(avaliar_polinomio(coef_a, alturas), 0.0)
        alturas_orig_grade = np.maximum(
            avaliar_polinomio(coef_h_original, volumes), 0.0
        )
        areas_orig_grade = np.maximum(
            avaliar_polinomio(coef_a_original, alturas_orig_grade), 0.0
        )
        areas_coef_orig_cota_efetiva = np.maximum(
            avaliar_polinomio(coef_a_original, alturas), 0.0
        )
        if not np.isfinite(alturas).all() or not np.isfinite(areas).all():
            problemas.append(
                {
                    "categoria": "Cálculo não finito",
                    "codigo_newave": codigo,
                    "hydro_id": hydro_id,
                    "status": STATUS_NAO_COMPARAVEL,
                    "mensagem": (
                        f"Usina {codigo}: avaliação polinomial gerou valor não finito; "
                        "revise os coeficientes do HIDR.DAT/MODIF.DAT."
                    ),
                }
            )
            estrutura_base[-1]["pontos_esperados"] = 0
            estrutura_base[-1]["erro_cadastro"] = "Avaliação polinomial não finita"
            continue

        for ponto, (volume, altura, area, altura_orig, area_orig, area_b_orig) in enumerate(
            zip(
                volumes,
                alturas,
                areas,
                alturas_orig_grade,
                areas_orig_grade,
                areas_coef_orig_cota_efetiva,
                strict=True,
            )
        ):
            registro = {
                "codigo_newave": codigo,
                "nome_usina": nome,
                "hydro_id": hydro_id,
                "point_id": ponto,
                "volume_hm3": float(volume),
                "height_m": float(altura),
                "area_km2": float(area),
                "height_original_na_grade_efetiva_m": float(altura_orig),
                "area_original_na_grade_efetiva_km2": float(area_orig),
                "area_coef_original_na_cota_efetiva_km2": float(area_b_orig),
                "vmin_efetivo": vmin,
                "vmax_efetivo": vmax,
                "alterada_modif": bool(planta["alterada_modif"]),
                "tipos_alteracao": planta["tipos_alteracao"],
                "origem_volume_minimo": planta["origem_volume_minimo"],
                "origem_volume_maximo": planta["origem_volume_maximo"],
                "origem_volume_cota": planta["origem_volume_cota"],
                "origem_cota_area": planta["origem_cota_area"],
            }
            for coluna in (*COEF_VOLUME_COTA, *COEF_COTA_AREA):
                registro[f"{coluna}_original"] = planta[f"{coluna}_original"]
                registro[f"{coluna}_efetivo"] = planta[f"{coluna}_efetivo"]
            linhas.append(registro)

    memoria = pd.DataFrame(linhas)
    if not linhas:
        memoria = pd.DataFrame(columns=["hydro_id", "point_id", "volume_hm3", "height_m", "area_km2",
                                       "codigo_newave", "nome_usina", "alterada_modif", "tipos_alteracao"])
    estrutura = pd.DataFrame(estrutura_base)
    colunas_problemas = [
        "categoria",
        "codigo_newave",
        "hydro_id",
        "status",
        "mensagem",
    ]
    return memoria, estrutura, pd.DataFrame(problemas, columns=colunas_problemas), originais


def ler_hydro_geometry(arquivos_brutos: dict[str, bytes]) -> tuple[pd.DataFrame, str]:
    """Localiza e valida estruturalmente hydro_geometry.parquet."""
    arquivos = expandir_arquivos(arquivos_brutos)
    nome, conteudo = _localizar(
        arquivos,
        {},
        "HYDRO_GEOMETRY",
        "HYDRO_GEOMETRY.PARQUET",
        obrigatorio=True,
    )
    try:
        tabela = pd.read_parquet(io.BytesIO(conteudo))
    except Exception as exc:
        raise ErroAba06(
            f"Não foi possível ler {nome}: {exc}. Confirme se o arquivo é um Parquet válido."
        ) from exc
    faltantes = set(COLUNAS_PARQUET) - set(tabela.columns)
    if faltantes:
        raise ErroAba06(
            f"{nome} não contém as colunas obrigatórias: {', '.join(sorted(faltantes))}."
        )
    tabela = tabela[list(COLUNAS_PARQUET)].copy()
    if tabela.duplicated().any():
        raise ErroAba06(f"{nome} contém linhas totalmente duplicadas.")
    for coluna in COLUNAS_PARQUET:
        try:
            tabela[coluna] = pd.to_numeric(tabela[coluna], errors="raise")
        except Exception as exc:
            raise ErroAba06(f"{nome}: a coluna {coluna} não é numérica: {exc}.") from exc
    if tabela.isna().any().any():
        colunas = tabela.columns[tabela.isna().any()].tolist()
        raise ErroAba06(f"{nome} contém nulos nas colunas: {', '.join(colunas)}.")
    valores = tabela[list(COLUNAS_PARQUET)].to_numpy(dtype=float)
    if not np.isfinite(valores).all():
        raise ErroAba06(f"{nome} contém valores não finitos.")
    try:
        tabela["hydro_id"] = tabela.hydro_id.map(inteiro_valido)
    except ErroCorrespondencia as exc:
        raise ErroAba06(f"{nome}: {exc}") from exc
    tabela = tabela.sort_values(["hydro_id", "volume_hm3"], kind="stable").reset_index(drop=True)
    for hydro_id, grupo in tabela.groupby("hydro_id", sort=False):
        volumes = grupo["volume_hm3"].to_numpy(dtype=float)
        if len(volumes) > 1 and not np.all(np.diff(volumes) > 0.0):
            raise ErroAba06(
                f"{nome}: volumes do hydro_id {hydro_id} não são estritamente crescentes."
            )
    tabela["point_id"] = tabela.groupby("hydro_id", sort=False).cumcount()
    return tabela, str(nome)


def _coincide(valor: float, referencia: float, tol_abs: float, tol_rel: float) -> bool:
    return abs(valor - referencia) <= tol_abs + tol_rel * abs(referencia)


def _diagnostico_numerico(
    linha: pd.Series,
    grandeza: str,
    valor_cobre: float,
    tol_abs: float,
    tol_rel: float,
    original_por_id: dict[int, pd.DataFrame],
) -> str:
    tipos = set(str(linha.get("tipos_alteracao", "")).split(" | "))
    hydro_id = int(linha["hydro_id"])
    point_id = int(linha["point_id"])
    if grandeza == "volume_hm3" and tipos & {"VOLMIN", "VOLMAX"}:
        original = original_por_id.get(hydro_id)
        if original is not None and point_id < len(original):
            candidato = float(original.iloc[point_id]["volume_original_hm3"])
            if _coincide(valor_cobre, candidato, tol_abs, tol_rel):
                return "alteração de volume permanente possivelmente não considerada"
    if grandeza == "height_m" and "VOLCOTA" in tipos:
        candidato = float(linha["height_original_na_grade_efetiva_m"])
        if _coincide(valor_cobre, candidato, tol_abs, tol_rel):
            return "alteração volume–cota possivelmente não considerada"
    if grandeza == "area_km2":
        if "VOLCOTA" in tipos:
            candidato = float(linha["area_original_na_grade_efetiva_km2"])
            if _coincide(valor_cobre, candidato, tol_abs, tol_rel):
                return "alteração volume–cota possivelmente não considerada"
        if "COTAREA" in tipos:
            candidato = float(linha["area_coef_original_na_cota_efetiva_km2"])
            if _coincide(valor_cobre, candidato, tol_abs, tol_rel):
                return "alteração cota–área possivelmente não considerada"
    return "divergência geométrica sem alteração correspondente"


def comparar_geometrias(
    esperado: pd.DataFrame,
    cobre: pd.DataFrame,
    estrutura_base: pd.DataFrame,
    depara: pd.DataFrame,
    original_por_id: dict[int, pd.DataFrame] | None = None,
    *,
    tolerancia_absoluta: float = 1e-6,
    tolerancia_relativa: float = 1e-9,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Alinha por ``hydro_id + point_id`` e compara volume, cota e área."""
    if tolerancia_absoluta < 0.0 or tolerancia_relativa < 0.0:
        raise ErroAba06("As tolerâncias absoluta e relativa não podem ser negativas.")
    original_por_id = original_por_id or {}
    esperado_merge = esperado.rename(
        columns={
            "volume_hm3": "volume_esperado_hm3",
            "height_m": "height_esperado_m",
            "area_km2": "area_esperada_km2",
        }
    )
    cobre_merge = cobre.rename(
        columns={
            "volume_hm3": "volume_cobre_hm3",
            "height_m": "height_cobre_m",
            "area_km2": "area_cobre_km2",
        }
    )
    mesclado = esperado_merge.merge(
        cobre_merge,
        on=["hydro_id", "point_id"],
        how="outer",
        indicator=True,
        validate="one_to_one",
    )
    nomes = depara.set_index("hydro_id") if not depara.empty else pd.DataFrame()
    linhas: list[dict[str, Any]] = []
    mapa_colunas = {
        "volume_hm3": ("volume_esperado_hm3", "volume_cobre_hm3"),
        "height_m": ("height_esperado_m", "height_cobre_m"),
        "area_km2": ("area_esperada_km2", "area_cobre_km2"),
    }
    for _, linha in mesclado.iterrows():
        hydro_id = int(linha["hydro_id"])
        if pd.notna(linha.get("codigo_newave")):
            codigo: Any = int(linha["codigo_newave"])
            nome = str(linha.get("nome_usina", ""))
        elif not nomes.empty and hydro_id in nomes.index:
            codigo = int(nomes.loc[hydro_id, "codigo_newave"])
            nome = str(nomes.loc[hydro_id, "nome_usina"])
        else:
            codigo = pd.NA
            nome = ""
        for grandeza, (col_esperado, col_cobre) in mapa_colunas.items():
            valor_esperado = linha.get(col_esperado, np.nan)
            valor_cobre = linha.get(col_cobre, np.nan)
            if linha["_merge"] == "left_only":
                status = STATUS_AUSENTE
                diferenca = limite = np.nan
                diagnostico = "ponto esperado ausente"
            elif linha["_merge"] == "right_only":
                status = STATUS_EXCEDENTE
                diferenca = limite = np.nan
                diagnostico = "ID ou ponto inesperado"
            else:
                valor_esperado = float(valor_esperado)
                valor_cobre = float(valor_cobre)
                diferenca = abs(valor_cobre - valor_esperado)
                limite = tolerancia_absoluta + tolerancia_relativa * abs(valor_esperado)
                status = STATUS_COINCIDENTE if diferenca <= limite else STATUS_DIVERGENTE
                diagnostico = ""
                if status == STATUS_DIVERGENTE:
                    diagnostico = _diagnostico_numerico(
                        linha,
                        grandeza,
                        valor_cobre,
                        tolerancia_absoluta,
                        tolerancia_relativa,
                        original_por_id,
                    )
            linhas.append(
                {
                    "codigo_newave": codigo,
                    "nome_usina": nome,
                    "hydro_id": hydro_id,
                    "point_id": int(linha["point_id"]),
                    "grandeza": grandeza,
                    "valor_esperado": valor_esperado,
                    "valor_cobre": valor_cobre,
                    "diferenca_absoluta": diferenca,
                    "tolerancia_limite": limite,
                    "status": status,
                    "diagnostico": diagnostico,
                    "volume_esperado_hm3": linha.get("volume_esperado_hm3", np.nan),
                    "volume_cobre_hm3": linha.get("volume_cobre_hm3", np.nan),
                    "height_esperado_m": linha.get("height_esperado_m", np.nan),
                    "height_cobre_m": linha.get("height_cobre_m", np.nan),
                    "area_esperada_km2": linha.get("area_esperada_km2", np.nan),
                    "area_cobre_km2": linha.get("area_cobre_km2", np.nan),
                    "alterada_modif": bool(linha.get("alterada_modif", False))
                    if pd.notna(linha.get("alterada_modif", False))
                    else False,
                    "tipos_alteracao": linha.get("tipos_alteracao", ""),
                    "origem_volume_minimo": linha.get("origem_volume_minimo", ""),
                    "origem_volume_maximo": linha.get("origem_volume_maximo", ""),
                    "origem_volume_cota": linha.get("origem_volume_cota", ""),
                    "origem_cota_area": linha.get("origem_cota_area", ""),
                }
            )
    comparacao = pd.DataFrame(linhas)
    if not linhas:
        comparacao = pd.DataFrame(columns=["hydro_id", "point_id", "status", "diagnostico", "grandeza",
                                            "codigo_newave", "nome_usina", "alterada_modif"])

    cobre_grupos = {int(k): g for k, g in cobre.groupby("hydro_id", sort=False)}
    esperado_grupos = {int(k): g for k, g in esperado.groupby("hydro_id", sort=False)}
    base_por_id = (
        estrutura_base.set_index("hydro_id").to_dict("index")
        if not estrutura_base.empty
        else {}
    )
    ids = sorted(set(base_por_id) | set(cobre_grupos) | set(esperado_grupos))
    linhas_estrutura: list[dict[str, Any]] = []
    for hydro_id in ids:
        base = base_por_id.get(hydro_id, {})
        esperado_h = esperado_grupos.get(hydro_id)
        cobre_h = cobre_grupos.get(hydro_id)
        qtd_e = 0 if esperado_h is None else len(esperado_h)
        qtd_c = 0 if cobre_h is None else len(cobre_h)
        min_e = np.nan if esperado_h is None or esperado_h.empty else float(esperado_h["volume_hm3"].min())
        max_e = np.nan if esperado_h is None or esperado_h.empty else float(esperado_h["volume_hm3"].max())
        min_c = np.nan if cobre_h is None or cobre_h.empty else float(cobre_h["volume_hm3"].min())
        max_c = np.nan if cobre_h is None or cobre_h.empty else float(cobre_h["volume_hm3"].max())
        diagnostico = ""
        aviso = str(base.get("aviso_esperado", "") or "")
        erro = str(base.get("erro_cadastro", "") or "")
        if not base:
            status = STATUS_EXCEDENTE
            diagnostico = "ID inesperado no hydro_geometry.parquet"
        elif erro:
            status = STATUS_NAO_COMPARAVEL
            diagnostico = erro
        elif qtd_e == 0 and qtd_c == 0 and aviso:
            status = STATUS_COINCIDENTE
            diagnostico = aviso
        elif qtd_e and not qtd_c:
            status = STATUS_AUSENTE
            diagnostico = "usina esperada ausente"
        elif qtd_c and not qtd_e:
            status = STATUS_EXCEDENTE
            diagnostico = "pontos excedentes para curva sem pontos esperados"
        else:
            extremos_ok = (
                qtd_e == qtd_c
                and _coincide(min_c, min_e, tolerancia_absoluta, tolerancia_relativa)
                and _coincide(max_c, max_e, tolerancia_absoluta, tolerancia_relativa)
            )
            if extremos_ok:
                status = STATUS_COINCIDENTE
            else:
                status = STATUS_DIVERGENTE
                diagnostico = "quantidade de pontos ou extremos diferente"
                tipos = set(str(base.get("tipos_alteracao", "")).split(" | "))
                if tipos & {"VOLMIN", "VOLMAX"}:
                    vmin_o = float(base.get("vmin_original", np.nan))
                    vmax_o = float(base.get("vmax_original", np.nan))
                    if (
                        qtd_c > 0
                        and _coincide(min_c, vmin_o, tolerancia_absoluta, tolerancia_relativa)
                        and _coincide(max_c, vmax_o, tolerancia_absoluta, tolerancia_relativa)
                    ):
                        diagnostico = "alteração de volume permanente possivelmente não considerada"
        linhas_estrutura.append(
            {
                "codigo_newave": base.get("codigo_newave", pd.NA),
                "nome_usina": base.get("nome_usina", ""),
                "hydro_id": hydro_id,
                "pontos_esperados": qtd_e,
                "pontos_cobre": qtd_c,
                "volume_minimo_esperado": min_e,
                "volume_minimo_cobre": min_c,
                "volume_maximo_esperado": max_e,
                "volume_maximo_cobre": max_c,
                "alterada_modif": bool(base.get("alterada_modif", False)),
                "tipos_alteracao": base.get("tipos_alteracao", ""),
                "status": status,
                "diagnostico": diagnostico,
            }
        )
    estrutura = pd.DataFrame(linhas_estrutura)

    gerais: list[dict[str, Any]] = []
    ordem_status = {
        STATUS_COINCIDENTE: 0,
        STATUS_DIVERGENTE: 1,
        STATUS_AUSENTE: 2,
        STATUS_EXCEDENTE: 2,
        STATUS_NAO_COMPARAVEL: 3,
    }
    for _, estrut in estrutura.iterrows():
        hydro_id = int(estrut["hydro_id"])
        bloco = comparacao[comparacao["hydro_id"] == hydro_id]
        status_itens = [str(estrut["status"]), *bloco["status"].astype(str).tolist()]
        status = max(status_itens, key=lambda item: ordem_status.get(item, 3))
        diagnosticos = [str(estrut["diagnostico"])] if estrut["diagnostico"] else []
        diagnosticos.extend(
            bloco.loc[bloco["diagnostico"].astype(str) != "", "diagnostico"].astype(str)
        )
        gerais.append(
            {
                "codigo_newave": estrut["codigo_newave"],
                "nome_usina": estrut["nome_usina"],
                "hydro_id": hydro_id,
                "pontos_esperados": int(estrut["pontos_esperados"]),
                "pontos_cobre": int(estrut["pontos_cobre"]),
                "pontos_divergentes": int(
                    bloco.loc[bloco["status"] != STATUS_COINCIDENTE, "point_id"].nunique()
                ),
                "status": status,
                "diagnostico": " | ".join(dict.fromkeys(diagnosticos)),
            }
        )
    if not gerais:
        geral = pd.DataFrame(columns=["codigo_newave", "nome_usina", "hydro_id", "pontos_esperados",
                                     "pontos_cobre", "pontos_divergentes", "status", "diagnostico"])
    else:
        geral = pd.DataFrame(gerais)
    return comparacao, estrutura, geral


def executar_validacao(
    arquivos_newave: dict[str, bytes],
    arquivos_cobre: dict[str, bytes],
    *,
    tolerancia_absoluta: float = 1e-6,
    tolerancia_relativa: float = 1e-9,
) -> ResultadoAba06:
    """Executa todo o fluxo da Aba 6, sem depender da interface Streamlit."""
    arquivos_nm = expandir_arquivos(arquivos_cobre)
    nome_json, hydros = _localizar(arquivos_nm, {}, "HYDROS", "HYDROS.JSON", obrigatorio=True)
    deck = ler_deck_newave(arquivos_newave, hydros)
    esperado, estrutura_base, problemas_calculo, originais = gerar_geometria_esperada(
        deck.cadastro_efetivo
    )
    cobre, arquivo_cobre = ler_hydro_geometry(arquivos_cobre)
    orfas = referencias_orfas(cobre, ler_identidades(hydros), "hydro_geometry.parquet")
    comparacao, estrutura, geral = comparar_geometrias(
        esperado,
        cobre[cobre.hydro_id.isin(deck.depara.hydro_id)],
        estrutura_base,
        deck.depara,
        originais,
        tolerancia_absoluta=tolerancia_absoluta,
        tolerancia_relativa=tolerancia_relativa,
    )
    inconsistencias = pd.concat(
        [deck.inconsistencias, problemas_calculo, orfas], ignore_index=True
    )
    divergencias = comparacao[comparacao["status"] != STATUS_COINCIDENTE].copy()
    pontos_div = divergencias[["hydro_id", "point_id"]].drop_duplicates()
    ids_ruins = set(geral.loc[geral["status"] != STATUS_COINCIDENTE, "hydro_id"].astype(int))
    if not inconsistencias.empty:
        ids_ruins.update(
            inconsistencias.loc[
                inconsistencias["hydro_id"].notna(), "hydro_id"
            ].astype(int)
        )
    reprovada = bool(ids_ruins) or not inconsistencias.empty
    completa = deck.completa and orfas.empty
    arquivos_usados = pd.DataFrame(
        [
            *(
                {"modelo": "NEWAVE", "arquivo": nome, "situacao": "Lido"}
                for nome in deck.arquivos_usados
            ),
            {"modelo": "Novo Modelo", "arquivo": arquivo_cobre, "situacao": "Lido"},
            {"modelo": "Novo Modelo", "arquivo": nome_json, "situacao": "Identidade das usinas"},
        ]
    )
    return ResultadoAba06(
        resultado_geral=geral,
        comparacao=comparacao,
        divergencias=divergencias,
        memoria_calculo=esperado,
        alteracoes=deck.alteracoes,
        estrutura=estrutura,
        depara=deck.depara,
        inconsistencias=inconsistencias,
        arquivos_usados=arquivos_usados,
        total_usinas_esperadas=int(deck.cobertura.codigo_newave.dropna().nunique()),
        total_usinas_encontradas=int(cobre["hydro_id"].nunique()),
        total_pontos_esperados=len(esperado),
        total_pontos_encontrados=len(cobre),
        total_alteracoes=len(deck.alteracoes),
        total_pontos_divergentes=len(pontos_div),
        total_usinas_divergentes=len(ids_ruins),
        veredito=("Inconclusiva — correspondência incompleta" if not completa else "Reprovada" if reprovada else "Aprovada"),
        cobertura=deck.cobertura,
        completa=completa,
    )


def _bytes_uploads(uploads: list[Any] | None) -> dict[str, bytes]:
    return {arquivo.name: arquivo.getvalue() for arquivo in uploads or []}


def _assinatura_arquivos(*grupos: dict[str, bytes]) -> str:
    resumo = hashlib.sha256()
    for grupo in grupos:
        for nome in sorted(grupo):
            resumo.update(nome.encode("utf-8"))
            resumo.update(grupo[nome])
    return resumo.hexdigest()


def _filtrar(
    tabela: pd.DataFrame,
    *,
    busca: str,
    hydro_ids: Sequence[int],
    status: Sequence[str],
    grandezas: Sequence[str] | None,
    somente_alteradas: bool,
) -> pd.DataFrame:
    resultado = tabela.copy()
    if busca:
        alvo = re.escape(busca.upper())
        mascara = pd.Series(False, index=resultado.index)
        for coluna in ("codigo_newave", "nome_usina", "hydro_id"):
            if coluna in resultado:
                mascara |= resultado[coluna].astype(str).str.upper().str.contains(alvo, na=False)
        resultado = resultado[mascara]
    if hydro_ids and "hydro_id" in resultado:
        resultado = resultado[resultado["hydro_id"].isin(hydro_ids)]
    if status and "status" in resultado:
        resultado = resultado[resultado["status"].isin(status)]
    if grandezas is not None and "grandeza" in resultado:
        resultado = resultado[resultado["grandeza"].isin(grandezas)]
    if somente_alteradas and "alterada_modif" in resultado:
        resultado = resultado[resultado["alterada_modif"].fillna(False)]
    return resultado


def mostrar_aba() -> None:
    """Renderiza a sexta aba do validador."""
    from app_unificada.apresentacao import st

    st.subheader("Geometria hidráulica")
    metodologia_visivel = estado.get("aba06_metodologia_visivel", False)
    if widget(st.button, 
        "Ocultar metodologia" if metodologia_visivel else "Mostrar metodologia utilizada",
        key="aba06_alternar_metodologia",
    ):
        estado["aba06_metodologia_visivel"] = not metodologia_visivel
        st.rerun()
    if metodologia_visivel:
        st.write(METODOLOGIA_ABA_06.replace("### ", "").replace("**", "").replace("`", ""))
        widget(st.download_button, 
            "Baixar relatório completo da metodologia",
            data=METODOLOGIA_ABA_06.encode("utf-8"),
            file_name="metodologia_aba_06_geometria_hidraulica.md",
            mime="text/markdown",
            key="aba06_relatorio_metodologia",
        )
    st.write(
        "Esta validação reconstrói as curvas volume–cota–área diretamente do "
        "HIDR.DAT, aplica em ordem as alterações geométricas permanentes do "
        "MODIF.DAT e compara o resultado com hydro_geometry.parquet. "
        "O cadastro hydros.json identifica os IDs reais por nomes únicos; "
        "a correspondência e sua cobertura são auditáveis."
    )
    col_nw, col_cb = st.columns(2)
    with col_nw:
        uploads_newave = arquivos_compartilhados('newave')
    with col_cb:
        uploads_cobre = [entrada_compartilhada('system/hydro_geometry.parquet'),
                        entrada_compartilhada('system/hydros.json')]
    with st.expander("Tolerâncias", expanded=False):
        col_abs, col_rel = st.columns(2)
        with col_abs:
            tol_abs = widget(st.number_input, 
                "Tolerância absoluta",
                min_value=0.0,
                value=1e-6,
                format="%.12f",
                key="aba06_tol_abs",
            )
        with col_rel:
            tol_rel = widget(st.number_input, 
                "Tolerância relativa",
                min_value=0.0,
                value=1e-9,
                format="%.12f",
                key="aba06_tol_rel",
            )

    arquivos_nw = _bytes_uploads(uploads_newave)
    arquivos_cb = _bytes_uploads(uploads_cobre)
    executar = widget(st.button, 
        "Executar validação da Aba 6",
        type="primary",
        disabled=not arquivos_nw or not arquivos_cb,
        key="aba06_executar",
    )
    if executar:
        try:
            with st.spinner("Reconstruindo e comparando a geometria hidráulica..."):
                resultado = executar_validacao(
                    arquivos_nw,
                    arquivos_cb,
                    tolerancia_absoluta=float(tol_abs),
                    tolerancia_relativa=float(tol_rel),
                )
            estado["aba06_resultado"] = resultado
            estado["aba06_versao_resultado"] = VERSAO_RESULTADO
            estado["aba06_assinatura"] = _assinatura_arquivos(
                arquivos_nw, arquivos_cb
            )
        except ErroAba06 as exc:
            st.error(str(exc))
            estado.pop("aba06_resultado", None)
            return
        except Exception as exc:
            st.error(
                "Erro inesperado durante a validação da Aba 6: "
                f"{exc}. Verifique os arquivos enviados e tente novamente."
            )
            estado.pop("aba06_resultado", None)
            return

    resultado: ResultadoAba06 | None = estado.get("aba06_resultado")
    if resultado is not None and estado.get("aba06_versao_resultado") != VERSAO_RESULTADO:
        estado.pop("aba06_resultado", None)
        estado.pop("aba06_assinatura", None)
        resultado = None
    if resultado is None:
        st.caption("Envie os dois decks e execute a validação.")
        return
    if arquivos_nw and arquivos_cb:
        assinatura = _assinatura_arquivos(arquivos_nw, arquivos_cb)
        if assinatura != estado.get("aba06_assinatura"):
            st.warning("Os arquivos selecionados mudaram. Execute novamente a validação.")
            estado.pop("aba06_resultado", None)
            return

    if resultado.veredito == "Aprovada":
        st.success("Validação aprovada: estrutura e valores geométricos coincidem.")
    elif not resultado.completa:
        st.warning(resultado.veredito + ". Os pares identificados permanecem disponíveis para análise.")
    else:
        st.error(
            f"Validação reprovada: {resultado.total_pontos_divergentes} ponto(s) e "
            f"{resultado.total_usinas_divergentes} usina(s) requerem análise."
        )
    metricas = [
        ("Usinas esperadas", resultado.total_usinas_esperadas),
        ("Usinas encontradas", resultado.total_usinas_encontradas),
        ("Pontos esperados", resultado.total_pontos_esperados),
        ("Pontos encontrados", resultado.total_pontos_encontrados),
        ("Alterações geométricas", resultado.total_alteracoes),
        ("Pontos divergentes", resultado.total_pontos_divergentes),
        ("Usinas divergentes", resultado.total_usinas_divergentes),
        ("Veredito", resultado.veredito),
    ]
    for inicio in (0, 4):
        colunas = st.columns(4)
        for coluna, (rotulo, valor) in zip(colunas, metricas[inicio : inicio + 4], strict=True):
            coluna.metric(rotulo, valor)

    st.divider()
    f1, f2, f3, f4 = st.columns([2, 2, 2, 1])
    with f1:
        busca = widget(st.text_input, "Código NEWAVE ou nome", key="aba06_busca")
    ids_disponiveis = sorted(resultado.resultado_geral["hydro_id"].astype(int).unique())
    with f2:
        hydro_ids = widget(st.multiselect, "hydro_id", ids_disponiveis, key="aba06_ids")
    status_disponiveis = [
        STATUS_COINCIDENTE,
        STATUS_DIVERGENTE,
        STATUS_AUSENTE,
        STATUS_EXCEDENTE,
        STATUS_NAO_COMPARAVEL,
    ]
    with f3:
        status = widget(st.multiselect, 
            "Status", status_disponiveis, default=status_disponiveis, key="aba06_status"
        )
    with f4:
        somente_alteradas = widget(st.checkbox, 
            "Somente alteradas", key="aba06_somente_alteradas"
        )
    grandezas = widget(st.multiselect, 
        "Grandezas",
        list(GRANDEZAS),
        default=list(GRANDEZAS),
        format_func=lambda item: ROTULOS_GRANDEZAS[item],
        key="aba06_grandezas",
    )

    def filtrar(tabela: pd.DataFrame, com_grandeza: bool = False) -> pd.DataFrame:
        return _filtrar(
            tabela,
            busca=busca,
            hydro_ids=hydro_ids,
            status=status,
            grandezas=grandezas if com_grandeza else None,
            somente_alteradas=somente_alteradas,
        )

    abas = st.tabs(
        [
            "Resultado geral",
            "Divergências",
            "Volume × cota",
            "Cota × área",
            "Alterações MODIF",
            "Estrutura e ausências",
            "Memória de cálculo",
            "De-para",
        ]
    )
    with abas[0]:
        tabela = filtrar(resultado.resultado_geral)
        st.dataframe(tabela, use_container_width=True, hide_index=True)
        widget(st.download_button, 
            "Exportar resultado completo",
            gerar_csv(resultado.comparacao),
            "aba_06_resultado_completo.csv",
            "text/csv",
            key="aba06_csv_completo",
        )
    with abas[1]:
        tabela = filtrar(resultado.divergencias, com_grandeza=True)
        st.dataframe(tabela, use_container_width=True, hide_index=True)
        widget(st.download_button, 
            "Exportar divergências",
            gerar_csv(resultado.divergencias),
            "aba_06_divergencias.csv",
            "text/csv",
            key="aba06_csv_divergencias",
        )
    with abas[2]:
        tabela = filtrar(
            resultado.comparacao[resultado.comparacao["grandeza"] == "height_m"],
            com_grandeza=False,
        )
        st.dataframe(tabela, use_container_width=True, hide_index=True)
    with abas[3]:
        tabela = filtrar(
            resultado.comparacao[resultado.comparacao["grandeza"] == "area_km2"],
            com_grandeza=False,
        )
        st.dataframe(tabela, use_container_width=True, hide_index=True)
        if not resultado.memoria_calculo.empty:
            opcoes = resultado.depara.sort_values("hydro_id").apply(
                lambda row: f"{int(row['codigo_newave'])} — {row['nome_usina']} (hydro_id {int(row['hydro_id'])})",
                axis=1,
            )
            escolha = widget(st.selectbox, "Usina para os gráficos", opcoes, key="aba06_grafico_usina")
            indice = int(opcoes[opcoes == escolha].index[0])
            hydro_id = int(resultado.depara.loc[indice, "hydro_id"])
            curva = resultado.comparacao[
                (resultado.comparacao["hydro_id"] == hydro_id)
                & (resultado.comparacao["grandeza"] == "height_m")
            ].sort_values("point_id")
            graf_h = curva.set_index("volume_esperado_hm3")[["height_esperado_m", "height_cobre_m"]]
            st.markdown("**Volume × cota — esperado e Novo Modelo**")
            st.line_chart(graf_h)
            curva_a = resultado.comparacao[
                (resultado.comparacao["hydro_id"] == hydro_id)
                & (resultado.comparacao["grandeza"] == "area_km2")
            ].sort_values("point_id")
            graf_a = curva_a.set_index("height_esperado_m")[["area_esperada_km2", "area_cobre_km2"]]
            st.markdown("**Cota × área — esperado e Novo Modelo**")
            st.line_chart(graf_a)
    with abas[4]:
        st.dataframe(resultado.alteracoes, use_container_width=True, hide_index=True)
        widget(st.download_button, 
            "Exportar alterações geométricas",
            gerar_csv(resultado.alteracoes),
            "aba_06_alteracoes_geometricas_modif.csv",
            "text/csv",
            key="aba06_csv_alteracoes",
        )
    with abas[5]:
        tabela = filtrar(resultado.estrutura)
        st.dataframe(tabela, use_container_width=True, hide_index=True)
        if not resultado.inconsistencias.empty:
            st.markdown("**Inconsistências de fonte/cálculo**")
            st.dataframe(resultado.inconsistencias, use_container_width=True, hide_index=True)
        widget(st.download_button, 
            "Exportar estrutura por usina",
            gerar_csv(resultado.estrutura),
            "aba_06_estrutura_por_usina.csv",
            "text/csv",
            key="aba06_csv_estrutura",
        )
    with abas[6]:
        tabela = _filtrar(
            resultado.memoria_calculo,
            busca=busca,
            hydro_ids=hydro_ids,
            status=[],
            grandezas=None,
            somente_alteradas=somente_alteradas,
        )
        st.dataframe(tabela, use_container_width=True, hide_index=True)
        widget(st.download_button, 
            "Exportar memória de cálculo",
            gerar_csv(resultado.memoria_calculo),
            "aba_06_memoria_calculo.csv",
            "text/csv",
            key="aba06_csv_memoria",
        )
    with abas[7]:
        st.dataframe(resultado.depara, use_container_width=True, hide_index=True)
        st.markdown("**Cobertura da correspondência entre as usinas**")
        st.dataframe(resultado.cobertura, use_container_width=True, hide_index=True)
        widget(st.download_button, "Exportar cobertura da correspondência", gerar_csv(resultado.cobertura),
               "aba_06_cobertura_correspondencia.csv", "text/csv", key="aba06_csv_cobertura")
        st.dataframe(resultado.arquivos_usados, use_container_width=True, hide_index=True)
        widget(st.download_button, 
            "Exportar de-para",
            gerar_csv(resultado.depara),
            "aba_06_depara_usinas.csv",
            "text/csv",
            key="aba06_csv_depara",
        )
