from app_unificada.integracao import entrada_compartilhada, arquivos_compartilhados, estado, widget, escopo, resultado_sob_demanda
import json
import re
import unicodedata
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd
from app_unificada.apresentacao import st


# ============================================================
# CONFIGURAÇÃO
# ============================================================









# ============================================================
# CONSTANTES
# ============================================================

PASTA_SCRIPT = Path(__file__).resolve().parent

ARQUIVO_THERMALS = Path("system") / "thermals.json"
ARQUIVO_THERMAL_BOUNDS = Path("constraints") / "thermal_bounds.parquet"
ARQUIVO_STAGES = Path("stages.json")

MESES = {
    1: "JAN",
    2: "FEV",
    3: "MAR",
    4: "ABR",
    5: "MAI",
    6: "JUN",
    7: "JUL",
    8: "AGO",
    9: "SET",
    10: "OUT",
    11: "NOV",
    12: "DEZ",
}

BLOCOS_TERMICOS_PMO = {
    "Ger. Máxima": "GERACAO TERMICA MAXIMA POR USINA",
    "Ger. Mínima": "GERACAO TERMICA MINIMA POR USINA",
    "CVU": "CUSTO DAS CLASSES TERMICAS",
}


# ============================================================
# FUNÇÕES GERAIS
# ============================================================

def converter_float(valor):
    try:
        return float(str(valor).replace(",", "."))
    except Exception:
        return None


def encontrar_raiz_deck(pasta):
    pasta = Path(pasta)

    if (
        (pasta / ARQUIVO_THERMALS).exists()
        and (pasta / ARQUIVO_THERMAL_BOUNDS).exists()
        and (pasta / ARQUIVO_STAGES).exists()
    ):
        return pasta

    for arquivo in pasta.rglob("thermals.json"):
        raiz = arquivo.parent.parent

        if (
            (raiz / ARQUIVO_THERMAL_BOUNDS).exists()
            and (raiz / ARQUIVO_STAGES).exists()
        ):
            return raiz

    raise FileNotFoundError(
        "Não foi possível localizar os arquivos térmicos do Novo Modelo."
    )


# ============================================================
# LEITURA Novo Modelo
# ============================================================

@st.cache_data(show_spinner=False)
def ler_thermals_json(caminho):
    with open(caminho, "r", encoding="utf-8") as arquivo:
        dados = json.load(arquivo)

    registros = []

    for thermal in dados.get("thermals", []):
        geracao = thermal.get("generation") or {}

        registros.append(
            {
                "thermal_id": thermal.get("id"),
                "Usina": thermal.get("name"),
                "Data início operação": thermal.get("operational_start_date"),
                "bus_id": thermal.get("bus_id"),
                "CVU cadastro": thermal.get("cost_per_mwh"),
                "Ger. mínima cadastro (MW)": geracao.get("min_mw"),
                "Ger. máxima cadastro (MW)": geracao.get("max_mw"),
                "entry_stage_id": thermal.get("entry_stage_id"),
                "exit_stage_id": thermal.get("exit_stage_id"),
            }
        )

    return pd.DataFrame(registros)


@st.cache_data(show_spinner=False)
def ler_stages_json(caminho):
    with open(caminho, "r", encoding="utf-8") as arquivo:
        dados = json.load(arquivo)

    registros = []

    for stage in dados.get("stages", []):
        registros.append(
            {
                "stage_id": stage.get("id"),
                "Data": pd.to_datetime(
                    stage.get("start_date"),
                    errors="coerce",
                ),
            }
        )

    return pd.DataFrame(registros)


@st.cache_data(show_spinner=False)
def ler_thermal_bounds(caminho):
    return pd.read_parquet(
        caminho,
        engine="pyarrow",
    )


def montar_cobre_termicas(
    df_thermals,
    df_bounds,
    df_stages,
):
    df = df_bounds.copy()

    mapa_nome = dict(
        zip(
            df_thermals["thermal_id"],
            df_thermals["Usina"],
        )
    )

    mapa_cvu = dict(
        zip(
            df_thermals["thermal_id"],
            df_thermals["CVU cadastro"],
        )
    )

    df["Usina"] = df["thermal_id"].map(mapa_nome)

    df = df.merge(
        df_stages,
        on="stage_id",
        how="left",
    )

    df["Mês"] = df["Data"].dt.strftime("%m/%Y")

    df = df.rename(
        columns={
            "min_generation_mw": "Ger. mínima (MW)",
            "max_generation_mw": "Ger. máxima (MW)",
            "cost_per_mwh": "CVU estágio",
        }
    )

    cvu_cadastro = pd.to_numeric(
        df[
            "thermal_id"
        ].map(
            mapa_cvu
        ),
        errors="coerce",
    )

    cvu_estagio = pd.to_numeric(
        df[
            "CVU estágio"
        ],
        errors="coerce",
    )

    # Regra do CVU efetivo:
    # - se o CVU do estágio existir, usa esse valor;
    # - o valor 0 é válido e deve ser mantido;
    # - só usa o CVU do cadastro quando o CVU do estágio
    #   estiver vazio / None / NaN.
    cvu_estagio_valido = (
        cvu_estagio.notna()
    )

    df[
        "CVU efetivo"
    ] = cvu_estagio.where(
        cvu_estagio_valido,
        cvu_cadastro,
    )

    df[
        "Origem CVU"
    ] = "Cadastro"

    df.loc[
        cvu_estagio_valido,
        "Origem CVU",
    ] = "Estágio"

    colunas = [
        "thermal_id",
        "Usina",
        "stage_id",
        "Data",
        "Mês",
        "Ger. mínima (MW)",
        "Ger. máxima (MW)",
        "CVU estágio",
        "CVU efetivo",
        "Origem CVU",
    ]

    return (
        df[colunas]
        .sort_values(
            ["thermal_id", "stage_id"]
        )
        .reset_index(drop=True)
    )


