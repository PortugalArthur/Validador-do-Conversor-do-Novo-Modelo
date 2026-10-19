"""Nomenclatura de apresentação, preservando identidades técnicas dos decks."""
import re

_REFERENCIA = re.compile(r"\bcobre(?:[-_]bridge)?\b", re.IGNORECASE)
_PROTEGIDO = re.compile(
    r"\b(?:entrada|termicas)\.cobre\b|"
    r"https?://[^\s\"'<>]+|[A-Za-z]:[\\/][^\n\"'<>]+|"
    r"\b[\w.-]*cobre[\w.-]*\.(?:zip|py|json|parquet|csv|dat|md|txt|xlsx)\b",
    re.IGNORECASE,
)


def padronizar_texto(texto):
    if not isinstance(texto, str) or texto == "cobre":
        return texto
    partes = []
    inicio = 0
    for trecho in _PROTEGIDO.finditer(texto):
        partes.append(_REFERENCIA.sub("Novo Modelo", texto[inicio:trecho.start()]))
        partes.append(trecho.group())
        inicio = trecho.end()
    partes.append(_REFERENCIA.sub("Novo Modelo", texto[inicio:]))
    return "".join(partes)


def padronizar_valor(valor):
    if isinstance(valor, str):
        return padronizar_texto(valor)
    if isinstance(valor, list):
        return [padronizar_valor(x) for x in valor]
    if isinstance(valor, tuple):
        return tuple(padronizar_valor(x) for x in valor)
    if isinstance(valor, dict):
        return {k: padronizar_valor(v) for k, v in valor.items()}
    return valor
