"""Referência de custo independente do PMO e do conversor, a partir do deck NEWAVE."""
from hashlib import sha256
import re

import pandas as pd
from inewave.newave import Clast, Conft, Dger

from .pos_estudo import limites_estudo, numero


FONTES_NEWAVE = ("CLAST.DAT", "CONFT.DAT", "DGER.DAT")
AUDITORIA = ["Código da classe", "Nome da classe", "Índice ano estudo", "Custo anual",
             "Origem custo CLAST", "Linhas anuais", "Linhas modificações", "Início modificação",
             "Fim modificação", "Motivo referência", "Fonte da linha"]
COLUNAS_REFERENCIA = ["Numero NEWAVE", "Usina", "Data", "Variável", "Valor", *AUDITORIA]


def texto(conteudo):
    try:
        return conteudo.decode("utf-8-sig")
    except UnicodeDecodeError:
        return conteudo.decode("latin-1")


def ler_horizonte(conteudo):
    try:
        dger = Dger.read(texto(conteudo))
        valores = (dger.ano_inicio_estudo, dger.mes_inicio_estudo, dger.num_anos_estudo)
        if any(numero(v) is None or int(v) != v for v in valores):
            raise ValueError("Ano, mês ou duração do estudo ausentes/inválidos.")
        ano, mes, anos = map(int, valores)
        horizonte = {"ano_inicial": ano, "mes_inicial": mes, "anos_estudo": anos}
        limites_estudo(horizonte)
        pre = dger.num_anos_pre_estudo
        if numero(pre) is None or pre < 0 or int(pre) != pre:
            raise ValueError("Duração de pré-estudo ausente/inválida.")
        horizonte["anos_pre_estudo"] = int(pre)
        return horizonte
    except Exception as exc:
        raise ValueError(f"DGER.DAT: não foi possível obter o horizonte: {exc}") from exc


def ler_clast(conteudo, anos=None):
    """Retém posição e datas textuais: NaT não distingue todas as omissões do formato."""
    original = texto(conteudo)
    linhas = original.splitlines()
    if len(linhas) < 3:
        raise ValueError("CLAST.DAT vazio ou sem registros de classes.")
    template = len(re.findall(r"X+\.X+", linhas[1]))
    n = template or anos
    if n is None or n < 1:
        raise ValueError("CLAST.DAT: número de custos não identificável sem template ou DGER.DAT.")
    fim = next((i for i, linha in enumerate(linhas[2:], 2) if linha[1:5].strip() == "9999"), None)
    if fim is None:
        raise ValueError("CLAST.DAT: terminador 9999 ausente.")
    try:
        objeto = Clast.read(original, numero_anos_planejamento=int(n))
        anual = objeto.usinas
        if anual is None or anual.empty:
            raise ValueError("Nenhuma classe lida.")
        anual = anual.copy()
        registros_anuais = list(enumerate(linhas[2:fim], 3))
        if len(anual) != len(registros_anuais) * n:
            raise ValueError("Quantidade de campos de custo incompatível com o layout.")
        anual["Linha"] = [linha for linha, _ in registros_anuais for _ in range(n)]
        anual["Erro anual"] = ""
        for j, (num_linha, conteudo_linha) in enumerate(registros_anuais):
            for indice in range(n):
                celula = conteudo_linha[29 + 8 * indice:29 + 8 * (indice + 1)].strip()
                if not celula or numero(celula) is None:
                    anual.loc[anual.index[j * n + indice], "Erro anual"] = (
                        f"CLAST.DAT linha {num_linha}: custo anual vazio ou inválido.")
            if conteudo_linha[29 + 8 * n:].strip():
                raise ValueError(f"Linha {num_linha}: conteúdo além das colunas anuais declaradas.")
        modificacoes = objeto.modificacoes
        if modificacoes is None:
            modificacoes = pd.DataFrame(columns=["codigo_usina", "nome_usina", "data_inicio", "data_fim", "custo"])
        else:
            modificacoes = modificacoes.copy()
        linhas_mod = [(i + 1, linhas[i]) for i in range(fim + 3, len(linhas)) if linhas[i].strip()]
        if len(modificacoes) != len(linhas_mod):
            raise ValueError("Registros de modificação não correspondem às linhas do arquivo.")
        modificacoes["Linha"] = [i for i, _ in linhas_mod]
        modificacoes["Início original"] = [linha[17:24] for _, linha in linhas_mod]
        modificacoes["Fim original"] = [linha[26:33] for _, linha in linhas_mod]
        modificacoes["Erro custo"] = ["" if linha[8:15].strip() and numero(linha[8:15]) is not None
                                      else f"CLAST.DAT linha {i}: custo da modificação inválido."
                                      for i, linha in linhas_mod]
        return {"df_clast_anual": anual, "df_clast_modificacoes": modificacoes,
                "clast_texto": original}
    except Exception as exc:
        raise ValueError(f"CLAST.DAT: falha na leitura posicional: {exc}") from exc


