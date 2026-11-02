"""Referência térmica independente, reconstruída somente das entradas NEWAVE.

Layouts: manual NEWAVE, out/2024, seções 3.15 a 3.19; pós-estudo: p. 32.
Não importa o conversor nem usa limites do Novo Modelo para obter a referência.
Sobreposições cuja precedência não está estabelecida permanecem inconsistentes.
"""
from hashlib import sha256
import math
from pathlib import PurePosixPath

import pandas as pd
from inewave.newave import Dger

from .fontes_clast import ler_horizonte, texto
from .pos_estudo import limites_estudo, numero


FONTE = "Entradas NEWAVE"
FONTES_OBRIGATORIAS = ("DGER.DAT", "CONFT.DAT", "TERM.DAT")
FONTES_NEWAVE = (*FONTES_OBRIGATORIAS, "EXPT.DAT", "MANUTT.DAT")
FONTES_MODELO = ("system/thermals.json", "constraints/thermal_bounds.parquet", "stages.json")
AUDITORIA = ["Situação NEWAVE", "Linha conft.dat", "Linha term.dat", "Potência vigente (MW)",
             "FCMAX (%)", "TEIF (%)", "IP cadastral (%)", "IP aplicada (%)", "Origem IP",
             "Manutenção explícita", "Dias no mês", "Redução manutenção (MW)",
             "IP derivada manutenção (%)", "Intervenções consideradas", "Alterações vigentes",
             "Geração mínima vigente (MW)", "Máximo físico calculado (MW)",
             "Máximo elevado até GTMIN", "Observação referência",
             "Motivo referência", "Fonte da linha"]
COLUNAS_REFERENCIA = ["Numero NEWAVE", "Usina", "Data", "Variável", "Valor", *AUDITORIA]


def _registros(conteudo, arquivo):
    linhas = texto(conteudo).splitlines()
    if len(linhas) < 2:
        raise ValueError(f"{arquivo}: faltam os dois registros de cabeçalho.")
    for cabecalho in linhas[:2]:
        codigo = cabecalho[17:20] if arquivo == "manutt.dat" else cabecalho[:5]
        if codigo.strip().isdigit():
            raise ValueError(f"{arquivo}: registro de dados no lugar do cabeçalho; nenhuma linha será descartada.")
    # Não encerrar na primeira linha vazia: nenhum registro posterior pode sumir.
    return [(i, linha) for i, linha in enumerate(linhas[2:], 3) if linha.strip()]


def _real(campo, contexto):
    try:
        valor = float(campo)
        if math.isfinite(valor):
            return valor
    except (ValueError, TypeError, OverflowError):
        pass
    raise ValueError(contexto + ": número ausente, inválido ou não finito.")


def _inteiro(campo, contexto, minimo=1):
    if not str(campo).strip().isdigit() or int(campo) < minimo:
        raise ValueError(contexto + ": inteiro ausente ou inválido.")
    return int(campo)


def _mes(campo, contexto, opcional=False):
    if opcional and not campo.strip():
        return pd.NaT
    partes = campo.split()
    try:
        if len(partes) == 2 and all(p.isdigit() for p in partes):
            return pd.Timestamp(int(partes[1]), int(partes[0]), 1)
    except (ValueError, OverflowError):
        pass
    raise ValueError(contexto + ": mês/ano ausente, parcial ou inválido.")


def ler_conft(conteudo):
    registros = []
    for n, linha in _registros(conteudo, "conft.dat"):
        codigo = _inteiro(linha[1:5], f"conft.dat linha {n}: código")
        nome, situacao = linha[6:18].strip(), linha[30:32].strip().upper()
        if not nome or situacao not in {"EX", "EE", "NE", "NC"}:
            raise ValueError(f"conft.dat linha {n}: nome ou situação inválidos.")
        registros.append(dict(codigo_usina=codigo, nome_usina=nome,
                              usina_existente=situacao, Linha=n))
    if not registros:
        raise ValueError("conft.dat: configuração térmica vazia.")
    df = pd.DataFrame(registros)
    if df.codigo_usina.duplicated().any():
        raise ValueError("conft.dat: códigos de usina duplicados; associação ambígua.")
    return df


def ler_term(conteudo):
    registros = []
    for n, linha in _registros(conteudo, "term.dat"):
        ctx = f"term.dat linha {n}"
        registro = dict(codigo_usina=_inteiro(linha[1:4], ctx + ": código"),
                        nome_usina=linha[5:17].strip(), Linha=n)
        for nome, a, b in (("POTEF", 19, 24), ("FCMAX", 25, 29),
                           ("TEIFT", 31, 37), ("IPTER", 38, 44)):
            registro[nome] = _real(linha[a:b], ctx + ": " + nome)
        for mes in range(1, 14):
            a = 45 + 7 * (mes - 1)
            registro[f"GTMIN_{mes}"] = _real(linha[a:a + 6], ctx + f": GTMIN {mes}")
        registros.append(registro)
    if not registros:
        raise ValueError("term.dat: cadastro térmico vazio.")
    df = pd.DataFrame(registros)
    if df.codigo_usina.duplicated().any():
        raise ValueError("term.dat: mais de um cadastro para o mesmo código.")
    return df


