"""Potência disponível por estágio, reconstruída sem usar a saída do conversor.

O cadastro desta análise é uma cópia do HIDR original. NUMCNJ/NUMMAQ/POTEFE
nunca modificam o cadastro que alimenta as outras sete comparações da aba 5.
"""
from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
from numbers import Real
import json
import math

import pandas as pd
import pyarrow.parquet as pq

from .correspondencia_usinas import inteiro_valido, ler_documento

GRANDEZA = "max_generation_mw"
ROTULO = "Potência máxima por estágio (MW)"
TOLERANCIA = 0.0001
NAO_VERIFICAVEL = "NÃO VERIFICÁVEL"
COMANDOS = {"NUMCNJ", "NUMMAQ", "POTEFE"}


@dataclass(frozen=True)
class ResultadoPotencia:
    comparacao: pd.DataFrame
    auditoria: pd.DataFrame
    problemas: pd.DataFrame
    completa: bool
    falha: bool


def numero(valor, campo):
    if isinstance(valor, bool) or not isinstance(valor, Real):
        raise ValueError(f"{campo} ausente ou não numérico.")
    n = float(valor)
    if not math.isfinite(n) or n < 0:
        raise ValueError(f"{campo} negativo ou não finito.")
    return n


def inteiro(valor, campo):
    n = numero(valor, campo)
    if n != int(n):
        raise ValueError(f"{campo} não é inteiro.")
    return int(n)


def disponibilidade_hidr(registro):
    """Taxas percentuais explícitas: nenhuma ausência é interpretada como zero."""
    teif = numero(registro.get("teif"), "TEIF HIDR.DAT")
    ip = numero(registro.get("ip"), "IP HIDR.DAT")
    if teif > 100 or ip > 100:
        raise ValueError("TEIF/IP HIDR.DAT fora do intervalo percentual de 0 a 100.")
    return teif, ip, (1.0 - teif / 100.0) * (1.0 - ip / 100.0)


def comandos_modif(conteudo):
    """Lê comandos de potência em ordem e conserva as linhas de origem."""
    comandos, problemas = {}, {}
    codigo = None
    estrutura = not conteudo.strip()
    for linha, original in enumerate(conteudo.decode("latin-1").splitlines(), 1):
        partes = original.split()
        if not partes:
            continue
        tipo = partes[0].upper()
        if tipo.startswith("P.CHAVE"):
            estrutura = True
        if tipo == "USINA":
            estrutura = True
            try:
                codigo = int(partes[1])
                if codigo < 0:
                    raise ValueError()
            except (ValueError, IndexError):
                raise ValueError(f"MODIF.DAT: código USINA inválido na linha {linha}.")
        elif tipo in COMANDOS or tipo.startswith("POTEF"):
            if codigo is None:
                raise ValueError(f"MODIF.DAT: {tipo} sem USINA na linha {linha}.")
            try:
                if tipo not in COMANDOS:
                    raise ValueError(f"comando de potência não suportado: {tipo}")
                esperado = 2 if tipo == "NUMCNJ" else 3
                if len(partes) != esperado:
                    raise ValueError("campos ausentes/excedentes")
                valor = float(partes[1].replace("D", "E").replace("d", "e"))
                numero(valor, tipo)
                if tipo != "POTEFE":
                    inteiro(valor, tipo)
                conjunto = 0 if tipo == "NUMCNJ" else inteiro(float(partes[2]), "conjunto")
                if tipo != "NUMCNJ" and conjunto < 1:
                    raise ValueError("conjunto deve ser positivo")
                comandos.setdefault(codigo, []).append((tipo, valor, conjunto, linha, original))
            except ValueError as exc:
                problemas[codigo] = f"MODIF.DAT linha {linha}: {exc}."
    if not estrutura:
        raise ValueError("MODIF.DAT sem estrutura reconhecível; ausência de alterações não comprovada.")
    return comandos, problemas


