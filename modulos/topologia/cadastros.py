"""Leitores e comparação de identidades; sem Streamlit, parquets ou conversão.

O PMO define o inventário. Complementos só esclarecem cadastro/representação.
IDs convertidos são lidos, nunca calculados pela posição de listas.
"""
from collections import Counter, defaultdict
from dataclasses import dataclass, field
import json
import math
import re

import pandas as pd


ARQUIVOS = {
    "hidreletricas": ("system/hydros.json", "hydros"),
    "termicas": ("system/thermals.json", "thermals"),
    "subsistemas": ("system/buses.json", "buses"),
    "interligacoes": ("system/lines.json", "lines"),
    "agrints": ("constraints/generic_constraints.json", "constraints"),
}
PRESENTE = "Presente"
AUSENTE = "Ausente no Novo Modelo"
ADICIONAL = "Somente no Novo Modelo"
DUPLICADO = "Cadastro duplicado"
AMBIGUO = "Identificação ambígua"
EXCLUIDO = "Não esperado como entidade independente"
PENDENTE = "Não verificado"
NOME_DIVERGENTE = "Nome divergente"
COLUNAS = ["categoria", "chave_cadastral", "codigo_newave", "nome_newave", "id_novo_modelo", "nome_novo_modelo",
           "situacao", "motivo", "referencia_newave", "complemento", "arquivo_novo_modelo",
           "criterio", "nome_verificado", "subsistema_a", "subsistema_b", "source_bus_id", "target_bus_id"]
NUM = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?"
RE_HIDRO = re.compile(rf"^\s*(\d+)\s+(.+?)\s+(\d+)\s+(\d+)\s+(\S+)\s+{NUM}\s+(EX|EE|NE|NC)\s+(?:SIM|NAO)\s+\d{{4}}\s+\d{{4}}\s+\d+\s*$")
RE_TERMICA = re.compile(r"^\s*(\d+)\s+(.+?)\s+(\S+)\s+(EX|EE|NE|NC)\s+\d+\s+\d+\s+\d+\s*$")
RE_INTERCAMBIO = re.compile(r"SISTEMA\s+(\d+)\s*:\s*(.*?)\s+SISTEMA\s+(\d+)\s*:\s*(.*?)\s+PATAMAR\s*:\s*\d+", re.I)
RE_AGRINT = re.compile(r"^AGRINT_(\d+)$")


class ErroTopologia(ValueError):
    """Fonte cadastral ilegível/incompleta, sem atribuir causa ao conversor."""


def normalizar_nome(nome):
    return " ".join(nome.upper().split()) if isinstance(nome, str) else ""


def _texto(conteudo):
    if not isinstance(conteudo, bytes) or not conteudo:
        raise ErroTopologia("Fonte cadastral ausente ou vazia.")
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return conteudo.decode(encoding)
        except UnicodeDecodeError:
            pass
    raise ErroTopologia("Não foi possível decodificar a fonte cadastral.")


def _id(valor):
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        return None
    if not 0 <= valor <= 2**63 - 1 or not math.isfinite(valor) or int(valor) != valor:
        return None
    return int(valor)


@dataclass
class Inventario:
    registros: list = field(default_factory=list)
    pendencias: list = field(default_factory=list)
    ausencia_comprovada: bool = False


@dataclass
class ResultadoTopologia:
    categoria: str
    tabela: pd.DataFrame
    total_newave: int
    total_esperado: int
    total_novo_modelo: int
    veredito: str
    pendencias: tuple
    composicao_agrints: pd.DataFrame | None = None


def _registro(codigo, nome, referencia, **outros):
    return {"codigo": codigo, "nome": nome.strip(), "referencia": referencia,
            "esperado": True, "complemento": "", "motivo": "", **outros}


def _conferir_total(registros, total, categoria):
    if total is None or len(registros) != total:
        raise ErroTopologia(f"PMO: total de {categoria} declara {total}; foram lidos {len(registros)} registros.")