def ler_expt(conteudo):
    registros = []
    for n, linha in _registros(conteudo, "expt.dat"):
        ctx = f"expt.dat linha {n}"
        tipo = linha[5:10].strip().upper()
        if tipo not in {"POTEF", "FCMAX", "TEIFT", "IPTER", "GTMIN"}:
            raise ValueError(ctx + ": tipo de alteração não reconhecido: " + tipo)
        inicio = _mes(linha[20:27], ctx + ": início")
        fim = _mes(linha[28:35], ctx + ": fim", opcional=True)
        if pd.notna(fim) and fim < inicio:
            raise ValueError(ctx + ": término anterior ao início.")
        registros.append(dict(codigo_usina=_inteiro(linha[:4], ctx + ": código"),
                              tipo=tipo, modificacao=_real(linha[11:19], ctx + ": valor"),
                              data_inicio=inicio, data_fim=fim, Linha=n))
    return pd.DataFrame(registros, columns=["codigo_usina", "tipo", "modificacao",
                                            "data_inicio", "data_fim", "Linha"])


def ler_manutt(conteudo):
    registros = []
    for n, linha in _registros(conteudo, "manutt.dat"):
        ctx = f"manutt.dat linha {n}"
        campo = linha[40:48]
        try:
            if len(campo) != 8 or not all(c.strip().isdigit() for c in (campo[:2], campo[2:4], campo[4:])):
                raise ValueError()
            inicio = pd.Timestamp(int(campo[4:]), int(campo[2:4]), int(campo[:2]))
        except (ValueError, OverflowError) as exc:
            raise ValueError(ctx + ": data da intervenção inválida.") from exc
        duracao = _inteiro(linha[49:52], ctx + ": duração")
        potencia = _real(linha[55:62], ctx + ": potência")
        if potencia < 0:
            raise ValueError(ctx + ": potência negativa.")
        unidade = linha[37:39].strip()
        registros.append(dict(codigo_usina=_inteiro(linha[17:20], ctx + ": código"),
                              codigo_unidade=unidade, data_inicio=inicio,
                              data_fim=inicio + pd.Timedelta(days=duracao),
                              duracao=duracao, potencia=potencia, Linha=n))
    return pd.DataFrame(registros, columns=["codigo_usina", "codigo_unidade", "data_inicio",
                                            "data_fim", "duracao", "potencia", "Linha"])


def ler_dger(conteudo):
    horizonte = ler_horizonte(conteudo)
    anos = numero(Dger.read(texto(conteudo)).num_anos_manutencao_utes)
    if anos is None or anos < 0 or not anos.is_integer():
        raise ValueError("dger.dat: número de anos de manutenção ausente ou inválido.")
    return {**horizonte, "anos_manutencao": int(anos)}


def faltantes(caso):
    """Arquivos condicionais não viram obrigatórios quando não são usados."""
    faltas = [caso.motivo(p) for p in FONTES_OBRIGATORIAS if caso.obter(p) is None]
    try:
        conft = caso.obter("CONFT.DAT")
        dger = caso.obter("DGER.DAT")
        expansao = conft is not None and ler_conft(conft.conteudo).usina_existente.isin(["EE", "NE"]).any()
        manutencao = dger is not None and ler_dger(dger.conteudo)["anos_manutencao"] > 0
        for papel, necessario in (("EXPT.DAT", expansao), ("MANUTT.DAT", manutencao)):
            declarado = papel in getattr(caso, "mapa", {})
            if caso.obter(papel) is None and (necessario or declarado or papel in getattr(caso, "erros", {})):
                faltas.append(caso.motivo(papel))
        for papel in FONTES_NEWAVE:
            declarado = getattr(caso, "mapa", {}).get(papel)
            arquivo = caso.obter(papel)
            if declarado and arquivo is not None and arquivo.origem != "Upload separado":
                esperado = PurePosixPath(declarado.replace("\\", "/")).name.casefold()
                encontrado = PurePosixPath(arquivo.nome.replace("\\", "/")).name.casefold()
                if esperado != encontrado:
                    faltas.append(f"{papel.lower()}: arquivo declarado {declarado} ausente; não usar outro arquivo como substituto.")
    except (ValueError, TypeError, OverflowError) as exc:
        faltas.append(str(exc))
    return list(dict.fromkeys(faltas))


