"""Configuração observada para line_bounds.parquet."""


def get_config(_df):
    return {
        "title": "Limites de intercâmbio",
        "description": "Limites direto e reverso por linha, estágio e bloco.",
        "filters": ["line_id", "stage_id", "block_id"],
        "date_filter": None,
        "unique_key": ["line_id", "stage_id", "block_id"],
    }
