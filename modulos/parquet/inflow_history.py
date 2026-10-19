"""Configuração observada para inflow_history.parquet."""


def get_config(_df):
    return {
        "title": "Histórico de afluências",
        "description": "Afluência por usina e intervalo de datas, preservada como date32.",
        "filters": ["hydro_id"],
        "date_filter": "start_date",
        "unique_key": ["hydro_id", "start_date", "end_date"],
    }