def linhas_exph(conteudo):
    """Chaves físicas dos registros tipo 2, inclusive os não lidos pela biblioteca."""
    linhas, problemas = {}, {}
    if conteudo is None:
        return linhas, problemas
    texto = conteudo.decode("latin-1").splitlines()
    if conteudo.strip() and len(texto) < 3:
        raise ValueError("EXPH.DAT sem os três registros de cabeçalho; ausência de expansão não comprovada.")
    codigo = None
    for num, original in enumerate(texto[3:], 4):
        cod = original[:4].strip()
        if cod == "9999":
            codigo = None
            continue
        if cod:
            if not cod.isdigit():
                raise ValueError(f"EXPH.DAT linha {num}: código inválido.")
            codigo = int(cod)
        if not original.strip():
            continue
        data, pot, maq, conj = (original[44:51].strip(), original[52:58].strip(),
                                original[60:62].strip(), original[64:65].strip())
        if not any((data, pot, maq, conj)):
            continue  # Registro somente de enchimento.
        if codigo is None:
            raise ValueError(f"EXPH.DAT linha {num}: máquina sem USINA.")
        try:
            dt = pd.to_datetime(data, format="%m/%Y")
            g, m = int(conj), int(maq)
            chave = (codigo, dt.year, dt.month, g, m)
            if chave in linhas:
                raise ValueError("máquina/data duplicada")
            linhas[chave] = num
        except (ValueError, TypeError):
            problemas[codigo] = f"EXPH.DAT linha {num}: registro de máquina incompleto ou inválido."
    return linhas, problemas


def configuracao(registro, comandos, conjuntos_futuros=()):
    n_original = inteiro(registro.get("numero_conjuntos_maquinas"), "NUMCNJ HIDR")
    n_inicial = n_original
    # Guardar os parâmetros de conjuntos futuros mesmo quando NUMCNJ os remove.
    grupos = set(range(1, n_original + 1)) | {g for t, _, g, _, _ in comandos if t != "NUMCNJ"}
    grupos.update(conjuntos_futuros)
    grupos |= set(range(1, max([n_original] + [int(v) for t, v, _, _, _ in comandos if t == "NUMCNJ"]) + 1))
    quantidades, potencias, fontes = {}, {}, {}
    for g in sorted(grupos):
        if f"maquinas_conjunto_{g}" not in registro or f"potencia_nominal_conjunto_{g}" not in registro:
            raise ValueError(f"Conjunto {g} sem parâmetros no HIDR.DAT.")
        quantidades[g] = inteiro(registro[f"maquinas_conjunto_{g}"], f"NUMMAQ conjunto {g}")
        potencias[g] = registro[f"potencia_nominal_conjunto_{g}"]
        fontes[g] = ("HIDR.DAT", None)
    for tipo, valor, g, linha, _ in comandos:
        if tipo == "NUMCNJ":
            n_inicial = int(valor)
        elif tipo == "NUMMAQ":
            quantidades[g] = int(valor)
        else:
            potencias[g] = valor
            fontes[g] = ("MODIF_POTEFE", linha)
    iniciais = {g: quantidades[g] if g <= n_inicial else 0 for g in grupos}
    return iniciais, potencias, fontes


