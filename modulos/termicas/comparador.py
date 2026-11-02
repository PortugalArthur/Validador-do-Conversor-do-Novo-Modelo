"""Comparação por grandeza, preservando a montagem efetiva térmica existente."""
from dataclasses import dataclass
from io import BytesIO
from numbers import Real

import pandas as pd

from .pos_estudo import limites_estudo, numero, selecionar_referencia
from .validador_CB_NW import montar_cobre_termicas, normalizar_nome_usina, MESES


APROVADO = "Teste aprovado"
REPROVADO = "Teste reprovado"


@dataclass(frozen=True)
class Grandeza:
    titulo: str
    pmo: str
    coluna: str
    campo: str
    unidade: str
    secao: str


GRANDEZAS = {
    "minima": Grandeza("Geração térmica mínima", "Ger. Mínima", "Ger. mínima (MW)",
                       "min_generation_mw", "MW", "GERACAO TERMICA MINIMA POR USINA"),
    "maxima": Grandeza("Geração térmica máxima", "Ger. Máxima", "Ger. máxima (MW)",
                       "max_generation_mw", "MW", "GERACAO TERMICA MAXIMA POR USINA"),
    "custo": Grandeza("Custo de geração", "CVU", "CVU efetivo", "cost_per_mwh",
                      "R$/MWh", "CUSTO DAS CLASSES TERMICAS"),
}
COLUNAS_TELA = ["Usina", "Estágio", "Período", "Horizonte", "Unidade", "Valor de referência",
                "Valor Novo Modelo", "Diferença", "Erro absoluto", "Tolerância", "Resultado", "Motivo"]


@dataclass
class ResultadoTermicas:
    tabela: pd.DataFrame
    inconsistencias: pd.DataFrame
    calendario: pd.DataFrame
    dezembro: pd.Timestamp
    grandeza: str
    tolerancia: float
    fonte_referencia: str = "PMO"

    def aprovado(self, horizonte=None):
        tabela = self.tabela
        erros = self.inconsistencias
        if horizonte:
            tabela = tabela[tabela.Horizonte.eq(horizonte)]
            erros = erros[erros.Horizonte.isin([horizonte, "Todos"])]
        return bool(len(tabela) and tabela.Resultado.eq(APROVADO).all() and erros.empty)


def inteiro(valor):
    return (isinstance(valor, Real) and not isinstance(valor, bool) and
            numero(valor) is not None and float(valor).is_integer() and valor >= 0)


def mes(valor):
    try:
        data = pd.Timestamp(valor)
        if pd.isna(data):
            return pd.NaT
        return data.tz_localize(None).to_period("M").to_timestamp()
    except (TypeError, ValueError, OverflowError):
        return pd.NaT


def indexar(tabela, campos):
    indice = {}
    for registro in tabela.to_dict("records"):
        indice.setdefault(tuple(registro[c] for c in campos), []).append(registro)
    return indice


