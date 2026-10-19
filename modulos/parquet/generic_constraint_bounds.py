"""Configuração observada para generic_constraint_bounds.parquet."""


def get_config(_df):
    return {
        "title": "Limites de restrições genéricas",
        "description": "Limites inferior e superior por restrição, estágio e bloco.",
        "filters": ["constraint_id", "stage_id", "block_id"],
        "date_filter": None,
        "unique_key": ["constraint_id", "stage_id", "block_id"],
    }