def programacao(codigo, status, deck, iniciais, potencias, linhas):
    exph = deck.exph
    rows = (exph[exph.codigo_usina == codigo] if exph is not None and not exph.empty else pd.DataFrame())
    if status == "EE" and (rows.empty or not rows.data_entrada_operacao.notna().any()):
        raise ValueError("Usina EE sem cronograma suficiente de máquinas no EXPH.DAT.")
    if status not in {"EX", "EE", "NE"}:
        raise ValueError(f"Status CONFHD não suportado: {status}.")
    h = deck.horizonte
    habilitacao = None
    if status == "NE":
        ench = rows[rows.data_inicio_enchimento.notna()] if not rows.empty else pd.DataFrame()
        if ench.empty:
            raise ValueError("Usina NE sem início de enchimento verificável.")
        agendas = set()
        for _, r in ench.iterrows():
            inicio = pd.Timestamp(r.data_inicio_enchimento)
            duracao = inteiro(r.duracao_enchimento, "duração do enchimento")
            agendas.add((inicio.year, inicio.month, duracao))
        if len(agendas) != 1:
            raise ValueError("EXPH.DAT possui agendas de enchimento incompatíveis.")
        ano, mes, duracao = agendas.pop()
        habilitacao = (ano - h.ano_inicio) * 12 + mes - h.mes_inicio + duracao
    eventos, vistos = [], set()
    chaves_lidas = set()
    for _, row in rows.iterrows():
        dt = row.get("data_entrada_operacao")
        if pd.isna(dt):
            # Campo potência/máquina/conjunto sem data não pode desaparecer.
            if any(not pd.isna(row.get(c)) for c in ("maquina_entrada", "conjunto_maquina_entrada", "potencia_instalada")):
                raise ValueError("EXPH.DAT: máquina sem data de entrada.")
            continue
        dt = pd.Timestamp(dt)
        g = inteiro(row.get("conjunto_maquina_entrada"), "conjunto EXPH")
        m = inteiro(row.get("maquina_entrada"), "máquina EXPH")
        if g not in potencias or m < 1:
            raise ValueError("EXPH.DAT: conjunto/máquina fora do cadastro.")
        if (g, m) in vistos:
            raise ValueError("EXPH.DAT: máquina duplicada; não somar registros.")
        vistos.add((g, m))
        sid = (dt.year - h.ano_inicio) * 12 + dt.month - h.mes_inicio
        efetiva = max(sid, habilitacao) if habilitacao is not None else sid
        chave = (codigo, dt.year, dt.month, g, m)
        chaves_lidas.add(chave)
        if status != "NE" and m <= iniciais[g]:
            if sid <= 0:
                continue  # Entrada histórica já incluída na configuração inicial.
            raise ValueError("EXPH.DAT: máquina futura já consta na configuração inicial.")
        eventos.append(dict(conjunto=g, maquina=m, estagio=sid, efetiva=efetiva,
                            data=dt.date().isoformat(), linha=linhas.get(chave),
                            potencia_exph=row.get("potencia_instalada")))
    if {k for k in linhas if k[0] == codigo} - chaves_lidas:
        raise ValueError("EXPH.DAT: registros de máquina não interpretados integralmente.")
    if status == "EX" and any(e["estagio"] > 0 for e in eventos):
        raise ValueError("Usina EX com expansão futura; situação cadastral requer verificação.")
    return eventos, habilitacao


