"""Rótulos de apresentação, sem substituir funções globais do Streamlit.

Os módulos de interface importam esta fachada explicitamente. Identificadores,
opções dos filtros, cálculos, caches, arquivos e dados exportados ficam intactos.
"""
from copy import deepcopy
from functools import wraps
from inspect import signature
import re

import pandas as pd
from pandas.io.formats.style import Styler
import streamlit as _streamlit
from .colunas import ordem_colunas


_REFERENCIA_PMO = re.compile(r"(?<!\w)PMO(?:\.[dD][aA][tT])?(?!\w)")
# Underscores também delimitam os nomes técnicos expostos nas tabelas. As
# chaves originais continuam intactas; apenas seus rótulos recebem o nome público.
_REFERENCIA_MODELO = re.compile(r"(?<![^\W_])cobre(?:[-_]bridge)?(?![^\W_])", re.IGNORECASE)
_CAMINHO = re.compile(r"https?://[^\s\"'<>]+|[A-Za-z]:[\\/][^\n\"'<>]+")


def texto_exibido(valor):
    """Muda apenas a referência textual, mantendo marcação e fontes originais."""
    if isinstance(valor, str):
        partes, inicio = [], 0
        for protegido in _CAMINHO.finditer(valor):
            trecho = _REFERENCIA_PMO.sub("pmo.dat", valor[inicio:protegido.start()])
            caminho = protegido.group()
            # URLs são destinos reais de navegação. Caminhos apresentados são
            # apenas rótulos; o caminho físico continua no objeto de origem.
            if not caminho.startswith(("http://", "https://")):
                caminho = _REFERENCIA_MODELO.sub("Novo Modelo", caminho)
            partes.extend((_REFERENCIA_MODELO.sub("Novo Modelo", trecho), caminho))
            inicio = protegido.end()
        partes.append(_REFERENCIA_MODELO.sub("Novo Modelo", _REFERENCIA_PMO.sub("pmo.dat", valor[inicio:])))
        return "".join(partes)
    if isinstance(valor, list):
        return [texto_exibido(v) for v in valor]
    if isinstance(valor, tuple):
        return tuple(texto_exibido(v) for v in valor)
    if isinstance(valor, dict):
        return {texto_exibido(k): texto_exibido(v) for k, v in valor.items()}
    return valor


def _formatter(funcao):
    return lambda valor: texto_exibido(funcao(valor))


def preparar_tabela(dados, configuracao=None):
    """Prepara uma vista; cabeçalhos são labels, nunca novas chaves técnicas."""
    if not isinstance(dados, (pd.DataFrame, Styler)):
        return dados, configuracao
    tabela = dados.data if isinstance(dados, Styler) else dados
    config = dict(configuracao or {})
    alterada = False
    for coluna in tabela.columns:
        existente = config.get(coluna)
        # None significa coluna deliberadamente oculta.
        if coluna in config and existente is None:
            continue
        rotulo = existente.get("label", coluna) if isinstance(existente, dict) else existente or coluna
        novo = texto_exibido(rotulo)
        if novo != rotulo:
            config[coluna] = {**existente, "label": novo} if isinstance(existente, dict) else {"label": novo}
            alterada = True
    exibicao = None
    for coluna in tabela.select_dtypes(include=["object", "string"]).columns:
        serie = tabela[coluna]
        nova = serie.map(texto_exibido)
        if serie.equals(nova):
            continue
        if exibicao is None:
            exibicao = deepcopy(dados) if isinstance(dados, Styler) else tabela.copy(deep=True)
        if isinstance(exibicao, Styler):
            # A formatação numérica e as funções de estilo continuam usando os
            # valores/chaves originais; somente o texto final da célula muda.
            j = tabela.columns.get_loc(coluna)
            for i, valor in enumerate(serie):
                if isinstance(valor, str) and texto_exibido(valor) != valor:
                    exibicao._display_funcs[(i, j)] = _formatter(exibicao._display_funcs[(i, j)])
        else:
            exibicao[coluna] = nova
    return (exibicao if exibicao is not None else dados), (config if alterada else configuracao)


def alinhar_colunas(dados, configuracao=None):
    """Só alinha a vista; formatos, dados, estilos e escolhas explícitas prevalecem."""
    tabela = dados.data if isinstance(dados, Styler) else dados
    if (not isinstance(tabela, pd.DataFrame)
            or isinstance(tabela.columns, pd.MultiIndex)
            or not tabela.columns.is_unique
            or not all(isinstance(c, str) for c in tabela.columns)):
        return configuracao
    config = dict(configuracao or {})
    alterada = False
    for coluna in tabela.columns:
        existente = config.get(coluna)
        if coluna in config and existente is None:
            continue  # Colunas ocultas continuam ocultas.
        if isinstance(existente, dict):
            if existente.get("alignment") is not None:
                continue
            tipo = existente.get("type_config") or {}
            tipo = tipo.get("type")
        elif existente is None or isinstance(existente, str):
            tipo = None
        else:
            continue
        dtype = tabela[coluna].dtype
        if pd.api.types.is_bool_dtype(dtype) or pd.api.types.is_complex_dtype(dtype):
            continue
        if tipo == "number" or pd.api.types.is_numeric_dtype(dtype):
            alinhamento = "right"
        elif tipo in ("text", "link") or pd.api.types.is_string_dtype(dtype):
            if existente is None:
                continue  # Texto já usa alinhamento à esquerda no componente nativo.
            alinhamento = "left"
        else:
            continue
        config[coluna] = ({**existente, "alignment": alinhamento}
                          if isinstance(existente, dict)
                          else {"alignment": alinhamento,
                                **({"label": existente} if isinstance(existente, str) else {})})
        alterada = True
    return config if alterada else configuracao