# ============================================================
# LEITURA DO HORIZONTE DO PMO
# ============================================================

def extrair_horizonte_pmo(linhas):
    """
    Lê exclusivamente os parâmetros do PERÍODO DE ESTUDO.
    Isso evita confundir, por exemplo, o ano inicial do histórico
    de vazões com o ano inicial do horizonte.
    """

    padroes = {
        "mes_inicial": re.compile(
            r"MES\s+INICIAL\s+DO\s+PERIODO\s+DE\s+ESTUDO\s+(\d+)",
            re.IGNORECASE,
        ),
        "ano_inicial": re.compile(
            r"ANO\s+INICIAL\s+DO\s+PERIODO\s+DE\s+ESTUDO\s+(\d+)",
            re.IGNORECASE,
        ),
        "anos_estudo": re.compile(
            r"NUMERO\s+DE\s+ANOS\s+DO\s+HORIZONTE\s+DE\s+ESTUDO\s+(\d+)",
            re.IGNORECASE,
        ),
    }

    resultado = {
        "mes_inicial": None,
        "ano_inicial": None,
        "anos_estudo": None,
    }

    for linha in linhas[:200]:
        for campo, padrao in padroes.items():
            if resultado[campo] is not None:
                continue

            match = padrao.search(linha)

            if match:
                resultado[campo] = int(
                    match.group(1)
                )

    if (
        resultado["mes_inicial"] is None
        or resultado["ano_inicial"] is None
        or resultado["anos_estudo"] is None
    ):
        raise ValueError(
            "Não foi possível identificar corretamente o horizonte "
            "do período de estudo no PMO.DAT."
        )

    if not 1 <= resultado["mes_inicial"] <= 12:
        raise ValueError(
            "Mês inicial inválido no PMO.DAT."
        )

    return resultado


def localizar_indice(
    linhas,
    texto,
    inicio=0,
):
    texto = texto.upper()

    for indice in range(
        inicio,
        len(linhas),
    ):
        if texto in linhas[indice].upper():
            return indice

    raise ValueError(
        f"Seção não encontrada no PMO.DAT: {texto}"
    )


def converter_linha_nova_usina(linha):
    """
    Formato:
    NUMERO NOME ... ANO V1 V2 ... V12
    """

    partes = linha.split()

    if len(partes) < 15:
        return None

    if not partes[0].isdigit():
        return None

    numero = int(partes[0])

    indice_ano = None

    for indice in range(
        2,
        len(partes),
    ):
        token = partes[indice]

        if (
            re.fullmatch(
                r"20\d{2}",
                token,
            )
            and len(partes) - indice - 1 == 12
        ):
            indice_ano = indice
            break

    if indice_ano is None:
        return None

    nome = " ".join(
        partes[1:indice_ano]
    ).strip()

    if not nome:
        return None

    valores = [
        converter_float(valor)
        for valor
        in partes[
            indice_ano + 1:
        ]
    ]

    if (
        len(valores) != 12
        or any(
            valor is None
            for valor in valores
        )
    ):
        return None

    return {
        "numero": numero,
        "nome": nome,
        "ano": int(
            partes[indice_ano]
        ),
        "valores": valores,
    }


def converter_linha_continuacao(
    linha,
    usina_atual,
):
    """
    Formato:
    ANO V1 V2 ... V12

    A linha só é aceita se uma usina já tiver sido identificada.
    """

    if usina_atual is None:
        return None

    partes = linha.split()

    if len(partes) != 13:
        return None

    if not re.fullmatch(
        r"20\d{2}",
        partes[0],
    ):
        return None

    valores = [
        converter_float(valor)
        for valor in partes[1:]
    ]

    if any(
        valor is None
        for valor in valores
    ):
        return None

    return {
        "numero": usina_atual["numero"],
        "nome": usina_atual["nome"],
        "ano": int(partes[0]),
        "valores": valores,
    }


def processar_segmento_termico(
    linhas_segmento,
    variavel,
    horizonte,
):
    registros = []
    usina_atual = None

    ano_inicial = horizonte[
        "ano_inicial"
    ]

    ano_final = (
        ano_inicial
        + horizonte["anos_estudo"]
        - 1
    )

    data_inicial = pd.Timestamp(
        year=ano_inicial,
        month=horizonte[
            "mes_inicial"
        ],
        day=1,
    )

    for linha in linhas_segmento:

        dado = converter_linha_nova_usina(
            linha
        )

        if dado is not None:
            usina_atual = {
                "numero": dado["numero"],
                "nome": dado["nome"],
            }

        else:
            dado = converter_linha_continuacao(
                linha,
                usina_atual,
            )

        if dado is None:
            continue

        if not (
            ano_inicial
            <= dado["ano"]
            <= ano_final
        ):
            continue

        for numero_mes, valor in enumerate(
            dado["valores"],
            start=1,
        ):
            data = pd.Timestamp(
                year=dado["ano"],
                month=numero_mes,
                day=1,
            )

            if data < data_inicial:
                continue

            registros.append(
                {
                    "Numero NEWAVE":
                        dado["numero"],
                    "Usina":
                        dado["nome"],
                    "Ano":
                        dado["ano"],
                    "Mês nº":
                        numero_mes,
                    "Data":
                        data,
                    "Mês":
                        data.strftime(
                            "%m/%Y"
                        ),
                    "Variável":
                        variavel,
                    "Valor":
                        valor,
                }
            )

    return pd.DataFrame(
        registros
    )