def ler_conft(conteudo):
    try:
        dados = Conft.read(texto(conteudo)).usinas
        if dados is None or dados.empty:
            raise ValueError("Cadastro de térmicas vazio.")
        return dados.copy()
    except Exception as exc:
        raise ValueError(f"CONFT.DAT: falha na identificação de térmicas e classes: {exc}") from exc


def data_campo(campo):
    partes = campo.split()
    if len(partes) != 2 or not all(p.isdigit() for p in partes):
        raise ValueError("Data parcialmente preenchida ou inválida.")
    return pd.Timestamp(int(partes[1]), int(partes[0]), 1)


def reconstruir(bruto, conft, horizonte):
    """Tabela independente por térmica/mês; conflitos não são resolvidos por ordem."""
    inicio, dezembro = limites_estudo(horizonte)
    anual = bruto["df_clast_anual"]
    modificacoes = bruto["df_clast_modificacoes"]
    problemas = []

    def problema(fonte, motivo):
        problemas.append({"Fonte": fonte, "Motivo": motivo, "Horizonte": "Todos"})

    anual_idx = {(codigo, indice): grupo.to_dict("records") for (codigo, indice), grupo in
                 anual.groupby(["codigo_usina", "indice_ano_estudo"], dropna=False)}
    if set(anual.indice_ano_estudo.dropna()) != set(range(1, horizonte["anos_estudo"] + 1)):
        problema("CLAST.DAT", "Quantidade de anos de custo incompatível com o estudo declarado no DGER.DAT.")
    classes = set(anual.codigo_usina.dropna())
    usados = set(conft.classe.dropna())
    if anual.codigo_usina.isna().any() or (anual.codigo_usina <= 0).any():
        problema("CLAST.DAT", "Classe com código ausente ou inválido.")
    for classe in classes - usados:
        problema("CLAST.DAT", f"Classe sem térmica associada no CONFT.DAT: {classe}.")
    for classe in set(modificacoes.codigo_usina.dropna()) - classes:
        problema("CLAST.DAT", f"Modificação com classe não cadastrada: {classe}.")
    mods_idx = {}
    for mod in modificacoes.to_dict("records"):
        erro = mod["Erro custo"]
        a, b = inicio, dezembro
        try:
            ini_raw, fim_raw = mod["Início original"], mod["Fim original"]
            if not ini_raw.strip() and not fim_raw.strip():
                if horizonte["anos_pre_estudo"]:
                    raise ValueError("Primeiro mês de planejamento com pré-estudo não comprovado.")
                a = b = inicio
            else:
                a = data_campo(ini_raw)
                b = data_campo(fim_raw) if fim_raw.strip() else dezembro
                if b < a and fim_raw.strip():
                    raise ValueError("Início posterior ao fim da modificação.")
        except (ValueError, TypeError) as exc:
            erro = f"CLAST.DAT linha {mod['Linha']}: {exc}"
            a, b = inicio, dezembro
        mods_idx.setdefault(mod["codigo_usina"], []).append({**mod, "inicio": a, "fim": b, "erro": erro})
    duplicados = set(conft.loc[conft.codigo_usina.duplicated(keep=False), "codigo_usina"])
    for codigo in duplicados:
        problema("CONFT.DAT", f"Código térmico duplicado: {codigo}.")
    linhas = []
    for usina in conft.to_dict("records"):
        codigo, classe = usina["codigo_usina"], usina["classe"]
        nome = usina["nome_usina"]
        identificacao = ""
        if pd.isna(codigo) or codigo <= 0 or pd.isna(classe) or classe <= 0 or not str(nome or "").strip():
            identificacao = "CONFT.DAT: código, classe ou nome ausente/inválido."
            problema("CONFT.DAT", identificacao)
        if codigo in duplicados:
            identificacao = "CONFT.DAT: código térmico duplicado."
        for data in pd.date_range(inicio, dezembro, freq="MS"):
            ano = data.year - inicio.year + 1
            registros = anual_idx.get((classe, ano), [])
            erros = [identificacao] if identificacao else []
            base = None
            nome_classe = ""
            if len(registros) != 1:
                erros.append("CLAST.DAT: custo anual da classe ausente ou duplicado.")
            else:
                registro = registros[0]
                base = numero(registro["valor"])
                nome_classe = registro["nome_usina"]
                if registro["Erro anual"] or base is None:
                    erros.append(registro["Erro anual"] or "CLAST.DAT: custo anual inválido.")
            vigentes = [m for m in mods_idx.get(classe, []) if m["inicio"] <= data <= m["fim"]]
            valores = [numero(m["custo"]) for m in vigentes]
            erros.extend(m["erro"] for m in vigentes if m["erro"])
            if any(v is None for v in valores):
                erros.append("CLAST.DAT: modificação vigente com custo inválido.")
            if len(set(valores)) > 1:
                erros.append("CLAST.DAT: modificações sobrepostas com custos conflitantes; precedência não comprovada.")
            valor = valores[0] if valores else base
            origem = "modificação vigente" if vigentes else "custo anual"
            linhas.append({"Numero NEWAVE": codigo, "Usina": nome, "Data": data, "Variável": "CVU",
                "Valor": None if erros else valor, "Código da classe": classe, "Nome da classe": nome_classe,
                "Índice ano estudo": ano, "Custo anual": base, "Origem custo CLAST": origem,
                "Linhas anuais": ", ".join(str(r["Linha"]) for r in registros),
                "Linhas modificações": ", ".join(str(m["Linha"]) for m in vigentes),
                "Início modificação": " | ".join(str(m["Início original"]).strip() for m in vigentes),
                "Fim modificação": " | ".join(str(m["Fim original"]).strip() for m in vigentes),
                "Motivo referência": " ".join(dict.fromkeys(erros)),
                "Fonte da linha": "CLAST.DAT::" + origem})
    return (pd.DataFrame(linhas, columns=COLUNAS_REFERENCIA),
            pd.DataFrame(problemas, columns=["Fonte", "Motivo", "Horizonte"]))