def manutencao_mensal(registros, data):
    """Intervalos [início, início+duração); não altera potência nem dados de entrada."""
    proximo = data + pd.offsets.MonthBegin(1)
    ativos = []
    for r in registros:
        dias = max(0, (min(r["data_fim"], proximo) - max(r["data_inicio"], data)).days)
        if dias:
            ativos.append((r, dias))
    erros = []
    for i, (a, _) in enumerate(ativos):
        for b, _ in ativos[i + 1:]:
            mesma = a["codigo_unidade"] == b["codigo_unidade"]
            indefinida = not a["codigo_unidade"] or not b["codigo_unidade"]
            if (mesma or indefinida) and max(a["data_inicio"], b["data_inicio"], data) < min(a["data_fim"], b["data_fim"], proximo):
                erros.append(f"manutt.dat: intervenções sobrepostas na mesma unidade ou sem unidade identificada (linhas {a['Linha']}, {b['Linha']}).")
    reducao = math.fsum(r["potencia"] * dias / data.days_in_month for r, dias in ativos)
    detalhe = " | ".join(f"linha {r['Linha']}, unidade {r['codigo_unidade'] or 'não informada'}: {dias} dias × {r['potencia']} MW / {data.days_in_month}" for r, dias in ativos)
    return reducao, detalhe, erros


def reconstruir(term, conft, expt, manutt, horizonte):
    inicio, dezembro = limites_estudo(horizonte)
    fim_manutencao = pd.Timestamp(inicio.year + horizonte["anos_manutencao"], 1, 1)
    codigo_conft = set(conft.codigo_usina)
    problemas = []
    for nome, df in (("expt.dat", expt), ("manutt.dat", manutt)):
        for codigo in sorted(set(df.codigo_usina) - codigo_conft):
            problemas.append({"Fonte": nome, "Motivo": f"Código {codigo} sem configuração em conft.dat.", "Horizonte": "Todos"})
    cadastros = {r["codigo_usina"]: r for r in term.to_dict("records")}
    expansoes = {c: g.to_dict("records") for c, g in expt.groupby("codigo_usina")}
    intervencoes = {c: g.to_dict("records") for c, g in manutt.groupby("codigo_usina")}
    linhas = []
    for usina in conft.to_dict("records"):
        if usina["usina_existente"] == "NC":
            continue  # Exclusão explícita do NEWAVE; permanece na consulta do conft.dat.
        codigo = usina["codigo_usina"]
        base = cadastros.get(codigo)
        for data in pd.date_range(inicio, dezembro, freq="MS"):
            erros, aplicadas = [], []
            explicita = data < fim_manutencao
            valores = {k: base.get(k) if base else None for k in ("POTEF", "FCMAX", "TEIFT", "IPTER")}
            if base is None:
                erros.append("term.dat: cadastro da usina ausente.")
            indice_minimo = data.month if explicita else 13
            valores["GTMIN"] = base.get(f"GTMIN_{indice_minimo}") if base else None
            ip_cadastral = valores["IPTER"]
            origem_ip = "term.dat"
            if explicita:
                valores["IPTER"], origem_ip = 0.0, "manutenção explícita; IP cadastral não aplicada"
            expansao = usina["usina_existente"] in {"EE", "NE"}
            if expansao:
                valores["POTEF"], valores["GTMIN"] = 0.0, 0.0
            vigentes = [r for r in expansoes.get(codigo, []) if r["data_inicio"] <= data and
                        (pd.isna(r["data_fim"]) or data <= r["data_fim"])]
            for tipo in ("POTEF", "FCMAX", "TEIFT", "IPTER", "GTMIN"):
                comandos = [r for r in vigentes if r["tipo"] == tipo]
                if comandos:
                    if len({r["modificacao"] for r in comandos}) > 1:
                        erros.append(f"expt.dat: {tipo} com alterações vigentes conflitantes; precedência não comprovada.")
                        valores[tipo] = None
                    else:
                        valores[tipo] = comandos[0]["modificacao"]
                    if tipo == "IPTER":
                        origem_ip = "expt.dat::IPTER"
                    aplicadas.extend(f"linha {r['Linha']}: {tipo}={r['modificacao']} ({r['data_inicio']:%Y-%m} a {r['data_fim'].strftime('%Y-%m') if pd.notna(r['data_fim']) else 'fim do estudo'})" for r in comandos)
            reducao, detalhe, erros_manut = manutencao_mensal(intervencoes.get(codigo, []), data) if explicita else (0.0, "", [])
            erros.extend(erros_manut)
            for tipo in ("POTEF", "GTMIN", "FCMAX", "TEIFT", "IPTER"):
                v = numero(valores[tipo])
                if v is None or v < 0 or (tipo in {"FCMAX", "TEIFT", "IPTER"} and v > 100):
                    erros.append(f"{tipo} vigente ausente ou fora do domínio permitido.")
            potencia, fcmax, teif, ip = (valores[k] for k in ("POTEF", "FCMAX", "TEIFT", "IPTER"))
            if potencia is not None and reducao > potencia:
                erros.append("manutt.dat: redução média superior à potência vigente.")
            if explicita and reducao > 0 and origem_ip == "expt.dat::IPTER" and ip not in (None, 0):
                erros.append("IPTER não nulo e manutenção explícita simultâneos: precedência não comprovada; referência não certificada.")
            maximo, referencia = None, None
            elevado = False
            if not erros:
                maximo = (potencia - reducao) * (fcmax / 100) * (1 - teif / 100) * (1 - ip / 100)
                if not math.isfinite(maximo):
                    erros.append("Geração máxima calculada não finita.")
                else:
                    elevado = valores["GTMIN"] > maximo
                    referencia = max(maximo, valores["GTMIN"])
            linhas.append({"Numero NEWAVE": codigo, "Usina": usina["nome_usina"], "Data": data,
                "Variável": "Ger. Máxima", "Valor": referencia,
                "Situação NEWAVE": usina["usina_existente"], "Linha conft.dat": usina["Linha"],
                "Linha term.dat": base["Linha"] if base else None, "Potência vigente (MW)": potencia,
                "FCMAX (%)": fcmax, "TEIF (%)": teif, "IP cadastral (%)": ip_cadastral,
                "IP aplicada (%)": ip, "Origem IP": origem_ip, "Manutenção explícita": explicita,
                "Dias no mês": data.days_in_month, "Redução manutenção (MW)": reducao,
                "IP derivada manutenção (%)": 100 * reducao / potencia if explicita and potencia is not None and potencia > 0 else None,
                "Intervenções consideradas": detalhe, "Alterações vigentes": " | ".join(aplicadas),
                "Geração mínima vigente (MW)": valores["GTMIN"], "Máximo físico calculado (MW)": maximo,
                "Máximo elevado até GTMIN": elevado,
                "Observação referência": "Máximo elevado até a geração mínima vigente (GTMIN)." if elevado else "",
                "Motivo referência": " ".join(dict.fromkeys(erros)),
                "Fonte da linha": "term.dat; conft.dat; dger.dat" + ("; expt.dat" if aplicadas else "") + ("; manutt.dat" if explicita else "")})
    return (pd.DataFrame(linhas, columns=COLUNAS_REFERENCIA),
            pd.DataFrame(problemas, columns=["Fonte", "Motivo", "Horizonte"]))


