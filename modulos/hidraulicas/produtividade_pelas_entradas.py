"""Oráculo independente para o escalar de produtividade do perfil 0.17.0.

Não consulta PMO, Streamlit, rede ou funções do conversor. A referência é
reconstruída das entradas; faltas de evidência ficam explícitas no resultado.
Premissa pontual: Novo Modelo v0.17.0, commit 1b059ac505a8d57b6549c0a60411c41a9d7167cb.
CMONT/CFUGA: vigência e sazonalização NEWAVE; não copiar defeitos do conversor.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from hashlib import sha256
from io import BytesIO
import json
import math
from numbers import Real
import re

import pandas as pd

from .correspondencia_usinas import inteiro_valido, resolver_correspondencia, ASSOCIADA

PERFIL = "copper_bridge_0.17.0"
VERSAO_MOTOR = "produtividade-entradas-2"
FONTES = ("HIDR.DAT", "CONFHD.DAT", "DGER.DAT", "MODIF.DAT", "VOLREF_SAZ.DAT", "EXPH.DAT")
CAMPO_PARQUET = "equivalent_productivity_mw_per_m3s"
COLUNAS = ["nome_usina", "codigo_newave", "hydro_id", "stage_id", "mes_ano",
           "calculado_entradas_mw_por_m3s", "lido_parquet_mw_por_m3s",
           "diferenca_assinada", "diferenca_absoluta", "tolerancia", "resultado", "motivo"]
COLUNAS_DIAGNOSTICO = ["categoria", "codigo_newave", "stage_id", "mensagem", "bloqueante"]


@dataclass(frozen=True)
class FonteEntrada:
    conteudo: bytes | None
    situacao: str = "Encontrado"
    origem: str = ""
    nome: str = ""
    motivo: str = ""


@dataclass
class DeckProdutividade:
    confhd: pd.DataFrame
    original: pd.DataFrame
    cadastro: pd.DataFrame
    calendario: list[date]
    sazonaliza: bool
    enchimento: set[int]
    sazonal: dict[int, dict[int, float]] = field(default_factory=dict)
    eventos: dict[int, list[dict]] = field(default_factory=dict)
    bloqueadas: dict[int, list[str]] = field(default_factory=dict)
    alteracoes: list[dict] = field(default_factory=list)
    meses_estudo: int | None = None


@dataclass
class ResultadoProdutividadeEntradas:
    comparacao: pd.DataFrame
    cobertura: pd.DataFrame
    diagnosticos: pd.DataFrame
    auditoria: pd.DataFrame
    proveniencia: pd.DataFrame
    metricas: dict
    conclusao: str
    perfil: str = PERFIL


def _diagnostico(destino, categoria, mensagem, codigo=None, stage=None, bloqueante=True):
    destino.append(dict(categoria=categoria, codigo_newave=codigo, stage_id=stage,
                        mensagem=mensagem, bloqueante=bloqueante))


def _numero(valor, campo):
    if isinstance(valor, bool):
        raise ValueError(f"{campo}: booleano não é valor numérico.")
    try:
        n = float(str(valor).replace("D", "E").replace("d", "e"))
    except (ValueError, TypeError):
        raise ValueError(f"{campo}: valor ausente/ilegível ({valor!r}).") from None
    if not math.isfinite(n):
        raise ValueError(f"{campo}: valor não finito.")
    return n


def _inteiro_texto(valor, campo):
    n = _numero(valor, campo)
    return inteiro_valido(n, campo)


def _texto(conteudo):
    try:
        return conteudo.decode("utf-8-sig")
    except UnicodeDecodeError:
        return conteudo.decode("latin-1")


def calcular_ponto(registro, *, volume_util=None, cmont=None, cfuga=None):
    """Retorna valor e memória de cálculo; não limita volume nem queda."""
    coef = [_numero(registro.get(f"a{i}_volume_cota"), f"a{i}_volume_cota") for i in range(5)]
    vmin = _numero(registro.get("volume_minimo"), "volume_minimo")
    vmax = _numero(registro.get("volume_maximo"), "volume_maximo")
    if vmax < vmin:
        raise ValueError("VMAX menor que VMIN no cadastro efetivo.")
    rho = _numero(registro.get("produtibilidade_especifica"), "produtibilidade_especifica")
    if rho < 0:
        raise ValueError("Produtividade específica negativa.")
    fuga = _numero(registro.get("canal_fuga_medio") if cfuga is None else cfuga, "CFUGA")
    tipo = _inteiro_texto(registro.get("tipo_perda"), "tipo_perda")
    perda = _numero(registro.get("perdas"), "perdas")
    if tipo not in (0, 1, 2):
        raise ValueError(f"Tipo de perda não suportado: {tipo}.")
    regulacao = str(registro.get("tipo_regulacao", "")).strip().upper()
    if regulacao not in ("M", "D", "S"):
        raise ValueError(f"Tipo de regulação não suportado: {regulacao!r}.")
    vref = None
    avisos = []
    if cmont is not None:
        montante = _numero(cmont, "CMONT")
        regra = "CMONT vigente"
    else:
        if volume_util is not None:
            util = _numero(volume_util, "Volume útil sazonal")
            if util < 0:
                raise ValueError("Volume útil sazonal negativo.")
            vref = vmin + util
            regra = "VMIN + volume útil sazonal"
        elif regulacao == "M":
            vref = vmin + 0.65 * (vmax - vmin)
            regra = "VMIN + 65% do volume útil"
        else:
            vref = _numero(registro.get("volume_referencia"), "volume_referencia")
            regra = "Volume de referência cadastral"
        if not vmin <= vref <= vmax:
            avisos.append("Volume de referência fora de VMIN/VMAX; sem limitador no perfil 0.17.")
        montante = coef[0] + coef[1] * vref + coef[2] * vref * vref + coef[3] * vref**3 + coef[4] * vref**4
    bruta = montante - fuga
    liquida = bruta
    if perda > 0:
        if tipo == 1:
            liquida *= 1 - perda / 100
        elif tipo == 2:
            liquida -= perda
    valor = rho * liquida
    if cmont is None and all(c == 0 for c in coef):
        valor = 0.0
        regra += "; polinômio explicitamente zero"
        avisos.append("Polinômio cadastral explicitamente zero: retorno zero documentado no perfil.")
    if liquida < 0:
        avisos.append("Queda líquida negativa; sem limitador no perfil pontual 0.17.")
    if perda < 0 or (tipo == 1 and perda > 100):
        avisos.append("Valor de perda fisicamente suspeito; regra de cálculo não ajustada.")
    if not math.isfinite(valor):
        raise ValueError("Produtividade calculada não finita.")
    return valor, dict(regra_volume=regra, vmin=vmin, vmax=vmax, vref=vref,
                      coeficientes=json.dumps(coef), cmont=montante, cfuga=fuga,
                      origem_cmont="MODIF.DAT" if cmont is not None else "Polinômio do cadastro efetivo",
                      origem_cfuga="MODIF.DAT" if cfuga is not None else "HIDR.DAT",
                      queda_bruta=bruta, queda_liquida=liquida, tipo_perda=tipo,
                      perda=perda, produtividade_especifica=rho, avisos=" | ".join(avisos))


def ler_modificacoes(conteudo, original, diagnosticos):
    """Leitor localizado de VOLMIN/VOLMAX/VOLCOTA/CFUGA/CMONT.

    Formato delimitado do ModifRegister (inewave), sem perder VOLCOTA na 1.15.1.
    Cinco campos VOLCOTA são exigidos: não presume zeros omitidos.
    """
    cadastro = original.copy(deep=True)
    eventos = defaultdict(list)
    bloqueadas = defaultdict(list)
    auditoria = []
    codigo = None
    relevantes = {"VOLMIN", "VOLMAX", "VOLCOTA", "CFUGA", "CMONT"}
    # Comandos reconhecidos cujo efeito não entra no escalar pontual deste perfil.
    fora_da_conta = {"VAZMIN", "VAZMINT", "VAZMAXT", "VMINT", "VMAXT", "VMINP",
                    "NUMMAQ", "NUMCNJ", "POTEFE", "COTAREA", "TURBMINT", "TURBMAXT"}
    for linha, texto in enumerate(_texto(conteudo).splitlines(), 1):
        partes = texto.split()
        if not partes:
            continue
        comando = partes[0].upper()
        if comando == "USINA":
            try:
                codigo = _inteiro_texto(partes[1], "Código MODIF")
            except (ValueError, IndexError) as exc:
                codigo = None
                _diagnostico(diagnosticos, "FONTE", f"MODIF.DAT linha {linha}: {exc}")
            continue
        if comando in fora_da_conta or comando in {"P.CHAVE", "XXXXXXXX", "9999"} or texto.lstrip().startswith(("&", "#", "!", "*")):
            continue
        if comando not in relevantes:
            motivo = f"MODIF.DAT linha {linha}: comando não reconhecido {comando!r}; efeito não presumido."
            if codigo is not None:
                bloqueadas[codigo].append(motivo)
            _diagnostico(diagnosticos, "FONTE", motivo, codigo)
            continue
        try:
            if codigo is None or codigo not in original.index:
                raise ValueError("Registro relevante sem usina cadastral identificada.")
            registro = dict(codigo_newave=codigo, arquivo="MODIF.DAT", linha=linha,
                            comando=comando, registro_original=texto.strip())
            if comando in ("VOLMIN", "VOLMAX"):
                if len(partes) != 3:
                    raise ValueError("Volume exige valor e unidade explícitos.")
                valor = _numero(partes[1], comando)
                unidade = partes[2].strip("'\"").lower()
                if unidade == "%":
                    base = original.loc[codigo]
                    valor = _numero(base.volume_minimo, "VMIN original") + valor / 100 * (
                        _numero(base.volume_maximo, "VMAX original") - _numero(base.volume_minimo, "VMIN original"))
                elif unidade not in ("h", "hm3", "hm³"):
                    raise ValueError(f"Unidade desconhecida: {unidade!r}.")
                coluna = "volume_minimo" if comando == "VOLMIN" else "volume_maximo"
                cadastro.loc[codigo, coluna] = valor
                registro.update(campo=coluna, valor_aplicado=valor, unidade=unidade)
            elif comando == "VOLCOTA":
                if len(partes) != 6:
                    raise ValueError("VOLCOTA exige cinco coeficientes explícitos.")
                coef = [_numero(x, "VOLCOTA") for x in partes[1:]]
                cadastro.loc[codigo, [f"a{i}_volume_cota" for i in range(5)]] = coef
                registro.update(campo="polinomio_volume_cota", valor_aplicado=json.dumps(coef))
            else:
                if len(partes) != 4:
                    raise ValueError("CFUGA/CMONT exige mês, ano e nível explícitos.")
                mes = _inteiro_texto(partes[1], "mês")
                ano = _inteiro_texto(partes[2], "ano")
                inicio = date(ano, mes, 1)
                valor = _numero(partes[3], comando)
                eventos[codigo].append(dict(tipo=comando, data=inicio, valor=valor, linha=linha))
                registro.update(campo=comando, valor_aplicado=valor, data=inicio.isoformat())
            auditoria.append(registro)
        except (ValueError, IndexError, OverflowError) as exc:
            motivo = f"MODIF.DAT linha {linha}, {comando}: {exc}"
            if codigo is not None:
                bloqueadas[codigo].append(motivo)
            _diagnostico(diagnosticos, "FONTE", motivo, codigo)
    for cod, lista in eventos.items():
        valores = defaultdict(set)
        for ev in lista:
            valores[(ev["tipo"], ev["data"])].add(ev["valor"])
        if any(len(v) > 1 for v in valores.values()):
            motivo = "CFUGA/CMONT contraditórios na mesma data; desempate não presumido."
            bloqueadas[cod].append(motivo)
            _diagnostico(diagnosticos, "FONTE", motivo, cod)
    return cadastro, dict(eventos), dict(bloqueadas), auditoria


def estados_temporais(eventos, calendario, sazonaliza, *, meses_estudo):
    """Vigência cronológica no estudo; repetição do ano efetivo no pós.

    A fronteira vem do DGER, nunca da última alteração do MODIF. Um mês
    sem novo registro conserva o estado anterior, inclusive na série que
    será repetida. CFUGA e CMONT têm vigências independentes; ausência de
    alteração permanece ausência, para usar o cadastro/polinômio.
    """
    meses_estudo = _inteiro_texto(meses_estudo, "Meses de estudo do DGER")
    if not 1 <= meses_estudo <= len(calendario):
        raise ValueError("Fronteira estudo/pós-estudo inválida.")
    if any(d.day != 1 for d in calendario) or any(
        b != date(a.year + (a.month == 12), a.month % 12 + 1, 1)
        for a, b in zip(calendario, calendario[1:])
    ):
        raise ValueError("Calendário temporal deve ser mensal e contínuo.")
    fim_estudo = calendario[meses_estudo - 1]
    tem_pos = meses_estudo < len(calendario)
    if tem_pos and fim_estudo.month != 12:
        raise ValueError("Pós-estudo sem término do estudo em dezembro; não presumir fronteira.")
    if tem_pos and any(e["data"] > fim_estudo for e in eventos):
        raise ValueError("CFUGA/CMONT declarado após o estudo: interpretação não estabelecida; não presumir valor.")
    ordenados = sorted(eventos, key=lambda e: (e["data"], e["linha"]))
    padrao = {}
    ativo = {}
    cursor = 0
    estados = []
    for data in calendario[:meses_estudo]:
        while cursor < len(ordenados) and ordenados[cursor]["data"] <= data:
            ev = ordenados[cursor]
            ativo[ev["tipo"]] = ev
            cursor += 1
        if data.year == fim_estudo.year:
            padrao[data.month] = dict(ativo)
        estados.append(dict(ativo))
    if tem_pos and sazonaliza and eventos and set(padrao) != set(range(1, 13)):
        raise ValueError("Último ano de estudo incompleto para sazonalizar CFUGA/CMONT; não completar meses por suposição.")
    for data in calendario[meses_estudo:]:
        estados.append(dict(padrao[data.month] if sazonaliza and eventos else ativo))
    return estados


def construir_calendario(ano, mes, anos_estudo, anos_pos):
    ano, mes = _inteiro_texto(ano, "ano inicial"), _inteiro_texto(mes, "mês inicial")
    estudo, pos = _inteiro_texto(anos_estudo, "anos estudo"), _inteiro_texto(anos_pos, "anos pós-estudo")
    date(ano, mes, 1)
    if estudo < 1:
        raise ValueError("DGER: estudo deve possuir pelo menos um ano.")
    n = 13 - mes + 12 * (estudo - 1) + 12 * pos
    return [date(ano + (mes - 1 + s) // 12, (mes - 1 + s) % 12 + 1, 1) for s in range(n)]


def ler_deck(fontes, diagnosticos):
    from inewave.newave import Hidr, Confhd, Dger, Exph, VolrefSaz
    for nome in FONTES:
        fonte = fontes[nome]
        if fonte.conteudo is None and (nome in FONTES[:3] or fonte.situacao != "Ausência confirmada"):
            raise ValueError(f"{nome}: {fonte.motivo or fonte.situacao}.")
        if fonte.conteudo is not None and not fonte.conteudo:
            raise ValueError(f"{nome}: arquivo vazio.")
    hidr_bytes = fontes["HIDR.DAT"].conteudo
    if len(hidr_bytes) not in {registros * tamanho for registros in (320, 600) for tamanho in (792, 832)}:
        raise ValueError("HIDR.DAT: tamanho não corresponde aos formatos conhecidos; sem leitura presumida.")
    original = Hidr.read(hidr_bytes).cadastro.copy()
    confhd = Confhd.read(_texto(fontes["CONFHD.DAT"].conteudo)).usinas
    if confhd is None or confhd.empty or confhd.codigo_usina.duplicated().any():
        raise ValueError("CONFHD.DAT: cadastro ausente/vazio ou códigos duplicados.")
    linhas = [l for l in _texto(fontes["CONFHD.DAT"].conteudo).splitlines()
              if re.match(r"^\s*\d+\s", l) and not l.strip().startswith("9999")]
    if len(linhas) != len(confhd):
        raise ValueError("CONFHD.DAT: quantidade de registros interpretados diferente do texto de entrada.")
    dger = Dger.read(_texto(fontes["DGER.DAT"].conteudo))
    calendario = construir_calendario(dger.ano_inicio_estudo, dger.mes_inicio_estudo,
                                      dger.num_anos_estudo, dger.num_anos_pos_estudo)
    meses_estudo = len(construir_calendario(dger.ano_inicio_estudo, dger.mes_inicio_estudo,
                                          dger.num_anos_estudo, 0))
    flag = getattr(dger, "sazonaliza_cfuga_cmont", None)
    if flag is None:
        flag = 0
        _diagnostico(diagnosticos, "ADVERTÊNCIA", "Flag CFUGA/CMONT não declarado: padrão 0 do perfil 0.17.", bloqueante=False)
    if flag not in (0, 1):
        raise ValueError("DGER: sazonaliza_cfuga_cmont diferente de 0/1.")
    enchimento = set()
    if fontes["EXPH.DAT"].conteudo is not None:
        df = Exph.read(_texto(fontes["EXPH.DAT"].conteudo)).expansoes
        if df is None:
            raise ValueError("EXPH.DAT: seção não interpretada.")
        enchimento = set(df.loc[df.data_inicio_enchimento.notna(), "codigo_usina"].map(int))
    sazonal = {}
    bloqueadas = {}
    if fontes["VOLREF_SAZ.DAT"].conteudo is not None:
        conteudo = fontes["VOLREF_SAZ.DAT"].conteudo
        df = VolrefSaz.read(_texto(conteudo)).volumes
        if df is None:
            raise ValueError("VOLREF_SAZ.DAT: seção não interpretada.")
        qtd = sum(bool(re.match(r"^\s*\d+\s", l)) and not l.strip().startswith("9999") for l in _texto(conteudo).splitlines())
        if len(df) != qtd * 12:
            raise ValueError("VOLREF_SAZ.DAT: registros/meses não interpretados integralmente.")
        for codigo, grupo in df.groupby("codigo_usina"):
            codigo = int(codigo)
            try:
                if grupo.mes.duplicated().any() or set(grupo.mes) != set(range(1, 13)):
                    raise ValueError("Referência sazonal exige doze meses únicos.")
                meses = {int(r.mes): _numero(r.valor, "VOLREF_SAZ") for r in grupo.itertuples()}
                if any(v < 0 for v in meses.values()):
                    raise ValueError("Volume útil sazonal negativo.")
                if any(v > 0 for v in meses.values()):
                    sazonal[codigo] = meses
            except ValueError as exc:
                bloqueadas[codigo] = [str(exc)]
                _diagnostico(diagnosticos, "FONTE", str(exc), codigo)
    if fontes["MODIF.DAT"].conteudo is not None:
        cadastro, eventos, erros, alteracoes = ler_modificacoes(fontes["MODIF.DAT"].conteudo, original, diagnosticos)
        for c, mensagens in erros.items():
            bloqueadas.setdefault(c, []).extend(mensagens)
    else:
        cadastro, eventos, alteracoes = original.copy(), {}, []
    return DeckProdutividade(confhd.copy(), original, cadastro, calendario, bool(flag),
                            enchimento, sazonal, eventos, bloqueadas, alteracoes, meses_estudo)


def selecionar_usinas(confhd, cadastro, enchimento):
    existentes = confhd[confhd.usina_existente.astype(str).str.strip().isin(["EX", "EE"])]
    rho = {int(r.codigo_usina): _numero(cadastro.loc[int(r.codigo_usina)].produtibilidade_especifica,
                                      "Produtividade cadastral da classificação") for r in existentes.itertuples()}
    postos = {int(r.codigo_usina): _inteiro_texto(r.posto, "posto") for r in existentes.itertuples()}
    geradores = {postos[c] for c, v in rho.items() if v > 0}
    ficticias = {c for c, v in rho.items() if v == 0 and postos[c] in geradores}
    status = confhd.usina_existente.astype(str).str.strip()
    if not status.isin(["EX", "EE", "NE", "NC"]).all():
        raise ValueError("CONFHD: situação de usina não suportada pelo perfil.")
    ativos = confhd[(status.isin(["EX", "EE"]) & ~confhd.codigo_usina.isin(ficticias)) |
                    ((status == "NE") & confhd.codigo_usina.isin(enchimento))].copy()
    return ativos, ficticias


def parcela_ficticia(codigo, deck):
    # Esta rota da 0.17 classifica com cadastro efetivo e não passa filling_codes.
    _, ficticias = selecionar_usinas(deck.confhd, deck.cadastro, set())
    rows = {int(r.codigo_usina): r for r in deck.confhd.itertuples()}
    reais = {c for c, r in rows.items() if str(r.usina_existente).strip() in ("EX", "EE") and c not in ficticias}
    if codigo not in reais:
        return 0.0, []  # A rota não emite resolução para NE: regra explícita, não falha de leitura.
    row = rows[codigo]
    jusante = _inteiro_texto(row.codigo_usina_jusante, "jusante")
    if jusante == 0:
        pares = [c for c in ficticias if rows[c].posto == row.posto]
        if len(pares) > 1:
            raise ValueError("Mais de uma fictícia terminal no mesmo posto.")
        if not pares:
            return 0.0, []
        jusante = pares[0]
    visitados = {codigo}
    total = 0.0
    percurso = []
    while jusante:
        if jusante in visitados:
            raise ValueError("Ciclo na parcela fictícia.")
        visitados.add(jusante)
        if jusante not in rows:
            raise ValueError(f"Jusante {jusante} não encontrada no CONFHD.")
        if jusante in reais:
            break
        r = rows[jusante]
        if jusante in ficticias:
            if jusante in deck.bloqueadas:
                raise ValueError("Cadastro/alteração não verificável de fictícia percorrida.")
            valor, _ = calcular_ponto(deck.cadastro.loc[jusante])
            total += valor
            percurso.append(dict(codigo=jusante, produtividade=valor))
        jusante = _inteiro_texto(r.codigo_usina_jusante, "jusante")
    return total, percurso


def conferir_calendario(conteudo, calendario):
    doc = json.loads(conteudo.decode("utf-8-sig"))
    stages = doc.get("stages")
    if not isinstance(stages, list) or len(stages) != len(calendario):
        raise ValueError("stages.json: cobertura diferente do calendário reconstruído pelo DGER.")
    por_id = {}
    for r in stages:
        sid = inteiro_valido(r.get("id"), "stage_id")
        if sid in por_id:
            raise ValueError("stages.json: ID duplicado.")
        por_id[sid] = r
    for sid, inicio in enumerate(calendario):
        fim = date(inicio.year + (inicio.month == 12), inicio.month % 12 + 1, 1)
        r = por_id.get(sid, {})
        if r.get("start_date") != inicio.isoformat() or r.get("end_date") != fim.isoformat():
            raise ValueError(f"stages.json: datas/ID incompatíveis no estágio {sid}; sem deslocamento automático.")


def ler_parquet(conteudo, ids, n, diagnosticos):
    df = pd.read_parquet(BytesIO(conteudo))
    obrigatorias = {"hydro_id", "stage_id", CAMPO_PARQUET}
    if not obrigatorias <= set(df.columns):
        raise ValueError(f"Parquet: colunas ausentes: {sorted(obrigatorias - set(df.columns))}.")
    registros = defaultdict(list)
    for linha, r in df.iterrows():
        try:
            hid = inteiro_valido(r.hydro_id)
            sid = None if pd.isna(r.stage_id) else inteiro_valido(r.stage_id, "stage_id")
            if hid not in ids:
                raise ValueError(f"hydro_id {hid} sem identidade no hydros.json.")
            if sid is not None and sid >= n:
                raise ValueError(f"Estágio {sid} fora do calendário.")
            registros[(hid, sid)].append(dict(valor=r[CAMPO_PARQUET], linha=linha))
        except ValueError as exc:
            _diagnostico(diagnosticos, "SAÍDA", f"Parquet linha {linha}: {exc}")
    for chave, lista in registros.items():
        if len(lista) > 1:
            _diagnostico(diagnosticos, "SAÍDA", f"Parquet: chave duplicada {chave}; sem escolha de valor.")
        for rec in lista:
            if not isinstance(rec["valor"], Real) or isinstance(rec["valor"], bool) or not math.isfinite(rec["valor"]):
                _diagnostico(diagnosticos, "SAÍDA", f"Parquet: valor não numérico/finito na chave {chave}.")
    return registros


def conferir_manifesto(conteudo, fontes, confirmado, diagnosticos):
    if conteudo is None:
        if not confirmado:
            _diagnostico(diagnosticos, "PROVENIÊNCIA", "Manifesto ausente: confirme explicitamente o perfil 0.17.0.")
        else:
            _diagnostico(diagnosticos, "ADVERTÊNCIA", "Perfil 0.17.0 confirmado pelo usuário; manifesto/hashes não disponíveis.", bloqueante=False)
        return
    doc = json.loads(conteudo.decode("utf-8-sig"))
    if doc.get("bridge_version") != "0.17.0":
        _diagnostico(diagnosticos, "PROVENIÊNCIA", f"Versão do manifesto {doc.get('bridge_version')!r} incompatível com 0.17.0.")
    lista = doc.get("input_files")
    if not isinstance(lista, list):
        raise ValueError("Manifesto: input_files ausente/inválido.")
    por_campo = defaultdict(list)
    for registro in lista:
        por_campo[str(registro.get("field", "")).lower()].append(registro)
    for nome in FONTES:
        campo = nome.removesuffix(".DAT").lower()
        encontrados = por_campo.get(campo, [])
        fonte = fontes[nome]
        if len(encontrados) > 1:
            _diagnostico(diagnosticos, "PROVENIÊNCIA", f"Manifesto: múltiplas fontes para {nome}.")
            continue
        if not encontrados or not encontrados[0].get("sha256"):
            if fonte.conteudo is not None:
                _diagnostico(diagnosticos, "ADVERTÊNCIA", f"Manifesto sem hash verificável para {nome}.", bloqueante=False)
            continue
        if fonte.conteudo is None or sha256(fonte.conteudo).hexdigest() != encontrados[0]["sha256"]:
            _diagnostico(diagnosticos, "PROVENIÊNCIA", f"{nome}: conteúdo não corresponde à fonte registrada na conversão.")


def finalizar(comparacao, cobertura, diagnosticos, auditoria, proveniencia, usinas=0, estagios=0):
    comp = pd.DataFrame(comparacao, columns=COLUNAS) if not isinstance(comparacao, pd.DataFrame) else comparacao
    comp = comp.copy()
    for coluna in ("codigo_newave", "hydro_id", "stage_id"):
        comp[coluna] = pd.array(comp[coluna], dtype="Int64")
    diag = pd.DataFrame(diagnosticos, columns=COLUNAS_DIAGNOSTICO)
    problemas = diag[diag.bloqueante.astype(bool)]
    status = comp.resultado
    verificados = status.isin(["Coincidente", "Divergente"]).sum()
    divergentes = int(status.eq("Divergente").sum())
    invalidos = int(status.isin(["Ausente no parquet", "Inválido no Novo Modelo"]).sum())
    pendentes = int(status.eq("Não verificável").sum())
    saida = int(problemas.categoria.eq("SAÍDA").sum())
    completa = len(comp) == usinas * estagios and len(comp) > 0 and pendentes == 0 and problemas.empty
    if problemas.categoria.eq("PROVENIÊNCIA").any():
        conclusao = "Inconclusiva"
    elif divergentes or invalidos or saida:
        conclusao = "Reprovada" + (" — cobertura incompleta" if pendentes or problemas.categoria.eq("FONTE").any() else "")
    elif completa and verificados == len(comp):
        conclusao = "Aprovada"
    else:
        conclusao = "Inconclusiva"
    metricas = {"Usinas esperadas": usinas, "Estágios": estagios, "Pares esperados": usinas * estagios,
                "Pares verificados": int(verificados), "Coincidentes": int(status.eq("Coincidente").sum()),
                "Divergências": divergentes, "Pares ausentes/inválidos": invalidos,
                "Pares não verificáveis": pendentes, "Pendências": len(problemas),
                "Inconsistências adicionais de saída": saida}
    return ResultadoProdutividadeEntradas(comp, cobertura, diag, pd.DataFrame(auditoria),
                                         pd.DataFrame(proveniencia), metricas, conclusao)


def executar_validacao_produtividade_entradas(fontes_newave, hydros_bytes, stages_bytes, parquet_bytes,
                                             *, tolerancia=0.0001, perfil=PERFIL,
                                             manifesto_bytes=None, perfil_confirmado=False):
    tolerancia = _numero(tolerancia, "tolerância")
    if tolerancia < 0 or perfil != PERFIL:
        raise ValueError("Tolerância negativa ou perfil não suportado.")
    fontes = {n: f if isinstance(f := fontes_newave.get(n), FonteEntrada) else
              FonteEntrada(f, "Encontrado" if f is not None else "Indisponível") for n in FONTES}
    diagnosticos, auditoria, comp, proveniencia = [], [], [], []
    cobertura = pd.DataFrame()
    for nome, f in fontes.items():
        proveniencia.append(dict(arquivo=nome, situacao=f.situacao, origem=f.origem, nome=f.nome,
                                 motivo=f.motivo, sha256=sha256(f.conteudo).hexdigest() if f.conteudo is not None else ""))
    for nome, conteudo in [("system/hydros.json", hydros_bytes), ("stages.json", stages_bytes),
                           ("system/hydro_energy_productivity.parquet", parquet_bytes),
                           ("conversion_manifest.json", manifesto_bytes)]:
        proveniencia.append(dict(arquivo=nome, situacao="Encontrado" if conteudo is not None else "Indisponível",
                                 origem="Novo Modelo", sha256=sha256(conteudo).hexdigest() if conteudo is not None else ""))
    try:
        conferir_manifesto(manifesto_bytes, fontes, perfil_confirmado, diagnosticos)
    except (ValueError, TypeError, AttributeError) as exc:
        _diagnostico(diagnosticos, "PROVENIÊNCIA", f"Manifesto inválido: {exc}")
    try:
        deck = ler_deck(fontes, diagnosticos)
        if any(d["bloqueante"] and d["categoria"] == "FONTE" and d["codigo_newave"] is None for d in diagnosticos):
            raise ValueError("Registro relevante sem usina identificada: efeito global não verificável.")
        ativos, _ = selecionar_usinas(deck.confhd, deck.original, deck.enchimento)
    except Exception as exc:
        _diagnostico(diagnosticos, "FONTE", f"Não foi possível reconstruir a referência: {exc}")
        return finalizar(comp, cobertura, diagnosticos, auditoria, proveniencia)
    usinas, n = len(ativos), len(deck.calendario)
    try:
        if hydros_bytes is None:
            raise ValueError("hydros.json não encontrado.")
        correspondencia = resolver_correspondencia(ativos, hydros_bytes)
        cobertura = correspondencia.cobertura
    except (ValueError, TypeError, KeyError) as exc:
        _diagnostico(diagnosticos, "SAÍDA", f"Cadastro de identidades inválido: {exc}")
        return finalizar(comp, cobertura, diagnosticos, auditoria, proveniencia, usinas, n)
    for r in cobertura.itertuples():
        if r.situacao_correspondencia != ASSOCIADA:
            _diagnostico(diagnosticos, "CORRESPONDÊNCIA", r.motivo, r.codigo_newave)
    calendario_valido = True
    try:
        if stages_bytes is None:
            raise ValueError("stages.json não encontrado.")
        conferir_calendario(stages_bytes, deck.calendario)
    except (ValueError, TypeError, KeyError) as exc:
        calendario_valido = False
        _diagnostico(diagnosticos, "CALENDÁRIO", str(exc))
    try:
        if parquet_bytes is None:
            raise ValueError("Parquet não encontrado.")
        registros = ler_parquet(parquet_bytes, set(correspondencia.identidades.hydro_id), n, diagnosticos)
    except Exception as exc:
        registros = {}
        _diagnostico(diagnosticos, "SAÍDA", f"Parquet inválido: {exc}")
    mapeados = {int(r.codigo_usina): int(r.hydro_id) for r in correspondencia.depara.itertuples()}
    extras = {hid for hid, _ in registros} - set(mapeados.values())
    if extras:
        _diagnostico(diagnosticos, "CORRESPONDÊNCIA", f"IDs do parquet sem par NEWAVE: {sorted(extras)}.")
    for row in ativos.itertuples():
        codigo = int(row.codigo_usina)
        hid = mapeados.get(codigo)
        bloqueios = list(deck.bloqueadas.get(codigo, []))
        extra, percurso = None, []
        try:
            if codigo not in deck.cadastro.index:
                raise ValueError("Usina sem cadastro HIDR.")
            extra, percurso = parcela_ficticia(codigo, deck)
            estados = estados_temporais(deck.eventos.get(codigo, []), deck.calendario,
                                       deck.sazonaliza, meses_estudo=deck.meses_estudo)
        except (ValueError, KeyError, OverflowError) as exc:
            bloqueios.append(str(exc))
            _diagnostico(diagnosticos, "FONTE", str(exc), codigo)
        for sid, data in enumerate(deck.calendario):
            registro = dict(nome_usina=row.nome_usina, codigo_newave=codigo, hydro_id=hid, stage_id=sid,
                            mes_ano=data.strftime("%m/%Y"), calculado_entradas_mw_por_m3s=None,
                            lido_parquet_mw_por_m3s=None, diferenca_assinada=None, diferenca_absoluta=None,
                            tolerancia=tolerancia, resultado="Não verificável", motivo="")
            try:
                if bloqueios:
                    raise ValueError(" | ".join(bloqueios))
                valores = estados[sid]
                cfuga, cmont = valores.get("CFUGA"), valores.get("CMONT")
                util = deck.sazonal.get(codigo, {}).get(data.month)
                proprio, memoria = calcular_ponto(deck.cadastro.loc[codigo], volume_util=util,
                                                  cmont=cmont["valor"] if cmont else None,
                                                  cfuga=cfuga["valor"] if cfuga else None)
                esperado = proprio + extra
                registro["calculado_entradas_mw_por_m3s"] = esperado
                memoria.update(codigo_newave=codigo, hydro_id=hid, stage_id=sid, mes_ano=registro["mes_ano"],
                               periodo="Estudo" if sid < deck.meses_estudo else "Pós-estudo",
                               regra_temporal=("Vigência cronológica" if sid < deck.meses_estudo else
                                               "Série efetiva do último ano de estudo" if deck.sazonaliza else
                                               "Estado do último mês de estudo"),
                               mes_referencia_temporal=(data if sid < deck.meses_estudo else
                                   date(deck.calendario[deck.meses_estudo - 1].year, data.month, 1)
                                   if deck.sazonaliza else deck.calendario[deck.meses_estudo - 1]).isoformat(),
                               produtividade_propria=proprio, parcela_ficticia=extra, percurso=json.dumps(percurso),
                               eventos_vigentes=json.dumps({t: dict(linha=e["linha"], data=e["data"].isoformat(), valor=e["valor"])
                                                            for t, e in valores.items()}),
                               alteracoes_permanentes=json.dumps([a for a in deck.alteracoes if a["codigo_newave"] == codigo
                                                                  and a["comando"] not in ("CFUGA", "CMONT")]))
                if hid is None or not calendario_valido:
                    raise ValueError("Correspondência/calendário não estabelecido; valor não confrontado.")
                chave = (hid, sid) if (hid, sid) in registros else (hid, None)
                lista = registros.get(chave, [])
                memoria.update(origem_parquet="Específico por estágio" if chave[1] is not None else "Padrão",
                               linhas_parquet=json.dumps([r["linha"] for r in lista]))
                if not lista:
                    registro.update(resultado="Ausente no parquet", motivo="Sem linha específica nem padrão.")
                elif len(lista) != 1:
                    registro.update(resultado="Inválido no Novo Modelo", motivo="Chave duplicada; nenhum valor escolhido.")
                elif not isinstance(lista[0]["valor"], Real) or isinstance(lista[0]["valor"], bool) or not math.isfinite(lista[0]["valor"]):
                    registro.update(resultado="Inválido no Novo Modelo", motivo="Valor observado não numérico/finito.")
                else:
                    observado = float(lista[0]["valor"])
                    diferenca = observado - esperado
                    registro.update(lido_parquet_mw_por_m3s=observado, diferenca_assinada=diferenca,
                                    diferenca_absoluta=abs(diferenca),
                                    resultado="Coincidente" if abs(diferenca) <= tolerancia else "Divergente")
                auditoria.append(memoria)
            except (ValueError, KeyError, OverflowError) as exc:
                registro["motivo"] = str(exc)
            comp.append(registro)
    return finalizar(comp, cobertura, diagnosticos, auditoria, proveniencia, usinas, n)


def gerar_csv(tabela):
    return tabela.to_csv(index=False, sep=";", decimal=",", lineterminator="\n").encode("utf-8-sig")