def ler_sistema_cadastral(conteudo):
    """Somente código/nome, não custa/limita nem lê séries de intercâmbio."""
    registros, dentro, terminou = [], False, False
    for n, linha in enumerate(_texto(conteudo).splitlines(), 1):
        if "CUSTO DO DEFICIT" in linha:
            dentro = True
            continue
        if not dentro:
            continue
        if re.match(r"^\s*999\s*$", linha):
            terminou = True
            break
        m = re.match(r"^\s*(\d+)\s+(.+?)\s+([01])(?:\s|$)", linha)
        if m:
            codigo, nome = int(m[1]), m[2].strip()
            item = _registro(codigo, nome, f"SISTEMA.DAT, linha {n}")
            # Repetições por patamar do mesmo cadastro não são novas barras.
            if not any(r["codigo"] == codigo and r["nome"] == nome for r in registros):
                registros.append(item)
    if not dentro or not terminou:
        raise ErroTopologia("SISTEMA.DAT: cadastro de subsistemas não foi delimitado integralmente.")
    return registros


def _conferir_complemento(registros, conteudo, categoria, inv):
    """Não incorpora novos cadastros de usina só para fazer o JSON coincidir."""
    from inewave.newave import Confhd, Conft
    try:
        df = (Confhd if categoria == "hidreletricas" else Conft).read(_texto(conteudo)).usinas
        if df is None:
            raise ValueError("cadastro vazio")
        fonte = defaultdict(list)
        for _, r in df.iterrows():
            fonte[int(r.codigo_usina)].append(r)
        for r in registros:
            pares = fonte.get(r["codigo"], [])
            if len(pares) != 1 or normalizar_nome(pares[0].nome_usina) != normalizar_nome(r["nome"]):
                inv.pendencias.append(f"Cadastro PMO e complemento incompatíveis: {r['nome']} (código {r['codigo']}).")
            elif normalizar_nome(pares[0].usina_existente) != r["status"]:
                inv.pendencias.append(f"Situação PMO e complemento incompatíveis: {r['nome']}.")
        if set(fonte) != {r["codigo"] for r in registros}:
            inv.pendencias.append("Os códigos do cadastro PMO e do complemento não são o mesmo conjunto.")
    except Exception as exc:
        inv.pendencias.append(f"Não foi possível conferir o complemento cadastral: {exc}")