@st.cache_data(show_spinner=False)
def ler_pmo_termicas(caminho_pmo, preservar_duplicatas=False):

    with open(
        caminho_pmo,
        "r",
        encoding="latin-1",
        errors="ignore",
    ) as arquivo:
        linhas = arquivo.readlines()

    horizonte = extrair_horizonte_pmo(
        linhas
    )

    # --------------------------------------------------------
    # LIMITES EXATOS DOS BLOCOS
    # --------------------------------------------------------

    inicio_max = localizar_indice(
        linhas,
        "GERACAO TERMICA MAXIMA POR USINA",
    )

    inicio_min = localizar_indice(
        linhas,
        "GERACAO TERMICA MINIMA POR USINA",
        inicio=inicio_max + 1,
    )

    fim_min = localizar_indice(
        linhas,
        "***CLASSES TERMICAS***",
        inicio=inicio_min + 1,
    )

    inicio_cvu = localizar_indice(
        linhas,
        "CUSTO DAS CLASSES TERMICAS",
        inicio=fim_min + 1,
    )

    fim_cvu = localizar_indice(
        linhas,
        "GERACAO POR CLASSE TERMICA",
        inicio=inicio_cvu + 1,
    )

    # A seção mínima termina antes das tabelas de indisponibilidade. O limite
    # antigo até CLASSES TERMICAS as englobava; drop_duplicates mascarava isso.
    # No modo auditável, preservar conflitos da própria grandeza sem confundir
    # indisponibilidades com geração. O modo legado mantém seu comportamento.
    fim_min_dados = fim_min
    if preservar_duplicatas:
        for indice in range(inicio_min + 1, fim_min):
            if re.search(r"INDISPONIBILIDADE\s+(PROGRAMADA|FORCADA)", linhas[indice], re.I):
                fim_min_dados = indice
                break

    segmentos = {
        "Ger. Máxima":
            linhas[
                inicio_max:
                inicio_min
            ],

        "Ger. Mínima":
            linhas[
                inicio_min:
                fim_min_dados
            ],

        "CVU":
            linhas[
                inicio_cvu:
                fim_cvu
            ],
    }

    dfs = []

    for variavel, segmento in segmentos.items():

        df = processar_segmento_termico(
            segmento,
            variavel,
            horizonte,
        )

        if df.empty:
            raise ValueError(
                f"Nenhum dado encontrado no bloco "
                f"{variavel} do PMO.DAT."
            )

        dfs.append(df)

    df = pd.concat(
        dfs,
        ignore_index=True,
    )

    if not preservar_duplicatas:
        df = df.drop_duplicates(
            subset=[
                "Numero NEWAVE",
                "Usina",
                "Data",
                "Variável",
            ]
        )
    df = (
        df.sort_values(
            [
                "Numero NEWAVE",
                "Data",
                "Variável",
            ]
        )
        .reset_index(
            drop=True
        )
    )

    # --------------------------------------------------------
    # VALIDAÇÃO DO RESULTADO
    # --------------------------------------------------------

    quantidade_periodos = (
        (
            horizonte["anos_estudo"]
            * 12
        )
        - (
            horizonte[
                "mes_inicial"
            ]
            - 1
        )
    )

    for variavel in segmentos:

        df_variavel = df[
            df["Variável"]
            == variavel
        ]

        qtd_usinas = (
            df_variavel[
                "Numero NEWAVE"
            ].nunique()
        )

        qtd_periodos = (
            df_variavel[
                "Data"
            ].nunique()
        )

        if qtd_usinas == 0:
            raise ValueError(
                f"Nenhuma térmica encontrada "
                f"em {variavel}."
            )

        if (
            qtd_periodos
            != quantidade_periodos
        ):
            raise ValueError(
                f"O bloco {variavel} possui "
                f"{qtd_periodos} períodos, mas "
                f"o horizonte indica "
                f"{quantidade_periodos}."
            )

    return df, horizonte



# ============================================================
# COMPARAÇÃO Novo Modelo x PMO.DAT
# ============================================================

def normalizar_nome_usina(nome):
    if pd.isna(nome):
        return ""

    texto = str(nome).strip().upper()

    texto = unicodedata.normalize(
        "NFKD",
        texto,
    )

    texto = "".join(
        caractere
        for caractere in texto
        if not unicodedata.combining(
            caractere
        )
    )

    texto = re.sub(
        r"[^A-Z0-9]+",
        " ",
        texto,
    )

    texto = re.sub(
        r"\s+",
        " ",
        texto,
    ).strip()

    return texto


