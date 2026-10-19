"""Ordem visual de colunas, sem alterar tabelas, valores ou arquivos exportados.

As prioridades dependem do esquema de cada tabela, nunca dos resultados das
linhas. Campos sem regra continuam presentes, na ordem relativa original.
"""
import re
import unicodedata

import pandas as pd
from pandas.io.formats.style import Styler


def _nome(valor):
    texto = unicodedata.normalize("NFKD", valor)
    texto = "".join(c for c in texto if not unicodedata.combining(c)).lower()
    texto = re.sub(r"[^a-z0-9]+", "_", texto).strip("_")
    return texto.replace("cobre", "novo_modelo")


def _prioridade(nome):
    # A identificação do teste e a entidade vêm antes dos seus IDs técnicos.
    if nome in {"grandeza", "penalidade", "parametro", "parametro_comparado", "campo", "variavel"}:
        return 0
    if nome in {"codigo_usina", "codigo_newave", "newave_code", "codigo_usina_newave", "codigo_ree", "codigo_submercado"}:
        return 5
    if nome in {
        "usina", "entidade", "nome", "hydro_name", "thermal_name", "nome_usina",
        "nome_usina_newave", "nome_newave", "nome_pmo", "nome_referencia_newave",
        "nome_fonte", "nome_fonte_novo_modelo", "nome_barra", "nome_barra_novo_modelo",
        "nome_bus_novo_modelo", "nome_hydro_novo_modelo", "nome_entidade_novo_modelo",
        "nome_linha", "nome_linha_novo_modelo", "restricao", "codigo_restricao",
        "grupo_agrint", "grupo_newave", "ree", "subsistema", "sistema", "classe",
        "sentido_pmo", "sentido", "de_newave", "para_newave", "de_novo_modelo",
        "para_novo_modelo", "nome_origem_pmo", "nome_destino_pmo",
        "nome_sistema_a_pmo", "nome_sistema_b_pmo", "nome_usina_pmo",
        "nome_montante_newave", "nome_jusante_newave",
        "arquivo", "arquivo_usado", "arquivo_newave_usado", "papel", "nome_arquivo",
    }:
        return 10
    if nome in {"nome_usina_novo_modelo", "nome_novo_modelo", "nome_verificado"}:
        return 12
    if nome in {"stage_id", "estagio", "estagio_novo_modelo", "estagio_newave"}:
        return 20
    if nome in {"data", "data_estagio", "periodo", "periodo_pmo", "periodo_novo_modelo",
                "data_inicial", "start_date", "end_date", "data_inicio", "data_fim",
                "mes_ano", "mes_ano_referencia"}:
        return 21
    if nome in {"ano", "mes", "etapa_no_ano", "lag", "defasagem"}:
        return 22
    if nome in {"patamar", "patamar_newave", "block_id", "bloco", "cenario", "serie"}:
        return 23
    # Coordenadas necessárias à leitura de curvas/segmentos e janelas FPHA.
    if nome in {"family_id", "segment_id", "familia", "segmento", "volume_hm3", "height_m"}:
        return 24
    if nome == "unidade":
        return 25
    if nome.startswith(("diferenca_absoluta", "erro_absoluto", "max_abs_difference", "maior_diferenca_abs")):
        return 40
    if nome.startswith("abs_difference_"):
        return 70  # Parcelas por coeficiente: o desvio máximo/resumo vem primeiro.
    if nome in {"resultado", "status", "situacao", "situacao_cadastral", "status_geral",
                "resultado_cascata", "resultado_canal_desvio", "resultado_expressao", "resultado_slack",
                "status_modelo", "status_janela", "status_vmin", "status_vmax", "mapping_status"}:
        return 41
    if nome.startswith(("diferenca", "difference")):
        return 42
    if nome.startswith("tolerancia"):
        return 50
    # Só promover resultados de comparação, não fontes, valores-base, fórmulas
    # ou parcelas intermediárias que também mencionem um dos modelos.
    if nome.startswith(("valor_newave", "valor_pmo", "valor_esperado", "valor_de_referencia",
                        "valor_referencia", "calculado_entradas", "pdtarm_newave_normalizada",
                        "newave_normalizado", "turbmax_calculado")):
        return 30
    if nome.startswith(("valor_novo_modelo", "lido_parquet", "rho_acum_novo_modelo",
                        "novo_modelo_rho_acum", "turbmax_novo_modelo")):
        return 31
    medidas = ("produtividade", "capacidade", "limite", "vazao_incremental", "volume_total",
               "geracao", "carga_bruta", "carga_liquida", "duracao", "fator", "soma_duracoes",
               "height", "area", "volume_minimo", "volume_maximo", "modelo", "model", "alpha", "lambda")
    if nome.startswith(medidas):
        if re.search(r"_(novo_modelo|actual)(?:_|$)", nome):
            return 31
        if re.search(r"_(newave|pmo|esperad[oa]|expected)(?:_|$)", nome):
            return 30
    if nome in {"valor", "valor_mw"}:
        return 30
    if nome in {"motivo", "observacao", "mensagem", "pendencia"}:
        return 60
    return 100