def carregar_referencia(caso):
    arquivos = {p: caso.obter(p) for p in FONTES_NEWAVE}
    faltas = [caso.motivo(p) for p, arquivo in arquivos.items() if arquivo is None]
    if faltas:
        raise ValueError("; ".join(faltas))
    horizonte = ler_horizonte(arquivos["DGER.DAT"].conteudo)
    bruto = ler_clast(arquivos["CLAST.DAT"].conteudo, horizonte["anos_estudo"])
    conft = ler_conft(arquivos["CONFT.DAT"].conteudo)
    referencia, problemas = reconstruir(bruto, conft, horizonte)
    return {**bruto, "df_conft": conft, "df_referencia": referencia,
            "horizonte_referencia": horizonte, "fonte_referencia": "CLAST.DAT",
            "colunas_auditoria_referencia": AUDITORIA,
            "inconsistencias_referencia": problemas,
            "proveniencia": caso.proveniencia(FONTES_NEWAVE),
            "assinatura_referencia": sha256(b"".join(arquivos[p].conteudo for p in FONTES_NEWAVE)).hexdigest()}


def carregar_custo(caso):
    from .validador_CB_NW import _render_carregar_termicas
    referencia = carregar_referencia(caso)
    dados = _render_carregar_termicas(caso, True, False)
    # Nenhum dado de PMO fictício é criado ou exposto pelo adaptador de custo.
    for chave in ("df_pmo", "horizonte_pmo", "df_comparacao"):
        dados.pop(chave, None)
    dados.update(referencia)
    dados["proveniencia"] = caso.proveniencia((*FONTES_NEWAVE, "system/thermals.json",
                                             "constraints/thermal_bounds.parquet", "stages.json"))
    return dados
