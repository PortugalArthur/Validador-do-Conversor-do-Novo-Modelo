"""Configuração observada para hydro_energy_productivity.parquet."""


def get_config(_df):
    return {
        "title": "Produtividade energética hidrelétrica",
        "description": "Produtividades e vazões de referência por usina e estágio.",
        "filters": ["hydro_id", "stage_id"],
        "date_filter": None,
        "unique_key": ["hydro_id", "stage_id"],
    }
