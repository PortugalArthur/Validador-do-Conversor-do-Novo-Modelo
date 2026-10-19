"""Configuração observada para tailrace_curves.parquet."""


def get_config(_df):
    return {
        "title": "Curvas de jusante",
        "description": "Segmentos e coeficientes polinomiais por usina e família de curva.",
        "filters": ["hydro_id", "family_id", "segment_id"],
        "date_filter": None,
        "unique_key": ["hydro_id", "family_id", "segment_id"],
    }
