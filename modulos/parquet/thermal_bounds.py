"""Configuração observada para thermal_bounds.parquet."""


def get_config(_df):
    return {
        "title": "Limites termelétricos",
        "description": "Limites de geração e custo por usina termelétrica e estágio.",
        "filters": ["thermal_id", "stage_id"],
        "date_filter": None,
        "unique_key": ["thermal_id", "stage_id"],
    }
