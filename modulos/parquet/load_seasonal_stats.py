"""Configuração observada para load_seasonal_stats.parquet."""


def get_config(_df):
    return {
        "title": "Estatísticas sazonais de carga",
        "description": "Média e desvio padrão de carga por barra e estágio.",
        "filters": ["bus_id", "stage_id"],
        "date_filter": None,
        "unique_key": ["bus_id", "stage_id"],
    }
