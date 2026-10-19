"""Composição cadastral AGRINT: pares dirigidos, sem comparar pesos ou limites.

AST é inspecionada, nunca executada. Direct/reverse definem a direção da
variável de fluxo; sinais/pesos dos coeficientes não são confrontados aqui.
"""
import ast
from collections import Counter, defaultdict
import math

import pandas as pd

from .cadastros import (ErroTopologia, normalizar_nome, ler_cadastros_json,
                        PRESENTE, PENDENTE, AUSENTE, ADICIONAL, DUPLICADO, NOME_DIVERGENTE)

COMPOSICAO_DIVERGENTE = "Interligações ou sentidos divergentes"
COLUNAS_TERMOS = ["grupo_newave", "origem_newave", "destino_newave", "origem_novo_modelo", "destino_novo_modelo",
                 "line_id", "nome_linha", "sentido_json", "situacao", "referencia_newave", "arquivo_novo_modelo"]


def ler_termos_expressao(expressao):
    """Reconhece somas lineares de line_direct/reverse, ignorando pesos.

    Não elimina termos de peso zero nem inverte direct/reverse por sinal:
    esta conferência descreve variáveis participantes, não efeito numérico.
    """
    if not isinstance(expressao, str) or not expressao.strip() or len(expressao) > 100_000:
        raise ErroTopologia("Expression AGRINT ausente, vazia ou excessivamente longa.")
    try:
        raiz = ast.parse(expressao.strip(), mode="eval").body
        def numero(no):
            if isinstance(no, ast.UnaryOp) and isinstance(no.op, (ast.UAdd, ast.USub)):
                return numero(no.operand)
            return (isinstance(no, ast.Constant) and isinstance(no.value, (int, float))
                    and not isinstance(no.value, bool) and math.isfinite(no.value))
        def termos(no):
            if isinstance(no, ast.Call) and isinstance(no.func, ast.Name) and no.func.id in {"line_direct", "line_reverse"}:
                if len(no.args) != 1 or no.keywords:
                    raise ValueError("argumentos de fluxo inválidos")
                ident = no.args[0]
                if not isinstance(ident, ast.Constant) or type(ident.value) is not int or not 0 <= ident.value <= 2**63 - 1:
                    raise ValueError("line_id inválido")
                return [(ident.value, no.func.id)]
            if isinstance(no, ast.BinOp) and isinstance(no.op, (ast.Add, ast.Sub)):
                return termos(no.left) + termos(no.right)
            if isinstance(no, ast.UnaryOp) and isinstance(no.op, (ast.UAdd, ast.USub)):
                return termos(no.operand)
            if isinstance(no, ast.BinOp) and isinstance(no.op, ast.Mult):
                if numero(no.left):
                    return termos(no.right)
                if numero(no.right):
                    return termos(no.left)
            raise ValueError("não é uma soma linear reconhecida de fluxos")
        return termos(raiz)
    except (SyntaxError, ValueError, TypeError, RecursionError, OverflowError) as exc:
        raise ErroTopologia(f"Expression AGRINT não reconhecida para conferir linhas e sentidos: {exc}.") from exc


def _rede(arquivos):
    barras = ler_cadastros_json(arquivos.get("system/buses.json"), "buses")
    linhas = ler_cadastros_json(arquivos.get("system/lines.json"), "lines")
    barras_id, linhas_id, pares = defaultdict(list), defaultdict(list), Counter()
    nomes = Counter(b["chave"] for b in barras)
    for b in barras:
        barras_id[b["id"]].append(b)
    for l in linhas:
        linhas_id[l["id"]].append(l)
        a, b = barras_id.get(l["source_bus_id"], []), barras_id.get(l["target_bus_id"], [])
        if (len(a) != 1 or len(b) != 1 or a[0]["problema"] or b[0]["problema"]
                or nomes[a[0]["chave"]] != 1 or nomes[b[0]["chave"]] != 1 or a[0]["chave"] == b[0]["chave"]):
            l["problema"] = "Linha com extremidades sem identificação única em buses.json."
        else:
            l.update(origem=a[0]["nome"], destino=b[0]["nome"])
            l["par"] = tuple(sorted((a[0]["chave"], b[0]["chave"])))
            pares[l["par"]] += 1
    return linhas_id, pares


def _participantes_novos(expressao, linhas, pares):
    novos, pendencias = defaultdict(list), []
    for ident, sentido in ler_termos_expressao(expressao):
        candidatos = linhas.get(ident, [])
        if len(candidatos) != 1:
            pendencias.append(f"{sentido}({ident}): line_id ausente ou duplicado em lines.json.")
            continue
        l = candidatos[0]
        if l["problema"] or pares[l.get("par")] != 1:
            pendencias.append(f"{sentido}({ident}): " + (l["problema"] or "há mais de uma linha para o par de subsistemas."))
            continue
        origem, destino = (l["origem"], l["destino"]) if sentido == "line_direct" else (l["destino"], l["origem"])
        chave = (normalizar_nome(origem), normalizar_nome(destino))
        novos[chave].append({"origem": origem, "destino": destino, "id": ident, "nome": l["nome"], "sentido": sentido})
    return novos, pendencias


def _texto_pares(pares):
    return "; ".join(f"{a} → {b}" for a, b in sorted(pares))