def ler_hidreletricas_pmo(linhas, complementos):
    inv = Inventario()
    dentro, total = False, None
    for n, linha in enumerate(linhas, 1):
        if all(s in linha for s in ("NUM", "NOME", "POSTO", "JUSANTE", "STATUS")):
            dentro = True
            continue
        if not dentro:
            continue
        m = re.search(r"TOTAL\s+DE\s+USINAS\s+(\d+)", linha)
        if m:
            total = int(m[1])
            break
        m = RE_HIDRO.match(linha)
        if m:
            inv.registros.append(_registro(int(m[1]), m[2], f"PMO, configuração hidráulica, linha {n}", posto=int(m[3]), status=m[6]))
    _conferir_total(inv.registros, total, "hidrelétricas")
    if "CONFHD.DAT" in complementos:
        _conferir_complemento(inv.registros, complementos["CONFHD.DAT"], "hidreletricas", inv)
    # Apenas atributos de classificação: não existe comparação de produtividade.
    dados, dentro = defaultdict(list), False
    padrao = re.compile(rf"^\s*(.+?)\s+(\d+)\s+{NUM}\s+{NUM}\s+{NUM}\s+{NUM}\s+({NUM})(?:\s|$)")
    for linha in linhas:
        if "NOME" in linha and "POSTO" in linha and "PROD.ESP." in linha:
            dentro = True
            continue
        if dentro and "POLINOMIO VOLUME-COTA" in linha:
            break
        if dentro and (m := padrao.match(linha)):
            dados[(normalizar_nome(m[1]), int(m[2]))].append(float(m[3]))
    rhos = {}
    for r in inv.registros:
        candidatos = dados.get((normalizar_nome(r["nome"]), r["posto"]), [])
        if len(candidatos) == 1:
            rhos[r["codigo"]] = candidatos[0]
    # Um zero arredondado pode não ser zero no cadastro binário. Quando existe
    # candidato à classificação fictícia, HIDR esclarece sem alterar o PMO.
    zero = {c for c, rho in rhos.items() if rho == 0}
    esclarecer = zero | {r["codigo"] for r in inv.registros if r["codigo"] not in rhos}
    confirmados = set()
    if esclarecer and "HIDR.DAT" in complementos:
        try:
            from inewave.newave import Hidr
            cadastro = Hidr.read(complementos["HIDR.DAT"]).cadastro
            for c in esclarecer:
                rhos[c] = float(cadastro.loc[c, "produtibilidade_especifica"])
                confirmados.add(c)
        except Exception as exc:
            inv.pendencias.append(f"Classificação de produtividade nula sem confirmação de HIDR.DAT: {exc}")
    geradores = {r["posto"] for r in inv.registros if r["status"] in {"EX", "EE"} and rhos.get(r["codigo"], 0) > 0}
    enchimento, cronograma = set(), False
    for linha in linhas:
        if "C R O N O G R A M A" in linha:
            cronograma = True
            continue
        if cronograma and "SAZONALIZACAO" in linha:
            break
        if cronograma and (m := re.match(r"^\s*(\S.*?\S|\S)\s+(\d{1,2})\s+(\d{4})\s+\d+\s*$", linha)):
            if 1 <= int(m[2]) <= 12:
                enchimento.add(normalizar_nome(m[1]))
    exph_codigos, exph_lido = set(), False
    if "EXPH.DAT" in complementos:
        try:
            from inewave.newave import Exph
            expansoes = Exph.read(_texto(complementos["EXPH.DAT"])).expansoes
            if expansoes is None:
                raise ValueError("nenhuma tabela de expansão lida")
            exph_codigos = set(expansoes.loc[expansoes.data_inicio_enchimento.notna(), "codigo_usina"].astype(int))
            exph_lido = True
        except Exception as exc:
            inv.pendencias.append(f"Registro de enchimento não esclarecido por EXPH.DAT: {exc}")
    for r in inv.registros:
        c, status = r["codigo"], r["status"]
        if status == "NC":
            r.update(esperado=False, motivo="NC: usina não considerada no cadastro de conversão.")
        elif status == "NE":
            pmo_enchimento = normalizar_nome(r["nome"]) in enchimento
            if pmo_enchimento and exph_lido and c not in exph_codigos:
                r.update(esperado=None, motivo="Registro de enchimento do PMO não foi confirmado no EXPH.DAT.")
            elif pmo_enchimento or c in exph_codigos:
                r["complemento"] = "EXPH.DAT: registro de enchimento" if c in exph_codigos else "PMO: início de enchimento no cronograma"
            elif exph_lido:
                r.update(esperado=False, motivo="NE sem registro de enchimento no EXPH.DAT.", complemento="EXPH.DAT")
            else:
                r.update(esperado=None, motivo="NE: não foi possível comprovar sua materialização pelo registro de enchimento.")
        elif c not in rhos:
            r.update(esperado=None, motivo="Dados cadastrais auxiliares insuficientes para classificar a representação hidráulica.")
        elif rhos[c] == 0 and r["posto"] in geradores:
            if c not in confirmados:
                r.update(esperado=None, motivo="Possível representação fictícia: o zero impresso no PMO precisa ser confirmado no HIDR.DAT.")
            else:
                r.update(esperado=False, motivo="Representação fictícia: produtividade nula e posto compartilhado com usina geradora.", complemento="HIDR.DAT: confirmação cadastral")
    inv.ausencia_comprovada = total == 0
    return inv


def ler_termicas_pmo(linhas, complementos):
    inv, dentro, total = Inventario(), False, None
    for n, linha in enumerate(linhas, 1):
        if "CONFIGURACAO DAS USINAS TERMICAS" in linha:
            dentro = True
            continue
        if not dentro:
            continue
        m = re.search(r"NUMERO DE USINAS TERMICAS\s+(\d+)", linha)
        if m:
            total = int(m[1])
            break
        if m := RE_TERMICA.match(linha):
            inv.registros.append(_registro(int(m[1]), m[2], f"PMO, configuração térmica, linha {n}", status=m[4]))
    _conferir_total(inv.registros, total, "termelétricas")
    if "CONFT.DAT" in complementos:
        _conferir_complemento(inv.registros, complementos["CONFT.DAT"], "termicas", inv)
    inv.ausencia_comprovada = total == 0
    return inv


