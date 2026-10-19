"""Referência térmica de pós-estudo: dezembro da fonte NEWAVE, nunca do modelo testado."""
import math

import pandas as pd


def numero(valor):
    if pd.api.types.is_bool(valor) or pd.isna(valor):
        return None
    try:
        valor = float(valor)
        return valor if math.isfinite(valor) else None
    except (ValueError, TypeError, OverflowError):
        return None


def selecionar_referencia(registros, *, dezembro=False, fonte="PMO"):
    """Aceita repetições idênticas, mas nunca escolhe entre valores conflitantes."""
    nome = "Referência de dezembro" if dezembro else "Referência mensal"
    valores_brutos = registros["Valor"] if isinstance(registros, pd.DataFrame) else registros
    if not len(valores_brutos):
        return None, nome + f" ausente no {fonte}."
    valores = [numero(v) for v in valores_brutos]
    if any(v is None for v in valores):
        return None, nome + f" inválida no {fonte}."
    if len(set(valores)) != 1:
        return None, nome + f" conflitante no {fonte}."
    return valores[0], ""


def limites_estudo(horizonte):
    inicio = pd.Timestamp(int(horizonte["ano_inicial"]), int(horizonte["mes_inicial"]), 1)
    anos = int(horizonte["anos_estudo"])
    if anos < 1:
        raise ValueError("Horizonte térmico de estudo inválido.")
    dezembro = pd.Timestamp(inicio.year + anos - 1, 12, 1)
    return inicio, dezembro
