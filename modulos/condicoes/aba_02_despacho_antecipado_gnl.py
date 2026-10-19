"""Aba 2 — despacho antecipado das usinas térmicas a GNL."""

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


NUMERO = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?"
RE_MES_ESTUDO = re.compile(
    r"MES INICIAL DO PERIODO DE ESTUDO\s+(\d{1,2})", re.IGNORECASE
)
RE_ANO_ESTUDO = re.compile(
    r"ANO INICIAL DO PERIODO DE ESTUDO\s+(\d{4})", re.IGNORECASE
)
TITULO_SECAO = (
    "ANTECIPACAO DE GERACAO POR USINA TERMICA E POR PATAMAR (MW E MWMED)"
)

CONFORME = "CONFORME"
DIVERGENTE = "DIVERGENTE"
AUSENTE_COBRE = "DESPACHO AUSENTE NO Novo Modelo"
NAO_MAPEADA = "USINA NÃO MAPEADA"
MAPEAMENTO_AMBIGUO = "MAPEAMENTO AMBÍGUO"
CONFIGURACAO_DIVERGENTE = "QUANTIDADE DE LAGS DIVERGENTE"


class ErroLeitura(ValueError):
    """Erro de entrada apresentado de forma amigável na interface."""


@dataclass(frozen=True)
class ResultadoValidacao:
    comparacao: pd.DataFrame
    detalhe_patamares: pd.DataFrame
    compromissos_extras: pd.DataFrame
    total_usinas_pmo: int
    total_lags_esperados: int
    total_comparados: int
    total_conformes: int
    total_divergentes: int
    total_ausentes: int
    total_problemas_mapeamento: int
    total_configuracoes_divergentes: int
    total_extras: int
    tolerancia_mw: float
    maior_diferenca_mw: float | None
    aprovada: bool


