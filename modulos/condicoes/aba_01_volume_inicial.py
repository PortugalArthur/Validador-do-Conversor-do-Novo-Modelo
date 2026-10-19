"""Aba 1 — volume inicial dos reservatórios NEWAVE × Novo Modelo."""

from __future__ import annotations

from app_unificada.integracao import entrada_compartilhada, arquivos_compartilhados, estado, widget
import hashlib
import json
import math
import re
import unicodedata
from dataclasses import dataclass
from io import StringIO
from typing import Any

import pandas as pd


NUMERO = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?"
RE_REGISTRO_VOLUME = re.compile(
    rf"^\s*(?P<codigo>\d+)\s+"
    rf"(?P<nome>.+?)\s+"
    rf"(?P<volume_hm3>-|{NUMERO})\s+"
    rf"(?P<percentual>{NUMERO})\s*$"
)
RE_BORDA = re.compile(r"^\s*X-+X-+X-+X-+X\s*$", re.IGNORECASE)

CONFORME = "CONFORME"
DIVERGENTE = "DIVERGENTE"
FICTICIA = "FICTÍCIA — EXCLUÍDA"
EM_ENCHIMENTO = "EM ENCHIMENTO — NÃO COMPARADA"
AUSENTE_STORAGE = "AUSENTE EM storage"
NAO_MAPEADA = "USINA NÃO MAPEADA"
MAPEAMENTO_AMBIGUO = "MAPEAMENTO AMBÍGUO"
CADASTRO_INVALIDO = "CADASTRO HIDRÁULICO INVÁLIDO"


class ErroLeitura(ValueError):
    """Erro de entrada apresentado de forma amigável na interface."""


@dataclass(frozen=True)
class ResultadoValidacao:
    tabela: pd.DataFrame
    storage_sem_correspondencia: pd.DataFrame
    total_pmo: int
    total_reais_pmo: int
    total_comparadas: int
    total_conformes: int
    total_divergentes: int
    total_ficticias: int
    total_em_enchimento: int
    total_problemas_estruturais: int
    tolerancia_hm3: float
    maior_diferenca_hm3: float | None
    aprovada: bool


def decodificar_texto(conteudo: bytes) -> str:
    """Decodifica arquivos NEWAVE nos encodings mais usuais."""
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return conteudo.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ErroLeitura("Não foi possível identificar a codificação do pmo.dat.")


def normalizar_nome(valor: Any) -> str:
    """Uniformiza caixa, acentos, pontuação e espaços para o de-para por nome."""
    texto = unicodedata.normalize("NFKD", str(valor).strip().upper())
    texto = "".join(caractere for caractere in texto if not unicodedata.combining(caractere))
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