def carregar_referencia(caso):
    faltas = faltantes(caso)
    if faltas:
        raise ValueError("; ".join(faltas))
    arquivos = {p: caso.obter(p) for p in FONTES_NEWAVE}
    horizonte = ler_dger(arquivos["DGER.DAT"].conteudo)
    term = ler_term(arquivos["TERM.DAT"].conteudo)
    conft = ler_conft(arquivos["CONFT.DAT"].conteudo)
    expt = ler_expt(arquivos["EXPT.DAT"].conteudo if arquivos["EXPT.DAT"] else b"\n\n")
    # Mesmo fora da janela, um arquivo presente e ilegível não é tratado como vazio.
    manutt = ler_manutt(arquivos["MANUTT.DAT"].conteudo if arquivos["MANUTT.DAT"] else b"\n\n")
    referencia, problemas = reconstruir(term, conft, expt, manutt, horizonte)
    return {"df_term": term, "df_conft": conft, "df_expt": expt, "df_manutt": manutt,
            "df_referencia": referencia, "horizonte_referencia": horizonte,
            "fonte_referencia": FONTE, "colunas_auditoria_referencia": AUDITORIA,
            "inconsistencias_referencia": problemas, "proveniencia": caso.proveniencia(FONTES_NEWAVE),
            "assinatura_referencia": sha256(b"".join(p.encode() + (a.conteudo if a else b"ausente")
                                                      for p, a in arquivos.items())).hexdigest()}


def carregar_maxima(caso):
    from .validador_CB_NW import _render_carregar_termicas
    referencia = carregar_referencia(caso)
    dados = _render_carregar_termicas(caso, True, False)
    for chave in ("df_pmo", "horizonte_pmo", "df_comparacao"):
        dados.pop(chave, None)
    dados.update(referencia)
    dados["proveniencia"] = caso.proveniencia((*FONTES_NEWAVE, *FONTES_MODELO))
    return dados