_TEXTOS = {"title", "header", "subheader", "markdown", "caption", "text", "write", "info",
           "warning", "error", "success", "spinner", "expander", "metric", "button", "download_button",
           "checkbox", "toggle", "number_input", "text_input", "text_area", "file_uploader", "date_input",
           "slider", "select_slider", "selectbox", "multiselect", "radio", "pills", "segmented_control", "tabs", "json"}
_OPCOES = {"selectbox", "multiselect", "radio", "select_slider", "pills", "segmented_control"}


class _Apresentacao:
    def __init__(self, alvo, configuracao_coluna=False):
        self._alvo = alvo
        self._configuracao_coluna = configuracao_coluna

    def __getattr__(self, nome):
        original = getattr(self._alvo, nome)
        if nome in {"sidebar", "column_config"}:
            return _Apresentacao(original, nome == "column_config")
        if nome in {"columns", "tabs"}:
            @wraps(original)
            def blocos(*args, **kwargs):
                if nome == "tabs":
                    if args:
                        args = (texto_exibido(args[0]), *args[1:])
                    for chave in ("tabs", "default"):
                        if chave in kwargs:
                            kwargs[chave] = texto_exibido(kwargs[chave])
                return [_Apresentacao(b) for b in original(*args, **kwargs)]
            blocos.__signature__ = signature(original)
            return blocos
        if nome == "dataframe":
            @wraps(original)
            def dataframe(*args, **kwargs):
                dados = args[0] if args else kwargs.get("data")
                dados, config = preparar_tabela(dados, kwargs.get("column_config"))
                config = alinhar_colunas(dados, config)
                if args:
                    args = (dados, *args[1:])
                else:
                    kwargs["data"] = dados
                if config is not None:
                    kwargs["column_config"] = config
                # Apenas a ordem visual. Dados/Styler, IDs, estilos, filtros e
                # bytes de exportação permanecem na ordem original.
                # Uma ordem explícita (por exemplo no visualizador) prevalece.
                if kwargs.get("column_order") is None:
                    ordem = ordem_colunas(dados, config)
                    if ordem is not None:
                        kwargs["column_order"] = ordem
                return original(*args, **kwargs)
            dataframe.__signature__ = signature(original)
            return dataframe
        if nome in {"line_chart", "area_chart", "bar_chart", "scatter_chart"}:
            @wraps(original)
            def grafico(*args, **kwargs):
                dados = args[0] if args else kwargs.get("data")
                if isinstance(dados, pd.DataFrame):
                    rotulos = {c: texto_exibido(c) for c in dados.columns}
                    dados = dados.rename(columns=rotulos)
                    for chave in ("x", "y", "color", "size"):
                        if chave in kwargs:
                            selecao = kwargs[chave]
                            if isinstance(selecao, list):
                                kwargs[chave] = [rotulos.get(c, c) for c in selecao]
                            elif isinstance(selecao, (str, int)):
                                kwargs[chave] = rotulos.get(selecao, selecao)
                    if args:
                        args = (dados, *args[1:])
                    else:
                        kwargs["data"] = dados
                return original(*args, **kwargs)
            grafico.__signature__ = signature(original)
            return grafico
        if nome in _TEXTOS or self._configuracao_coluna and callable(original):
            @wraps(original)
            def texto(*args, **kwargs):
                if nome == "button":
                    rotulo = args[0] if args else kwargs.get("label", "")
                    if isinstance(rotulo, str) and rotulo.startswith("Executar"):
                        kwargs.setdefault("type", "primary")
                if nome == "write":
                    args = tuple(texto_exibido(a) for a in args)
                elif args:
                    args = (texto_exibido(args[0]), *args[1:])
                for chave in ("label", "body", "text", "help", "placeholder"):
                    if chave in kwargs:
                        kwargs[chave] = texto_exibido(kwargs[chave])
                if nome == "download_button":
                    # Muda o nome oferecido para salvar, nunca os bytes exportados
                    # nem o nome físico dos arquivos fornecidos pelo usuário.
                    if "file_name" in kwargs and isinstance(kwargs["file_name"], str):
                        kwargs["file_name"] = _REFERENCIA_MODELO.sub("Novo Modelo", kwargs["file_name"])
                    if len(args) > 2 and isinstance(args[2], str):
                        args = (*args[:2], _REFERENCIA_MODELO.sub("Novo Modelo", args[2]), *args[3:])
                if nome in _OPCOES:
                    formato = kwargs.get("format_func", str)
                    kwargs["format_func"] = _formatter(formato)
                return original(*args, **kwargs)
            texto.__signature__ = signature(original)
            return texto
        return original

    def __enter__(self):
        self._alvo.__enter__()
        return self

    def __exit__(self, *args):
        return self._alvo.__exit__(*args)


st = _Apresentacao(_streamlit)