def montar_base_comparacao(
    df_cobre,
    df_pmo,
):
    mapa_variaveis_cobre = {
        "Ger. mínima":
            "Ger. mínima (MW)",
        "Ger. máxima":
            "Ger. máxima (MW)",
        "CVU":
            "CVU efetivo",
    }

    mapa_variaveis_pmo = {
        "Ger. mínima":
            "Ger. Mínima",
        "Ger. máxima":
            "Ger. Máxima",
        "CVU":
            "CVU",
    }

    partes = []

    for variavel in [
        "Ger. mínima",
        "Ger. máxima",
        "CVU",
    ]:

        coluna_cobre = (
            mapa_variaveis_cobre[
                variavel
            ]
        )

        nome_pmo = (
            mapa_variaveis_pmo[
                variavel
            ]
        )

        cobre = df_cobre[
            [
                "thermal_id",
                "Usina",
                "Data",
                coluna_cobre,
            ]
        ].copy()

        cobre = cobre.rename(
            columns={
                "Usina":
                    "Usina Novo Modelo",
                coluna_cobre:
                    "Novo Modelo",
            }
        )

        cobre[
            "Usina chave"
        ] = cobre[
            "Usina Novo Modelo"
        ].apply(
            normalizar_nome_usina
        )

        pmo = df_pmo[
            df_pmo[
                "Variável"
            ]
            == nome_pmo
        ][
            [
                "Numero NEWAVE",
                "Usina",
                "Data",
                "Valor",
            ]
        ].copy()

        pmo = pmo.rename(
            columns={
                "Usina":
                    "Usina PMO",
                "Valor":
                    "PMO.DAT",
            }
        )

        pmo[
            "Usina chave"
        ] = pmo[
            "Usina PMO"
        ].apply(
            normalizar_nome_usina
        )

        comparacao = cobre.merge(
            pmo,
            on=[
                "Usina chave",
                "Data",
            ],
            how="inner",
        )

        comparacao[
            "Variável"
        ] = variavel

        comparacao[
            "Dif. PMO.DAT - Novo Modelo"
        ] = (
            comparacao[
                "PMO.DAT"
            ]
            - comparacao[
                "Novo Modelo"
            ]
        )

        partes.append(
            comparacao
        )

    if not partes:
        return pd.DataFrame()

    df = pd.concat(
        partes,
        ignore_index=True,
    )

    return (
        df.sort_values(
            [
                "Usina PMO",
                "Data",
                "Variável",
            ]
        )
        .reset_index(
            drop=True
        )
    )


def criar_matriz_comparacao(
    df,
    coluna_valor,
):
    if df.empty:
        return pd.DataFrame()

    base = df.copy()

    base[
        "Ano"
    ] = base[
        "Data"
    ].dt.year

    base[
        "MesNum"
    ] = base[
        "Data"
    ].dt.month

    tabela = base.pivot_table(
        index=[
            "Numero NEWAVE",
            "Usina PMO",
            "Ano",
        ],
        columns="MesNum",
        values=coluna_valor,
        aggfunc="first",
    )

    tabela = tabela.reindex(
        columns=range(
            1,
            13,
        )
    )

    tabela.columns = [
        MESES[mes]
        for mes in range(
            1,
            13,
        )
    ]

    return tabela.reset_index()


def exportar_comparacao_excel(
    matriz_cobre,
    matriz_pmo,
    matriz_dif,
    variavel,
    tolerancia,
):
    buffer = BytesIO()

    with pd.ExcelWriter(
        buffer,
        engine="openpyxl",
    ) as writer:

        matriz_cobre.to_excel(
            writer,
            sheet_name="Novo Modelo",
            index=False,
        )

        matriz_pmo.to_excel(
            writer,
            sheet_name="PMO_DAT",
            index=False,
        )

        matriz_dif.to_excel(
            writer,
            sheet_name="DIF_PMO_COBRE",
            index=False,
        )

        workbook = writer.book

        from openpyxl.formatting.rule import CellIsRule
        from openpyxl.styles import (
            Font,
            PatternFill,
        )

        for nome_aba in [
            "Novo Modelo",
            "PMO_DAT",
            "DIF_PMO_COBRE",
        ]:
            worksheet = workbook[
                nome_aba
            ]

            worksheet.freeze_panes = "D2"

            for cell in worksheet[1]:
                cell.font = Font(
                    name=cell.font.name,
                    size=cell.font.size,
                    bold=True,
                    italic=cell.font.italic,
                    vertAlign=cell.font.vertAlign,
                    underline=cell.font.underline,
                    strike=cell.font.strike,
                    color=cell.font.color,
                )

            for column_cells in worksheet.columns:
                largura = 0

                for cell in column_cells:
                    valor = (
                        ""
                        if cell.value is None
                        else str(
                            cell.value
                        )
                    )

                    largura = max(
                        largura,
                        len(valor),
                    )

                worksheet.column_dimensions[
                    column_cells[0].column_letter
                ].width = min(
                    largura + 2,
                    30,
                )

        # ----------------------------------------------------
        # DESTAQUE DAS DIFERENÇAS NO EXCEL
        # ----------------------------------------------------

        worksheet_dif = workbook[
            "DIF_PMO_COBRE"
        ]

        if worksheet_dif.max_row >= 2:

            preenchimento_vermelho = PatternFill(
                fill_type="solid",
                fgColor="FECACA",
            )

            fonte_vermelha = Font(
                color="991B1B",
                bold=True,
            )

            # Colunas dos meses: D até O
            intervalo_diferencas = (
                f"D2:O{worksheet_dif.max_row}"
            )

            worksheet_dif.conditional_formatting.add(
                intervalo_diferencas,
                CellIsRule(
                    operator="greaterThan",
                    formula=[str(tolerancia)],
                    fill=preenchimento_vermelho,
                    font=fonte_vermelha,
                ),
            )

            worksheet_dif.conditional_formatting.add(
                intervalo_diferencas,
                CellIsRule(
                    operator="lessThan",
                    formula=[str(-tolerancia)],
                    fill=preenchimento_vermelho,
                    font=fonte_vermelha,
                ),
            )

    buffer.seek(0)

    return buffer.getvalue()



# ============================================================
# CAMINHOS LOCAIS
# ============================================================