def validar(dados, grandeza, tolerancia=0.0):
    """Gera a grade esperada; ausências nunca desaparecem por inner merge."""
    spec = GRANDEZAS[grandeza]
    tol = numero(tolerancia)
    if tol is None or tol < 0:
        raise ValueError("Tolerância absoluta inválida.")
    fonte = dados.get("fonte_referencia", "PMO")
    if fonte not in {"PMO", "CLAST.DAT", "Entradas NEWAVE"}:
        raise ValueError("Origem de referência térmica não reconhecida.")
    clast = fonte == "CLAST.DAT"
    entradas = fonte == "Entradas NEWAVE"
    externa = clast or entradas
    arquivo_ref = "Entradas NEWAVE" if entradas else ("CLAST.DAT" if clast else "pmo.dat")
    inicio, dezembro = limites_estudo(dados["horizonte_referencia"] if externa else dados["horizonte_pmo"])
    erros = []
    problemas_fonte = dados.get("inconsistencias_referencia")
    if problemas_fonte is not None:
        erros.extend(problemas_fonte.to_dict("records"))

    def problema(fonte, motivo, horizonte="Todos"):
        erros.append({"Fonte": fonte, "Motivo": motivo, "Horizonte": horizonte})

    cadastro = dados["df_thermals"].copy().reindex(columns=[
        "thermal_id", "Usina", "CVU cadastro", "bus_id", "Ger. mínima cadastro (MW)",
        "Ger. máxima cadastro (MW)", "Data início operação", "entry_stage_id", "exit_stage_id"])
    referencia_fonte = dados["df_referencia"] if externa else dados["df_pmo"]
    ref = referencia_fonte.copy()
    calendario = dados["df_stages"].copy().reindex(columns=["stage_id", "Data"])
    bounds = dados["df_bounds"].copy().reindex(columns=[
        "thermal_id", "stage_id", "min_generation_mw", "max_generation_mw", "cost_per_mwh"])
    cadastro["chave"] = cadastro.Usina.map(normalizar_nome_usina)
    ref["chave"] = ref.Usina.map(normalizar_nome_usina)
    ref["Data"] = ref.Data.map(mes)
    if any(pd.notna(v) and pd.Timestamp(v).day != 1 for v in calendario.Data):
        problema("stages.json", "Estágio mensal com data de início diferente do primeiro dia do mês.")
    calendario["Data"] = pd.to_datetime(calendario.Data.map(mes))
    if ref.Data.isna().any():
        problema(arquivo_ref, "Data inválida nas tabelas térmicas.")
    if ref.empty or ref.Data.max().year != dezembro.year:
        problema(arquivo_ref, "Último ano das tabelas térmicas incompatível com o horizonte declarado.")
    if ((ref.Data < inicio) | (ref.Data > dezembro)).any():
        problema(arquivo_ref, "Tabela térmica fora do horizonte de estudo declarado.")
    invalido = ~calendario.stage_id.map(inteiro) | calendario.Data.isna()
    if invalido.any() or calendario.empty:
        problema("stages.json", "Calendário vazio ou com ID/data de estágio inválidos.")
    ids_cal_duplicados = set(calendario.loc[calendario.stage_id.duplicated(keep=False), "stage_id"])
    if ids_cal_duplicados or calendario.Data.duplicated(keep=False).any():
        problema("stages.json", "IDs ou competências de estágio duplicados.")
    calendario = calendario.loc[~invalido].copy()
    if (calendario.Data < inicio).any():
        problema("stages.json", "Existem estágios anteriores ao início do estudo.")
    if len(calendario):
        esperados = pd.date_range(inicio, max(dezembro, calendario.Data.max()), freq="MS")
        ausentes = esperados.difference(pd.DatetimeIndex(calendario.Data))
        for data in ausentes:
            problema("stages.json", "Competência sem estágio: " + data.strftime("%Y-%m"),
                     "Pós-estudo" if data > dezembro else "Estudo")

    ids_validos = cadastro.thermal_id.map(inteiro)
    if (~ids_validos | cadastro.chave.eq("")).any():
        problema("system/thermals.json", "Cadastro com ID ou nome inválido.")
    duplicados = set(cadastro.loc[cadastro.thermal_id.duplicated(keep=False), "thermal_id"])
    for ident in duplicados:
        problema("system/thermals.json", f"thermal_id duplicado: {ident}.")
    if ref.chave.eq("").any():
        problema(arquivo_ref, "Nome de usina ausente na referência.")
    ids = set(cadastro.loc[ids_validos, "thermal_id"])
    estagios = set(calendario.stage_id)
    for ident in set(bounds.thermal_id) - ids:
        problema("thermal_bounds.parquet", f"ID térmico sem cadastro válido: {ident}.")
    for ident in set(bounds.stage_id) - estagios:
        problema("thermal_bounds.parquet", f"Estágio sem calendário válido: {ident}.")

    # Reutiliza o resolvedor existente; não acrescenta fallback para limites.
    calendario_montagem = calendario.drop_duplicates("stage_id", keep=False)
    base = montar_cobre_termicas(cadastro, bounds, calendario_montagem)
    indice_modelo = indexar(base, ("thermal_id", "stage_id"))
    indice_raw = indexar(bounds, ("thermal_id", "stage_id"))
    indice_cal = indexar(calendario, ("Data",))
    ref_selecionada = ref[ref["Variável"].eq(spec.pmo)]
    indice_ref = indexar(ref_selecionada, ("chave", "Data"))
    referencias = {chave_data: selecionar_referencia([r["Valor"] for r in registros],
                                                    dezembro=chave_data[1] == dezembro, fonte=fonte)
                   for chave_data, registros in indice_ref.items()}
    for chave_data, registros in indice_ref.items():
        motivos_fonte = list(dict.fromkeys(r.get("Motivo referência", "") for r in registros
                                          if r.get("Motivo referência", "")))
        if motivos_fonte:
            # Na reconstrução, a capacidade física pode estar disponível mesmo
            # quando GTMIN é incompatível. Exibi-la não elimina a inconsistência.
            referencias[chave_data] = (referencias[chave_data][0] if entradas else None, " ".join(motivos_fonte))
    indice_cad = {chave: grupo for chave, grupo in cadastro.groupby("chave")}
    indice_nomes_ref = {chave: grupo for chave, grupo in ref_selecionada.groupby("chave")}
    nomes_todas_grandezas = {chave: grupo for chave, grupo in ref.groupby("chave")}
    datas = sorted(set(pd.date_range(inicio, dezembro, freq="MS")) |
                   set(calendario.loc[calendario.Data > dezembro, "Data"]))
    linhas = []
    vazio = pd.DataFrame(columns=ref.columns)
    extras = dados.get("colunas_auditoria_referencia", [])
    for chave in sorted((set(cadastro.chave) | set(ref.chave)) - {""}):
        cad = indice_cad.get(chave, cadastro.iloc[:0])
        refs = indice_nomes_ref.get(chave, vazio)
        nomes_ref = refs[["Numero NEWAVE", "Usina"]].drop_duplicates()
        ambiguo = len(cad) > 1 or len(nomes_ref) > 1
        if len(cad) == 1 and cad.iloc[0].thermal_id in duplicados:
            ambiguo = True
        ident = cad.iloc[0].thermal_id if len(cad) == 1 else None
        codigo = nomes_ref.iloc[0]["Numero NEWAVE"] if len(nomes_ref) == 1 else None
        nome = (str(cad.iloc[0].Usina) if len(cad) else
                str(nomes_todas_grandezas[chave].iloc[0].Usina))
        for data in datas:
            pos = data > dezembro
            ref_data = dezembro if pos else data
            motivos = []
            cal = indice_cal.get((data,), [])
            estagio = cal[0]["stage_id"] if len(cal) == 1 else None
            if len(cal) != 1 or estagio in ids_cal_duplicados:
                estagio = None
                motivos.append("Estágio ausente ou ambíguo no calendário.")
            referencia, motivo = referencias.get((chave, ref_data), (
                None, f"Referência de dezembro ausente no {fonte}." if pos else f"Referência mensal ausente no {fonte}."))
            if motivo:
                motivos.append(motivo)
            valor = None
            origem = "constraints/thermal_bounds.parquet::" + spec.campo
            if ambiguo:
                motivos.append("Associação de usina ambígua ou ID duplicado.")
                referencia = None
            if ident is None or not inteiro(ident):
                motivos.append("Usina sem cadastro válido no Novo Modelo.")
            elif estagio is not None and not ambiguo:
                registros = indice_modelo.get((ident, estagio), [])
                raw = indice_raw.get((ident, estagio), [])
                if len(raw) != 1 or len(registros) != 1:
                    motivos.append("Registro do Novo Modelo ausente ou duplicado no estágio.")
                else:
                    registro = registros[0]
                    if grandeza == "custo" and registro["Origem CVU"] == "Cadastro":
                        origem = "system/thermals.json::cost_per_mwh"
                    valor = numero(registro[spec.coluna])
                    declarado = raw[0][spec.campo]
                    if (not pd.isna(declarado) and numero(declarado) is None) or valor is None:
                        motivos.append("Valor do Novo Modelo ausente, inválido ou não finito.")
                        valor = None
            dif = referencia - valor if referencia is not None and valor is not None and (not motivos or entradas) else None
            if dif is not None and abs(dif) > tol:
                motivos.append("Diferença superior à tolerância.")
            ingredientes = indice_ref.get((chave, ref_data), [])
            metadados = {coluna: ingredientes[0].get(coluna) if len(ingredientes) == 1 else None for coluna in extras}
            tipo_ref = ("Pós-estudo — dezembro reconstruído do CLAST" if pos else "CLAST mensal reconstruído") if clast else (
                "Regra de pós-estudo — dezembro do PMO" if pos else "PMO mensal")
            if entradas:
                tipo_ref = "Pós-estudo — dezembro calculado das entradas NEWAVE" if pos else "Máximo calculado das entradas NEWAVE"
            linhas.append({
                "Usina": nome, "Estágio": estagio, "Período": data.strftime("%Y-%m"),
                "Horizonte": "Pós-estudo" if pos else "Estudo", "Unidade": spec.unidade,
                "Valor de referência": referencia, "Valor Novo Modelo": valor,
                "Diferença": dif, "Erro absoluto": abs(dif) if dif is not None else None,
                "Tolerância": tol, "Resultado": REPROVADO if motivos else APROVADO,
                "Motivo": " ".join(motivos), "Grandeza": spec.titulo,
                "thermal_id": ident, "Código NEWAVE": codigo, "Data": data,
                "Competência de referência": ref_data.strftime("%Y-%m"),
                "Tipo de referência": tipo_ref,
                "Fonte de referência": metadados.get("Fonte da linha", arquivo_ref + "::" + spec.secao),
                "Fonte Novo Modelo": origem,
                "Nome Novo Modelo": " | ".join(cad.Usina.astype(str)),
                "Nome NEWAVE": " | ".join(nomes_ref.Usina.astype(str)), **metadados,
            })
    colunas = [*COLUNAS_TELA, "Grandeza", "thermal_id", "Código NEWAVE", "Data",
               "Competência de referência", "Tipo de referência", "Fonte de referência",
               "Fonte Novo Modelo", "Nome Novo Modelo", "Nome NEWAVE", *extras]
    tabela = pd.DataFrame(linhas, columns=colunas)
    tabela["Estágio"] = tabela["Estágio"].astype("Int64")
    return ResultadoTermicas(tabela, pd.DataFrame(erros, columns=["Fonte", "Motivo", "Horizonte"]),
                            calendario, dezembro, grandeza, tol, fonte)


