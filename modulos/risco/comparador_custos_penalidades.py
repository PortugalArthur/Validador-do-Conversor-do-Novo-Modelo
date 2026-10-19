"""Motor de custos unitários: lista positiva, evidência e julgamento binário."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext
from hashlib import sha256
from io import BytesIO
from typing import Any
import re

import pandas as pd
import pyarrow.parquet as pq

from .fontes_custos_penalidades import (
    APROVADO, REPROVADO, REGRA_PROD_MEDIA, FATOR, ErroLeitura, Fonte, FontesNewave,
    ausente, consenso, conteudo, ler_json, normalizar, numero,
)
from .penalidades_restricoes_genericas import comparar_penalidades_genericas


GRUPOS = {
    "deficit": "Déficit de energia",
    "excess_cost": "Excesso de energia",
    "exchange_cost": "Intercâmbio",
    "curtailment_cost": "Corte de geração eólica",
    "spillage_cost": "Vertimento",
    "turbined_cost": "Turbinamento — micropenalidade",
    "diversion_cost": "Volume desviado — micropenalidade",
    "water_withdrawal_violation_cost": "Retirada de água — DESVIO",
    "outflow_violation_below_cost": "Defluência mínima — VAZMIN",
    "turbined_violation_below_cost": "Turbinamento mínimo — TURBMN",
    "outflow_violation_above_cost": "Turbinamento máximo — TURBMX",
    "generation_violation_below_cost": "Geração hidráulica mínima — GHMIN",
    "evaporation_violation_cost": "Violação da evaporação",
    "vminop": "VMIN_OP — curva guia",
    "eletri": "Restrições elétricas — ELETRI",
}
MICROS = {"spillage_cost": Decimal("0.000300"), "turbined_cost": Decimal("0.000333"), "diversion_cost": Decimal("0.000300")}
CONSTANTES = {"excess_cost": ("bus", Decimal("0.000355")), "exchange_cost": ("line", Decimal("0.000273")),
              "curtailment_cost": ("non_controllable_source", Decimal("0.000344"))}
HIDRO = tuple(MICROS) + ("water_withdrawal_violation_cost", "outflow_violation_below_cost",
                         "turbined_violation_below_cost", "outflow_violation_above_cost",
                         "generation_violation_below_cost", "evaporation_violation_cost")
DECIMAIS = ("Valor original NEWAVE", "Valor NEWAVE", "Valor Novo Modelo", "Diferença", "Erro absoluto", "Tolerância efetiva", "Tolerância absoluta", "Tolerância relativa (%)")
CONSTANTES_TEMPO = "Penalidades constantes no tempo"
VARIANTES_ESTAGIO = "Penalidades variantes por estágio"


def _representacao_newave(fontes, campo):
    """A dimensão vem da definição da fonte, nunca da igualdade dos números."""
    if campo in MICROS:
        return "Por configuração"
    if any(k[0] == campo for k in fontes.periodicas):
        return "Por período"
    bases={"water_withdrawal_violation_cost":"DESVIO", "outflow_violation_below_cost":"VAZMIN",
           "turbined_violation_below_cost":"TURBMN", "outflow_violation_above_cost":"TURBMX"}
    if campo in bases:
        refs=fontes.bases.get(bases[campo],[])
        if refs and all(f.unidade_original == "(R$/hm³)·(mês/h)" for f in refs):
            return "Valor único"
        # Alternativa documentada depende da produtividade da configuração.
        return "Por configuração" if refs else "Por período"
    if campo == "evaporation_violation_cost":
        return "Por configuração"
    return "Valor único"


def _classificar_temporalidade(tabela, fontes, campos_temporais_modelo):
    """Separa por representação declarada, independentemente dos custos/tolerância."""
    saida={}
    for campo, rows in tabela.groupby("Grupo",sort=False):
        nw=_representacao_newave(fontes,campo)
        nm="Por estágio" if campo in campos_temporais_modelo else "Valor único"
        temporal=nw != "Valor único" or nm != "Valor único"
        incompleta=rows[["Valor NEWAVE","Valor Novo Modelo"]].isna().any().any()
        motivo=f"Definição nas fontes: NEWAVE — {nw.lower()}; Novo Modelo — {nm.lower()}."
        if temporal:
            motivo+=" A dimensão temporal é preservada mesmo quando os coeficientes se repetem."
        else:
            motivo+=" Custos definidos uma única vez, sem dimensão temporal."
        replica=temporal and nm == "Valor único"
        if replica:
            motivo+=" O custo único do Novo Modelo é repetido, sem alteração, nos estágios comparados."
        saida[campo]={"aba":VARIANTES_ESTAGIO if temporal else CONSTANTES_TEMPO,
                      "representacao_newave":nw,"representacao_novo_modelo":nm,
                      "replica_custo_unico_novo_modelo":replica,
                      "evidencia_incompleta":bool(incompleta),"motivo":motivo}
    return saida


@dataclass(frozen=True)
class ResultadoValidacao:
    tabela: pd.DataFrame
    metadados: dict[str, Any]

    @property
    def total(self):
        return len(self.tabela)

    @property
    def aprovados(self):
        return int((self.tabela["Resultado"] == APROVADO).sum())

    @property
    def reprovados(self):
        return self.total-self.aprovados

    @property
    def aprovada(self):
        return self.total > 0 and self.reprovados == 0


def julgar(referencia, observado, absoluta=0, relativa=0, motivo=""):
    a, r = numero(absoluta), numero(relativa)
    if a is None or r is None or a < 0 or r < 0:
        raise ErroLeitura("As tolerâncias devem ser finitas e não negativas.")
    ref, obs = numero(referencia), numero(observado)
    with localcontext() as ctx:
        ctx.prec=50
        delta=obs-ref if ref is not None and obs is not None else None
        limite=max(a,abs(ref)*r/100) if ref is not None else None
        if not motivo and ref is None:
            motivo="Referência NEWAVE ausente, inválida ou não finita."
        if not motivo and obs is None:
            motivo="Custo do novo modelo ausente, inválido ou não finito."
        if not motivo and abs(delta)>limite:
            motivo="Diferença de custo superior à tolerância escolhida."
        return {"Diferença":delta,"Erro absoluto":abs(delta) if delta is not None else None,
                "Tolerância efetiva":limite,"Tolerância absoluta":a,"Tolerância relativa (%)":r,
                "Resultado":REPROVADO if motivo else APROVADO,"Motivo":motivo}


def _lista(dados, chave, nome):
    lista=dados.get(chave)
    if not isinstance(lista,list):
        raise ErroLeitura(f"{nome}: lista {chave} ausente ou inválida.")
    ids=set()
    for item in lista:
        if not isinstance(item,dict) or type(item.get("id")) is not int or not isinstance(item.get("name"),str):
            raise ErroLeitura(f"{nome}: entidade sem id/nome válidos.")
        if item["id"] in ids:
            raise ErroLeitura(f"{nome}: identificador repetido.")
        ids.add(item["id"])
    return lista


def ler_stages_json(fonte):
    stages=ler_json(fonte,"stages.json").get("stages")
    if not isinstance(stages,list) or not stages:
        raise ErroLeitura("stages.json: estágios ausentes.")
    saida=[]
    for s in stages:
        try:
            if type(s.get("id")) is not int:
                raise ValueError()
            d=date.fromisoformat(str(s["start_date"]))
            if d.day!=1:
                raise ValueError()
            saida.append({"id":s["id"],"data":d})
        except (KeyError,ValueError,TypeError,AttributeError) as exc:
            raise ErroLeitura("Estágio sem id/data mensal válidos.") from exc
    if len({s["id"] for s in saida})!=len(saida) or len({s["data"] for s in saida})!=len(saida):
        raise ErroLeitura("Estágio com id ou data repetidos.")
    saida.sort(key=lambda s:s["data"])
    return saida


def _valor(dados, *caminho):
    for k in caminho:
        if not isinstance(dados,dict):
            return None
        dados=dados.get(k)
    return numero(dados)


def _overrides(fonte, chave, campos, nome):
    if fonte is None:
        return {}
    try:
        tabela=pq.read_table(BytesIO(conteudo(fonte)))
    except Exception as exc:
        raise ErroLeitura(f"Não foi possível ler {nome}.") from exc
    relevantes=[c for c in campos if c in tabela.column_names]
    if not relevantes:
        return {}
    if not {chave,"stage_id"}<=set(tabela.column_names):
        raise ErroLeitura(f"{nome}: chaves ausentes.")
    # Não interpretar nem expor campos que não pertencem à lista positiva.
    rows=tabela.select([chave,"stage_id",*relevantes]).to_pylist()
    saida={}
    pares=set()
    for row in rows:
        if not any(row[c] is not None for c in relevantes):
            continue
        par=(row[chave],row["stage_id"])
        if None in par or par in pares:
            raise ErroLeitura(f"{nome}: chaves nulas ou repetidas em custos incluídos.")
        pares.add(par)
        for c in relevantes:
            if row[c] is None:
                continue
            ent,est=row[chave],row["stage_id"]
            if isinstance(ent,bool) or isinstance(est,bool) or int(ent)!=ent or int(est)!=est:
                raise ErroLeitura(f"{nome}: identificador de entidade/estágio inválido.")
            v=numero(row[c])
            if v is None:
                raise ErroLeitura(f"{nome}: custo incluído inválido ou não finito.")
            saida[(int(ent),int(est),c)]=v
    return saida


def validar_penalidades(*args, **kwargs):
    with localcontext() as ctx:
        ctx.prec=50
        return _validar_penalidades(*args,**kwargs)


def _validar_penalidades(pmo_dat, penalties_json, buses_json, hydros_json, stages_json,
                        override_hydro_parquet=None, override_bus_parquet=None,
                        generic_constraints_json=None, *, tolerancia_absoluta=0,
                        tolerancia_relativa=0, arquivos_newave=None,
                        ncs_json=None, manifest_json=None):
    """Lê, calcula e compara sem modificar as fontes. Argumento legado de barra não é utilizado."""
    julgar(0,0,tolerancia_absoluta,tolerancia_relativa)
    stages=ler_stages_json(stages_json)
    fontes=FontesNewave(pmo_dat,stages[0]["data"],arquivos_newave)
    penalties=ler_json(penalties_json,"penalties.json")
    buses=_lista(ler_json(buses_json,"buses.json"),"buses","buses.json")
    hydros=_lista(ler_json(hydros_json,"hydros.json"),"hydros","hydros.json")
    overrides=_overrides(override_hydro_parquet,"hydro_id",HIDRO,"penalty_overrides_hydro.parquet")
    registros=[]
    campos_temporais_modelo={campo for _,_,campo in overrides}

    def adicionar(campo, ref, valor, origem_modelo, *, entidade="Global", estagio="Único", periodo="", unidade="R$/MWh", motivo="", detalhamento_modelo=""):
        custo=numero(valor)
        erro="; ".join(x for x in (ref.motivo,motivo) if x)
        if not erro and (custo is None or custo<0):
            erro="Custo do novo modelo ausente, inválido, negativo ou não finito."
        if not erro and ref.valor is not None and ref.valor<0:
            erro="Referência NEWAVE negativa."
        registro={"Grupo":campo,"Penalidade":GRUPOS[campo],"Entidade":entidade,"Estágio":estagio,
                  "Período":periodo,"Unidade":unidade,
                  "Valor original NEWAVE":ref.original,"Unidade original NEWAVE":ref.unidade_original,
                  "Valor NEWAVE":ref.valor,"Valor Novo Modelo":custo,"Fonte NEWAVE":ref.origem,
                  "Fórmula e conversão":ref.formula,"Ingredientes NEWAVE":ref.ingredientes,
                  "Fonte Novo Modelo":origem_modelo,"Detalhamento Novo Modelo":detalhamento_modelo}
        registro.update(julgar(ref.valor,custo,tolerancia_absoluta,tolerancia_relativa,erro))
        registros.append(registro)

    # Constantes do manual: não consultar coeficientes candidatos nos arquivos.
    for campo,(bloco,constante) in CONSTANTES.items():
        ref=Fonte(constante,"Manual NEWAVE: tabela de micropenalidades, perfil acordado",constante,
                  formula=f"Constante do manual = {constante}", ingredientes="Perfil das tabelas fornecidas; custos unitários")
        adicionar(campo,ref,_valor(penalties,bloco,campo),f"penalties.json::{bloco}.{campo}")
        if campo=="excess_cost":
            for bus in buses:
                if normalizar(bus["name"]) in fontes.deficits:
                    adicionar(campo,ref,_valor(penalties,bloco,campo),"penalties.json::bus.excess_cost (valor global aplicável)",entidade=f"{bus['name']} [bus_id={bus['id']}]")

    # Segmentos: não descartar barras reais esperadas ausentes no novo modelo.
    globais=penalties.get("bus",{}).get("deficit_segments",[])
    todos=list(fontes.deficits.values())
    maxseg=max([len(fs) for fs in todos]+[len(globais) if isinstance(globais,list) else 0,1])
    for i in range(maxseg):
        refs=[fs[i] if i<len(fs) else ausente("Segmento NEWAVE ausente.") for fs in todos]
        ref=consenso(refs,"Não há custo único demonstrável para o segmento global de déficit.")
        c=globais[i].get("cost") if isinstance(globais,list) and i<len(globais) and isinstance(globais[i],dict) else None
        adicionar("deficit",ref,c,f"penalties.json::bus.deficit_segments[{i}].cost",entidade=f"Global — segmento {i+1}")
    for nome,refs in fontes.deficits.items():
        correspondentes=[b for b in buses if normalizar(b["name"])==nome]
        if not correspondentes:
            for i,ref in enumerate(refs):
                adicionar("deficit",ref,None,"system/buses.json",entidade=f"{nome} — segmento {i+1}",motivo="Barra real correspondente ausente no novo modelo.")
        for b in correspondentes:
            segs=b.get("deficit_segments")
            if segs is None:
                segs=globais
                origem="penalties.json::bus.deficit_segments"
            else:
                origem=f"system/buses.json::bus_id={b['id']}.deficit_segments"
            segs=segs if isinstance(segs,list) else []
            for i in range(max(len(refs),len(segs))):
                ref=refs[i] if i<len(refs) else ausente("Segmento sem referência NEWAVE.")
                c=segs[i].get("cost") if i<len(segs) and isinstance(segs[i],dict) else None
                adicionar("deficit",ref,c,f"{origem}[{i}].cost",entidade=f"{b['name']} [bus_id={b['id']}] — segmento {i+1}",motivo="Identidade de barra ambígua." if len(correspondentes)>1 else "")

    def referencia(campo,stage,ree=None):
        if campo in MICROS:
            prod=fontes.produtividade("PROD_MEDIA_SIN",stage["data"])
            if prod.valor is None:
                return prod
            val=MICROS[campo]*prod.valor
            return Fonte(val,"Manual NEWAVE: micropenalidade; "+prod.origem,None,"Fórmula",
                         f"{prod.formula}; custo = {MICROS[campo]} × {prod.valor} = {val}",f"PROD_MEDIA_SIN={prod.valor}; {prod.origem}; {prod.formula}; {prod.ingredientes}")
        if campo=="generation_violation_below_cost":
            fs=fontes.bases.get("GHMIN",[])
            if ree:
                fs=[f for f in fs if f.ree in (ree,"SIN")]
            if any(f.unidade_original!="R$/MWh" for f in fs):
                return ausente("Unidade de GHMIN incompatível com a comparação direta em R$/MWh.")
            return consenso(fs,"GHMIN sem correspondência inequívoca de REE/patamar.")
        return fontes.periodica(campo,stage["data"],ree)

    ids_h={h["id"] for h in hydros}
    ids_s={s["id"] for s in stages}
    for hid,sid,campo in overrides:
        if hid not in ids_h or sid not in ids_s:
            adicionar(campo,ausente("Substituição de custo com entidade ou estágio sem correspondência."),overrides[(hid,sid,campo)],
                      f"constraints/penalty_overrides_hydro.parquet::{campo}",entidade=f"hydro_id={hid}",estagio=sid,unidade="R$/(m³/s·h)" if campo!="generation_violation_below_cost" else "R$/MWh")
    for campo in HIDRO:
        unidade="R$/MWh" if campo=="generation_violation_below_cost" else "R$/(m³/s·h)"
        global_val=_valor(penalties,"hydro",campo)
        fs=[referencia(campo,s) for s in stages]
        # O valor global é somente herança. Comparar apenas o custo efetivo,
        # sem linha adicional para um valor substituído no mesmo estágio.
        if not hydros:
            for s in stages:
                adicionar(campo,ausente("Universo hidráulico ausente."),None,"system/hydros.json",
                          entidade="Todas as usinas",estagio=s["id"],periodo=f"{s['data']:%Y-%m}",unidade=unidade)
        for s,ref in zip(stages,fs):
            # Conferir cada entidade antes de apresentar uma única comparação.
            # A evidência guarda IDs/origens, sem listar nomes na entidade.
            grupos={}
            for h in hydros:
                chave=(h["id"],s["id"],campo)
                custo=global_val
                origem=f"penalties.json::hydro.{campo}"
                if isinstance(h.get("penalties"),dict) and h["penalties"].get(campo) is not None:
                    custo=numero(h["penalties"][campo])
                    origem=f"system/hydros.json::penalties.{campo}"
                if chave in overrides:
                    custo=overrides[chave]
                    origem=f"constraints/penalty_overrides_hydro.parquet::{campo}"
                ree=normalizar(h["ree"]) if isinstance(h.get("ree"),str) else None
                f=referencia(campo,s,ree) if ree else ref
                grupos.setdefault((custo,origem,f),[]).append(h)
            if not grupos:
                continue
            valores={custo for custo,_,_ in grupos}
            custo=next(iter(valores)) if len(valores)==1 else None
            motivo=("Custos efetivos distintos entre usinas no mesmo estágio; não há valor único para todas as usinas. Nenhum custo foi escolhido ou calculado por média."
                    if len(valores)>1 else "")
            refs=list(dict.fromkeys(f for _,_,f in grupos))
            f=consenso(refs,"Referências NEWAVE sem correspondência única para todas as usinas no estágio.")
            origens="; ".join(dict.fromkeys(origem for _,origem,_ in grupos))
            detalhes="\n".join(
                f"hydro_ids={','.join(str(h['id']) for h in hs)}; custo={v}; fonte={origem}; referência NEWAVE={rf.valor}"
                for (v,origem,rf),hs in grupos.items())
            adicionar(campo,f,custo,origens,entidade="Todas as usinas",estagio=s["id"],periodo=f"{s['data']:%Y-%m}",
                      unidade=unidade,motivo=motivo,detalhamento_modelo=detalhes)

    # Corte: custo específico por fonte no JSON, com herança do global.
    if ncs_json is not None:
        ncs=_lista(ler_json(ncs_json,"non_controllable_sources.json"),"non_controllable_sources","non_controllable_sources.json")
        for src in ncs:
            especifico=src.get("curtailment_cost") is not None
            c=numero(src["curtailment_cost"]) if especifico else _valor(penalties,"non_controllable_source","curtailment_cost")
            origem="system/non_controllable_sources.json::curtailment_cost" if especifico else "penalties.json::non_controllable_source.curtailment_cost"
            adicionar("curtailment_cost",Fonte(Decimal("0.000344"),"Manual NEWAVE: micropenalidade de corte",Decimal("0.000344")),c,origem,
                      entidade=f"{src['name']} [source_id={src['id']}]")

    genericas=ler_json(generic_constraints_json,"generic_constraints.json") if generic_constraints_json is not None else {"constraints":[]}
    comparar_penalidades_genericas(fontes,genericas,adicionar)

    arquivos={"pmo.dat":pmo_dat,"penalties.json":penalties_json,"system/buses.json":buses_json,"system/hydros.json":hydros_json,"stages.json":stages_json,
              "constraints/penalty_overrides_hydro.parquet":override_hydro_parquet,"constraints/generic_constraints.json":generic_constraints_json,
              "system/non_controllable_sources.json":ncs_json}
    arquivos.update(arquivos_newave or {})
    meta={"versao_newave":fontes.versao,"perfil_manual":"Tabelas NEWAVE individualizado fornecidas, manual pp. 87–89",
          "fator_conversao":f"{FATOR}; convenção NEWAVE arredondada; exclusiva da aba de custos de penalidades", "regra_prod_media_sin":REGRA_PROD_MEDIA,
          "correspondencia_turbmx":{"newave":"Penalidade por violação de turbinamento máximo — TURBMX",
                                    "novo_modelo":"hydro.outflow_violation_above_cost",
                                    "criterio":"Correspondência de custos solicitada pelo usuário; não valida equivalência das restrições físicas."},
          "fontes_sha256":{k:sha256(conteudo(v)).hexdigest() for k,v in arquivos.items() if v is not None}}
    if manifest_json is not None:
        manifesto=ler_json(manifest_json,"conversion_manifest.json")
        # Somente proveniência; não expor o conteúdo completo do caso.
        meta["conversor"]={k:v for k,v in manifesto.items() if k in {"converter_version","version","source_model","bridge_version"}}
    tabela=pd.DataFrame(registros)
    temporalidade=_classificar_temporalidade(tabela,fontes,campos_temporais_modelo)
    meta["comportamento_temporal"]=temporalidade
    tabela["Comportamento temporal"]=tabela.Grupo.map(lambda campo:temporalidade[campo]["aba"])
    tabela["Representação NEWAVE"]=tabela.Grupo.map(lambda campo:temporalidade[campo]["representacao_newave"])
    tabela["Representação Novo Modelo"]=tabela.Grupo.map(lambda campo:temporalidade[campo]["representacao_novo_modelo"])
    tabela["Aplicação Novo Modelo"]=tabela.Grupo.map(lambda campo:
        "Custo único repetido nos estágios, sem alteração" if temporalidade[campo]["replica_custo_unico_novo_modelo"] else "Conforme a fonte declarada")
    # Uma entrada única não ganha dimensão temporal por ter sido usada no loop
    # de comparação. Consolidar apenas linhas integralmente idênticas.
    constantes=tabela["Comportamento temporal"].eq(CONSTANTES_TEMPO)
    tabela.loc[constantes,["Estágio","Período"]]=""
    tabela=tabela.drop_duplicates().reset_index(drop=True)
    return ResultadoValidacao(tabela,meta)


def formatar_tabela(tabela, *, exibir_ids=False):
    saida=tabela.copy()
    if not exibir_ids and "Entidade" in saida:
        # Só apresentação: não alterar identidades usadas para comparar,
        # consolidar ou auditar entidades que possam ter o mesmo nome.
        saida["Entidade"]=saida["Entidade"].map(lambda nome:
            re.sub(r"\s*\[(?:source_id|ncs_id|bus_id|hydro_id|constraint_id)=-?\d+\]", "", str(nome)))
        if "Penalidade" in saida:
            deficit=saida["Penalidade"].eq(GRUPOS["deficit"])
            saida.loc[deficit,"Entidade"]=saida.loc[deficit,"Entidade"].str.replace(
                r"\s*— segmento 1$", "", regex=True)
    if "Estágio" in saida:
        saida["Estágio"]=saida["Estágio"].map(str)
    for c in DECIMAIS:
        if c in saida:
            saida[c]=saida[c].map(lambda v: format(v,"f") if isinstance(v,Decimal) else "" if v is None or pd.isna(v) else str(v))
    return saida


def exportar_csv(tabela):
    if not tabela.empty and tabela["Comportamento temporal"].eq(CONSTANTES_TEMPO).all():
        tabela=tabela.drop(columns=["Estágio","Período"],errors="ignore")
    return formatar_tabela(tabela,exibir_ids=True).to_csv(index=False,sep=";").encode("utf-8-sig")