def resolver_caminho_local(
    caminho_digitado,
):
    """
    Resolve caminhos locais de forma previsível.

    - Caminho absoluto: usa exatamente o caminho informado.
    - Caminho relativo: resolve em relação à pasta onde
      está este arquivo .py, e não ao diretório de trabalho
      atual do Streamlit.
    """

    if caminho_digitado is None:
        return None

    caminho_texto = str(
        caminho_digitado
    ).strip()

    if not caminho_texto:
        return None

    caminho = Path(
        caminho_texto
    ).expanduser()

    if not caminho.is_absolute():
        caminho = (
            PASTA_SCRIPT
            / caminho
        )

    return caminho.resolve()


# ============================================================
# SIDEBAR
# ============================================================



def _render_termicas_cadastro(df_thermals, df_stages, df_bounds, df_cobre, df_pmo, df_comparacao, horizonte_pmo, tolerancia_comp=0.0):
    c1, c2, c3, c4 = st.columns(
        4
    )

    c1.metric(
        "Térmicas",
        len(df_thermals),
    )

    c2.metric(
        "Barras",
        df_thermals[
            "bus_id"
        ].nunique(),
    )

    c3.metric(
        "Potência máxima total",
        f"{df_thermals['Ger. máxima cadastro (MW)'].fillna(0).sum():,.2f} MW",
    )

    maior_cvu = (
        df_thermals[
            "CVU cadastro"
        ]
        .fillna(0)
        .max()
    )

    c4.metric(
        "Maior CVU",
        f"{maior_cvu:,.2f}",
    )

    st.divider()

    f1, f2 = st.columns(
        [3, 1]
    )

    usinas_cadastro = sorted(
        df_thermals[
            "Usina"
        ]
        .dropna()
        .astype(str)
        .unique()
        .tolist()
    )

    usina_cadastro = widget(f1.selectbox, 
        "Usina",
        ["Todas"] + usinas_cadastro,
        key="cobre_busca",
    )

    barras = sorted(
        df_thermals[
            "bus_id"
        ]
        .dropna()
        .unique()
        .tolist()
    )

    barra = widget(f2.selectbox, 
        "Barra",
        ["Todas"] + barras,
        key="cobre_barra",
    )

    df_exibir = (
        df_thermals.copy()
    )

    if usina_cadastro != "Todas":
        df_exibir = df_exibir[
            df_exibir[
                "Usina"
            ]
            .astype(str)
            == usina_cadastro
        ]

    if barra != "Todas":
        df_exibir = df_exibir[
            df_exibir[
                "bus_id"
            ]
            == barra
        ]

    st.dataframe(
        df_exibir,
        use_container_width=True,
        hide_index=True,
        height=620,
    )


def _render_termicas_limites(df_thermals, df_stages, df_bounds, df_cobre, df_pmo, df_comparacao, horizonte_pmo, tolerancia_comp=0.0):
    c1, c2, c3 = st.columns(
        3
    )

    c1.metric(
        "Registros",
        len(df_cobre),
    )

    c2.metric(
        "Térmicas",
        df_cobre[
            "thermal_id"
        ].nunique(),
    )

    c3.metric(
        "Estágios",
        df_cobre[
            "stage_id"
        ].nunique(),
    )

    st.divider()

    f1, f2 = st.columns(
        2
    )

    usinas = sorted(
        df_cobre[
            "Usina"
        ]
        .dropna()
        .unique()
        .tolist()
    )

    usina = widget(f1.selectbox, 
        "Usina",
        ["Todas"] + usinas,
        key="cobre_usina_limites",
    )

    meses = (
        df_cobre[
            ["Data", "Mês"]
        ]
        .dropna()
        .drop_duplicates()
        .sort_values("Data")
    )

    mes = widget(f2.selectbox, 
        "Mês",
        ["Todos"]
        + meses["Mês"].tolist(),
        key="cobre_mes_limites",
    )

    df_exibir = (
        df_cobre.copy()
    )

    if usina != "Todas":
        df_exibir = df_exibir[
            df_exibir[
                "Usina"
            ]
            == usina
        ]

    if mes != "Todos":
        df_exibir = df_exibir[
            df_exibir[
                "Mês"
            ]
            == mes
        ]

    st.dataframe(
        df_exibir,
        use_container_width=True,
        hide_index=True,
        height=650,
        column_config={
            "Data":
                st.column_config.DateColumn(
                    "Data",
                    format="MM/YYYY",
                ),
            "Ger. mínima (MW)":
                st.column_config.NumberColumn(
                    "Ger. mínima (MW)",
                    format="%.4f",
                ),
            "Ger. máxima (MW)":
                st.column_config.NumberColumn(
                    "Ger. máxima (MW)",
                    format="%.4f",
                ),
            "CVU estágio":
                st.column_config.NumberColumn(
                    "CVU estágio",
                    format="%.2f",
                ),
            "CVU efetivo":
                st.column_config.NumberColumn(
                    "CVU efetivo",
                    format="%.2f",
                ),
        },
    )