def ler_interligacoes_pmo(linhas):
    inv, dentro, fim = Inventario(), False, False
    for n, linha in enumerate(linhas, 1):
        if "CAPACIDADES DE INTERCAMBIO ENTRE OS SUBSISTEMAS" in linha:
            dentro = True
        if dentro and "DADOS DE CARGA ADICIONAL DE ENERGIA" in linha:
            fim = True
            break
        if dentro and (m := RE_INTERCAMBIO.search(linha)):
            a, b = m[2].strip(), m[4].strip()
            chave = tuple(sorted((normalizar_nome(a), normalizar_nome(b))))
            referencia = f"PMO, cabeçalho de intercâmbio, linha {n}"
            existente = next((r for r in inv.registros if r["chave"] == chave), None)
            if existente:
                existente["referencia"] += f"; {n}"
            else:
                inv.registros.append(_registro(None, f"{a} — {b}", referencia, chave=chave,
                                               subsistema_a=a, subsistema_b=b,
                                               numero_pmo_a=int(m[1]), numero_pmo_b=int(m[3])))
    if not dentro or not fim:
        inv.pendencias.append("Seção de interligações do PMO ausente ou sem delimitador final; não é prova de zero linhas.")
    elif not inv.registros:
        inv.ausencia_comprovada = True
    return inv


def ler_subsistemas_pmo(linhas, complementos):
    inv, dentro, principal = Inventario(), False, False
    for n, linha in enumerate(linhas, 1):
        if "DADOS DOS SUBSISTEMAS" in linha:
            dentro, principal = True, True
            continue
        if dentro and any(s in linha for s in ("CAPACIDADES DE INTERCAMBIO", "DADOS DE CARGA", "DADOS DE MERCADO", "ASSOCIACAO ENTRE")):
            dentro = False
        if dentro:
            m = re.match(rf"^\s*(.+?)\s+{NUM}\s+{NUM}\s+{NUM}\s+{NUM}\s+{NUM}\s+{NUM}\s+{NUM}\s+{NUM}\s*$", linha)
            if m:
                inv.registros.append(_registro(None, m[1], f"PMO, subsistemas, linha {n}"))
    rede = ler_interligacoes_pmo(linhas)
    for par in rede.registros:
        for lado in ("a", "b"):
            nome = par["subsistema_" + lado]
            if not any(normalizar_nome(r["nome"]) == normalizar_nome(nome) for r in inv.registros):
                inv.registros.append(_registro(None, nome, par["referencia"]))
    if "SISTEMA.DAT" in complementos:
        try:
            registros = ler_sistema_cadastral(complementos["SISTEMA.DAT"])
            nomes = defaultdict(list)
            for r in registros:
                nomes[normalizar_nome(r["nome"])].append(r)
            for r in inv.registros:
                candidatos = nomes.get(normalizar_nome(r["nome"]), [])
                if len(candidatos) == 1:
                    r.update(codigo=candidatos[0]["codigo"], complemento=candidatos[0]["referencia"])
                else:
                    inv.pendencias.append(f"Subsistema {r['nome']} não possui vínculo único no SISTEMA.DAT.")
            for r in registros:
                if not any(normalizar_nome(e["nome"]) == normalizar_nome(r["nome"]) for e in inv.registros):
                    inv.registros.append({**r, "complemento": "SISTEMA.DAT: subsistema não impresso nas seções lidas do PMO"})
            if len({r["codigo"] for r in registros}) != len(registros):
                inv.pendencias.append("SISTEMA.DAT possui códigos com nomes incompatíveis.")
        except ErroTopologia as exc:
            inv.pendencias.append(str(exc))
    if not principal:
        inv.pendencias.append("Tabela principal de subsistemas não foi localizada no PMO.")
    if not inv.registros:
        inv.pendencias.append("Não foi possível estabelecer o inventário de subsistemas.")
    return inv