def reconstruir(deck, depara, calendario, *, modif_bytes=None, exph_bytes=None,
                modif_nao_utilizado=False, erros_fontes=None):
    comandos, erros, linhas = {}, dict(erros_fontes or {}), {}
    global_erro = erros.get("MODIF.DAT") or erros.get("ARQUIVOS.DAT")
    if not global_erro:
        if modif_bytes is None and not modif_nao_utilizado:
            global_erro = "MODIF.DAT ausente: ausência de modificações não comprovada."
        elif modif_bytes is not None:
            try:
                comandos, erros_usina = comandos_modif(modif_bytes)
                erros.update(erros_usina)
            except ValueError as exc:
                global_erro = str(exc)
    try:
        linhas, erros_exph = linhas_exph(exph_bytes)
        erros.update(erros_exph)
    except ValueError as exc:
        erros["EXPH.DAT"] = str(exc)
    referencias, auditoria = [], []
    statuses = deck.confhd.set_index("codigo_usina")["usina_existente"]
    for _, vinculo in depara.iterrows():
        codigo, hid = int(vinculo.codigo_usina), int(vinculo.hydro_id)
        status = str(statuses.loc[codigo]).strip()
        reg, iniciais, potencias, fontes, eventos, habilitacao = None, {}, {}, {}, [], None
        teif, ip, disponibilidade = None, None, None
        problema = global_erro or erros.get(codigo) or erros.get("EXPH.DAT")
        if not problema:
            try:
                reg = deck.cadastro_original.loc[codigo]
                if isinstance(reg, pd.DataFrame):
                    raise ValueError("Código duplicado no HIDR.DAT.")
                exph = deck.exph
                futuros = (exph.loc[exph.codigo_usina.eq(codigo), "conjunto_maquina_entrada"].dropna()
                           if exph is not None and not exph.empty else [])
                conjuntos = [inteiro(g, "conjunto EXPH") for g in futuros]
                if any(g < 1 for g in conjuntos):
                    raise ValueError("EXPH.DAT: conjunto deve ser positivo.")
                iniciais, potencias, fontes = configuracao(reg, comandos.get(codigo, []), conjuntos)
                eventos, habilitacao = programacao(codigo, status, deck, iniciais, potencias, linhas)
                teif, ip, disponibilidade = disponibilidade_hidr(reg)
            except (ValueError, KeyError, TypeError, OverflowError) as exc:
                problema = str(exc)
        for _, est in calendario.iterrows():
            sid = int(est.stage_id)
            motivo = problema or ""
            online = {} if status == "NE" else iniciais.copy()
            parcial = None
            nominal = None
            if not motivo:
                consulta = min(sid, deck.horizonte.meses_estudo - 1)
                if sid >= deck.horizonte.meses_estudo and (any(e["efetiva"] >= deck.horizonte.meses_estudo for e in eventos)
                        or (habilitacao is not None and habilitacao >= deck.horizonte.meses_estudo)):
                    motivo = "Entrada/enchimento posterior ao estudo: regra do pós-estudo não verificada."
                for e in eventos:
                    if e["efetiva"] <= consulta:
                        g = e["conjunto"]
                        online[g] = online.get(g, 0) + 1
                try:
                    nominal = sum(n * numero(potencias[g], f"Potência nominal conjunto {g}")
                                  for g, n in online.items() if n)
                    parcial = nominal * disponibilidade
                except ValueError as exc:
                    motivo = str(exc)
            referencias.append(dict(hydro_id=hid, codigo_usina=codigo,
                nome_usina_newave=vinculo.nome_usina_newave, stage_id=sid,
                data=est.data, periodo=est.periodo, pos_estudo=est.pos_estudo,
                valor_newave=parcial if not motivo else None,
                base_newave=None if status == "NE" or problema else disponibilidade * sum(
                    n * numero(potencias[g], f"Potência nominal conjunto {g}") for g,n in iniciais.items() if n
                ) if parcial is not None else None,
                temporal_newave=parcial if eventos and not motivo else None,
                origem_newave="HIDR_MODIF_EXPH_TEIF_IP" if eventos else "HIDR_MODIF_TEIF_IP",
                motivo=motivo, status_confhd=status))
            if reg is not None:
                for g in sorted(potencias):
                    auditoria.append(dict(codigo_usina=codigo, hydro_id=hid,
                        nome_usina_newave=vinculo.nome_usina_newave, status_confhd=status,
                        stage_id=sid, periodo=est.periodo, conjunto=g,
                        quantidade_original=reg.get(f"maquinas_conjunto_{g}"),
                        quantidade_inicial=iniciais[g], quantidade_em_operacao=online.get(g, 0) if not problema else None,
                        potencia_nominal_original=reg.get(f"potencia_nominal_conjunto_{g}"),
                        potencia_nominal_efetiva=potencias[g], origem_potencia_nominal=fontes[g][0],
                        comandos_modif=json.dumps([
                            dict(tipo=t, valor=v, conjunto=c, linha=l, texto=texto)
                            for t,v,c,l,texto in comandos.get(codigo, [])
                        ], ensure_ascii=False),
                        linha_modif=fontes[g][1], eventos_exph=json.dumps([e for e in eventos if e["conjunto"] == g],default=str,ensure_ascii=False),
                        termino_enchimento_stage_id=habilitacao, potencia_calculada_newave=parcial,
                        teif_hidr_pct=reg.get("teif"), ip_hidr_pct=reg.get("ip"),
                        teif_aplicada_pct=teif, ip_aplicada_pct=ip,
                        origem_teif_ip="HIDR.DAT", fator_disponibilidade=disponibilidade,
                        potencia_nominal_calculada_newave=nominal,
                        potencia_disponivel_calculada_newave=parcial,
                        regra_pos_estudo="Configuração final do estudo" if est.pos_estudo else "Cronograma NEWAVE",
                        motivo=motivo))
    return pd.DataFrame(referencias), pd.DataFrame(auditoria)


def ler_saida(hydros, bounds):
    doc = ler_documento(hydros)
    bases = {inteiro_valido(h["id"]): h.get("generation", {}).get(GRANDEZA)
             if isinstance(h.get("generation"), dict) else None for h in doc["hydros"]}
    nomes = {inteiro_valido(h["id"]): h["name"] for h in doc["hydros"]}
    tabela = pq.read_table(BytesIO(bounds) if isinstance(bounds, bytes) else bounds)
    overrides, problemas = {}, []
    for hid, base in bases.items():
        try:
            numero(base, f"HYDROS_JSON.generation.{GRANDEZA}")
        except ValueError as exc:
            problemas.append(dict(categoria="POTENCIA_BASE_INVALIDA", hydro_id=hid, mensagem=str(exc)))
    for r in tabela.select(["hydro_id", "stage_id"] + ([GRANDEZA] if GRANDEZA in tabela.column_names else [])).to_pylist():
        hid, sid = inteiro_valido(r["hydro_id"]), inteiro_valido(r["stage_id"], "stage_id")
        if (hid,sid) in overrides:
            raise ValueError("Par usina/estágio duplicado no Parquet.")
        overrides[(hid,sid)] = r.get(GRANDEZA)
        if hid not in bases:
            problemas.append(dict(categoria="POTENCIA_SAIDA_ORFA",hydro_id=hid,stage_id=sid,mensagem="ID ausente no cadastro convertido."))
    return bases, nomes, overrides, problemas


