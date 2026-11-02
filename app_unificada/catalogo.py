"""Dependências declarativas; disponibilidade não representa veredito numérico."""
from dataclasses import dataclass
import re


@dataclass(frozen=True)
class Aba:
    id: str
    titulo: str
    modulo: str
    funcao: str = "mostrar_aba"
    necessarios: tuple[str, ...] = ()
    opcionais: tuple[str, ...] = ()

    def faltantes(self, caso):
        faltantes = []
        for p in self.necessarios:
            if caso.obter(p) is not None:
                continue
            # Disponibilidade, não validação: um JSON condicional pode não ser
            # emitido quando o PMO declara explicitamente AGRINT desativado.
            if self.modulo == "modulos.topologia.interface" and self.funcao == "mostrar_agrints" and p in {"constraints/generic_constraints.json", "system/buses.json", "system/lines.json"}:
                texto = caso.pmo.conteudo
                flags = re.findall(rb"CONSIDERA AGRUPAMENTO DE INTERCAMBIOS\s+(SIM|NAO)", texto)
                secao = re.search(rb"AGRUPAMENTOS DE INTERCAMBIOS(.*?)(?:LIMITES DOS AGRUPAMENTOS|$)", texto, re.S)
                tem_grupo = secao is not None and re.search(rb"^\|\s*\d+\s*\|", secao[1], re.M) is not None
                if flags and set(flags) == {b"NAO"} and not tem_grupo and (p != "constraints/generic_constraints.json" or p not in caso.erros):
                    continue
            faltantes.append(caso.motivo(p))
        return faltantes


@dataclass(frozen=True)
class Ferramenta:
    id: str
    titulo: str
    descricao: str
    abas: tuple[Aba, ...]
    escopo_estado: str | None = None


P = "pmo.dat"
H = "system/hydros.json"
B = "system/buses.json"
L = "system/lines.json"
S = "stages.json"
G = "constraints/generic_constraints.json"
GB = "constraints/generic_constraint_bounds.parquet"
LS = "scenarios/load_seasonal_stats.parquet"
LF = "scenarios/load_factors.json"
NS = "system/non_controllable_sources.json"
NST = "scenarios/non_controllable_stats.parquet"
NF = "scenarios/non_controllable_factors.json"
TH = "system/thermals.json"
TB = "constraints/thermal_bounds.parquet"


def a(grupo, numero, titulo, arquivo, deps, opcionais=(), funcao="mostrar_aba"):
    return Aba(f"aba{numero:02}", f"{numero}. {titulo}", f"modulos.{grupo}.{arquivo}", funcao, tuple(deps), tuple(opcionais))


