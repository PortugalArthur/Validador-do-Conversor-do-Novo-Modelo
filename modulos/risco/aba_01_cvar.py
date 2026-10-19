"""Aba 1 — validação dos parâmetros Alpha e Lambda do CVaR.

As responsabilidades de leitura, associação, comparação e apresentação são
mantidas separadas para facilitar a inclusão de novas abas no aplicativo.
"""

from __future__ import annotations

from app_unificada.integracao import entrada_compartilhada, arquivos_compartilhados, estado, widget, resultado_sob_demanda
import json
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from io import BytesIO
from pathlib import Path
from typing import Any, BinaryIO

import pandas as pd


TITULO_SECAO = "***DADOS DO MECANISMO DE AVERSAO AO RISCO (CVAR)"
RE_LINHA_TABELA = re.compile(r"^\s*(?P<ano>\d{4}|POS)\s+(?P<valores>.+?)\s*$")
RE_NUMERO = re.compile(r"^[+-]?(?:\d+(?:[.,]\d*)?|[.,]\d+)(?:[EeDd][+-]?\d+)?$")
MESES = ("JAN", "FEV", "MAR", "ABR", "MAI", "JUN", "JUL", "AGO", "SET", "OUT", "NOV", "DEZ")
CEM = Decimal("100")


class ErroLeitura(ValueError):
    """Erro de estrutura ou conteúdo em um arquivo de entrada."""


@dataclass(frozen=True)
class DadosCvarPmo:
    por_ano_mes: dict[tuple[int, int], dict[str, Any]]
    ano_inicial: int
    ultimo_ano_estudo: int
    linha_inicio_secao: int
    valores_pos: dict[int, dict[str, Decimal]]


@dataclass(frozen=True)
class ResultadoValidacao:
    tabela: pd.DataFrame
    total: int
    iguais: int
    divergentes: int
    ano_inicial: int
    ultimo_ano_estudo: int
    primeiro_estagio_pos: int | None
    aprovada: bool


def _conteudo_bytes(fonte: bytes | BinaryIO | Path | str) -> bytes:
    if isinstance(fonte, bytes):
        return fonte
    if isinstance(fonte, (Path, str)):
        return Path(fonte).read_bytes()
    if hasattr(fonte, "seek"):
        fonte.seek(0)
    conteudo = fonte.read()
    if not isinstance(conteudo, bytes):
        raise ErroLeitura("O arquivo deve ser fornecido em modo binário.")
    return conteudo


def decodificar_pmo(fonte: bytes | BinaryIO | Path | str) -> str:
    conteudo = _conteudo_bytes(fonte)
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return conteudo.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ErroLeitura("Não foi possível identificar a codificação do pmo.dat.")


def _decimal_pmo(texto: str, numero_linha: int) -> Decimal:
    normalizado = texto.replace(",", ".").replace("D", "E").replace("d", "e")
    if not RE_NUMERO.fullmatch(texto):
        raise ErroLeitura(f"Valor CVaR inválido na linha {numero_linha}: {texto!r}.")
    try:
        valor = Decimal(normalizado)
    except InvalidOperation as exc:
        raise ErroLeitura(f"Valor CVaR inválido na linha {numero_linha}: {texto!r}.") from exc
    if not valor.is_finite():
        raise ErroLeitura(f"Valor CVaR não finito na linha {numero_linha}.")
    return valor


