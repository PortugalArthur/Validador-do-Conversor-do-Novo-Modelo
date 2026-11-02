"""Orquestra os motores existentes; não contém fórmulas de conversão."""
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from importlib import import_module
import json
import math
from pathlib import Path
from time import perf_counter
from uuid import uuid4

import pandas as pd

from .catalogo import FERRAMENTAS
from .integracao import escopo
from .parametros_validacao import valor_persistido


APROVADA = "Aprovada"
REPROVADA = "Reprovada"
PENDENTE = "Não concluída"
INDISPONIVEL = "Indisponível"
NA = "Não aplicável"
FALHA = "Falha de execução"

PARAMETROS = {
    ("hidraulicas", "aba03"): ("aba03_tol_volume", "aba03_tol_potencia", "aba03_tol_prod", "aba03_tol_perda",
        "aba03_tol_evap", "aba03_tol_volref", "aba03_tol_enchimento", "aba03_tol_vazao_minima"),
    ("hidraulicas", "aba04"): ("aba04_pdtmed_tolerancia",),
    ("hidraulicas", "aba04_entradas"): ("tolerancia", "perfil_confirmado"),
    ("hidraulicas", "aba05"): tuple("aba05_tol_" + g for g in (
        "min_storage_hm3", "max_storage_hm3", "min_turbined_m3s", "max_turbined_m3s",
        "min_outflow_m3s", "water_withdrawal_m3s", "min_generation_mw", "max_generation_mw")),
    ("hidraulicas", "aba06"): ("aba06_tol_abs", "aba06_tol_rel"),
    ("hidraulicas", "aba07"): ("aba7_tolerancia",),
    ("hidraulicas", "aba08"): ("aba8_tol",),
    ("hidraulicas", "aba09_prodt_armazenamento"): ("tolerancia",),
    ("intercambios", "aba01"): ("aba1_tolerancia",),
    ("intercambios", "aba02"): ("aba2_tolerancia",),
    ("intercambios", "aba03"): ("aba3_tolerancia",),
    ("condicoes", "aba01"): ("aba01_volume_tolerancia",),
    ("condicoes", "aba02"): ("aba02_gnl_tolerancia",),
    ("condicoes", "aba03"): ("aba03_tolerancia",),
    ("condicoes", "aba04"): ("aba04_tolerancia",),
    ("risco", "aba02"): ("custos_absoluta", "custos_relativa"),
    **{("carga", f"aba{i:02}"): (chave,) for i, chave in enumerate((
        "load_tolerance", "factor_tolerance", "ncs_tolerance", "ncs_factor_tolerance",
        "net_load_tolerance", "duration_tolerance"), 1)},
    **{("termicas", g): ("tolerancia",) for g in ("minima", "maxima", "custo")},
}


@dataclass(frozen=True)
class Executor:
    id: str
    ferramenta: object
    aba: object
    modo: str = "principal"

    @property
    def nome(self):
        if self.modo == "entradas":
            return "Produtividade de geração — validação do Novo Modelo"
        if self.ferramenta.id == "hidraulicas" and self.aba.id == "aba04":
            return "Produtividade de geração — comparação com pmo.dat"
        return self.aba.titulo.split(". ", 1)[-1]

    @property
    def escopo(self):
        grupo = self.ferramenta.escopo_estado or self.ferramenta.id
        aba = "aba04_entradas" if self.modo == "entradas" else self.aba.id
        if grupo == "hidraulicas" and aba == "aba09":
            aba = "aba09_prodt_armazenamento"
        return grupo, aba


def registro():
    suportados = {"topologia", "hidraulicas", "intercambios", "condicoes", "risco", "penalidades", "carga", "termicas"}
    executores = []
    for ferramenta in FERRAMENTAS:
        if ferramenta.id == "parquet":
            continue
        if ferramenta.id not in suportados:
            raise ValueError("Ferramenta sem executor global: " + ferramenta.titulo)
        for aba in ferramenta.abas:
            base = ferramenta.id + "." + aba.id
            if base == "hidraulicas.aba04":
                executores.append(Executor(base + ".entradas", ferramenta, aba, "entradas"))
            else:
                executores.append(Executor(base, ferramenta, aba))
    return tuple(executores)


