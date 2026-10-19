"""Configuração observada para penalty_overrides_bus.parquet."""


def get_config(_df):
    return {
        "title": "Sobrescritas de penalidade por barra",
        "description": "Custo de excesso por barra e estágio.",
        "filters": ["bus_id", "stage_id"],
        "date_filter": None,
        "unique_key": ["bus_id", "stage_id"],
    }