def ler_agrints_pmo(linhas, complementos):
    inv, dentro, terminou, flag = Inventario(), False, False, None
    grupos, grupo_atual = {}, None
    for n, linha in enumerate(linhas, 1):
        if m := re.search(r"CONSIDERA AGRUPAMENTO DE INTERCAMBIOS\s+(SIM|NAO)", linha):
            flag = m[1]
        if "AGRUPAMENTOS DE INTERCAMBIOS" in linha:
            dentro = True
            continue
        if dentro and "LIMITES DOS AGRUPAMENTOS" in linha:
            terminou = True
            break
        if dentro and (m := re.match(r"^\s*\|\s*(\d+)\s*\|", linha)):
            grupo = int(m[1])
            grupo_atual = grupo
            if grupo not in grupos:
                grupos[grupo] = _registro(grupo, f"AGRINT_{grupo}", f"PMO, agrupamentos, linha {n}", participantes=[], composicao_incompleta=False)
        if dentro and linha.strip().startswith("|"):
            celulas = [c.strip() for c in linha.strip().split("|")[1:-1]]
            if celulas and (not celulas[0] or celulas[0].isdigit()):
                if grupo_atual is None:
                    inv.pendencias.append(f"PMO: termo AGRINT sem grupo identificável na linha {n}.")
                elif len(celulas) != 4 or not celulas[1] or not celulas[2]:
                    grupos[grupo_atual]["composicao_incompleta"] = True
                    inv.pendencias.append(f"PMO: DE/PARA do AGRINT {grupo_atual} incompletos na linha {n}.")
                else:
                    grupos[grupo_atual]["participantes"].append({"origem": celulas[1], "destino": celulas[2], "referencia": f"PMO, agrupamentos, linha {n}"})
    inv.registros = list(grupos.values())
    if "DGER.DAT" in complementos:
        try:
            from inewave.newave import Dger
            declarado = Dger.read(_texto(complementos["DGER.DAT"])).agrupamento_livre
            if declarado in (0, 1):
                flag_deck = "SIM" if declarado == 1 else "NAO"
                if flag is not None and flag != flag_deck:
                    inv.pendencias.append("Ativação AGRINT incompatível entre PMO e DGER.DAT.")
                elif flag is None:
                    flag = flag_deck
        except Exception as exc:
            inv.pendencias.append(f"Não foi possível esclarecer a ativação de AGRINT no DGER.DAT: {exc}")
    if flag == "NAO":
        if inv.registros:
            inv.pendencias.append("PMO declara AGRINT desativado, mas apresenta grupos; conferir as fontes.")
        else:
            inv.ausencia_comprovada = True
    elif not dentro or not terminou or not inv.registros:
        # O complemento não substitui uma declaração de ativação ausente.
        inv.pendencias.append("Composição cadastral AGRINT não foi integralmente identificada no PMO; não presumir zero grupos.")
    if "AGRINT.DAT" in complementos and flag == "SIM":
        codigos, fim = set(), False
        for linha in _texto(complementos["AGRINT.DAT"]).splitlines():
            if re.match(r"^\s*999\s*$", linha):
                fim = True
                break
            if m := re.match(r"^\s*(\d+)\s+\d+\s+\d+\s+", linha):
                codigos.add(int(m[1]))
        if fim and not codigos and not grupos:
            inv.pendencias = [p for p in inv.pendencias if not p.startswith("Composição cadastral AGRINT")]
            inv.ausencia_comprovada = True
        elif not fim or codigos != set(grupos):
            inv.pendencias.append("Cadastros AGRINT do PMO e AGRINT.DAT ausentes/incompatíveis.")
    return inv


def ler_cadastros_json(conteudo, lista, *, agrints=False):
    try:
        obj = json.loads(conteudo.decode("utf-8-sig"))
    except (AttributeError, UnicodeError, ValueError) as exc:
        raise ErroTopologia(f"JSON cadastral inválido: {exc}") from exc
    itens = obj.get(lista) if isinstance(obj, dict) else None
    if not isinstance(itens, list):
        raise ErroTopologia(f"JSON não contém uma lista em {lista}.")
    registros = []
    ids_todos = Counter(_id(i.get("id")) for i in itens if isinstance(i, dict))
    for i, item in enumerate(itens):
        if not isinstance(item, dict):
            raise ErroTopologia(f"Registro {i} do cadastro {lista} não é um objeto.")
        nome = item.get("name")
        chave = normalizar_nome(nome)
        if agrints and not chave.startswith("AGRINT"):
            continue
        ident = _id(item.get("id"))
        r = {"id": ident, "nome": nome if isinstance(nome, str) else "", "chave": chave,
             "duplicado": ident is not None and ids_todos[ident] > 1, "problema": ""}
        if ident is None or not chave:
            r["problema"] = "ID inteiro não negativo ou nome cadastral ausente/inválido."
        if agrints:
            r["expressao"] = item.get("expression")
            if m := RE_AGRINT.fullmatch(chave):
                r["chave"] = int(m[1])
            else:
                r["problema"] = "Nome de cadastro AGRINT fora do formato AGRINT_<grupo>."
        if lista == "lines":
            r.update(source_bus_id=_id(item.get("source_bus_id")), target_bus_id=_id(item.get("target_bus_id")))
        registros.append(r)
    return registros


