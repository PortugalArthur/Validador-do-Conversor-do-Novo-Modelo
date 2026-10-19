"""Configuração observada para hydro_geometry.parquet."""


def get_config(_df):
    return {
        "title": "Geometria dos reservatórios",
        "description": "Pontos de volume, cota e área por usina hidrelétrica.",
        "filters": ["hydro_id"],
        "date_filter": None,
        "unique_key": ["hydro_id", "volume_hm3"],
    }