def parametros(executor, caso, sessao):
    grupo, aba = executor.escopo
    valores = {}
    for chave in PARAMETROS.get((grupo, aba), ()):
        if chave == "perfil_confirmado":
            valor = sessao.get(f"parametro.modulo.{caso.assinatura}.{grupo}.{aba}.{chave}", False)
            if not isinstance(valor, bool):
                raise ValueError("Confirmação de premissas inválida.")
        else:
            padrao_chave = ("termicas_tolerancia" if grupo == "termicas" else "produtividade_tolerancia") if chave == "tolerancia" else chave
            if grupo == "termicas" and aba == "maxima" and chave == "tolerancia":
                padrao_chave = "termicas_maxima_tolerancia"
            valor = valor_persistido(sessao, caso, grupo, aba, chave, padrao_chave=padrao_chave)
            if isinstance(valor, bool) or not isinstance(valor, (int, float)) or not math.isfinite(valor) or valor < 0:
                raise ValueError("Tolerância inválida: " + chave)
            valor = float(valor)
        valores[chave] = valor
    return valores


def configuracao(caso, sessao, executores=None):
    valores = {}
    for e in registro() if executores is None else executores:
        try:
            valores[e.id] = parametros(e, caso, sessao)
        except (ValueError, TypeError) as exc:
            valores[e.id] = {"erro_parametros": str(exc)}
    return valores


def revisao():
    raiz = Path(__file__).resolve().parent.parent
    resumo = sha256()
    for pasta in (raiz / "app_unificada", raiz / "modulos"):
        for p in sorted(pasta.rglob("*.py")):
            resumo.update(p.relative_to(raiz).as_posix().encode())
            resumo.update(p.read_bytes())
    return resumo.hexdigest()