def validar_potencia(deck, depara, calendario, hydros, bounds, tolerancia=TOLERANCIA, **fontes):
    tol = numero(tolerancia, "Tolerância da potência")
    refs, auditoria = reconstruir(deck, depara, calendario, **fontes)
    bases, nomes, overrides, problemas = ler_saida(hydros, bounds)
    linhas = []
    for _, r in refs.iterrows():
        hid,sid = int(r.hydro_id),int(r.stage_id)
        base, temporal = bases.get(hid), overrides.get((hid,sid))
        bruto = temporal if temporal is not None else base
        origem = "HYDRO_BOUNDS" if temporal is not None else "HYDROS_JSON"
        motivo, valor, diff = r.motivo, None, None
        try:
            valor = numero(bruto, f"{origem}.{GRANDEZA}")
        except ValueError as exc:
            motivo_saida = str(exc)
        else:
            motivo_saida = ""
        status = NAO_VERIFICAVEL if r.motivo else "DIVERGENTE"
        if not r.motivo and not motivo_saida:
            diff = float(r.valor_newave) - valor
            status = "IGUAL" if abs(diff) <= tol else "DIVERGENTE"
        if motivo_saida or r.motivo:
            problemas.append(dict(categoria="POTENCIA_FONTE_PENDENTE" if r.motivo else "POTENCIA_SAIDA_INVALIDA",
                codigo_newave=r.codigo_usina,hydro_id=hid,stage_id=sid,
                mensagem=" ".join(x for x in (motivo,motivo_saida) if x)))
        linhas.append(dict(grandeza=GRANDEZA,tipo_analise="COMPARACAO_NEWAVE_COBRE",
            referencia_lado_calculado="Potência disponível das máquinas em operação — entradas NEWAVE com TEIF/IP",
            hydro_id=hid,codigo_usina=r.codigo_usina,nome_usina_newave=r.nome_usina_newave,
            stage_id=sid,data=r.data,periodo=r.periodo,pos_estudo=r.pos_estudo,
            valor_newave=r.valor_newave,base_newave=r.base_newave,temporal_newave=r.temporal_newave,
            origem_newave=r.origem_newave,nome_usina_cobre=nomes.get(hid),
            valor_cobre=valor,base_cobre=base,temporal_cobre=temporal,origem_cobre=origem,
            tolerancia=tol,diferenca=diff,diferenca_absoluta=abs(diff) if diff is not None else None,
            status=status,observacao=" ".join(x for x in (motivo,motivo_saida) if x)))
    for (hid,sid) in overrides:
        if sid < 0 or sid >= deck.horizonte.total_estagios:
            problemas.append(dict(categoria="POTENCIA_ESTAGIO_INVALIDO",hydro_id=hid,stage_id=sid,mensagem="Estágio fora do horizonte NEWAVE."))
    comp = pd.DataFrame(linhas)
    probs = pd.DataFrame(problemas)
    completa = not comp.empty and not comp.status.eq(NAO_VERIFICAVEL).any() and probs.empty
    falha = (not comp.empty and comp.status.eq("DIVERGENTE").any()) or any(
        p["categoria"] in {"POTENCIA_SAIDA_INVALIDA", "POTENCIA_BASE_INVALIDA", "POTENCIA_ESTAGIO_INVALIDO"}
        for p in problemas)
    if not auditoria.empty and not comp.empty:
        auditoria = auditoria.merge(comp[["hydro_id","stage_id","valor_cobre","base_cobre","temporal_cobre","origem_cobre","diferenca_absoluta","tolerancia","status"]],on=["hydro_id","stage_id"],how="left",validate="many_to_one")
    return ResultadoPotencia(comp,auditoria,probs,bool(completa),bool(falha))