def conferir_composicao(resultado, inv, cadastros, arquivos):
    tabela = resultado.tabela.copy()
    tabela["criterio"] = "Número/nome do grupo e interligações dirigidas"
    if inv.registros:
        tabela["arquivo_novo_modelo"] = "constraints/generic_constraints.json; system/lines.json; system/buses.json"
    tabela["participantes_newave"] = ""
    tabela["participantes_novo_modelo"] = ""
    tabela["composicao_verificada"] = False
    tabela["interligacoes_ausentes"] = ""
    tabela["interligacoes_adicionais"] = ""
    pendencias, detalhes = list(resultado.pendencias), []
    por_grupo = {r["codigo"]: r for r in inv.registros}
    # Ausência declarada não exige a rede nem leitura de expressões.
    linhas, pares, falha_rede = {}, Counter(), ""
    if inv.registros:
        try:
            linhas, pares = _rede(arquivos)
        except ErroTopologia as exc:
            falha_rede = str(exc)
    por_id = defaultdict(list)
    for c in cadastros:
        por_id[c["id"]].append(c)
    for indice, registro in tabela.iterrows():
        if pd.isna(registro.codigo_newave):
            continue
        grupo = int(registro.codigo_newave)
        nw = por_grupo[grupo]
        esperados = defaultdict(list)
        for p in nw["participantes"]:
            esperados[(normalizar_nome(p["origem"]), normalizar_nome(p["destino"]))].append(p)
        tabela.at[indice, "participantes_newave"] = _texto_pares(esperados)
        novos, falhas = {}, []
        # Ausência/duplicidade de grupo já estão comprovadas pelo cadastro.
        if registro.situacao in (PRESENTE, NOME_DIVERGENTE):
            if nw["composicao_incompleta"] or not esperados or any(a == b for a, b in esperados):
                falhas.append("DE/PARA do PMO incompletos ou inválidos para o grupo.")
            if falha_rede:
                falhas.append(falha_rede)
            else:
                candidatos = por_id.get(registro.id_novo_modelo, [])
                try:
                    novos, erros = _participantes_novos(candidatos[0]["expressao"], linhas, pares)
                    falhas.extend(erros)
                except ErroTopologia as exc:
                    falhas.append(str(exc))
            tabela.at[indice, "participantes_novo_modelo"] = _texto_pares(novos)
            if falhas:
                tabela.at[indice, "situacao"] = PENDENTE
                tabela.at[indice, "motivo"] = (registro.motivo + " " if registro.situacao == NOME_DIVERGENTE else "") + " ".join(falhas)
                pendencias.extend(f"AGRINT {grupo}: {p}" for p in falhas)
            else:
                faltantes, adicionais = set(esperados) - set(novos), set(novos) - set(esperados)
                tabela.at[indice, "composicao_verificada"] = True
                tabela.at[indice, "interligacoes_ausentes"] = _texto_pares(faltantes)
                tabela.at[indice, "interligacoes_adicionais"] = _texto_pares(adicionais)
                if faltantes or adicionais:
                    tabela.at[indice, "situacao"] = COMPOSICAO_DIVERGENTE
                    tabela.at[indice, "motivo"] = ("Interligações/sentidos diferentes. Ausentes: " + (_texto_pares(faltantes) or "nenhum")
                                                    + ". Adicionais: " + (_texto_pares(adicionais) or "nenhum") + ". " + registro.motivo)
                elif registro.situacao == PRESENTE:
                    tabela.at[indice, "motivo"] = "Grupo, interligações participantes e sentidos conferidos. Coeficientes e limites não comparados."
        for par in sorted(set(esperados) | set(novos)):
            a = esperados.get(par, [])
            b = novos.get(par, [])
            situacao = PENDENTE if falhas or registro.situacao not in (PRESENTE, NOME_DIVERGENTE, AUSENTE) else PRESENTE if a and b else AUSENTE if a else ADICIONAL
            detalhes.append({"grupo_newave": grupo, "origem_newave": a[0]["origem"] if a else "", "destino_newave": a[0]["destino"] if a else "",
                             "origem_novo_modelo": b[0]["origem"] if b else "", "destino_novo_modelo": b[0]["destino"] if b else "",
                             "line_id": b[0]["id"] if b else None, "nome_linha": b[0]["nome"] if b else "", "sentido_json": b[0]["sentido"] if b else "",
                             "situacao": situacao, "referencia_newave": "; ".join(p["referencia"] for p in a),
                             "arquivo_novo_modelo": "constraints/generic_constraints.json; system/lines.json; system/buses.json"})
    resultado.tabela = tabela
    resultado.composicao_agrints = pd.DataFrame(detalhes, columns=COLUNAS_TERMOS)
    resultado.composicao_agrints["line_id"] = pd.array(resultado.composicao_agrints.line_id, dtype="Int64")
    resultado.pendencias = tuple(dict.fromkeys(pendencias))
    if resultado.pendencias:
        resultado.veredito = "Inconclusiva"
    elif tabela.situacao.isin([AUSENTE, ADICIONAL, DUPLICADO, NOME_DIVERGENTE, COMPOSICAO_DIVERGENTE]).any():
        resultado.veredito = "Reprovada"
    return resultado