def assinatura(caso, config):
    dados = (caso.assinatura, revisao(), config)
    return sha256(json.dumps(dados, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def dependencias(executor, caso, config):
    if "erro_parametros" in config:
        return [config["erro_parametros"]]
    grupo, aba = executor.ferramenta.id, executor.aba.id
    if executor.modo == "entradas":
        papeis = ("HIDR.DAT", "CONFHD.DAT", "DGER.DAT", "system/hydros.json", "stages.json", "system/hydro_energy_productivity.parquet")
        faltas = [caso.motivo(p) for p in papeis if caso.obter(p) is None]
        if caso.obter("conversion_manifest.json") is None and not config["perfil_confirmado"]:
            faltas.append("Confirme as premissas na aba 4 para executar sem manifesto.")
        return faltas
    faltas = list(executor.aba.faltantes(caso))
    if grupo == "termicas":
        papeis = ["system/thermals.json", "constraints/thermal_bounds.parquet", "stages.json"]
        if aba == "custo":
            papeis += ["CONFT.DAT", "DGER.DAT"]
        elif aba == "maxima":
            faltas += import_module("modulos.termicas.fontes_geracao_maxima").faltantes(caso)
        faltas += [caso.motivo(p) for p in papeis if caso.obter(p) is None]
    return list(dict.fromkeys(faltas))


def _bytes(caso, papel):
    arquivo = caso.obter(papel)
    return arquivo.conteudo if arquivo is not None else None


def executar_motor(e, caso, p):
    """Apenas preparação e chamada: mesmos motores e argumentos das telas."""
    grupo, aba = e.ferramenta.id, e.aba.id
    b = lambda papel: _bytes(caso, papel)
    m = import_module(e.aba.modulo)
    h, s = "system/hydros.json", "stages.json"
    if grupo == "topologia":
        categoria = {"aba01": "hidreletricas", "aba02": "termicas", "aba03": "subsistemas", "aba04": "interligacoes", "aba05": "agrints"}[aba]
        with escopo(caso, *e.escopo):
            return m.executar_categoria(categoria)
    if grupo == "hidraulicas":
        if e.modo == "entradas":
            fontes = import_module("modulos.hidraulicas.validacao_produtividade_novo_modelo")
            if "conversion_manifest.json" in caso.erros:
                raise ValueError("Manifesto inválido: " + caso.erros["conversion_manifest.json"])
            return fontes.executar_validacao_produtividade_entradas(fontes.fontes_do_caso(caso), b(h), b(s),
                b("system/hydro_energy_productivity.parquet"), manifesto_bytes=b("conversion_manifest.json"),
                tolerancia=p["tolerancia"], perfil_confirmado=p["perfil_confirmado"])
        if aba == "aba01":
            return m.validar_usinas(b("pmo.dat"), b(h))
        if aba == "aba02":
            return m.validar_cascatas(b("pmo.dat"), b(h))
        if aba == "aba03":
            nomes = ("volume_hm3", "potencia_mw", "produtividade", "perda_cfmed", "evaporacao_mm", "volref_hm3", "vazao_enchimento_m3s", "vazao_minima_m3s")
            tols = {nome: p[chave] for nome, chave in zip(nomes, PARAMETROS[("hidraulicas", "aba03")])}
            return m.validar_parametros(b("pmo.dat"), b(h), b("VOLREF_SAZ.DAT"), tols,
                hidr_bytes=b("HIDR.DAT"), modif_bytes=b("MODIF.DAT"), dger_bytes=b("DGER.DAT"),
                modif_nao_utilizado="MODIF.DAT" in caso.mapa and not caso.mapa["MODIF.DAT"].strip(),
                erros_fontes_vazao={n: caso.erros[n] for n in ("HIDR.DAT", "MODIF.DAT", "DGER.DAT", "ARQUIVOS.DAT") if n in caso.erros})
        if aba == "aba04":
            return m.executar_comparacao(b("pmo.dat"), b("system/hydro_energy_productivity.parquet"), b(h), p["aba04_pdtmed_tolerancia"])
        if aba == "aba05":
            dados = {a.name: a.getvalue() for a in caso.arquivos_newave(("DGER.DAT", "CONFHD.DAT", "HIDR.DAT", "MODIF.DAT", "EXPH.DAT", "GHMIN.DAT", "DSVAGUA.DAT", "VOLREF_SAZ.DAT"))}
            erros = {n: caso.erros[n] for n in ("MODIF.DAT", "EXPH.DAT", "ARQUIVOS.DAT") if n in caso.erros}
            for n in ("MODIF.DAT", "EXPH.DAT"):
                if caso.mapa.get(n) and caso.obter(n) is None:
                    erros[n] = caso.motivo(n)
            return m.validar_aba_05(dados, b(h), b("constraints/hydro_bounds.parquet"),
                {k.removeprefix("aba05_tol_"): v for k, v in p.items()}, fontes_potencia={
                    "modif_nao_utilizado": "MODIF.DAT" in caso.mapa and not caso.mapa["MODIF.DAT"].strip(), "erros_fontes": erros})
        if aba == "aba06":
            dados = {a.name: a.getvalue() for a in caso.arquivos_newave(("CONFHD.DAT", "HIDR.DAT", "MODIF.DAT", "EXPH.DAT"))}
            dados = m.complementar_fontes_aba06(caso, dados)
            return m.executar_validacao(dados, {h: b(h), "system/hydro_geometry.parquet": b("system/hydro_geometry.parquet")},
                tolerancia_absoluta=p["aba06_tol_abs"], tolerancia_relativa=p["aba06_tol_rel"])
        if aba == "aba07":
            return m.executar_validacao(b("polinjus.csv"), b("system/tailrace_curves.parquet"), b("HIDR.DAT"), b(h), p["aba7_tolerancia"], pmo=b("pmo.dat"))
        if aba == "aba08":
            return m.executar_validacao(b("fpha_eco.csv"), b("system/hydro_production_models.json"), b(h), b("pmo.dat"), b("DGER.DAT"), b(s), tolerancia=p["aba8_tol"])
        if aba == "aba09":
            motor = import_module("modulos.hidraulicas.comparacao_prodt_armazenamento")
            return motor.executar_comparacao(*(b(n) for n in motor.ALVOS), tolerancia=p["tolerancia"])
    if grupo == "intercambios":
        if aba == "aba01":
            return m.validar_intercambios(*(b(n) for n in ("pmo.dat", "system/buses.json", "system/lines.json", "constraints/line_bounds.parquet")), tolerancia_mw=p["aba1_tolerancia"])
        if aba == "aba02":
            return m.validar_agrints(*(b(n) for n in ("pmo.dat", "system/buses.json", "system/lines.json", "constraints/generic_constraints.json", "constraints/generic_constraint_bounds.parquet")), tolerancia_mw=p["aba2_tolerancia"])
        return m.validar_restricoes_eletricas(*(b(n) for n in ("pmo.dat", h, "system/lines.json", "constraints/generic_constraints.json", "constraints/generic_constraint_bounds.parquet")), tolerancia_mw=p["aba3_tolerancia"])
    if grupo == "condicoes":
        if aba == "aba01":
            return m.validar_volumes_iniciais(b("pmo.dat"), b("initial_conditions.json"), b(h), p["aba01_volume_tolerancia"])
        if aba == "aba02":
            return m.validar_despacho_antecipado(b("pmo.dat"), b("initial_conditions.json"), b("system/thermals.json"), p["aba02_gnl_tolerancia"])
        if aba == "aba03":
            return m.validar_vazoes_passadas(b("VAZPAST.DAT"), b("pmo.dat"), b("initial_conditions.json"), b(h), p["aba03_tolerancia"])
        return m.validar_historico_vazoes(*(b(n) for n in ("VAZOES.DAT", "POSTOS.DAT", "DGER.DAT", "pmo.dat", h, "scenarios/inflow_history.parquet")), tolerancia_m3s=p["aba04_tolerancia"])
    if grupo == "risco":
        return m.validar_cvar(b("pmo.dat"), b(s))
    if grupo == "penalidades":
        erros = [f"{n}: {caso.erros[n]}" for n in m.PAPEIS if n in caso.erros]
        if erros:
            raise ValueError("; ".join(erros))
        return m.validar_penalidades(*(b(n) for n in ("pmo.dat", "penalties.json", "system/buses.json", h, s, "constraints/penalty_overrides_hydro.parquet")),
            generic_constraints_json=b("constraints/generic_constraints.json"), tolerancia_absoluta=p["custos_absoluta"], tolerancia_relativa=p["custos_relativa"],
            arquivos_newave={n: b(n) for n in ("SISTEMA.DAT", "PENALID.DAT", "CURVA.DAT", "REE.DAT") if b(n) is not None},
            ncs_json=b("system/non_controllable_sources.json"), manifest_json=b("conversion_manifest.json"))
    if grupo == "carga":
        tol = next(iter(p.values()))
        if aba == "aba01":
            sistema, adicional, carga = m._load_pmo_sources(b("pmo.dat"), b("scenarios/load_seasonal_stats.parquet"))
            return m.build_comparison(sistema, adicional, carga, m.infer_bus_mapping(sistema, carga), tol)
        if aba == "aba02":
            return m.build_factor_comparison(*m._load_factor_sources(*(b(n) for n in ("SISTEMA.DAT", "PATAMAR.DAT", "scenarios/load_factors.json"))), tolerance=tol)
        if aba == "aba03":
            return m.build_non_controllable_comparison(*m._load_non_controllable_sources(*(b(n) for n in ("SISTEMA.DAT", "system/non_controllable_sources.json", "scenarios/non_controllable_stats.parquet"))), tolerance_mw=tol)
        if aba == "aba04":
            return m.build_non_controllable_factor_comparison(*m._load_non_controllable_factor_sources(*(b(n) for n in ("SISTEMA.DAT", "PATAMAR.DAT", "scenarios/non_controllable_factors.json"))), tolerance=tol)
        if aba == "aba05":
            return m.build_net_load_comparison(*m._load_net_load_sources(*(b(n) for n in ("pmo.dat", "system/buses.json", "scenarios/load_seasonal_stats.parquet", "scenarios/load_factors.json", "system/non_controllable_sources.json", "scenarios/non_controllable_stats.parquet", "scenarios/non_controllable_factors.json"))), tolerance_mw=tol)
        return m.build_block_duration_comparison(*m._load_block_duration_sources(b("PATAMAR.DAT"), b(s)), tolerance=tol)
    if grupo == "termicas":
        motor = import_module("modulos.termicas.comparador")
        if aba == "custo":
            dados = import_module("modulos.termicas.fontes_clast").carregar_custo(caso)
        elif aba == "maxima":
            dados = import_module("modulos.termicas.fontes_geracao_maxima").carregar_maxima(caso)
        else:
            dados = m._render_carregar_termicas(caso, True, True)
        return motor.validar(dados, aba, p["tolerancia"])
    raise ValueError("Executor não implementado: " + e.id)


def _veredito_nativo(valor):
    base = valor.split(" — ", 1)[0]
    return {"Aprovada": APROVADA, "Aprovado": APROVADA, "Reprovada": REPROVADA,
            "Reprovado": REPROVADA, "Não aplicável": NA, "Indisponível": INDISPONIVEL,
            "Inconclusiva": PENDENTE, "Não concluído": PENDENTE}.get(base, PENDENTE), valor


def resumir(e, r):
    grupo, aba = e.ferramenta.id, e.aba.id
    if grupo == "topologia":
        return _veredito_nativo(r.veredito)
    if grupo == "hidraulicas":
        if e.modo == "entradas" or aba == "aba09":
            return _veredito_nativo(r.conclusao)
        if aba in ("aba05", "aba06"):
            return _veredito_nativo(r.veredito)
        if aba == "aba04":
            df = r.comparacao
            if df.resultado.eq("Divergente").any():
                return REPROVADA, "Há divergências numéricas."
            numericos = df.resultado.isin(["Coincidente", "Divergente"])
            excluidos = df.resultado.eq("Não comparável — exclusão justificada") & ~df.problema_estrutural
            if not numericos.any() or (~(numericos | excluidos)).any():
                return PENDENTE, "Comparação sem pares suficientes ou com pendências de cobertura."
            return APROVADA, "Comparações numéricas concluídas."
        if aba == "aba03" and r.aprovada and not r.vazao_minima_validada:
            return PENDENTE, "Vazão mínima cadastral não integralmente verificada."
        if aba == "aba01" and r.aprovada and not r.total_esperado:
            return PENDENTE, "Nenhuma usina hidráulica esperada para comparação."
        if aba == "aba02" and r.aprovada and r.comparacao.empty:
            return PENDENTE, "Nenhuma ligação hidráulica comparada."
        if aba == "aba07":
            if not r.total_segmentos_comparados:
                return PENDENTE, "Nenhum segmento de jusante comparado."
            return (APROVADA if r.aprovada else REPROVADA), "Conforme a conclusão dos polinômios."
        return (APROVADA if r.aprovada else REPROVADA), "Conforme o resultado integral da aba."
    if grupo == "carga":
        if r.detail.empty:
            return PENDENTE, "Nenhuma comparação produzida."
        if aba == "aba04":
            # A aba individual também aceita o ajuste mínimo já identificado
            # pelo próprio motor (fator NEWAVE zero representado como positivo).
            aprovados = r.detail.resultado.str.startswith("OK", na=False)
            return (APROVADA if aprovados.all() else REPROVADA), "Conforme o mesmo critério da aba individual de fatores da geração não controlada."
        return (APROVADA if r.detail.resultado.eq("OK").all() else REPROVADA), "Conforme a tabela integral de comparação."
    if grupo == "termicas":
        if r.tabela.empty:
            return PENDENTE, "Nenhuma comparação térmica produzida."
        return (APROVADA if r.aprovado() else REPROVADA), "Inclui estudo e pós-estudo."
    if grupo == "intercambios" and aba == "aba01":
        if not r.total and (r.pos_estudo is None or not r.pos_estudo.aplicavel):
            return PENDENTE, "Nenhuma capacidade comparada."
        return (APROVADA if r.aprovada_integral else REPROVADA), "Inclui estudo e pós-estudo."
    if grupo == "intercambios" and aba == "aba02" and r.aprovada and not (r.total_composicoes or r.total_limites):
        return PENDENTE, "Nenhuma composição ou limite de AGRINT comparado."
    if grupo == "intercambios" and aba == "aba03" and r.aprovada and not r.total_restricoes:
        return PENDENTE, "Nenhuma restrição elétrica comparada."
    if grupo == "risco" and not r.total:
        return PENDENTE, "Nenhum parâmetro CVaR comparado."
    if grupo == "penalidades" and not r.total:
        return PENDENTE, "Nenhum custo comparado."
    return (APROVADA if r.aprovada else REPROVADA), "Conforme o resultado integral da aba."


def executar_lote(caso, config, progresso=None, executores=None):
    executores = tuple(registro() if executores is None else executores)
    config = deepcopy(config)
    resultado = {"id": uuid4().hex, "assinatura": assinatura(caso, config), "configuracao": config,
                 "estado": "Em execução", "inicio": datetime.now(timezone.utc).isoformat(), "resultados": []}
    for i, e in enumerate(executores):
        if progresso:
            progresso(i, len(executores), e.nome)
        inicio = perf_counter()
        try:
            faltas = dependencias(e, caso, config[e.id])
            if faltas:
                conclusao, motivo = INDISPONIVEL, "; ".join(faltas)
            else:
                nativo = executar_motor(e, caso, config[e.id])
                conclusao, motivo = resumir(e, nativo)
                del nativo
        except Exception as exc:
            conclusao, motivo = FALHA, f"{type(exc).__name__}: {exc}"
        resultado["resultados"].append(dict(id=e.id, validacao=e.nome, menu=e.ferramenta.titulo,
            aba=e.aba.titulo, conclusao=conclusao, motivo=motivo, segundos=perf_counter()-inicio))
    resultado.update(estado="Concluída", termino=datetime.now(timezone.utc).isoformat())
    if progresso:
        progresso(len(executores), len(executores), "Validações concluídas")
    return resultado


def tabela_reprovadas(resultado):
    return pd.DataFrame([{"Validação": r["validacao"], "Menu": r["menu"], "Aba": r["aba"]}
                         for r in resultado["resultados"] if r["conclusao"] == REPROVADA], columns=["Validação", "Menu", "Aba"])


def mostrar_resumo(caso, *, entradas_pendentes=False):
    from .apresentacao import st
    sessao = st.session_state
    st.subheader("Validação completa")
    config = configuracao(caso, sessao) if caso else {}
    sig = assinatura(caso, config) if caso else None
    clicou = st.button("Executar todas as validações disponíveis", key="executar_todas_validacoes",
                       type="primary", disabled=caso is None or entradas_pendentes)
    if entradas_pendentes:
        st.caption("Prepare os novos dados antes de executar as validações.")
        return
    if clicou:
        sessao["lote_validacoes"] = {"estado": "Em execução", "assinatura": sig}
        barra = st.progress(0., text="Preparando as validações...")
        def progresso(i, total, nome):
            barra.progress(i / total if total else 1., text=f"{i}/{total} · {nome}")
        sessao["lote_validacoes"] = executar_lote(caso, config, progresso)
    resultado = sessao.get("lote_validacoes")
    if not resultado or caso is None:
        return
    if resultado["assinatura"] != sig:
        st.write("Os dados ou parâmetros mudaram. Execute novamente para atualizar o resumo.")
        return
    if resultado["estado"] != "Concluída":
        st.write("A execução anterior não foi concluída. Execute novamente.")
        return
    registros = resultado["resultados"]
    aprovadas = sum(r["conclusao"] == APROVADA for r in registros)
    reprovadas = sum(r["conclusao"] == REPROVADA for r in registros)
    a, b = st.columns(2)
    a.metric("Validações aprovadas", aprovadas)
    b.metric("Validações reprovadas", reprovadas)
    pendencias = [r for r in registros if r["conclusao"] not in (APROVADA, REPROVADA)]
    st.caption(f"{len(registros)} validações verificadas · {len(pendencias)} não executadas, não aplicáveis ou sem conclusão.")
    if reprovadas:
        st.dataframe(tabela_reprovadas(resultado), hide_index=True, width="stretch",
                     column_order=["Validação", "Menu", "Aba"])
    elif aprovadas:
        st.write("Nenhuma validação concluída foi reprovada.")
    if pendencias:
        with st.expander("Validações não concluídas e motivos"):
            st.dataframe(pd.DataFrame([{"Validação": r["validacao"], "Menu": r["menu"], "Aba": r["aba"],
                "Situação": r["conclusao"], "Motivo": r["motivo"]} for r in pendencias]), hide_index=True, width="stretch")
    with st.expander("Parâmetros utilizados na execução"):
        st.dataframe(pd.DataFrame([{"Validação": e.nome, "Parâmetro": k, "Valor": str(v)}
            for e in registro() for k, v in resultado["configuracao"][e.id].items()]), hide_index=True, width="stretch")
