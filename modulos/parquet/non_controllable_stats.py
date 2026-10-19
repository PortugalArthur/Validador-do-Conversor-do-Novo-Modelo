"""Configuração observada para non_controllable_stats.parquet."""


def get_config(_df):
    return {
        "title": "Estatísticas de fontes não controláveis",
        "description": "Média e desvio padrão por fonte não controlável e estágio.",
        "filters": ["ncs_id", "stage_id"],
        "date_filter": None,
        "unique_key": ["ncs_id", "stage_id"],
    }