def _render_termicas_matriz(df_thermals, df_stages, df_bounds, df_cobre, df_pmo, df_comparacao, horizonte_pmo, tolerancia_comp=0.0):
    st.subheader("Matriz mensal")

    f1, f2, f3 = st.columns(
        3
    )

    usinas_matriz = sorted(
        df_cobre[
            "Usina"
        ]
        .dropna()
        .unique()
        .tolist()
    )

    usina_matriz = widget(f1.selectbox, 
        "Usina",
        ["Todas"]
        + usinas_matriz,
        key="cobre_matriz_usina",
    )

    variavel_matriz = widget(f2.selectbox, 
        "Variável",
        [
            "Ger. mínima",
            "Ger. máxima",
            "CVU",
        ],
        key="cobre_matriz_variavel",
    )

    anos_matriz = sorted(
        df_cobre[
            "Data"
        ]
        .dropna()
        .dt.year
        .unique()
        .tolist()
    )

    ano_matriz = widget(f3.selectbox, 
        "Ano",
        ["Todos"]
        + anos_matriz,
        key="cobre_matriz_ano",
    )

    df_matriz_cobre = (
        df_cobre.copy()
    )

    if usina_matriz != "Todas":
        df_matriz_cobre = (
            df_matriz_cobre[
                df_matriz_cobre[
                    "Usina"
                ]
                == usina_matriz
            ]
        )

    if ano_matriz != "Todos":
        df_matriz_cobre = (
            df_matriz_cobre[
                df_matriz_cobre[
                    "Data"
                ].dt.year
                == ano_matriz
            ]
        )

    mapa_variavel = {
        "Ger. mínima":
            "Ger. mínima (MW)",
        "Ger. máxima":
            "Ger. máxima (MW)",
        "CVU":
            "CVU efetivo",
    }

    coluna_valor = mapa_variavel[
        variavel_matriz
    ]

    df_matriz_cobre["Ano"] = (
        df_matriz_cobre[
            "Data"
        ].dt.year
    )

    df_matriz_cobre["MesNum"] = (
        df_matriz_cobre[
            "Data"
        ].dt.month
    )

    tabela_cobre = (
        df_matriz_cobre
        .pivot_table(
            index=[
                "thermal_id",
                "Usina",
                "Ano",
            ],
            columns="MesNum",
            values=coluna_valor,
            aggfunc="first",
        )
    )

    tabela_cobre = (
        tabela_cobre.reindex(
            columns=range(
                1,
                13,
            )
        )
    )

    tabela_cobre.columns = [
        MESES[mes]
        for mes in range(
            1,
            13,
        )
    ]

    tabela_cobre = (
        tabela_cobre
        .reset_index()
    )

    if tabela_cobre.empty:

        st.info(
            "Nenhum registro encontrado."
        )

    else:

        st.dataframe(
            tabela_cobre,
            use_container_width=True,
            hide_index=True,
            height=680,
            column_config={
                mes:
                    st.column_config.NumberColumn(
                        mes,
                        format="%.2f",
                    )
                for mes
                in MESES.values()
            },
        )


def _render_termicas_pmo(df_thermals, df_stages, df_bounds, df_cobre, df_pmo, df_comparacao, horizonte_pmo, tolerancia_comp=0.0):
    c1, c2, c3, c4 = st.columns(
        4
    )

    c1.metric(
        "Térmicas",
        df_pmo[
            "Numero NEWAVE"
        ].nunique(),
    )

    c2.metric(
        "Períodos",
        df_pmo[
            "Data"
        ].nunique(),
    )

    c3.metric(
        "Variáveis",
        df_pmo[
            "Variável"
        ].nunique(),
    )

    c4.metric(
        "Registros",
        len(df_pmo),
    )

    st.divider()

    if horizonte_pmo:
        st.caption(
            f"Início do horizonte: "
            f"{horizonte_pmo['mes_inicial']:02d}/"
            f"{horizonte_pmo['ano_inicial']}"
        )

    f1, f2, f3 = st.columns(
        3
    )

    usinas_pmo = (
        df_pmo[
            [
                "Numero NEWAVE",
                "Usina",
            ]
        ]
        .drop_duplicates()
        .sort_values(
            [
                "Usina",
                "Numero NEWAVE",
            ]
        )
    )

    usinas_pmo["label"] = (
        usinas_pmo[
            "Numero NEWAVE"
        ].astype(str)
        + " - "
        + usinas_pmo[
            "Usina"
        ].astype(str)
    )

    mapa_usinas = dict(
        zip(
            usinas_pmo["label"],
            usinas_pmo[
                "Numero NEWAVE"
            ],
        )
    )

    usina_pmo = widget(f1.selectbox, 
        "Usina",
        ["Todas"]
        + usinas_pmo[
            "label"
        ].tolist(),
        key="pmo_usina",
    )

    variavel = widget(f2.selectbox, 
        "Variável",
        ["Todas"]
        + list(
            BLOCOS_TERMICOS_PMO.keys()
        ),
        key="pmo_variavel",
    )

    meses_pmo = (
        df_pmo[
            [
                "Data",
                "Mês",
            ]
        ]
        .drop_duplicates()
        .sort_values("Data")
    )

    mes_pmo = widget(f3.selectbox, 
        "Mês",
        ["Todos"]
        + meses_pmo[
            "Mês"
        ].tolist(),
        key="pmo_mes",
    )

    df_exibir = (
        df_pmo.copy()
    )

    if usina_pmo != "Todas":
        df_exibir = df_exibir[
            df_exibir[
                "Numero NEWAVE"
            ]
            == mapa_usinas[
                usina_pmo
            ]
        ]

    if variavel != "Todas":
        df_exibir = df_exibir[
            df_exibir[
                "Variável"
            ]
            == variavel
        ]

    if mes_pmo != "Todos":
        df_exibir = df_exibir[
            df_exibir[
                "Mês"
            ]
            == mes_pmo
        ]

    if df_exibir.empty:

        st.info(
            "Nenhum registro encontrado."
        )

    else:

        df_matriz = (
            df_exibir.copy()
        )

        df_matriz["Ano"] = (
            df_matriz["Data"]
            .dt.year
        )

        df_matriz["MesNum"] = (
            df_matriz["Data"]
            .dt.month
        )

        tabela = df_matriz.pivot_table(
            index=[
                "Numero NEWAVE",
                "Usina",
                "Variável",
                "Ano",
            ],
            columns="MesNum",
            values="Valor",
            aggfunc="first",
        )

        tabela = tabela.reindex(
            columns=range(
                1,
                13,
            )
        )

        tabela.columns = [
            MESES[mes]
            for mes in range(
                1,
                13,
            )
        ]

        tabela = tabela.reset_index()

        st.dataframe(
            tabela,
            use_container_width=True,
            hide_index=True,
            height=680,
            column_config={
                mes:
                    st.column_config.NumberColumn(
                        mes,
                        format="%.2f",
                    )
                for mes
                in MESES.values()
            },
        )