def comparar_cadastros(categoria, inv, novos, arquivo):
    codigos = [r["codigo"] for r in inv.registros if r["codigo"] is not None]
    if len(set(codigos)) != len(codigos):
        inv.pendencias.append("Inventário NEWAVE possui códigos cadastrais duplicados; conferir as fontes.")
    indices_nw, indices_nm = defaultdict(list), defaultdict(list)
    for i, r in enumerate(inv.registros):
        chave = r.get("chave", r["codigo"] if categoria == "agrints" else normalizar_nome(r["nome"]))
        indices_nw[chave].append((i, r))
    for i, r in enumerate(novos):
        indices_nm[r["chave"]].append((i, r))
    linhas, usados = [], set()
    def linha(nw, nm, status, motivo):
        chave = nw.get("chave", nm.get("chave", normalizar_nome(nw.get("nome", ""))))
        if categoria == "agrints" and nw.get("codigo") is not None:
            chave = nw["codigo"]
        if isinstance(chave, tuple):
            chave = " — ".join(map(str, chave))
        chave = str(chave)
        return {"categoria": categoria, "chave_cadastral": chave,
                "codigo_newave": nw.get("codigo"), "nome_newave": nw.get("nome", ""),
                "id_novo_modelo": nm.get("id"), "nome_novo_modelo": nm.get("nome", ""),
                "situacao": status, "motivo": motivo, "referencia_newave": nw.get("referencia", ""),
                "complemento": nw.get("complemento", ""), "arquivo_novo_modelo": arquivo,
                "criterio": "Par direto de subsistemas" if categoria == "interligacoes" else "Número do grupo no nome AGRINT" if categoria == "agrints" else "Nome cadastral único",
                "nome_verificado": status == PRESENTE and nw.get("nome_conferivel", True),
                "subsistema_a": nw.get("subsistema_a", nm.get("subsistema_a", "")),
                "subsistema_b": nw.get("subsistema_b", nm.get("subsistema_b", "")),
                "source_bus_id": nm.get("source_bus_id"), "target_bus_id": nm.get("target_bus_id")}
    for chave, registros in indices_nw.items():
        candidatos = indices_nm.get(chave, [])
        for _, nw in registros:
            if len(registros) > 1:
                linhas.append(linha(nw, {}, AMBIGUO, "Mais de um cadastro NEWAVE para a mesma identidade."))
                continue
            if nw["esperado"] is False:
                linhas.append(linha(nw, {}, EXCLUIDO, nw["motivo"]))
                continue
            if not candidatos:
                # Uma linha de identidade desconhecida pode ser o cadastro que
                # falta; não declarar ausência comprovada nesse caso.
                status = PENDENTE if nw["esperado"] is None or any(r["problema"] for r in novos) else AUSENTE
                linhas.append(linha(nw, {}, status, nw["motivo"] or "Nenhum cadastro correspondente identificado."))
                continue
            for i, nm in candidatos:
                usados.add(i)
                if len(candidatos) > 1 or nm["duplicado"]:
                    status, motivo = DUPLICADO, "Mais de um registro ou ID duplicado para o cadastro."
                elif nm["problema"]:
                    status, motivo = PENDENTE, nm["problema"]
                elif nw["esperado"] is None:
                    status, motivo = PENDENTE, nw["motivo"]
                elif nw.get("nome_esperado") is not None and normalizar_nome(nm["nome"]) != nw["nome_esperado"]:
                    status, motivo = NOME_DIVERGENTE, f"Nome cadastral esperado pelas fontes: {nw['nome_esperado']}."
                else:
                    status, motivo = PRESENTE, "Cadastro identificado nas duas referências."
                    if not nw.get("nome_conferivel", True):
                        motivo += " Existência conferida; nome gerado não verificável sem códigos originais únicos."
                linhas.append(linha(nw, nm, status, motivo))
    for i, nm in enumerate(novos):
        if i in usados:
            continue
        status = PENDENTE if nm["problema"] else DUPLICADO if nm["duplicado"] else ADICIONAL
        linhas.append(linha({}, nm, status, nm["problema"] or "Sem cadastro correspondente identificado no inventário NEWAVE."))
    tabela = pd.DataFrame(linhas, columns=COLUNAS)
    for c in ("codigo_newave", "id_novo_modelo", "source_bus_id", "target_bus_id"):
        tabela[c] = pd.array(tabela[c], dtype="Int64")
    pendencias = list(inv.pendencias)
    if tabela.situacao.isin([PENDENTE, AMBIGUO]).any() or any(r.get("nome_conferivel") is False for r in inv.registros):
        pendencias.append("Há identificações ou nomes que não puderam ser integralmente verificados.")
    faltas = tabela.situacao.isin([AUSENTE, ADICIONAL, DUPLICADO, NOME_DIVERGENTE]).any()
    if pendencias:
        veredito = "Inconclusiva"
    elif faltas:
        veredito = "Reprovada"
    elif inv.ausencia_comprovada and not novos:
        veredito = "Não aplicável"
    elif not inv.registros:
        veredito = "Inconclusiva"
        pendencias.append("Inventário vazio sem declaração cadastral de ausência.")
    else:
        veredito = "Aprovada"
    return ResultadoTopologia(categoria, tabela, len(inv.registros), sum(r["esperado"] is True for r in inv.registros),
                             len(novos), veredito, tuple(dict.fromkeys(pendencias)))


