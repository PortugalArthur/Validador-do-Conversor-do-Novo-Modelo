"""Configuração observada para hydro_bounds.parquet."""


def get_config(_df):
    return {
        "title": "Limites hidrelétricos",
        "description": "Limites e retiradas de água por usina hidrelétrica e estágio.",
        "filters": ["hydro_id", "stage_id"],
        "date_filter": None,
        "unique_key": ["hydro_id", "stage_id"],
    }