def _render_termicas_comparacao(df_thermals, df_stages, df_bounds, df_cobre, df_pmo, df_comparacao, horizonte_pmo, tolerancia_comp=0.0):
    f1, f2, f3, f4 = st.columns(
        4
    )

    variavel_comp = widget(f1.selectbox, 
        "Variável",
        [
            "Ger. mínima",
            "Ger. máxima",
            "CVU",
        ],
        key="comparacao_variavel",
    )

    usinas_comp = (
        df_comparacao[
            [
                "Numero NEWAVE",
                "Usina PMO",
            ]
        ]
        .drop_duplicates()
        .sort_values(
            [
                "Usina PMO",
                "Numero NEWAVE",
            ]
        )
    )

    usinas_comp[
        "label"
    ] = (
        usinas_comp[
            "Numero NEWAVE"
        ].astype(str)
        + " - "
        + usinas_comp[
            "Usina PMO"
        ].astype(str)
    )

    mapa_usinas_comp = dict(
        zip(
            usinas_comp[
                "label"
            ],
            usinas_comp[
                "Numero NEWAVE"
            ],
        )
    )

    usina_comp = widget(f2.selectbox, 
        "Usina",
        ["Todas"]
        + usinas_comp[
            "label"
        ].tolist(),
        key="comparacao_usina",
    )

    anos_comp = sorted(
        df_comparacao[
            "Data"
        ]
        .dropna()
        .dt.year
        .unique()
        .tolist()
    )

    ano_comp = widget(f3.selectbox, 
        "Ano",
        ["Todos"]
        + anos_comp,
        key="comparacao_ano",
    )


    df_comp_filtrado = (
        df_comparacao[
            df_comparacao[
                "Variável"
            ]
            == variavel_comp
        ]
        .copy()
    )

    if usina_comp != "Todas":
        df_comp_filtrado = (
            df_comp_filtrado[
                df_comp_filtrado[
                    "Numero NEWAVE"
                ]
                == mapa_usinas_comp[
                    usina_comp
                ]
            ]
        )

    if ano_comp != "Todos":
        df_comp_filtrado = (
            df_comp_filtrado[
                df_comp_filtrado[
                    "Data"
                ].dt.year
                == ano_comp
            ]
        )

    matriz_cobre_comp = (
        criar_matriz_comparacao(
            df_comp_filtrado,
            "Novo Modelo",
        )
    )

    matriz_pmo_comp = (
        criar_matriz_comparacao(
            df_comp_filtrado,
            "PMO.DAT",
        )
    )

    matriz_dif_comp = (
        criar_matriz_comparacao(
            df_comp_filtrado,
            "Dif. PMO.DAT - Novo Modelo",
        )
    )

    if df_comp_filtrado.empty:

        st.info(
            "Nenhum registro encontrado "
            "para os filtros selecionados."
        )

    else:

        c1, c2, c3 = st.columns(
            3
        )

        c1.metric(
            "Usinas comparadas",
            df_comp_filtrado[
                "Numero NEWAVE"
            ].nunique(),
        )

        c2.metric(
            "Períodos",
            df_comp_filtrado[
                "Data"
            ].nunique(),
        )

        diferencas = (
            df_comp_filtrado[
                "Dif. PMO.DAT - Novo Modelo"
            ]
            .abs()
        )

        c3.metric(
            "Maior diferença absoluta",
            (
                f"{diferencas.max():,.4f}"
                if not diferencas.empty
                else "0.0000"
            ),
        )

        st.divider()

        arquivo_excel = (
            exportar_comparacao_excel(
                matriz_cobre_comp,
                matriz_pmo_comp,
                matriz_dif_comp,
                variavel_comp,
                tolerancia_comp,
            )
        )

        nome_variavel_arquivo = (
            variavel_comp
            .lower()
            .replace(
                ".",
                "",
            )
            .replace(
                " ",
                "_",
            )
        )

        widget(st.download_button, 
            "Exportar Excel",
            data=arquivo_excel,
            file_name=(
                "comparacao_termicas_"
                f"{nome_variavel_arquivo}.xlsx"
            ),
            mime=(
                "application/"
                "vnd.openxmlformats-officedocument."
                "spreadsheetml.sheet"
            ),
            use_container_width=False,
            key="exportar_comparacao_excel",
        )

        # =================================================
        # USINAS COM DIFERENÇAS
        # =================================================

        st.subheader(
            "Usinas com valores diferentes"
        )

        usinas_com_diferenca = (
            df_comp_filtrado[
                df_comp_filtrado[
                    "Dif. PMO.DAT - Novo Modelo"
                ]
                .abs()
                > tolerancia_comp
            ][
                [
                    "Numero NEWAVE",
                    "Usina PMO",
                ]
            ]
            .drop_duplicates()
            .sort_values(
                [
                    "Usina PMO",
                    "Numero NEWAVE",
                ]
            )
            .reset_index(
                drop=True
            )
        )

        usinas_com_diferenca = (
            usinas_com_diferenca.rename(
                columns={
                    "Usina PMO":
                        "Usina",
                }
            )
        )

        if usinas_com_diferenca.empty:

            st.success(
                "Nenhuma usina apresenta diferença "
                "para os filtros selecionados."
            )

        else:

            st.dataframe(
                usinas_com_diferenca,
                use_container_width=True,
                hide_index=True,
                height=min(
                    500,
                    38
                    + 35
                    * len(
                        usinas_com_diferenca
                    ),
                ),
            )

        st.subheader("Novo Modelo")

        st.dataframe(
            matriz_cobre_comp,
            use_container_width=True,
            hide_index=True,
            height=420,
            column_config={
                mes:
                    st.column_config.NumberColumn(
                        mes,
                        format="%.4f",
                    )
                for mes
                in MESES.values()
            },
        )

        st.subheader("PMO.DAT")

        st.dataframe(
            matriz_pmo_comp,
            use_container_width=True,
            hide_index=True,
            height=420,
            column_config={
                mes:
                    st.column_config.NumberColumn(
                        mes,
                        format="%.4f",
                    )
                for mes
                in MESES.values()
            },
        )

        st.subheader(
            "Diferença PMO.DAT - Novo Modelo"
        )

        colunas_meses = [
            mes
            for mes
            in MESES.values()
            if mes in matriz_dif_comp.columns
        ]

        def destacar_diferencas(
            dataframe
        ):
            estilos = pd.DataFrame(
                "",
                index=dataframe.index,
                columns=dataframe.columns,
            )

            for coluna in colunas_meses:

                valores = pd.to_numeric(
                    dataframe[coluna],
                    errors="coerce",
                )

                mascara = (
                    valores.notna()
                    & (
                        valores.abs()
                        > tolerancia_comp
                    )
                )

                estilos.loc[
                    mascara,
                    coluna,
                ] = (
                    "background-color: #FECACA; "
                    "color: #991B1B; "
                    "font-weight: bold;"
                )

            return estilos

        matriz_dif_estilizada = (
            matriz_dif_comp.style.apply(
                destacar_diferencas,
                axis=None,
            )
            .format(
                {
                    coluna: "{:.4f}"
                    for coluna
                    in colunas_meses
                }
            )
        )

        st.dataframe(
            matriz_dif_estilizada,
            use_container_width=True,
            hide_index=True,
            height=420,
        )