FERRAMENTAS = (
    Ferramenta("topologia", "Topologia", "Existência e identificação de usinas, subsistemas, interligações diretas e AGRINTs.", (
        a("topologia", 1, "Hidrelétricas", "interface", (P, H), ("CONFHD.DAT", "EXPH.DAT", "HIDR.DAT"), funcao="mostrar_hidreletricas"),
        a("topologia", 2, "Termelétricas", "interface", (P, TH), ("CONFT.DAT",), funcao="mostrar_termicas"),
        a("topologia", 3, "Subsistemas", "interface", (P, B), ("SISTEMA.DAT",), funcao="mostrar_subsistemas"),
        a("topologia", 4, "Interligações diretas", "interface", (P, B, L), ("SISTEMA.DAT",), funcao="mostrar_interligacoes"),
        a("topologia", 5, "AGRINTs", "interface", (P, G, B, L), ("AGRINT.DAT", "DGER.DAT"), funcao="mostrar_agrints"),
    )),
    Ferramenta("hidraulicas", "Hidráulicas", "Cadastro, cascatas, produtividade, limites, geometria e FPHA.", (
        a("hidraulicas", 1, "Presença e identificação das usinas", "aba_01_usinas_hidraulicas", (P, H)),
        a("hidraulicas", 2, "Formação das cascatas hidráulicas", "aba_02_cascatas_hidraulicas", (P, H)),
        a("hidraulicas", 3, "Parâmetros hidráulicos", "aba_03_parametros_hidraulicos", (P, H), ("VOLREF_SAZ.DAT", "HIDR.DAT", "MODIF.DAT", "DGER.DAT")),
        a("hidraulicas", 4, "Validação da produtividade NEWAVE × Novo Modelo", "aba_04_produtividade_hidraulica", (P, H, "system/hydro_energy_productivity.parquet"),
          ("HIDR.DAT", "CONFHD.DAT", "DGER.DAT", "MODIF.DAT", "VOLREF_SAZ.DAT", "EXPH.DAT", S, "conversion_manifest.json")),
        a("hidraulicas", 5, "Alterações por estágio", "aba_05_alteracoes", ("DGER.DAT", "CONFHD.DAT", "HIDR.DAT", H, "constraints/hydro_bounds.parquet"), ("MODIF.DAT", "EXPH.DAT", "GHMIN.DAT", "DSVAGUA.DAT", "VOLREF_SAZ.DAT")),
        a("hidraulicas", 6, "Geometria hidráulica", "aba_06_geometria_hidraulica", ("HIDR.DAT", "CONFHD.DAT", "MODIF.DAT", H, "system/hydro_geometry.parquet"), ("EXPH.DAT",)),
        a("hidraulicas", 7, "Polinômios de jusante", "aba_07_polinomios_jusante", (P, "polinjus.csv", "HIDR.DAT", H, "system/tailrace_curves.parquet")),
        a("hidraulicas", 8, "FPHA e janela de ajuste", "aba_08_fpha", (P, "fpha_eco.csv", "DGER.DAT", H, S, "system/hydro_production_models.json")),
        a("hidraulicas", 9, "Produtividade própria — PRODT", "aba_09_produtividade_acumulada", (P, H, S, "system/hydro_energy_productivity.parquet")),
    )),
    Ferramenta("intercambios", "Intercâmbios", "Intercâmbios, agrupamentos AGRINT e restrições elétricas.", (
        a("intercambios", 1, "Intercâmbios entre subsistemas", "aba_01_intercambios_subsistemas", (P, B, L, "constraints/line_bounds.parquet")),
        a("intercambios", 2, "Agrupamentos AGRINT", "aba_02_agrints", (P, B, L, G, GB)),
        a("intercambios", 3, "Restrições elétricas", "aba_03_restricoes_eletricas", (P, H, L, G, GB)),
    )),
    Ferramenta("condicoes", "Condições iniciais e vazões", "Reservatórios, despacho GNL, vazões passadas e histórico.", (
        a("condicoes", 1, "Volume inicial dos reservatórios", "aba_01_volume_inicial", (P, H, "initial_conditions.json")),
        a("condicoes", 2, "Despacho antecipado das usinas a GNL", "aba_02_despacho_antecipado_gnl", (P, TH, "initial_conditions.json")),
        a("condicoes", 3, "Vazões passadas", "aba_03_vazoes_passadas", (P, H, "initial_conditions.json", "VAZPAST.DAT")),
        a("condicoes", 4, "Histórico de vazões", "aba_04_historico_vazoes", (P, H, "VAZOES.DAT", "POSTOS.DAT", "DGER.DAT", "scenarios/inflow_history.parquet")),
    )),
    Ferramenta("risco", "Mecanismos de aversão ao risco", "Parâmetros CVaR.", (
        a("risco", 1, "Parâmetros CVaR — Alpha e Lambda", "aba_01_cvar", (P, S)),
    )),
    # Mantém o escopo antigo para conservar resultados, tolerâncias e filtros das sessões.
    Ferramenta("penalidades", "Custos das penalidades", "Comparação dos custos, tolerâncias e metodologia de cálculo.", (
        Aba("aba02", "Custos das penalidades", "modulos.risco.aba_02_penalidades_slack",
            necessarios=(S, H, B, "penalties.json"),
            opcionais=(P, "constraints/penalty_overrides_hydro.parquet", G, NS, "SISTEMA.DAT", "PENALID.DAT", "CURVA.DAT", "REE.DAT", "conversion_manifest.json")),
    ), escopo_estado="risco"),
    Ferramenta("carga", "Carga e Geração Não Simulada", "Carga bruta, fatores, geração não simulada e patamares.", (
        a("carga", 1, "Formação da carga bruta", "valida_CNSP", (P, LS), funcao="_render_load_validation"),
        a("carga", 2, "Fatores por patamar", "valida_CNSP", ("SISTEMA.DAT", "PATAMAR.DAT", LF), funcao="_render_factor_validation"),
        a("carga", 3, "Geração não controlada", "valida_CNSP", ("SISTEMA.DAT", NS, NST), funcao="_render_non_controllable_validation"),
        a("carga", 4, "Fatores da geração não controlada", "valida_CNSP", ("SISTEMA.DAT", "PATAMAR.DAT", NF), funcao="_render_non_controllable_factor_validation"),
        a("carga", 5, "Carga líquida por patamar", "valida_CNSP", (P, B, LS, LF, NS, NST, NF), funcao="_render_net_load_validation"),
        a("carga", 6, "Duração dos patamares", "valida_CNSP", ("PATAMAR.DAT", S), funcao="_render_block_duration_validation"),
    )),
    Ferramenta("termicas", "Térmicas", "Geração mínima, geração máxima e custo de geração, incluindo pós-estudo.", (
        # Fontes principais habilitam as subabas; a interface verifica as demais dependências.
        Aba("minima", "1. Geração térmica mínima", "modulos.termicas.validador_CB_NW", "renderizar_termicas", (P,), (TH, TB, S)),
        Aba("maxima", "2. Geração térmica máxima", "modulos.termicas.validador_CB_NW", "renderizar_termicas", ("DGER.DAT", "CONFT.DAT", "TERM.DAT"), ("EXPT.DAT", "MANUTT.DAT", P, TH, TB, S)),
        Aba("custo", "3. Custo de geração", "modulos.termicas.validador_CB_NW", "renderizar_termicas", ("CLAST.DAT",), ("CONFT.DAT", "DGER.DAT", TH, TB, S)),
    )),
    Ferramenta("parquet", "Visualizador de parquet", "Consulta dos arquivos convertidos, sem edição.", ()),
)
POR_ID = {f.id: f for f in FERRAMENTAS}


def disponibilidade(ferramenta, caso):
    if ferramenta.id == "parquet":
        return (1 if caso.parquets else 0), 1
    return sum(not a.faltantes(caso) for a in ferramenta.abas), len(ferramenta.abas)


def papeis_utilizados():
    return {p for f in FERRAMENTAS for a in f.abas for p in (*a.necessarios, *a.opcionais)}