def decodificar_texto(conteudo: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return conteudo.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ErroLeitura("Não foi possível identificar a codificação do pmo.dat.")


def normalizar_nome(valor: Any) -> str:
    texto = unicodedata.normalize("NFKD", str(valor).strip().upper())
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    texto = re.sub(r"[^A-Z0-9]+", " ", texto)
    return " ".join(texto.split())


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


def ler_inicio_estudo_pmo(conteudo: bytes) -> date:
    texto = decodificar_texto(conteudo)
    mes_match = RE_MES_ESTUDO.search(texto)
    ano_match = RE_ANO_ESTUDO.search(texto)
    if mes_match is None or ano_match is None:
        raise ErroLeitura(
            "Não foi possível localizar o mês e o ano iniciais do estudo no pmo.dat."
        )
    mes = int(mes_match.group(1))
    ano = int(ano_match.group(1))
    if not 1 <= mes <= 12:
        raise ErroLeitura(f"Mês inicial do estudo inválido: {mes}.")
    return date(ano, mes, 1)


def adicionar_meses(data: date, quantidade: int) -> date:
    indice = data.year * 12 + data.month - 1 + quantidade
    return date(indice // 12, indice % 12 + 1, 1)


def _valores_linha(linha: str, total_lags: int, contexto: str) -> list[float]:
    tokens = linha[53:].split() if len(linha) > 53 else []
    if len(tokens) != 2 * total_lags:
        raise ErroLeitura(
            f"{contexto}: eram esperados {2 * total_lags} valores MW/MWmed, "
            f"mas foram encontrados {len(tokens)}."
        )
    valores: list[float] = []
    for token in tokens:
        if re.fullmatch(NUMERO, token) is None:
            raise ErroLeitura(f"{contexto}: valor inválido {token!r}.")
        valores.append(float(token))
    return valores


def ler_despacho_antecipado_pmo(conteudo: bytes) -> pd.DataFrame:
    """Lê a seção por usina e devolve uma linha para cada patamar e LAG."""
    linhas = decodificar_texto(conteudo).splitlines()
    inicio = next(
        (i for i, linha in enumerate(linhas) if TITULO_SECAO in linha.upper()),
        None,
    )
    if inicio is None:
        raise ErroLeitura(
            "A seção de antecipação de geração por usina térmica e por patamar "
            "não foi encontrada no pmo.dat."
        )

    registros: list[dict[str, Any]] = []
    atual: dict[str, Any] | None = None
    patamar_atual = 0
    codigos_vistos: set[int] = set()

    for numero_linha, linha in enumerate(linhas[inicio + 1 :], start=inicio + 2):
        if registros and re.match(r"^\s*X-+", linha):
            break
        if not linha.strip() or re.match(r"^\s*X-+", linha):
            continue
        if len(linha) < 53:
            continue

        campo_codigo = linha[:8].strip()
        if campo_codigo.isdigit():
            codigo = int(campo_codigo)
            nome = linha[8:23].strip()
            classe = linha[23:36].strip()
            subsistema = linha[36:45].strip()
            campo_lag = linha[45:53].strip()
            if not nome or not classe or not subsistema or not campo_lag.isdigit():
                continue
            total_lags = int(campo_lag)
            if total_lags <= 0:
                raise ErroLeitura(
                    f"pmo.dat, linha {numero_linha}: quantidade de LAGs inválida."
                )
            if codigo in codigos_vistos:
                raise ErroLeitura(
                    f"A seção de despacho antecipado possui o código térmico "
                    f"repetido {codigo}."
                )
            codigos_vistos.add(codigo)
            atual = {
                "codigo_newave": codigo,
                "nome_newave": nome,
                "classe_newave": classe,
                "subsistema_newave": subsistema,
                "total_lags_pmo": total_lags,
            }
            patamar_atual = 1
        elif atual is not None and not linha[:53].strip():
            patamar_atual += 1
        else:
            continue

        assert atual is not None
        valores = _valores_linha(
            linha,
            int(atual["total_lags_pmo"]),
            f"pmo.dat, linha {numero_linha}",
        )
        total_lags = int(atual["total_lags_pmo"])
        valores_mw = valores[:total_lags]
        valores_mwmed = valores[total_lags:]
        for lag in range(1, total_lags + 1):
            registros.append(
                {
                    **atual,
                    "patamar": patamar_atual,
                    "lag": lag,
                    "geracao_pmo_mw": valores_mw[lag - 1],
                    "geracao_pmo_mwmed": valores_mwmed[lag - 1],
                }
            )

    if not registros:
        raise ErroLeitura(
            "A seção de despacho antecipado foi localizada, mas nenhum registro foi lido."
        )
    tabela = pd.DataFrame(registros)
    quantidades = tabela.groupby(["codigo_newave", "lag"])["patamar"].nunique()
    if (quantidades <= 0).any():
        raise ErroLeitura("Foi encontrada uma usina sem dados de patamar no pmo.dat.")
    return tabela


def ler_thermals(
    conteudo: bytes,
) -> tuple[dict[int, dict[str, Any]], dict[str, list[int]]]:
    dados = _carregar_json(conteudo, "thermals.json")
    registros = dados.get("thermals")
    if not isinstance(registros, list) or not registros:
        raise ErroLeitura("thermals.json não possui uma lista não vazia em 'thermals'.")
    por_id: dict[int, dict[str, Any]] = {}
    ids_por_nome: dict[str, list[int]] = {}
    for posicao, registro in enumerate(registros, start=1):
        if not isinstance(registro, dict):
            raise ErroLeitura(f"Registro {posicao} inválido em thermals.json.")
        thermal_id = _inteiro(registro.get("id"), f"thermals.json, registro {posicao}, id")
        nome = registro.get("name")
        if not isinstance(nome, str) or not nome.strip():
            raise ErroLeitura(f"Nome ausente no registro {posicao} de thermals.json.")
        if thermal_id in por_id:
            raise ErroLeitura(f"thermals.json possui o thermal_id repetido {thermal_id}.")
        por_id[thermal_id] = registro
        ids_por_nome.setdefault(normalizar_nome(nome), []).append(thermal_id)
    return por_id, ids_por_nome


def ler_compromissos(
    conteudo: bytes,
) -> dict[tuple[int, date, date], float]:
    dados = _carregar_json(conteudo, "initial_conditions.json")
    registros = dados.get("past_anticipated_commitments")
    if not isinstance(registros, list):
        raise ErroLeitura(
            "initial_conditions.json: 'past_anticipated_commitments' deve ser uma lista."
        )
    resultado: dict[tuple[int, date, date], float] = {}
    for posicao, registro in enumerate(registros, start=1):
        if not isinstance(registro, dict):
            raise ErroLeitura(
                "initial_conditions.json, past_anticipated_commitments, "
                f"registro {posicao}: item inválido."
            )
        thermal_id = _inteiro(
            registro.get("thermal_id"),
            f"initial_conditions.json, compromisso {posicao}, thermal_id",
        )
        try:
            inicio = date.fromisoformat(str(registro.get("start_date")))
            fim = date.fromisoformat(str(registro.get("end_date")))
        except ValueError as exc:
            raise ErroLeitura(
                f"initial_conditions.json, compromisso {posicao}: data inválida."
            ) from exc
        if fim <= inicio:
            raise ErroLeitura(
                f"initial_conditions.json, compromisso {posicao}: end_date deve ser "
                "posterior a start_date."
            )
        valor = _numero_finito(
            registro.get("value_mw"),
            f"initial_conditions.json, compromisso {posicao}, value_mw",
        )
        chave = (thermal_id, inicio, fim)
        if chave in resultado:
            raise ErroLeitura(
                "initial_conditions.json possui compromisso repetido para "
                f"thermal_id {thermal_id}, {inicio} a {fim}."
            )
        resultado[chave] = valor
    return resultado


def _lead_stages(thermal: dict[str, Any]) -> int | None:
    config = thermal.get("anticipated_config")
    if not isinstance(config, dict) or config.get("lead_stages") is None:
        return None
    try:
        return _inteiro(config.get("lead_stages"), "anticipated_config.lead_stages")
    except ErroLeitura:
        return None


def validar_despacho_antecipado(
    pmo_bytes: bytes,
    initial_conditions_bytes: bytes,
    thermals_bytes: bytes,
    tolerancia_mw: float,
) -> ResultadoValidacao:
    tolerancia = _numero_finito(tolerancia_mw, "A tolerância")
    if tolerancia < 0:
        raise ErroLeitura("A tolerância não pode ser negativa.")

    inicio_estudo = ler_inicio_estudo_pmo(pmo_bytes)
    detalhe = ler_despacho_antecipado_pmo(pmo_bytes)
    thermals_por_id, ids_por_nome = ler_thermals(thermals_bytes)
    compromissos = ler_compromissos(initial_conditions_bytes)

    agrupado = (
        detalhe.groupby(
            [
                "codigo_newave",
                "nome_newave",
                "classe_newave",
                "subsistema_newave",
                "total_lags_pmo",
                "lag",
            ],
            as_index=False,
        )
        .agg(
            valor_esperado_pmo_mw=("geracao_pmo_mwmed", "sum"),
            quantidade_patamares=("patamar", "nunique"),
        )
        .sort_values(["codigo_newave", "lag"])
    )

    linhas: list[dict[str, Any]] = []
    chaves_usadas: set[tuple[int, date, date]] = set()
    for registro in agrupado.to_dict("records"):
        nome = str(registro["nome_newave"])
        lag = int(registro["lag"])
        data_inicio = adicionar_meses(inicio_estudo, lag - 1)
        data_fim = adicionar_meses(inicio_estudo, lag)
        linha: dict[str, Any] = {
            **registro,
            "thermal_id": None,
            "nome_cobre": None,
            "lead_stages_cobre": None,
            "start_date": data_inicio.isoformat(),
            "end_date": data_fim.isoformat(),
            "valor_cobre_mw": None,
            "diferenca_mw": None,
            "diferenca_absoluta_mw": None,
            "tolerancia_mw": tolerancia,
            "resultado": None,
            "observacao": None,
        }
        candidatos = ids_por_nome.get(normalizar_nome(nome), [])
        if not candidatos:
            linha["resultado"] = NAO_MAPEADA
            linha["observacao"] = "Nome do PMO sem correspondência em thermals.json."
            linhas.append(linha)
            continue
        if len(candidatos) > 1:
            linha["resultado"] = MAPEAMENTO_AMBIGUO
            linha["observacao"] = (
                "Nome normalizado repetido em thermals.json nos IDs: "
                + ", ".join(map(str, candidatos))
                + "."
            )
            linhas.append(linha)
            continue

        thermal_id = candidatos[0]
        thermal = thermals_por_id[thermal_id]
        lead_stages = _lead_stages(thermal)
        linha["thermal_id"] = thermal_id
        linha["nome_cobre"] = thermal["name"]
        linha["lead_stages_cobre"] = lead_stages
        chave = (thermal_id, data_inicio, data_fim)
        if chave in compromissos:
            chaves_usadas.add(chave)
            cobre = compromissos[chave]
            diferenca = cobre - float(registro["valor_esperado_pmo_mw"])
            linha["valor_cobre_mw"] = cobre
            linha["diferenca_mw"] = diferenca
            linha["diferenca_absoluta_mw"] = abs(diferenca)

        if lead_stages != int(registro["total_lags_pmo"]):
            linha["resultado"] = CONFIGURACAO_DIVERGENTE
            linha["observacao"] = (
                f"PMO declara {int(registro['total_lags_pmo'])} LAG(s), mas "
                f"thermals.json declara {lead_stages!r}."
            )
        elif chave not in compromissos:
            linha["resultado"] = AUSENTE_COBRE
            linha["observacao"] = (
                "Não há compromisso para a usina e o intervalo esperado deste LAG."
            )
        elif float(linha["diferenca_absoluta_mw"]) <= tolerancia:
            linha["resultado"] = CONFORME
            linha["observacao"] = "Diferença dentro da tolerância escolhida."
        else:
            linha["resultado"] = DIVERGENTE
            linha["observacao"] = "Diferença superior à tolerância escolhida."
        linhas.append(linha)

    comparacao = pd.DataFrame(linhas)
    for coluna in ("codigo_newave", "thermal_id", "lead_stages_cobre"):
        comparacao[coluna] = comparacao[coluna].astype("Int64")

    extras: list[dict[str, Any]] = []
    for chave in sorted(set(compromissos) - chaves_usadas):
        thermal_id, data_inicio, data_fim = chave
        extras.append(
            {
                "thermal_id": thermal_id,
                "nome_cobre": thermals_por_id.get(thermal_id, {}).get("name"),
                "start_date": data_inicio.isoformat(),
                "end_date": data_fim.isoformat(),
                "value_mw": compromissos[chave],
                "diagnostico": (
                    "thermal_id inexistente em thermals.json"
                    if thermal_id not in thermals_por_id
                    else "sem correspondência exata com usina/LAG da seção do PMO"
                ),
            }
        )
    compromissos_extras = pd.DataFrame(
        extras,
        columns=[
            "thermal_id",
            "nome_cobre",
            "start_date",
            "end_date",
            "value_mw",
            "diagnostico",
        ],
    )

    total_conformes = int((comparacao["resultado"] == CONFORME).sum())
    total_divergentes = int((comparacao["resultado"] == DIVERGENTE).sum())
    total_ausentes = int((comparacao["resultado"] == AUSENTE_COBRE).sum())
    total_mapeamento = int(
        comparacao["resultado"].isin({NAO_MAPEADA, MAPEAMENTO_AMBIGUO}).sum()
    )
    total_config = int((comparacao["resultado"] == CONFIGURACAO_DIVERGENTE).sum())
    diferencas = comparacao["diferenca_absoluta_mw"].dropna()
    maior_diferenca = float(diferencas.max()) if not diferencas.empty else None
    total_extras = len(compromissos_extras)
    aprovada = (
        total_conformes == len(comparacao)
        and len(comparacao) > 0
        and total_extras == 0
    )

    return ResultadoValidacao(
        comparacao=comparacao,
        detalhe_patamares=detalhe,
        compromissos_extras=compromissos_extras,
        total_usinas_pmo=int(detalhe["codigo_newave"].nunique()),
        total_lags_esperados=len(comparacao),
        total_comparados=total_conformes + total_divergentes,
        total_conformes=total_conformes,
        total_divergentes=total_divergentes,
        total_ausentes=total_ausentes,
        total_problemas_mapeamento=total_mapeamento,
        total_configuracoes_divergentes=total_config,
        total_extras=total_extras,
        tolerancia_mw=tolerancia,
        maior_diferenca_mw=maior_diferenca,
        aprovada=aprovada,
    )


def gerar_csv(tabela: pd.DataFrame) -> bytes:
    buffer = StringIO()
    tabela.to_csv(buffer, index=False, sep=";", decimal=",")
    return buffer.getvalue().encode("utf-8-sig")


def mostrar_aba() -> None:
    from app_unificada.apresentacao import st

    st.subheader("Despacho antecipado das usinas térmicas a GNL")
    st.markdown(
        "Esta aba verifica se a antecipação de geração apresentada pelo NEWAVE "
        "foi gravada corretamente em `past_anticipated_commitments` no "
        "`initial_conditions.json`. O `thermals.json` confirma a identidade da "
        "usina térmica e a quantidade de LAGs configurada."
    )

    with st.expander("Como a comparação é executada"):
        st.markdown(
            """
Na seção **ANTECIPACAO DE GERACAO POR USINA TERMICA E POR PATAMAR
(MW E MWmed)**, cada linha de patamar contém uma contribuição em `MWmed`.
Como o Novo Modelo armazena um único valor por usina e período, a referência de cada
LAG é a soma direta dessas contribuições:

```text
valor esperado do LAG = Σ MWmed dos patamares
diferença absoluta = |value_mw Novo Modelo − valor esperado do LAG|
```

Não é aplicada conversão de unidade ou correção aos valores. A tolerância
escolhida absorve apenas diferenças de precisão, pois o relatório do PMO imprime
duas casas decimais. As datas de cada LAG são formadas a partir do mês e ano
iniciais do estudo informados no próprio `pmo.dat`.
            """
        )

    coluna_pmo, coluna_initial, coluna_thermals = st.columns(3)
    with coluna_pmo:
        arquivo_pmo = entrada_compartilhada('pmo.dat')
    with coluna_initial:
        arquivo_initial = entrada_compartilhada('initial_conditions.json')
    with coluna_thermals:
        arquivo_thermals = entrada_compartilhada('system/thermals.json')

    tolerancia = widget(st.number_input, 
        "Tolerância absoluta (MW)",
        min_value=0.0,
        value=0.02,
        step=0.01,
        format="%.6f",
        help=(
            "Maior diferença aceita entre a soma dos MWmed dos patamares no PMO "
            "e value_mw no Novo Modelo."
        ),
        key="aba02_gnl_tolerancia",
    )

    if arquivo_pmo is None or arquivo_initial is None or arquivo_thermals is None:
        st.info("Envie os três arquivos para iniciar a validação.")
        return

    pmo_bytes = arquivo_pmo.getvalue()
    initial_bytes = arquivo_initial.getvalue()
    thermals_bytes = arquivo_thermals.getvalue()
    hash_arquivos = hashlib.sha256()
    for marcador, conteudo in (
        (b"PMO", pmo_bytes),
        (b"INITIAL", initial_bytes),
        (b"THERMALS", thermals_bytes),
    ):
        hash_arquivos.update(marcador)
        hash_arquivos.update(b"\0")
        hash_arquivos.update(conteudo)
    hash_arquivos.update(f"{float(tolerancia):.17g}".encode("ascii"))
    assinatura = hash_arquivos.hexdigest()
    chave_cache = "aba02_gnl_resultado_cache"

    executar = widget(st.button, 
        "Executar validação", type="primary", key="aba02_gnl_executar"
    )
    if executar:
        try:
            with st.spinner("Lendo e comparando os despachos antecipados..."):
                calculado = validar_despacho_antecipado(
                    pmo_bytes,
                    initial_bytes,
                    thermals_bytes,
                    float(tolerancia),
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

    metricas = st.columns(7)
    metricas[0].metric("Usinas GNL no PMO", resultado.total_usinas_pmo)
    metricas[1].metric("LAGs esperados", resultado.total_lags_esperados)
    metricas[2].metric("Comparados", resultado.total_comparados)
    metricas[3].metric("Conformes", resultado.total_conformes)
    metricas[4].metric("Divergentes", resultado.total_divergentes)
    metricas[5].metric("Ausentes", resultado.total_ausentes)
    metricas[6].metric("Extras no Novo Modelo", resultado.total_extras)

    if resultado.aprovada:
        st.success(
            "Validação aprovada: todas as usinas, configurações de LAG, datas e "
            f"gerações estão corretas na tolerância de {resultado.tolerancia_mw:.6f} MW."
        )
    else:
        st.error(
            "Validação reprovada: há valores divergentes, compromissos ausentes ou "
            "extras, ou problemas na identificação/configuração das usinas."
        )

    if resultado.total_problemas_mapeamento:
        st.error(
            f"{resultado.total_problemas_mapeamento} LAG(s) possuem problema de mapeamento."
        )
    if resultado.total_configuracoes_divergentes:
        st.error(
            f"{resultado.total_configuracoes_divergentes} LAG(s) pertencem a usinas "
            "com quantidade de LAGs divergente em thermals.json."
        )
    if resultado.maior_diferenca_mw is not None:
        st.caption(
            "Maior diferença absoluta entre os LAGs encontrados: "
            f"{resultado.maior_diferenca_mw:.12g} MW."
        )

    aba_comparacao, aba_patamares, aba_extras = st.tabs(
        ["Comparação por LAG", "Detalhe por patamar", "Diagnóstico de extras"]
    )
    with aba_comparacao:
        filtro = widget(st.selectbox, 
            "Mostrar",
            ["Somente problemas", "Todos os LAGs", "Somente conformes", "Somente divergentes"],
            key="aba02_gnl_filtro",
        )
        exibicao = resultado.comparacao
        if filtro == "Somente problemas":
            exibicao = exibicao[exibicao["resultado"] != CONFORME]
        elif filtro == "Somente conformes":
            exibicao = exibicao[exibicao["resultado"] == CONFORME]
        elif filtro == "Somente divergentes":
            exibicao = exibicao[exibicao["resultado"] == DIVERGENTE]
        st.dataframe(
            exibicao,
            hide_index=True,
            use_container_width=True,
            column_config={
                "valor_esperado_pmo_mw": st.column_config.NumberColumn(
                    "Soma MWmed PMO (MW)", format="%.6f"
                ),
                "valor_cobre_mw": st.column_config.NumberColumn(
                    "value_mw Novo Modelo", format="%.6f"
                ),
                "diferenca_mw": st.column_config.NumberColumn(
                    "Diferença Novo Modelo − PMO (MW)", format="%.9f"
                ),
                "diferenca_absoluta_mw": st.column_config.NumberColumn(
                    "Diferença absoluta (MW)", format="%.9f"
                ),
            },
        )

    with aba_patamares:
        st.caption(
            "Valores originais lidos no PMO. O campo geracao_pmo_mwmed é somado "
            "entre os patamares para formar a referência de cada LAG."
        )
        st.dataframe(
            resultado.detalhe_patamares,
            hide_index=True,
            use_container_width=True,
        )

    with aba_extras:
        if resultado.compromissos_extras.empty:
            st.success("Nenhum compromisso antecipado extra foi encontrado no Novo Modelo.")
        else:
            st.error(
                "Existem compromissos no Novo Modelo sem correspondência exata na seção do PMO."
            )
            st.dataframe(
                resultado.compromissos_extras,
                hide_index=True,
                use_container_width=True,
            )

    st.markdown("#### Exportações")
    download_1, download_2, download_3 = st.columns(3)
    with download_1:
        widget(st.download_button, 
            "Baixar comparação por LAG",
            data=gerar_csv(resultado.comparacao),
            file_name="validacao_despacho_antecipado_gnl.csv",
            mime="text/csv",
            use_container_width=True,
        )
    with download_2:
        widget(st.download_button, 
            "Baixar detalhe por patamar",
            data=gerar_csv(resultado.detalhe_patamares),
            file_name="detalhe_patamares_despacho_antecipado_gnl.csv",
            mime="text/csv",
            use_container_width=True,
        )
    with download_3:
        problemas = resultado.comparacao[resultado.comparacao["resultado"] != CONFORME]
        widget(st.download_button, 
            "Baixar somente problemas",
            data=gerar_csv(problemas),
            file_name="problemas_despacho_antecipado_gnl.csv",
            mime="text/csv",
            use_container_width=True,
        )