def _render_carregar_termicas(caso, cobre, pmo):
    dados = dict(df_thermals=pd.DataFrame(), df_stages=pd.DataFrame(),
                 df_bounds=pd.DataFrame(), df_cobre=pd.DataFrame(), df_pmo=pd.DataFrame(),
                 df_comparacao=pd.DataFrame(), horizonte_pmo=None)
    if cobre:
        raiz = encontrar_raiz_deck(caso.materializar_cobre())
        dados["df_thermals"] = ler_thermals_json(str(raiz / ARQUIVO_THERMALS))
        dados["df_stages"] = ler_stages_json(str(raiz / ARQUIVO_STAGES))
        dados["df_bounds"] = ler_thermal_bounds(str(raiz / ARQUIVO_THERMAL_BOUNDS))
        dados["df_cobre"] = montar_cobre_termicas(dados["df_thermals"], dados["df_bounds"], dados["df_stages"])
    if pmo:
        dados["df_pmo"], dados["horizonte_pmo"] = ler_pmo_termicas(
            str(caso.materializar_pmo()), preservar_duplicatas=True)
        if dados["df_pmo"].empty:
            raise ValueError("Nenhum dado térmico foi encontrado no PMO.DAT.")
    if cobre and pmo:
        dados["df_comparacao"] = montar_base_comparacao(dados["df_cobre"], dados["df_pmo"])
    return dados


def _render_aba_termica(caso, nome):
    from app_unificada.catalogo import POR_ID
    indice = 1 if nome == "pmo" else 2 if nome == "comparacao" else 0
    faltas = POR_ID["termicas"].abas[indice].faltantes(caso)
    with escopo(caso, "termicas", nome):
        tolerancia = 0.0
        if nome == "comparacao":
            tolerancia = widget(st.number_input, "Tolerância aceitável", min_value=0.0,
                                value=0.0, step=0.01, format="%.4f", key="comparacao_tolerancia",
                                help="Diferenças absolutas menores ou iguais à tolerância são aceitáveis.")
        if faltas:
            st.warning("Esta aba está indisponível para o caso ativo.")
            for motivo in faltas:
                st.caption(motivo)
            widget(st.button, "Executar validação", disabled=True, key="executar.termicas")
            return
        def calcular():
            try:
                with st.spinner("Processando os dados térmicos desta aba..."):
                    return _render_carregar_termicas(caso, nome != "pmo", nome in {"pmo", "comparacao"})
            except Exception as erro:
                st.error(f"Não foi possível processar esta aba: {erro}")
                return None
        dados = resultado_sob_demanda(nome, calcular)
        if dados is None:
            return
        if nome == "comparacao" and dados["df_comparacao"].empty:
            st.warning("Não foi possível encontrar dados coincidentes entre Novo Modelo e PMO.DAT.")
            return
        globals()["_render_termicas_" + nome](**dados, tolerancia_comp=tolerancia)


def _render_tabs_termicas(rotulos, chave):
    salva = "selecao." + chave
    atual = st.session_state.get(chave, st.session_state.get(salva, rotulos[0]))
    tabs = st.tabs(rotulos, default=atual, key=chave, on_change="rerun")
    st.session_state[salva] = st.session_state.get(chave, atual)
    return tabs


def renderizar_termicas(caso):
    from .interface import renderizar
    renderizar(caso)
