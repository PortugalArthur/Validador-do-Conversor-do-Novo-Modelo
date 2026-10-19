"""Correspondência dos custos VMIN_OP e ELETRI, sem validar limites ou flags."""
from __future__ import annotations

import re

from .fontes_custos_penalidades import ErroLeitura, ausente, consenso, normalizar


def comparar_penalidades_genericas(fontes, dados, adicionar):
    lista=dados.get("constraints")
    if not isinstance(lista,list):
        raise ErroLeitura("generic_constraints.json: lista constraints ausente.")
    curvas,eletricas={},{}
    ids=set()
    for item in lista:
        if not isinstance(item,dict):
            raise ErroLeitura("Restrição genérica inválida.")
        name=normalizar(item.get("name",""))
        m=re.fullmatch(r"VMINOP_(.+)",name)
        e=re.fullmatch(r"RE_(\d+)",name)
        if not m and not e:
            continue
        if type(item.get("id")) is not int or item["id"] in ids:
            raise ErroLeitura("Restrição de custo incluído sem identificador único válido.")
        ids.add(item["id"])
        if m:
            curvas.setdefault(m.group(1),[]).append(item)
        if e:
            eletricas.setdefault(int(e.group(1)),[]).append(item)

    def custo(item):
        slack=item.get("slack") if item else None
        return slack.get("penalty") if isinstance(slack,dict) else None

    for ree in sorted(set(curvas)|set(fontes.curvas)):
        ref=fontes.curvas.get(ree,ausente("Custo de curva guia ausente para o REE."))
        for item in curvas.get(ree,[None]):
            adicionar("vminop",ref,custo(item),"constraints/generic_constraints.json::slack.penalty",
                      entidade=f"VminOP_{ree}"+(f" [constraint_id={item['id']}]" if item else ""),estagio="Vigência declarada")
    for codigo in sorted(set(eletricas)|fontes.codigos):
        refs=fontes.bases.get("ELETRI",[])
        ref=consenso(refs,"Custo ELETRI ausente ou sem alcance inequívoco.")
        if any(f.unidade_original!="R$/MWh" for f in refs):
            ref=ausente("Unidade do coeficiente ELETRI incompatível com a comparação direta em R$/MWh.")
        if codigo not in fontes.codigos:
            ref=ausente("Restrição elétrica sem correspondente NEWAVE demonstrado para aplicar o coeficiente ELETRI.")
        for item in eletricas.get(codigo,[None]):
            adicionar("eletri",ref,custo(item),"constraints/generic_constraints.json::slack.penalty",
                      entidade=f"RE_{codigo}"+(f" [constraint_id={item['id']}]" if item else ""),estagio="Vigência declarada")
    for campo,existe in (("vminop",bool(curvas or fontes.curvas)),("eletri",bool(eletricas or fontes.codigos))):
        if not existe:
            adicionar(campo,ausente("Não há fonte e correspondência suficientes para estabelecer o custo deste grupo."),None,"constraints/generic_constraints.json::slack.penalty")