def _carregar_json(conteudo: bytes, nome_arquivo: str) -> dict[str, Any]:
    try:
        dados = json.loads(conteudo.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ErroLeitura(f"Não foi possível ler {nome_arquivo}: {exc}") from exc
    if not isinstance(dados, dict):
        raise ErroLeitura(f"{nome_arquivo} deve possuir um objeto JSON na raiz.")
    return dados


def ler_volumes_pmo(conteudo: bytes) -> pd.DataFrame:
    """Lê somente a seção VOLUME ARMAZENADO INICIAL do pmo.dat."""
    linhas = decodificar_texto(conteudo).splitlines()
    inicio = next(
        (i for i, linha in enumerate(linhas) if "VOLUME ARMAZENADO INICIAL" in linha.upper()),
        None,
    )
    if inicio is None:
        raise ErroLeitura(
            "A seção 'VOLUME ARMAZENADO INICIAL' não foi encontrada no pmo.dat."
        )

    registros: list[dict[str, Any]] = []
    encontrou_dados = False
    for linha in linhas[inicio + 1 :]:
        if encontrou_dados and RE_BORDA.match(linha):
            break
        match = RE_REGISTRO_VOLUME.match(linha)
        if not match:
            continue
        encontrou_dados = True
        item = match.groupdict()
        volume_hm3 = None if item["volume_hm3"] == "-" else float(item["volume_hm3"])
        percentual = float(item["percentual"])
        registros.append(
            {
                "codigo_newave": int(item["codigo"]),
                "nome_newave": item["nome"].strip(),
                "volume_util_inicial_pmo_hm3": volume_hm3,
                "percentual_volume_util_pmo": percentual,
            }
        )

    if not registros:
        raise ErroLeitura(
            "A seção de volume inicial foi localizada, mas nenhum registro foi lido."
        )

    tabela = pd.DataFrame(registros)
    repetidos = tabela.loc[
        tabela["codigo_newave"].duplicated(False), "codigo_newave"
    ].unique()
    if len(repetidos):
        raise ErroLeitura(
            "A seção de volume inicial possui códigos NEWAVE repetidos: "
            + ", ".join(map(str, sorted(map(int, repetidos))))
            + "."
        )
    return tabela


def ler_hydros(conteudo: bytes) -> tuple[dict[int, dict[str, Any]], dict[str, list[int]]]:
    """Lê o cadastro e cria índices por ID e por nome normalizado."""
    dados = _carregar_json(conteudo, "hydros.json")
    registros = dados.get("hydros")
    if not isinstance(registros, list) or not registros:
        raise ErroLeitura("hydros.json não possui uma lista não vazia em 'hydros'.")

    por_id: dict[int, dict[str, Any]] = {}
    ids_por_nome: dict[str, list[int]] = {}
    for posicao, registro in enumerate(registros, start=1):
        if not isinstance(registro, dict):
            raise ErroLeitura(f"Registro {posicao} inválido em hydros.json.")
        hydro_id = _inteiro(registro.get("id"), f"hydros.json, registro {posicao}, id")
        nome = registro.get("name")
        if not isinstance(nome, str) or not nome.strip():
            raise ErroLeitura(f"Nome ausente no registro {posicao} de hydros.json.")
        if hydro_id in por_id:
            raise ErroLeitura(f"hydros.json possui o hydro_id repetido {hydro_id}.")
        por_id[hydro_id] = registro
        ids_por_nome.setdefault(normalizar_nome(nome), []).append(hydro_id)
    return por_id, ids_por_nome


def ler_condicoes_iniciais(
    conteudo: bytes,
) -> tuple[dict[int, float], dict[int, float]]:
    """Lê os volumes usuais e os volumes de reservatórios em enchimento."""
    dados = _carregar_json(conteudo, "initial_conditions.json")

    def ler_lista(campo: str) -> dict[int, float]:
        registros = dados.get(campo, [])
        if not isinstance(registros, list):
            raise ErroLeitura(
                f"initial_conditions.json: o campo '{campo}' deve ser uma lista."
            )
        resultado: dict[int, float] = {}
        for posicao, registro in enumerate(registros, start=1):
            if not isinstance(registro, dict):
                raise ErroLeitura(
                    f"initial_conditions.json, {campo}, registro {posicao}: item inválido."
                )
            hydro_id = _inteiro(
                registro.get("hydro_id"),
                f"initial_conditions.json, {campo}, registro {posicao}, hydro_id",
            )
            valor = _numero_finito(
                registro.get("value_hm3"),
                f"initial_conditions.json, {campo}, hydro_id {hydro_id}, value_hm3",
            )
            if hydro_id in resultado:
                raise ErroLeitura(
                    f"initial_conditions.json possui hydro_id {hydro_id} repetido em '{campo}'."
                )
            resultado[hydro_id] = valor
        return resultado

    storage = ler_lista("storage")
    filling_storage = ler_lista("filling_storage")
    if not storage and not filling_storage:
        raise ErroLeitura(
            "initial_conditions.json não possui registros em 'storage' nem em "
            "'filling_storage'."
        )
    sobrepostos = sorted(set(storage) & set(filling_storage))
    if sobrepostos:
        raise ErroLeitura(
            "Os mesmos hydro_id aparecem em storage e filling_storage: "
            + ", ".join(map(str, sobrepostos))
            + "."
        )
    return storage, filling_storage


def _eh_ficticia(nome: str) -> bool:
    normalizado = normalizar_nome(nome)
    return normalizado == "FICT" or normalizado.startswith("FICT ") or normalizado.startswith("FICT.")


def validar_volumes_iniciais(
    pmo_bytes: bytes,
    initial_conditions_bytes: bytes,
    hydros_bytes: bytes,
    tolerancia_hm3: float,
) -> ResultadoValidacao:
    """Compara o volume total calculado do NEWAVE com o informado no Novo Modelo."""
    tolerancia = _numero_finito(tolerancia_hm3, "A tolerância")
    if tolerancia < 0:
        raise ErroLeitura("A tolerância não pode ser negativa.")

    pmo = ler_volumes_pmo(pmo_bytes)
    hydros_por_id, ids_por_nome = ler_hydros(hydros_bytes)
    storage, filling_storage = ler_condicoes_iniciais(initial_conditions_bytes)

    linhas: list[dict[str, Any]] = []
    ids_pmo_mapeados: set[int] = set()
    for registro in pmo.to_dict("records"):
        nome = str(registro["nome_newave"])
        linha: dict[str, Any] = {
            **registro,
            "hydro_id": None,
            "nome_cobre": None,
            "volume_minimo_hm3": None,
            "volume_maximo_hm3": None,
            "volume_util_total_hm3": None,
            "volume_total_esperado_hm3": None,
            "volume_total_cobre_hm3": None,
            "diferenca_hm3": None,
            "diferenca_absoluta_hm3": None,
            "tolerancia_hm3": tolerancia,
            "resultado": None,
            "observacao": None,
        }

        if _eh_ficticia(nome):
            linha["resultado"] = FICTICIA
            linha["observacao"] = "Usina fictícia do NEWAVE; não é esperada em hydros.json."
            linhas.append(linha)
            continue

        candidatos = ids_por_nome.get(normalizar_nome(nome), [])
        if not candidatos:
            linha["resultado"] = NAO_MAPEADA
            linha["observacao"] = "Nome do PMO sem correspondência em hydros.json."
            linhas.append(linha)
            continue
        if len(candidatos) > 1:
            linha["resultado"] = MAPEAMENTO_AMBIGUO
            linha["observacao"] = (
                "Mais de um hydro_id possui o mesmo nome normalizado em hydros.json: "
                + ", ".join(map(str, candidatos))
                + "."
            )
            linhas.append(linha)
            continue

        hydro_id = candidatos[0]
        hydro = hydros_por_id[hydro_id]
        ids_pmo_mapeados.add(hydro_id)
        linha["hydro_id"] = hydro_id
        linha["nome_cobre"] = hydro["name"]
        reservatorio = hydro.get("reservoir")
        if not isinstance(reservatorio, dict):
            linha["resultado"] = CADASTRO_INVALIDO
            linha["observacao"] = "Campo reservoir ausente ou inválido em hydros.json."
            linhas.append(linha)
            continue
        try:
            minimo = _numero_finito(
                reservatorio.get("min_storage_hm3"),
                f"hydros.json, hydro_id {hydro_id}, min_storage_hm3",
            )
            maximo = _numero_finito(
                reservatorio.get("max_storage_hm3"),
                f"hydros.json, hydro_id {hydro_id}, max_storage_hm3",
            )
        except ErroLeitura as exc:
            linha["resultado"] = CADASTRO_INVALIDO
            linha["observacao"] = str(exc)
            linhas.append(linha)
            continue
        if maximo < minimo:
            linha["resultado"] = CADASTRO_INVALIDO
            linha["observacao"] = "max_storage_hm3 é menor que min_storage_hm3."
            linhas.append(linha)
            continue

        percentual = float(registro["percentual_volume_util_pmo"])
        volume_util_total = maximo - minimo
        esperado = minimo + (percentual / 100.0) * volume_util_total
        linha.update(
            {
                "volume_minimo_hm3": minimo,
                "volume_maximo_hm3": maximo,
                "volume_util_total_hm3": volume_util_total,
                "volume_total_esperado_hm3": esperado,
            }
        )

        if hydro_id in storage:
            cobre = storage[hydro_id]
            diferenca = cobre - esperado
            diferenca_absoluta = abs(diferenca)
            linha["volume_total_cobre_hm3"] = cobre
            linha["diferenca_hm3"] = diferenca
            linha["diferenca_absoluta_hm3"] = diferenca_absoluta
            if diferenca_absoluta <= tolerancia:
                linha["resultado"] = CONFORME
                linha["observacao"] = "Diferença dentro da tolerância escolhida."
            else:
                linha["resultado"] = DIVERGENTE
                linha["observacao"] = "Diferença superior à tolerância escolhida."
        elif hydro_id in filling_storage:
            linha["resultado"] = EM_ENCHIMENTO
            linha["observacao"] = (
                "O hydro_id aparece em filling_storage, com volume de enchimento "
                f"{filling_storage[hydro_id]:.6f} hm³, e não em storage."
            )
        else:
            linha["resultado"] = AUSENTE_STORAGE
            linha["observacao"] = (
                "hydro_id presente em hydros.json, mas ausente em storage e filling_storage."
            )
        linhas.append(linha)

    tabela = pd.DataFrame(linhas)
    for coluna in ("codigo_newave", "hydro_id"):
        tabela[coluna] = tabela[coluna].astype("Int64")

    ids_condicoes = set(storage) | set(filling_storage)
    ids_sem_correspondencia = sorted(ids_condicoes - ids_pmo_mapeados)
    storage_sem_correspondencia = pd.DataFrame(
        [
            {
                "hydro_id": hydro_id,
                "nome_cobre": hydros_por_id.get(hydro_id, {}).get("name"),
                "origem": "storage" if hydro_id in storage else "filling_storage",
                "value_hm3": storage.get(hydro_id, filling_storage.get(hydro_id)),
                "diagnostico": (
                    "hydro_id inexistente em hydros.json"
                    if hydro_id not in hydros_por_id
                    else "sem correspondência entre as usinas reais da seção do PMO"
                ),
            }
            for hydro_id in ids_sem_correspondencia
        ],
        columns=["hydro_id", "nome_cobre", "origem", "value_hm3", "diagnostico"],
    )

    total_conformes = int((tabela["resultado"] == CONFORME).sum())
    total_divergentes = int((tabela["resultado"] == DIVERGENTE).sum())
    total_ficticias = int((tabela["resultado"] == FICTICIA).sum())
    total_em_enchimento = int((tabela["resultado"] == EM_ENCHIMENTO).sum())
    estruturais = {AUSENTE_STORAGE, NAO_MAPEADA, MAPEAMENTO_AMBIGUO, CADASTRO_INVALIDO}
    total_problemas_estruturais = int(tabela["resultado"].isin(estruturais).sum())
    diferencas = tabela["diferenca_absoluta_hm3"].dropna()
    maior_diferenca = float(diferencas.max()) if not diferencas.empty else None
    aprovada = (
        total_divergentes == 0
        and total_problemas_estruturais == 0
        and storage_sem_correspondencia.empty
        and total_conformes > 0
    )

    return ResultadoValidacao(
        tabela=tabela,
        storage_sem_correspondencia=storage_sem_correspondencia,
        total_pmo=len(tabela),
        total_reais_pmo=len(tabela) - total_ficticias,
        total_comparadas=total_conformes + total_divergentes,
        total_conformes=total_conformes,
        total_divergentes=total_divergentes,
        total_ficticias=total_ficticias,
        total_em_enchimento=total_em_enchimento,
        total_problemas_estruturais=total_problemas_estruturais,
        tolerancia_hm3=tolerancia,
        maior_diferenca_hm3=maior_diferenca,
        aprovada=aprovada,
    )


def gerar_csv(tabela: pd.DataFrame) -> bytes:
    buffer = StringIO()
    tabela.to_csv(buffer, index=False, sep=";", decimal=",")
    return buffer.getvalue().encode("utf-8-sig")


def mostrar_aba() -> None:
    """Renderiza a primeira aba do aplicativo."""
    from app_unificada.apresentacao import st

    st.subheader("Volume inicial dos reservatórios")
    st.markdown(
        "Esta aba verifica se o volume inicial convertido para o Novo Modelo corresponde "
        "ao percentual de armazenamento útil declarado pelo NEWAVE. O `pmo.dat` "
        "fornece o percentual, o `hydros.json` identifica a usina e seus volumes "
        "mínimo e máximo, e o `initial_conditions.json` fornece o volume total "
        "gravado pelo Novo Modelo."
    )

    with st.expander("Como a comparação é executada"):
        st.markdown(
            """
Para cada usina real da seção **VOLUME ARMAZENADO INICIAL**:

```text
volume útil total = volume máximo − volume mínimo
volume total esperado = volume mínimo + (percentual NEWAVE / 100) × volume útil total
diferença absoluta = |volume total Novo Modelo − volume total esperado|
```

O resultado é **CONFORME** quando a diferença absoluta é menor ou igual à
tolerância escolhida. O `V.INIC(Hm3)` do PMO é exibido como rastreabilidade,
mas não determina o resultado porque é impresso com apenas uma casa decimal.
Usinas fictícias são excluídas e reservatórios presentes em `filling_storage`
são identificados separadamente como estando em enchimento.
            """
        )

    coluna_pmo, coluna_initial, coluna_hydros = st.columns(3)
    with coluna_pmo:
        arquivo_pmo = entrada_compartilhada('pmo.dat')
    with coluna_initial:
        arquivo_initial = entrada_compartilhada('initial_conditions.json')
    with coluna_hydros:
        arquivo_hydros = entrada_compartilhada('system/hydros.json')

    tolerancia = widget(st.number_input, 
        "Tolerância absoluta (hm³)",
        min_value=0.0,
        value=0.01,
        step=0.01,
        format="%.6f",
        help=(
            "Maior diferença absoluta aceita entre o volume total calculado a partir "
            "do NEWAVE e o valor de storage no Novo Modelo."
        ),
        key="aba01_volume_tolerancia",
    )

    if arquivo_pmo is None or arquivo_initial is None or arquivo_hydros is None:
        st.info("Envie os três arquivos para iniciar a validação.")
        return

    pmo_bytes = arquivo_pmo.getvalue()
    initial_bytes = arquivo_initial.getvalue()
    hydros_bytes = arquivo_hydros.getvalue()
    hash_arquivos = hashlib.sha256()
    for marcador, conteudo in (
        (b"PMO", pmo_bytes),
        (b"INITIAL", initial_bytes),
        (b"HYDROS", hydros_bytes),
    ):
        hash_arquivos.update(marcador)
        hash_arquivos.update(b"\0")
        hash_arquivos.update(conteudo)
    hash_arquivos.update(f"{float(tolerancia):.17g}".encode("ascii"))
    assinatura = hash_arquivos.hexdigest()
    chave_cache = "aba01_volume_resultado_cache"

    executar = widget(st.button, 
        "Executar validação", type="primary", key="aba01_volume_executar"
    )
    if executar:
        try:
            with st.spinner("Calculando e comparando os volumes iniciais..."):
                calculado = validar_volumes_iniciais(
                    pmo_bytes,
                    initial_bytes,
                    hydros_bytes,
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
    metricas[0].metric("Usinas reais no PMO", resultado.total_reais_pmo)
    metricas[1].metric("Comparadas", resultado.total_comparadas)
    metricas[2].metric("Conformes", resultado.total_conformes)
    metricas[3].metric("Divergentes", resultado.total_divergentes)
    metricas[4].metric("Em enchimento", resultado.total_em_enchimento)
    metricas[5].metric("Problemas estruturais", resultado.total_problemas_estruturais)
    metricas[6].metric("Fictícias excluídas", resultado.total_ficticias)

    if resultado.aprovada:
        st.success(
            "Validação aprovada: todos os volumes comparáveis estão dentro da "
            f"tolerância de {resultado.tolerancia_hm3:.6f} hm³."
        )
    else:
        st.error(
            "Validação reprovada: há divergências de volume, problemas de cadastro "
            "ou condições iniciais sem correspondência."
        )

    if resultado.maior_diferenca_hm3 is not None:
        st.caption(
            "Maior diferença absoluta entre as usinas comparadas: "
            f"{resultado.maior_diferenca_hm3:.12g} hm³."
        )

    st.markdown("#### Resultado por usina")
    opcoes_filtro = [
        "Somente problemas",
        "Todas as usinas",
        "Somente divergentes",
        "Somente conformes",
        "Somente em enchimento",
        "Somente fictícias excluídas",
    ]
    filtro = widget(st.selectbox, "Mostrar", opcoes_filtro, key="aba01_volume_filtro")
    exibicao = resultado.tabela
    if filtro == "Somente problemas":
        exibicao = exibicao[
            ~exibicao["resultado"].isin({CONFORME, FICTICIA, EM_ENCHIMENTO})
        ]
    elif filtro == "Somente divergentes":
        exibicao = exibicao[exibicao["resultado"] == DIVERGENTE]
    elif filtro == "Somente conformes":
        exibicao = exibicao[exibicao["resultado"] == CONFORME]
    elif filtro == "Somente em enchimento":
        exibicao = exibicao[exibicao["resultado"] == EM_ENCHIMENTO]
    elif filtro == "Somente fictícias excluídas":
        exibicao = exibicao[exibicao["resultado"] == FICTICIA]

    colunas_exibicao = [
        "codigo_newave",
        "nome_newave",
        "hydro_id",
        "nome_cobre",
        "percentual_volume_util_pmo",
        "volume_util_inicial_pmo_hm3",
        "volume_minimo_hm3",
        "volume_maximo_hm3",
        "volume_util_total_hm3",
        "volume_total_esperado_hm3",
        "volume_total_cobre_hm3",
        "diferenca_hm3",
        "diferenca_absoluta_hm3",
        "resultado",
        "observacao",
    ]
    st.dataframe(
        exibicao[colunas_exibicao],
        hide_index=True,
        use_container_width=True,
        column_config={
            "percentual_volume_util_pmo": st.column_config.NumberColumn(
                "V.INIC NEWAVE (%)", format="%.2f"
            ),
            "volume_util_inicial_pmo_hm3": st.column_config.NumberColumn(
                "V.INIC útil NEWAVE (hm³)", format="%.4f"
            ),
            "volume_minimo_hm3": st.column_config.NumberColumn(
                "Volume mínimo (hm³)", format="%.6f"
            ),
            "volume_maximo_hm3": st.column_config.NumberColumn(
                "Volume máximo (hm³)", format="%.6f"
            ),
            "volume_util_total_hm3": st.column_config.NumberColumn(
                "Volume útil total (hm³)", format="%.6f"
            ),
            "volume_total_esperado_hm3": st.column_config.NumberColumn(
                "Volume total esperado (hm³)", format="%.6f"
            ),
            "volume_total_cobre_hm3": st.column_config.NumberColumn(
                "Volume total Novo Modelo (hm³)", format="%.6f"
            ),
            "diferenca_hm3": st.column_config.NumberColumn(
                "Diferença Novo Modelo − esperado (hm³)", format="%.9f"
            ),
            "diferenca_absoluta_hm3": st.column_config.NumberColumn(
                "Diferença absoluta (hm³)", format="%.9f"
            ),
        },
    )

    if not resultado.storage_sem_correspondencia.empty:
        st.markdown("#### Condições iniciais sem correspondência no PMO")
        st.error(
            "Há registros em storage ou filling_storage que não puderam ser "
            "relacionados a uma usina real da seção do PMO."
        )
        st.dataframe(
            resultado.storage_sem_correspondencia,
            hide_index=True,
            use_container_width=True,
        )

    st.markdown("#### Exportações")
    download_1, download_2 = st.columns(2)
    with download_1:
        widget(st.download_button, 
            "Baixar resultado completo",
            data=gerar_csv(resultado.tabela),
            file_name="validacao_volume_inicial_reservatorios.csv",
            mime="text/csv",
            use_container_width=True,
        )
    with download_2:
        problemas = resultado.tabela[
            ~resultado.tabela["resultado"].isin({CONFORME, FICTICIA, EM_ENCHIMENTO})
        ]
        widget(st.download_button, 
            "Baixar somente problemas",
            data=gerar_csv(problemas),
            file_name="problemas_volume_inicial_reservatorios.csv",
            mime="text/csv",
            use_container_width=True,
        )