def ler_cvar_pmo(fonte: bytes | BinaryIO | Path | str) -> DadosCvarPmo:
    """Lê as matrizes ALFA e LAMBDA localizadas pelo conteúdo da seção."""
    linhas = decodificar_pmo(fonte).splitlines()
    inicio = next((i for i, linha in enumerate(linhas) if TITULO_SECAO in linha), None)
    if inicio is None:
        raise ErroLeitura(f"A seção {TITULO_SECAO!r} não foi encontrada no pmo.dat.")

    tabelas: dict[str, dict[int | str, tuple[list[Decimal], int]]] = {
        "alpha": {},
        "lambda": {},
    }
    parametro: str | None = None
    dados_iniciados = False

    for indice in range(inicio + 1, len(linhas)):
        linha = linhas[indice]
        linha_normalizada = linha.upper()
        if "(ALFA)" in linha_normalizada:
            parametro = "alpha"
            dados_iniciados = False
            continue
        if "(LAMBDA)" in linha_normalizada:
            parametro = "lambda"
            dados_iniciados = False
            continue
        if parametro is None:
            continue

        correspondencia = RE_LINHA_TABELA.match(linha)
        if correspondencia:
            tokens = correspondencia.group("valores").split()
            if len(tokens) == 12 and all(RE_NUMERO.fullmatch(token) for token in tokens):
                chave_texto = correspondencia.group("ano")
                chave: int | str = int(chave_texto) if chave_texto.isdigit() else "POS"
                if chave in tabelas[parametro]:
                    raise ErroLeitura(
                        f"Registro {chave!r} repetido na tabela {parametro.upper()} do PMO."
                    )
                tabelas[parametro][chave] = (
                    [_decimal_pmo(token, indice + 1) for token in tokens],
                    indice + 1,
                )
                dados_iniciados = True
                continue

        # A borda posterior à primeira linha de dados encerra logicamente cada
        # matriz. Depois de LAMBDA, ela também encerra a seção necessária.
        if dados_iniciados and re.match(r"^\s*X-+X\s*$", linha):
            if parametro == "lambda":
                break
            parametro = None
            dados_iniciados = False

    for nome in ("alpha", "lambda"):
        anos = {chave for chave in tabelas[nome] if isinstance(chave, int)}
        if not anos:
            raise ErroLeitura(f"A tabela {nome.upper()} foi localizada, mas não contém anos.")

    anos_alpha = {chave for chave in tabelas["alpha"] if isinstance(chave, int)}
    anos_lambda = {chave for chave in tabelas["lambda"] if isinstance(chave, int)}
    if anos_alpha != anos_lambda:
        raise ErroLeitura("As tabelas ALFA e LAMBDA não possuem os mesmos anos de estudo.")

    por_ano_mes: dict[tuple[int, int], dict[str, Any]] = {}
    for ano in sorted(anos_alpha):
        valores_alpha, linha_alpha = tabelas["alpha"][ano]
        valores_lambda, linha_lambda = tabelas["lambda"][ano]
        for mes in range(1, 13):
            por_ano_mes[(ano, mes)] = {
                "alpha": valores_alpha[mes - 1],
                "lambda": valores_lambda[mes - 1],
                "linha_alpha": linha_alpha,
                "linha_lambda": linha_lambda,
            }

    valores_pos: dict[int, dict[str, Decimal]] = {}
    if "POS" in tabelas["alpha"] and "POS" in tabelas["lambda"]:
        alpha_pos, _ = tabelas["alpha"]["POS"]
        lambda_pos, _ = tabelas["lambda"]["POS"]
        valores_pos = {
            mes: {"alpha": alpha_pos[mes - 1], "lambda": lambda_pos[mes - 1]}
            for mes in range(1, 13)
        }

    return DadosCvarPmo(
        por_ano_mes=por_ano_mes,
        ano_inicial=min(anos_alpha),
        ultimo_ano_estudo=max(anos_alpha),
        linha_inicio_secao=inicio + 1,
        valores_pos=valores_pos,
    )


def _decimal_json(valor: Any, campo: str, stage_id: int) -> Decimal:
    if isinstance(valor, bool) or not isinstance(valor, (int, Decimal)):
        raise ErroLeitura(f"O estágio {stage_id} possui {campo} não numérico.")
    convertido = valor if isinstance(valor, Decimal) else Decimal(valor)
    if not convertido.is_finite():
        raise ErroLeitura(f"O estágio {stage_id} possui {campo} não finito.")
    return convertido