def validar_topologia(categoria, pmo, arquivos_novo_modelo, complementos=None):
    if categoria not in ARQUIVOS:
        raise ErroTopologia(f"Categoria de Topologia desconhecida: {categoria}.")
    complementos = complementos or {}
    linhas = _texto(pmo).splitlines()
    leitores = {"hidreletricas": ler_hidreletricas_pmo, "termicas": ler_termicas_pmo,
                "subsistemas": ler_subsistemas_pmo, "agrints": ler_agrints_pmo}
    inv = ler_interligacoes_pmo(linhas) if categoria == "interligacoes" else leitores[categoria](linhas, complementos)
    arquivo, lista = ARQUIVOS[categoria]
    conteudo = arquivos_novo_modelo.get(arquivo)
    if conteudo is None:
        if categoria == "agrints" and inv.ausencia_comprovada and not inv.pendencias:
            return comparar_cadastros(categoria, inv, [], arquivo)
        raise ErroTopologia(f"Cadastro necessário ausente: {arquivo}.")
    novos = ler_cadastros_json(conteudo, lista, agrints=categoria == "agrints")
    if categoria == "agrints":
        for r in inv.registros:
            r["nome_esperado"] = r["nome"]
    if categoria == "interligacoes":
        barras = ler_cadastros_json(arquivos_novo_modelo.get("system/buses.json"), "buses")
        nomes_barras = Counter(r["chave"] for r in barras)
        por_id = defaultdict(list)
        for r in barras:
            por_id[r["id"]].append(r)
        for r in novos:
            a, b = por_id.get(r["source_bus_id"], []), por_id.get(r["target_bus_id"], [])
            if (len(a) != 1 or len(b) != 1 or a[0]["problema"] or b[0]["problema"]
                    or a[0]["chave"] == b[0]["chave"]
                    or nomes_barras[a[0]["chave"]] != 1 or nomes_barras[b[0]["chave"]] != 1):
                r["problema"] = "Extremidades da linha sem identificação única em buses.json."
                r["chave"] = ("__linha_sem_identidade__", r["id"])
            else:
                r["chave"] = tuple(sorted((a[0]["chave"], b[0]["chave"])))
                r.update(subsistema_a=a[0]["nome"], subsistema_b=b[0]["nome"])
        codigos = defaultdict(list)
        if "SISTEMA.DAT" in complementos:
            try:
                sistema = ler_sistema_cadastral(complementos["SISTEMA.DAT"])
                if len({r["codigo"] for r in sistema}) != len(sistema):
                    inv.pendencias.append("SISTEMA.DAT tem códigos repetidos com nomes incompatíveis.")
                for r in sistema:
                    codigos[normalizar_nome(r["nome"])].append(r["codigo"])
            except ErroTopologia as exc:
                inv.pendencias.append(str(exc))
        for r in inv.registros:
            a, b = (codigos.get(n, []) for n in r["chave"])
            r["nome_conferivel"] = len(a) == len(b) == 1
            if r["nome_conferivel"]:
                x, y = sorted((a[0], b[0]))
                r["nome_esperado"] = f"{x}_{y}"
                r["complemento"] = "SISTEMA.DAT: códigos originais das extremidades"
    resultado = comparar_cadastros(categoria, inv, novos, arquivo)
    if categoria == "agrints":
        from .agrints import conferir_composicao
        return conferir_composicao(resultado, inv, novos, arquivos_novo_modelo)
    return resultado
