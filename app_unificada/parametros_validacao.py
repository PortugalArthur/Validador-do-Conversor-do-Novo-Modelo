"""Padrões compartilhados entre widgets existentes e execução global."""
PADROES = {
    "aba03_tol_volume": .51, "aba03_tol_potencia": .15,
    "aba03_tol_prod": .000001, "aba03_tol_perda": .051,
    "aba03_tol_evap": 0., "aba03_tol_volref": .51,
    "aba03_tol_enchimento": .10, "aba03_tol_vazao_minima": .01,
    "aba04_pdtmed_tolerancia": .0001, "produtividade_tolerancia": .0001,
    "aba06_tol_abs": .000001, "aba06_tol_rel": .000000001,
    "aba7_tolerancia": .000001, "aba8_tol": .05,
    "aba1_tolerancia": .5, "aba2_tolerancia": .5, "aba3_tolerancia": .5,
    "aba01_volume_tolerancia": .01, "aba02_gnl_tolerancia": .02,
    "aba03_tolerancia": .01, "aba04_tolerancia": .01,
    "custos_absoluta": 0., "custos_relativa": 0.,
    "load_tolerance": .01, "factor_tolerance": .000001,
    "ncs_tolerance": .01, "ncs_factor_tolerance": .000001,
    "net_load_tolerance": .5, "duration_tolerance": .000001,
    "termicas_tolerancia": 0.,
    "termicas_maxima_tolerancia": .01,
    **{"aba05_tol_" + g: .0001 for g in (
        "min_storage_hm3", "max_storage_hm3", "min_turbined_m3s",
        "max_turbined_m3s", "min_outflow_m3s", "min_generation_mw", "max_generation_mw")},
    "aba05_tol_water_withdrawal_m3s": .000001,
}


def padrao(chave):
    return PADROES[chave]


def valor_persistido(sessao, caso, ferramenta, aba, chave, *, padrao_chave=None):
    prefixo = f"parametro.modulo.{caso.assinatura}.{ferramenta}.{aba}."
    if prefixo + chave in sessao:
        return sessao[prefixo + chave]
    if chave == "aba1_tolerancia":
        # A interface de intercâmbios originalmente usa uma chave por linha.
        valores = [v for k, v in sessao.items() if k.startswith(prefixo + "aba_01_intercambios_subsistemas.py:")
                   and k.endswith(":Tolerância absoluta (MW)")]
        if valores:
            if any(v != valores[0] for v in valores):
                raise ValueError("Abra a aba de intercâmbios e confirme a tolerância vigente.")
            return valores[0]
    if ferramenta == "termicas" and chave == "tolerancia":
        legado = f"parametro.modulo.{caso.assinatura}.termicas.comparacao.comparacao_tolerancia"
        if legado in sessao:
            return sessao[legado]
    return padrao(padrao_chave or chave)
