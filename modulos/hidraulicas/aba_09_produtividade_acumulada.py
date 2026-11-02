"""Aba 9 — confronto direto da produtividade própria para energia armazenada.

O nome histórico deste módulo é mantido apenas como ponto de entrada da rota.
Não lê parâmetros acumulados nem aplica normalização temporal.
"""


def mostrar_aba() -> None:
    from app_unificada.integracao import caso_atual, escopo
    from .comparacao_prodt_armazenamento import mostrar_comparacao_prodt

    with escopo(caso_atual(), "hidraulicas", "aba09_prodt_armazenamento"):
        mostrar_comparacao_prodt()