def ler_cvar_stages(fonte: bytes | BinaryIO | Path | str) -> pd.DataFrame:
    """Lê id, data e CVaR de cada estágio usando as chaves explícitas do JSON."""
    try:
        dados = json.loads(
            _conteudo_bytes(fonte).decode("utf-8-sig"),
            parse_float=Decimal,
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ErroLeitura("stages.json inválido.") from exc

    stages = dados.get("stages") if isinstance(dados, dict) else None
    if not isinstance(stages, list) or not stages:
        raise ErroLeitura("stages.json não contém uma lista 'stages' preenchida.")

    registros: list[dict[str, Any]] = []
    for posicao, stage in enumerate(stages):
        if not isinstance(stage, dict) or "id" not in stage or "start_date" not in stage:
            raise ErroLeitura(f"Estágio na posição {posicao} sem 'id' ou 'start_date'.")
        stage_id = stage["id"]
        if isinstance(stage_id, bool) or not isinstance(stage_id, int):
            raise ErroLeitura(f"ID de estágio inválido na posição {posicao}.")
        try:
            data_inicio = date.fromisoformat(str(stage["start_date"]))
        except ValueError as exc:
            raise ErroLeitura(f"Data inicial inválida no estágio {stage_id}.") from exc
        if data_inicio.day != 1:
            raise ErroLeitura(f"O estágio mensal {stage_id} não começa no primeiro dia do mês.")
        try:
            cvar = stage["risk_measure"]["cvar"]
            alpha = _decimal_json(cvar["alpha"], "alpha", stage_id)
            lambda_ = _decimal_json(cvar["lambda"], "lambda", stage_id)
        except (KeyError, TypeError) as exc:
            raise ErroLeitura(
                f"O estágio {stage_id} não contém risk_measure.cvar.alpha/lambda."
            ) from exc
        registros.append(
            {
                "Estágio": stage_id,
                "Data inicial": data_inicio,
                "Alpha Novo Modelo": alpha,
                "Lambda Novo Modelo": lambda_,
            }
        )

    tabela = pd.DataFrame(registros)
    if tabela["Estágio"].duplicated().any():
        raise ErroLeitura("stages.json possui IDs de estágio repetidos.")
    if tabela["Data inicial"].duplicated().any():
        raise ErroLeitura("stages.json possui datas iniciais de estágio repetidas.")
    return tabela.sort_values("Estágio").reset_index(drop=True)


def comparar_cvar(dados_pmo: DadosCvarPmo, stages: pd.DataFrame) -> ResultadoValidacao:
    """Associa cada ID Novo Modelo à referência mensal PMO e compara exatamente."""
    registros: list[dict[str, Any]] = []
    primeiro_estagio_pos: int | None = None

    for stage in stages.to_dict("records"):
        data_inicio: date = stage["Data inicial"]
        stage_id = int(stage["Estágio"])
        pos_estudo = data_inicio.year > dados_pmo.ultimo_ano_estudo
        if data_inicio.year < dados_pmo.ano_inicial:
            raise ErroLeitura(
                f"O estágio {stage_id} ({data_inicio:%Y-%m}) antecede o horizonte do PMO."
            )

        # Regra explícita do pós-estudo: conserva-se o perfil mês a mês do
        # último ano numérico do período de estudo. A linha POS é lida apenas
        # para rastreabilidade e nunca substitui essa regra.
        ano_referencia = dados_pmo.ultimo_ano_estudo if pos_estudo else data_inicio.year
        referencia = dados_pmo.por_ano_mes.get((ano_referencia, data_inicio.month))
        if referencia is None:
            raise ErroLeitura(
                f"Não há referência PMO para o estágio {stage_id} "
                f"({data_inicio:%Y-%m})."
            )
        if pos_estudo and primeiro_estagio_pos is None:
            primeiro_estagio_pos = stage_id

        alpha_newave: Decimal = referencia["alpha"]
        lambda_newave: Decimal = referencia["lambda"]
        alpha_esperado = alpha_newave / CEM
        lambda_esperado = lambda_newave / CEM
        alpha_cobre: Decimal = stage["Alpha Novo Modelo"]
        lambda_cobre: Decimal = stage["Lambda Novo Modelo"]
        status_alpha = "Igual" if alpha_esperado == alpha_cobre else "Divergente"
        status_lambda = "Igual" if lambda_esperado == lambda_cobre else "Divergente"
        status = "Igual" if status_alpha == status_lambda == "Igual" else "Divergente"

        registros.append(
            {
                "Estágio": stage_id,
                "Período Novo Modelo": data_inicio.strftime("%Y-%m"),
                "Referência NEWAVE": f"{ano_referencia}-{data_inicio.month:02d}",
                "Origem da referência": (
                    f"Último ano ({dados_pmo.ultimo_ano_estudo}) estendido ao pós-estudo"
                    if pos_estudo
                    else "Horizonte de estudo"
                ),
                "Alpha NEWAVE (%)": alpha_newave,
                "Alpha esperado Novo Modelo": alpha_esperado,
                "Alpha Novo Modelo": alpha_cobre,
                "Status Alpha": status_alpha,
                "Lambda NEWAVE (%)": lambda_newave,
                "Lambda esperado Novo Modelo": lambda_esperado,
                "Lambda Novo Modelo": lambda_cobre,
                "Status Lambda": status_lambda,
                "Status": status,
                "Linha Alpha PMO": referencia["linha_alpha"],
                "Linha Lambda PMO": referencia["linha_lambda"],
            }
        )

    tabela = pd.DataFrame(registros)
    contagem = tabela["Status"].value_counts()
    iguais = int(contagem.get("Igual", 0))
    divergentes = int(contagem.get("Divergente", 0))
    return ResultadoValidacao(
        tabela=tabela,
        total=len(tabela),
        iguais=iguais,
        divergentes=divergentes,
        ano_inicial=dados_pmo.ano_inicial,
        ultimo_ano_estudo=dados_pmo.ultimo_ano_estudo,
        primeiro_estagio_pos=primeiro_estagio_pos,
        aprovada=divergentes == 0,
    )


def validar_cvar(
    pmo: bytes | BinaryIO | Path | str,
    stages_json: bytes | BinaryIO | Path | str,
) -> ResultadoValidacao:
    return comparar_cvar(ler_cvar_pmo(pmo), ler_cvar_stages(stages_json))


def _texto_decimal(valor: Any) -> str:
    if not isinstance(valor, Decimal):
        return str(valor)
    texto = format(valor, "f")
    if "." in texto:
        texto = texto.rstrip("0").rstrip(".")
    return texto or "0"


def _formatar_decimais(tabela: pd.DataFrame) -> pd.DataFrame:
    formatada = tabela.copy()
    for coluna in (
        "Alpha NEWAVE (%)",
        "Alpha esperado Novo Modelo",
        "Alpha Novo Modelo",
        "Lambda NEWAVE (%)",
        "Lambda esperado Novo Modelo",
        "Lambda Novo Modelo",
    ):
        formatada[coluna] = formatada[coluna].map(_texto_decimal)
    return formatada


def _tabela_para_exibicao(tabela: pd.DataFrame) -> pd.DataFrame:
    return _formatar_decimais(tabela).drop(
        columns=[
            "Origem da referência",
            "Alpha esperado Novo Modelo",
            "Status Alpha",
            "Lambda esperado Novo Modelo",
            "Status Lambda",
        ]
    )


def mostrar_aba() -> None:
    from app_unificada.apresentacao import st

    st.subheader("Parâmetros CVaR: Alpha e Lambda")
    st.markdown(
        "Compara, estágio a estágio, os parâmetros impressos no `pmo.dat` "
        "com `risk_measure.cvar.alpha` e `lambda` do `stages.json`."
    )
    with st.expander("Metodologia e rastreabilidade"):
        st.markdown(
            """
            - As matrizes **ALFA** e **LAMBDA** são localizadas dentro da seção
              `***DADOS DO MECANISMO DE AVERSAO AO RISCO (CVAR)`, sem números
              de linha fixos.
            - O identificador exibido é o `id` explícito de cada estágio Novo Modelo;
              sua `start_date` determina o ano/mês da referência NEWAVE.
            - O esperado no Novo Modelo é sempre `valor NEWAVE / 100`.
            - Após o último ano numérico do estudo, repete-se o perfil mensal
              desse último ano. A linha `POS` é lida para rastreabilidade, mas
              não se sobrepõe a essa regra.
            - A igualdade usa decimais exatos, sem arredondamento e sem
              tolerância. Assim, qualquer diferença real aparece na tabela.
            """
        )

    c1, c2 = st.columns(2)
    pmo_fonte = entrada_compartilhada('pmo.dat')
    stages_fonte = entrada_compartilhada('stages.json')

    if not pmo_fonte or not stages_fonte:
        st.info("Forneça o pmo.dat e o stages.json para iniciar a validação.")
        return
    def calcular():
        try:
            with st.spinner("Lendo e comparando os parâmetros CVaR..."):
                return validar_cvar(pmo_fonte, stages_fonte)
        except ErroLeitura as exc:
            st.error(str(exc))
        except Exception as exc:
            st.error(f"Erro inesperado: {exc}")
        return None
    resultado = resultado_sob_demanda("cvar", calcular)
    if resultado is None:
        return

    m1, m2, m3 = st.columns(3)
    m1.metric("Estágios comparados", resultado.total)
    m2.metric("Iguais", resultado.iguais)
    m3.metric("Divergentes", resultado.divergentes)
    if resultado.aprovada:
        st.success(f"Igual: Alpha e Lambda coincidem nos {resultado.total} estágios.")
    else:
        st.error(f"Foram encontrados {resultado.divergentes} estágio(s) divergente(s).")

    st.caption(
        f"Horizonte NEWAVE identificado: {resultado.ano_inicial}–"
        f"{resultado.ultimo_ano_estudo}. "
        + (
            f"Pós-estudo no Novo Modelo a partir do estágio {resultado.primeiro_estagio_pos}."
            if resultado.primeiro_estagio_pos is not None
            else "O deck Novo Modelo não contém estágios posteriores ao estudo."
        )
    )
    somente_divergentes = widget(st.toggle, "Mostrar somente divergentes", value=False)
    tabela = resultado.tabela
    if somente_divergentes:
        tabela = tabela[tabela["Status"] == "Divergente"]
    exibicao = _tabela_para_exibicao(tabela)

    def destacar_status(linha: pd.Series) -> list[str]:
        cor = "background-color: #ffe0e0; color: #8b0000" if linha["Status"] == "Divergente" else ""
        return [cor] * len(linha)

    st.dataframe(
        exibicao.style.apply(destacar_status, axis=1),
        hide_index=True,
        use_container_width=True,
        height=560,
    )
    csv = _tabela_para_exibicao(resultado.tabela).to_csv(
        index=False, sep=";"
    ).encode("utf-8-sig")
    widget(st.download_button, 
        "Baixar comparação completa em CSV",
        data=csv,
        file_name="validacao_parametros_cvar.csv",
        mime="text/csv",
    )
