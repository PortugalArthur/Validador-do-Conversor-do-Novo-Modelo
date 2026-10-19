"""Configuração observada para inflow_seasonal_stats.parquet."""


def get_config(_df):
    return {
        "title": "Estatísticas sazonais de afluência",
        "description": "Média e desvio padrão de afluência por usina e estágio.",
        "filters": ["hydro_id", "stage_id"],
        "date_filter": None,
        "unique_key": ["hydro_id", "stage_id"],
    }