def matriz(tabela, coluna):
    if tabela.empty:
        return pd.DataFrame(columns=["Usina", "Ano", *MESES.values()])
    base = tabela.assign(Ano=pd.to_datetime(tabela.Período).dt.year,
                         Mes=pd.to_datetime(tabela.Período).dt.month)
    if base.duplicated(["Usina", "Ano", "Mes"]).any():
        raise ValueError("Matriz com usinas/competências ambíguas; consulte a auditoria.")
    saida = base.pivot(index=["Usina", "Ano"], columns="Mes", values=coluna).reindex(columns=range(1, 13))
    saida.columns = list(MESES.values())
    return saida.reset_index()


def csv(tabela):
    return tabela.to_csv(index=False, sep=";", decimal=",", lineterminator="\n").encode("utf-8-sig")


def excel(resultado, recorte, dados):
    """Mantém matrizes e destaque; acrescenta estudo/pós e proveniência completos."""
    from openpyxl.formatting.rule import CellIsRule
    from openpyxl.styles import PatternFill, Font
    buffer = BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        folhas = {"Comparação completa": resultado.tabela,
                  "Recorte": recorte,
                  "Estudo": resultado.tabela[resultado.tabela.Horizonte.eq("Estudo")],
                  "Pós-estudo": resultado.tabela[resultado.tabela.Horizonte.eq("Pós-estudo")],
                  "Inconsistências": resultado.inconsistencias,
                  "Cadastro": dados["df_thermals"], "Dados Novo Modelo": dados["df_cobre"]}
        if resultado.fonte_referencia == "CLAST.DAT":
            folhas.update({"CLAST anual": dados["df_clast_anual"],
                           "CLAST modificações": dados["df_clast_modificacoes"],
                           "Referência NEWAVE": dados["df_referencia"], "CONFT": dados["df_conft"],
                           "Proveniência": pd.DataFrame(dados["proveniencia"])})
        elif resultado.fonte_referencia == "Entradas NEWAVE":
            folhas.update({"Referência NEWAVE": dados["df_referencia"],
                           "TERM": dados["df_term"], "CONFT": dados["df_conft"],
                           "EXPT": dados["df_expt"], "MANUTT": dados["df_manutt"],
                           "Comparação auxiliar": resultado.tabela,
                           "Proveniência": pd.DataFrame(dados["proveniencia"])})
        else:
            folhas["Dados PMO"] = dados["df_pmo"]
        for nome, coluna in (("Matriz Novo Modelo", "Valor Novo Modelo"),
                             ("Matriz referência", "Valor de referência"), ("Matriz diferenças", "Diferença")):
            folhas[nome] = matriz(recorte, coluna)
        for nome, tabela in folhas.items():
            tabela.to_excel(writer, sheet_name=nome, index=False)
            ws = writer.book[nome]
            ws.freeze_panes = "C2"
            ws.auto_filter.ref = ws.dimensions
            for celula in ws[1]:
                celula.font = Font(bold=True)
                ws.column_dimensions[celula.column_letter].width = min(45, max(15, len(str(celula.value)) + 2))
        ws = writer.book["Matriz diferenças"]
        if ws.max_row > 1:
            for operador, valor in (("greaterThan", resultado.tolerancia), ("lessThan", -resultado.tolerancia)):
                ws.conditional_formatting.add(f"C2:N{ws.max_row}", CellIsRule(
                    operator=operador, formula=[str(valor)], fill=PatternFill("solid", fgColor="FECACA"),
                    font=Font(color="991B1B", bold=True)))
    return buffer.getvalue()
