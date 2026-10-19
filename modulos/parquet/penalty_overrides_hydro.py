"""Configuração observada para penalty_overrides_hydro.parquet."""


def get_config(_df):
    return {
        "title": "Sobrescritas de penalidade hidrelétrica",
        "description": "Custos e violações por usina hidrelétrica e estágio.",
        "filters": ["hydro_id", "stage_id"],
        "date_filter": None,
        "unique_key": ["hydro_id", "stage_id"],
    }