def ordem_colunas(dados, configuracao=None):
    """Devolve uma permutação completa para column_order, ou None sem regra.

    DataFrames e Stylers não são reindexados nem copiados. Matrizes hierárquicas,
    nomes duplicados e colunas numéricas mantêm sua apresentação original.
    Configurações existentes, inclusive colunas deliberadamente ocultas, não mudam.
    """
    tabela = dados.data if isinstance(dados, Styler) else dados
    if not isinstance(tabela, pd.DataFrame) or isinstance(tabela.columns, pd.MultiIndex):
        return None
    colunas = list(tabela.columns)
    if not tabela.columns.is_unique or not all(isinstance(c, str) for c in colunas):
        return None
    config = configuracao or {}

    def nome_semantico(coluna):
        chave = _nome(coluna)
        existente = config.get(coluna)
        rotulo = existente.get("label") if isinstance(existente, dict) else existente
        # Labels ajudam tabelas com chaves genéricas, sem renomear nenhuma chave.
        if isinstance(rotulo, str) and _prioridade(chave) == 100:
            chave = _nome(rotulo)
        return chave

    nomes = {c: nome_semantico(c) for c in colunas}
    tem_entidade = any(_prioridade(n) in (5, 10, 12) for n in nomes.values())
    tem_erro_absoluto = any(_prioridade(n) == 40 for n in nomes.values())
    comparacao_numerica = {30, 31} <= {_prioridade(n) for n in nomes.values()}
    nome_principal = next((n for n in ("usina", "nome_usina", "hydro_name", "nome_usina_newave", "nome_newave")
                           if n in nomes.values()), None)
    tem_data = any(n in {"data", "data_estagio"} for n in nomes.values())

    def prioridade(coluna):
        nome = nomes[coluna]
        peso = _prioridade(nome)
        if comparacao_numerica:
            # Nomes auxiliares e o segundo rótulo do mesmo período continuam
            # na tabela, à direita; não devem afastar os dois valores e o status.
            if nome_principal and nome != nome_principal and nome in {
                "nome_usina_newave", "nome_newave", "nome_usina_novo_modelo", "nome_novo_modelo"
            }:
                peso = 80
            if tem_data and nome == "periodo":
                peso = 80
        if not tem_entidade and _nome(coluna) in {"hydro_id", "thermal_id", "ncs_id", "bus_id", "line_id", "constraint_id"}:
            peso = 15  # Sem nome disponível, o ID identifica a entidade.
        if peso == 42 and not tem_erro_absoluto:
            peso = 40  # Se só há uma diferença, deixá-la junto dos valores.
        # CVaR apresenta dois pares: manter Alpha/Alpha e Lambda/Lambda juntos.
        if peso in (30, 31) and nome.startswith(("alpha_", "lambda_")):
            return (30, (0 if nome.startswith("alpha_") else 2) + (peso == 31))
        return (peso, 0)

    ordem = sorted(colunas, key=prioridade)  # Ordenação estável dos detalhes.
    return ordem if ordem != colunas else None
