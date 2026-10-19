"""Referências independentes e rastreáveis para os custos incluídos na aba 2."""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path
from typing import Any


# Convenção NEWAVE arredondada, exclusiva da aba de custos de penalidades.
# Não altera constantes do conversor nem de outros módulos do validador.
FATOR = Decimal("2.63")
NUM = r"[+-]?(?:\d+(?:[.,]\d*)?|[.,]\d+)(?:[EeDd][+-]?\d+)?"
APROVADO = "Teste aprovado"
REPROVADO = "Teste reprovado"
PERIODICAS = {
    "PENALIDADE POR VIOLACAO DOS OUTROS USOS DA AGUA": "water_withdrawal_violation_cost",
    "PENALIDADE POR VIOLACAO DE VAZAO MINIMA": "outflow_violation_below_cost",
    "PENALIDADE POR VIOLACAO DE TURBINAMENTO MINIMO": "turbined_violation_below_cost",
    "PENALIDADE POR VIOLACAO DE TURBINAMENTO MAXIMO": "outflow_violation_above_cost",
    "PENALIDADE POR VIOLACAO DA EVAPORACAO": "evaporation_violation_cost",
}
REQUISITOS = {
    "DESVIO DE AGUA": "DESVIO", "ENERGIA DE VAZAO MINIMA": "VAZMIN",
    "TURBINAMENTO MINIMO": "TURBMN", "GERACAO HIDRAULICA CONTROLAVEL MINIMA": "GHMIN",
    "TURBINAMENTO MAXIMO": "TURBMX",
    "RESTRICAO ELETRICA ESPECIAL": "ELETRI",
}

REGRA_PROD_MEDIA = {
    "grandeza": "Média aritmética de PRODT por configuração NEWAVE",
    "coluna": "PRODT: produtibilidade equivalente do volume mínimo ao volume máximo, inclusive em reservatórios com volume variável",
    "formula": "PROD_MEDIA_SIN = soma(PRODT) / N; sem substituição por PDTMED ou PRODTM",
    "universo": "Conjunto completo de usinas declarado e impresso na configuração do PMO; zeros válidos incluídos; sem ponderação nem filtros do modelo convertido",
    "manual": "https://www.cepel.br/wp-content/uploads/2024/10/ManualUsuario-2.pdf",
}


class ErroLeitura(ValueError):
    pass


def conteudo(fonte: Any) -> bytes:
    if isinstance(fonte, bytes):
        return fonte
    if isinstance(fonte, (str, Path)):
        return Path(fonte).read_bytes()
    if hasattr(fonte, "getvalue"):
        return fonte.getvalue()
    fonte.seek(0)
    return fonte.read()


def texto(fonte: Any) -> str:
    b = conteudo(fonte)
    try:
        return b.decode("utf-8-sig")
    except UnicodeDecodeError:
        return b.decode("latin1")


def normalizar(valor: Any) -> str:
    s = unicodedata.normalize("NFKD", str(valor).upper())
    return " ".join("".join(c for c in s if not unicodedata.combining(c)).split())


def numero(valor: Any) -> Decimal | None:
    if valor is None or isinstance(valor, bool):
        return None
    try:
        d = Decimal(str(valor).strip().replace(",", ".").replace("D", "E").replace("d", "e"))
        return d if d.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def ler_json(fonte: Any, nome: str) -> dict:
    def unico(pares):
        obj = {}
        for chave, valor in pares:
            if chave in obj:
                raise ErroLeitura(f"Chave JSON repetida em {nome}.")
            obj[chave] = valor
        return obj
    try:
        d = json.loads(conteudo(fonte).decode("utf-8-sig"), parse_float=Decimal, object_pairs_hook=unico)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ErroLeitura(f"Não foi possível interpretar {nome}.") from exc
    if not isinstance(d, dict):
        raise ErroLeitura(f"{nome} deve conter um objeto JSON.")
    return d


@dataclass(frozen=True)
class Fonte:
    valor: Decimal | None
    origem: str
    original: Decimal | None = None
    unidade_original: str = "R$/MWh"
    formula: str = "Leitura direta; sem conversão."
    ingredientes: str = ""
    motivo: str = ""
    ree: str = "SIN"
    faixa: str = ""


def ausente(motivo: str) -> Fonte:
    return Fonte(None, "Referência NEWAVE", motivo=motivo)


def consenso(fontes: list[Fonte], motivo: str) -> Fonte:
    if not fontes:
        return ausente(motivo)
    origens="; ".join(dict.fromkeys(x.origem for x in fontes))
    evidencias="; ".join(f"REE={x.ree}, faixa={x.faixa or 'única'}: original={x.original} {x.unidade_original}, comparável={x.valor}" for x in fontes)
    if any(f.valor is None for f in fontes):
        return Fonte(None,origens,ingredientes=evidencias,motivo="; ".join(dict.fromkeys(f.motivo for f in fontes if f.valor is None and f.motivo)) or motivo)
    if len({f.valor for f in fontes}) != 1:
        return Fonte(None,origens,ingredientes=evidencias,motivo=motivo + " Há coeficientes distintos; não foi escolhida uma ocorrência arbitrária.")
    f = fontes[0]
    return replace(f, origem=origens,
                   ree=", ".join(sorted({x.ree for x in fontes})),
                   faixa=", ".join(sorted({x.faixa for x in fontes if x.faixa})))


def _meses(linha: str, cabecalho: str | None, inicio: date | None) -> dict[int, Decimal]:
    m = re.match(r"^\s*(\d{4}|POS)\s+(.+?)\s*$", linha, re.I)
    if not m:
        return {}
    if cabecalho:
        marcador = re.search(r"ANO\s*[\\/]\s*MES", cabecalho, re.I)
        meses = list(re.finditer(r"(?<!\S)(?:[1-9]|1[0-2])(?!\S)", cabecalho[marcador.end():])) if marcador else []
        if [int(x.group()) for x in meses] == list(range(1, 13)):
            finais = [marcador.end() + x.end() for x in meses]
            iniciais = [marcador.end(), *finais[:-1]]
            if min(b-a for a,b in zip(iniciais, finais)) >= 4:
                saida = {}
                for mes, a, b in zip(range(1,13), iniciais, finais):
                    raw = linha.ljust(finais[-1])[a:b].strip()
                    if raw:
                        d = numero(raw)
                        if d is None:
                            raise ErroLeitura(f"Coeficiente mensal inválido: mês {mes}.")
                        saida[mes] = d
                return saida
    tokens = m.group(2).split()
    if len(tokens) == 12:
        primeiro = 1
    elif inicio and m.group(1) == str(inicio.year) and len(tokens) == 13-inicio.month:
        primeiro = inicio.month
    else:
        raise ErroLeitura("Linha periódica sem correspondência inequívoca com os meses.")
    vals = [numero(x) for x in tokens]
    if any(v is None for v in vals):
        raise ErroLeitura("Coeficiente periódico inválido ou não finito.")
    return dict(zip(range(primeiro, 13), vals))


def calcular_media_configuracao(config, prodt, cadastro, quantidade):
    """Média da coluna PRODT do PMO, independente dos custos convertidos.

    Mantém o universo completo conferido pelo total e pelo cadastro NEWAVE.
    PDTMED e PRODTM não participam da seleção, do cálculo nem de fallbacks.
    """
    origem=f"pmo.dat: configuração {config}; tabela PRODT e cadastro hidráulico"

    def falha(motivo):
        return Fonte(None,origem,unidade_original="MW/(m³/s)",motivo=motivo)

    if not quantidade or len(prodt)!=quantidade:
        return falha("Tabela PRODT incompleta ou quantidade de usinas não declarada para conferir o universo da configuração.")
    nomes=[nome for nome,_,_ in prodt]
    if len(set(nomes))!=len(nomes):
        return falha("Nomes repetidos nas produtibilidades da configuração; média não calculada.")
    if not set(nomes).issubset(cadastro):
        return falha("Faltam dados cadastrais NEWAVE para conferir as usinas e os volumes da configuração.")
    valores=[]
    ingredientes=[]
    for nome,prodt_val,linha_prodt in prodt:
        vmin,vmax,linha_cadastro=cadastro[nome]
        if vmin is None or vmax is None or vmax<vmin:
            return falha(f"Volumes cadastrais inválidos para {nome}; média não calculada.")
        if prodt_val is None or prodt_val<0:
            return falha(f"PRODT inválida para {nome}; média não calculada.")
        valores.append(prodt_val)
        ingredientes.append(f"{nome}: PRODT={prodt_val} MW/(m³/s), linha {linha_prodt}; produtibilidade equivalente do volume mínimo ao máximo")
    with localcontext() as ctx:
        ctx.prec=50
        soma=sum(valores,Decimal(0))
        media=soma/Decimal(len(valores))
    return Fonte(media,origem,None,"MW/(m³/s)",
                 f"PROD_MEDIA_SIN(configuração {config}) = soma(PRODT) / N = {soma} / {len(valores)} = {media}",
                 f"Universo NEWAVE completo: {len(valores)} usinas; soma={soma}; zeros válidos incluídos; sem ponderação. "+"; ".join(ingredientes))


class FontesNewave:
    """Não recebe qualquer valor numérico do modelo convertido."""
    def __init__(self, pmo: Any | None, inicio: date | None = None, arquivos: dict | None = None):
        self.texto = texto(pmo) if pmo is not None else ""
        self.linhas = self.texto.splitlines()
        self.arquivos = {str(k).upper(): v for k,v in (arquivos or {}).items()}
        self.periodicas: dict[tuple[str, int | str, int], list[Fonte]] = {}
        self.deficits: dict[str, list[Fonte]] = {}
        self.bases: dict[str, list[Fonte]] = {}
        self.curvas: dict[str, Fonte] = {}
        self.codigos: set[int] = set()
        self.configs: dict[tuple[int,int], int] = {}
        self.produtos: dict[tuple[str,int], Fonte] = {}
        self.versao = "Não informada"
        self.erros: dict[str,str] = {}
        self._ler_pmo(inicio)
        self._complementos()

    def _ler_pmo(self, inicio):
        secao = ""
        campo = None
        ree = "SIN"
        faixa = ""
        requisito = None
        cabecalho = None
        config = None
        calendario = False
        deficit_ativo = deficit_iniciado = False
        tabela_prodt = False
        linhas_da_tabela=0
        prodt: dict[int, list[tuple[str,Decimal,int]]] = {}
        cadastro: dict[str, tuple[Decimal,Decimal,int]] = {}
        tabela_cadastro=False
        quantidade_usinas = None
        for n, raw in enumerate(self.linhas, 1):
            s = normalizar(raw)
            versao = re.search(r"VERSAO\s+(\d+(?:\.\d+)+)", s)
            if versao:
                self.versao = versao.group(1)
            if s.startswith("***"):
                secao = s
                campo, requisito, cabecalho = None, None, None
                calendario = False
                deficit_ativo = False
                tabela_prodt = False
                tabela_cadastro=False
            if "NOME" in s and "POSTO" in s and "VMIN" in s and "VMAX" in s and "PROD.ESP." in s:
                tabela_cadastro=True
            if tabela_cadastro and "POLINOMIO VOLUME-COTA" in s:
                tabela_cadastro=False
            if tabela_cadastro:
                cmatch=re.fullmatch(rf"\s*(.+?)\s+\d+\s+({NUM})\s+({NUM})\s+({NUM})\s+({NUM})\s+({NUM})(?:\s+.*)?",raw)
                if cmatch:
                    nome=normalizar(cmatch.group(1))
                    volumes=(numero(cmatch.group(2)),numero(cmatch.group(3)),n)
                    if nome in cadastro and cadastro[nome][:2]!=volumes[:2]:
                        raise ErroLeitura("Cadastro PMO com volumes conflitantes para a mesma usina.")
                    cadastro[nome]=volumes
            nm = re.fullmatch(r"NUMERO DE USINAS\s+(\d+)",s)
            if nm:
                quantidade_usinas=int(nm.group(1))
            if "CONFIGURACOES POR QUALQUER MODIFICACAO NA EXPANSAO" in s:
                calendario = True
            if calendario:
                p = raw.split()
                if len(p) == 13 and re.fullmatch(r"\d{4}", p[0]) and all(x.isdigit() for x in p[1:]):
                    for mes, c in enumerate(p[1:],1):
                        chave=(int(p[0]),mes)
                        if chave in self.configs and self.configs[chave]!=int(c):
                            raise ErroLeitura("Calendário NEWAVE com configurações conflitantes para o mesmo mês.")
                        self.configs[chave] = int(c)
            cm = re.fullmatch(r"CONFIGURACAO\s*:\s*(\d+)", s)
            if cm:
                config = int(cm.group(1))
                tabela_prodt=False
                linhas_da_tabela=0
            if "PRODUTIBILIDADE***" in secao and s=="USINA PRODT":
                tabela_prodt="PRODT"
                linhas_da_tabela=0
                continue
            if "PRODUTIBILIDADE***" in secao and s=="USINA PRODTM PDTMIN PDTMED PDTMAX":
                tabela_prodt=False
            if tabela_prodt and config is not None:
                pmrow=re.fullmatch(rf"\s*(.+?)\s+({NUM})\s*",raw)
                if pmrow:
                    prodt.setdefault(config,[]).append((normalizar(pmrow.group(1)),numero(pmrow.group(2)),n))
                    linhas_da_tabela+=1
                elif linhas_da_tabela and s.startswith("X-"):
                    tabela_prodt=False
                else:
                    # Valor ilegível em uma usina conhecida não é ausência legítima.
                    partes=raw.rsplit(None,1)
                    if len(partes)==2 and normalizar(partes[0]) in cadastro:
                        prodt.setdefault(config,[]).append((normalizar(partes[0]),None,n))
                        linhas_da_tabela+=1
            # Somente grandezas explicitamente declaradas, nunca inferidas de custos.
            pm = re.fullmatch(rf"(MAX_PRODTACUM_SIN)\s*[:=]\s*({NUM})", s)
            if pm and config is not None:
                chave=(pm.group(1),config)
                val=numero(pm.group(2))
                if chave in self.produtos and self.produtos[chave].valor!=val:
                    raise ErroLeitura("Produtividade NEWAVE explicitamente declarada com valores conflitantes.")
                self.produtos[chave] = Fonte(val, f"pmo.dat: linha {n}, configuração {config}, {pm.group(1)}", val, "MW/(m³/s)")
            if "DADOS REES E SUBSISTEMAS" in secao:
                if "CUSTO DO DEFICIT POR PATAMARES" in s:
                    deficit_ativo=True
                    deficit_iniciado=False
                elif deficit_ativo and deficit_iniciado and s.startswith("X-"):
                    deficit_ativo=False
                p = raw.split()
                if deficit_ativo and len(p) >= 9 and all(re.fullmatch(NUM,x) for x in p[-8:]):
                    nome = normalizar(" ".join(p[:-8]))
                    custos = [numero(x) for x in p[-8:-4]]
                    fractions = [numero(x) for x in p[-4:]]
                    indices = [i for i,(c,f) in enumerate(zip(custos,fractions)) if c != 0 or f != 0]
                    if indices:
                        deficit_iniciado=True
                        if nome in self.deficits:
                            raise ErroLeitura("Subsistema repetido na tabela de custo de déficit.")
                        self.deficits[nome] = [Fonte(custos[i], f"pmo.dat: linha {n}, subsistema {nome}, segmento {i+1}", custos[i]) for i in indices]
            if "DADOS DE PENALIDADE POR PERIODO" in secao:
                if "PRODUTIBILIDADES ACUMULADAS PARA CALCULO" in s:
                    campo=None
                if s.startswith("PENALIDADE POR VIOLACAO"):
                    campo = next((v for k,v in PERIODICAS.items() if k in s), None)
                    ree, faixa, cabecalho = "SIN", "", None
                    if campo and "(R$/HM3)*(MES/H)" not in s.replace(" ",""):
                        self.erros[campo] = "Unidade do coeficiente periódico não reconhecida no PMO."
                        campo = None
                if campo:
                    if s.startswith("REE:"):
                        ree = s.split(":",1)[1].strip()
                    elif s.startswith("PATAMAR:"):
                        faixa = s.split(":",1)[1].strip()
                    elif re.search(r"ANO\s*[\\/]\s*MES", s):
                        cabecalho = raw
                    elif re.match(r"^\s*(\d{4}|POS)\s+", raw):
                        try:
                            ano = raw.split()[0]
                            ano = int(ano) if ano.isdigit() else "POS"
                            for mes, valor in _meses(raw,cabecalho,inicio).items():
                                f = Fonte(valor*FATOR, f"pmo.dat: linha {n}, {campo}, REE={ree}, faixa={faixa or 'única'}, {ano}-{mes:02d}", valor,
                                          "(R$/hm³)·(mês/h)", f"{valor} × {FATOR} = {valor*FATOR}", f"C_M3S2HM3={FATOR}; convenção NEWAVE arredondada; exclusiva desta aba", ree=ree, faixa=faixa)
                                self.periodicas.setdefault((campo,ano,mes),[]).append(f)
                        except ErroLeitura as exc:
                            self.erros[campo] = f"pmo.dat, linha {n}: {exc}"
            if "DADOS DE PENALIDADE***" in secao:
                if s.startswith("REQUISITO:"):
                    requisito = REQUISITOS.get(s.split(":",1)[1].strip())
                if requisito:
                    m = re.match(rf"(.+?)\s+(?:SIM|NAO)\s+({NUM})(.*)", s)
                    if m:
                        resto = m.group(3).split()
                        pat = resto[0] if requisito == "GHMIN" and resto and resto[0].isdigit() else ""
                        val = numero(m.group(2))
                        un = "R$/MWh" if "MWH" in s else ("(R$/hm³)·(mês/h)" if "HM3" in s else "Não identificada")
                        self.bases.setdefault(requisito,[]).append(Fonte(val,f"pmo.dat: linha {n}, {requisito}, REE={m.group(1).strip()}, patamar={pat or 'único'}",val,un,ree=m.group(1).strip(),faixa=pat))
                        # A segunda faixa não pode ser descartada.
                        if requisito == "VAZMIN" and resto and re.fullmatch(NUM,resto[0]):
                            val2=numero(resto[0])
                            self.bases[requisito].append(Fonte(val2,f"pmo.dat: linha {n}, VAZMIN, REE={m.group(1).strip()}, faixa=2",val2,un,ree=m.group(1).strip(),faixa="2"))
                    scalar = re.search(rf"PENALIDADE\s*\([^)]*MWH\)\s*:\s*({NUM})",s)
                    if scalar:
                        val=numero(scalar.group(1))
                        self.bases.setdefault(requisito,[]).append(Fonte(val,f"pmo.dat: linha {n}, {requisito}",val))
            if "DADOS DE CURVA GUIA" in secao:
                if s.startswith("REE:"):
                    ree=s.split(":",1)[1].strip()
                m=re.search(rf"PENALIDADE POR VIOLACAO DA CURVA.*?:\s*({NUM})",s)
                if m:
                    val=numero(m.group(1))
                    f=Fonte(val,f"pmo.dat: linha {n}, curva guia, REE={ree}",val,ree=ree)
                    if ree in self.curvas and self.curvas[ree].valor != val:
                        f=ausente(f"Custos conflitantes de curva guia para {ree}.")
                    self.curvas[ree]=f
            if "RESTRICOES ELETRICAS ESPECIAIS" in secao:
                m=re.match(r"^\s*(\d+)\s+\d{2}/\d{4}\s+\d+\s+",raw)
                if m:
                    self.codigos.add(int(m.group(1)))
        anos=[k[1] for k in self.periodicas if isinstance(k[1],int)]
        self.ultimo_ano=max(anos) if anos else None
        for cfg, linhas in prodt.items():
            self.produtos.setdefault(("PROD_MEDIA_SIN",cfg),calcular_media_configuracao(cfg,linhas,cadastro,quantidade_usinas))

    def _complementos(self):
        """Leitores fixos do deck, sem escolher entre custos conflitantes."""
        ree_nomes={}
        if "REE.DAT" in self.arquivos:
            for raw in texto(self.arquivos["REE.DAT"]).splitlines():
                m=re.match(r"^\s*(\d+)\s+(\S+)\s+\d+",raw)
                if m and int(m.group(1)) < 999:
                    ree_nomes[int(m.group(1))]=normalizar(m.group(2))
        if "PENALID.DAT" in self.arquivos:
            linhas=texto(self.arquivos["PENALID.DAT"]).splitlines()
            for chave in ("DESVIO","VAZMIN","TURBMN","TURBMX","GHMIN","ELETRI"):
                if self.bases.get(chave):
                    continue
                refs=[]
                for n,raw in enumerate(linhas,1):
                    if raw[:7].strip().upper()!=chave:
                        continue
                    val=numero(raw[14:22].strip())
                    codigo=raw[36:39].strip()
                    nome=ree_nomes.get(int(codigo),f"código {codigo}") if codigo.isdigit() else "SIN"
                    patamar=raw[42:44].strip()
                    energeticos=[raw[14:22].strip(),raw[24:32].strip()]
                    volumetricos=[raw[46:54].strip(),raw[56:64].strip()]
                    for i,(e,v) in enumerate(zip(energeticos,volumetricos),1):
                        if not e and not v:
                            continue
                        valor=numero(v if v else e)
                        un="(R$/hm³)·(mês/h)" if v else "R$/MWh"
                        motivo=""
                        if e and v:
                            motivo="PENALID.DAT informa custos nas duas unidades sem precedência demonstrada para esta referência."
                        refs.append(Fonte(None if motivo else valor,f"PENALID.DAT: linha {n}, {chave}, REE={nome}, faixa={i}, patamar={patamar or 'todos'}",valor,un,motivo=motivo,ree=nome,faixa=f"{i}; carga={patamar or 'todos'}"))
                if refs:
                    self.bases[chave]=refs
        if "SISTEMA.DAT" in self.arquivos and not self.deficits:
            ativo=False
            for n,raw in enumerate(texto(self.arquivos["SISTEMA.DAT"]).splitlines(),1):
                if "CUSTO DO DEFICIT" == normalizar(raw):
                    ativo=True
                    continue
                if not ativo:
                    continue
                if raw.strip()=="999":
                    break
                p=raw.split()
                if len(p)>=11 and p[0].isdigit() and p[-9]=="0":
                    nome=normalizar(" ".join(p[1:-9]))
                    if nome in self.deficits:
                        raise ErroLeitura("SISTEMA.DAT: subsistema repetido na tabela de custos.")
                    cs=[numero(x) for x in p[-8:-4]]
                    fs=[numero(x) for x in p[-4:]]
                    self.deficits[nome]=[Fonte(c,f"SISTEMA.DAT: linha {n}, {nome}, segmento {i+1}",c) for i,(c,f) in enumerate(zip(cs,fs)) if c!=0 or f!=0]
        if "CURVA.DAT" in self.arquivos:
            ativo=False
            do_pmo=set(self.curvas)
            for n,raw in enumerate(texto(self.arquivos["CURVA.DAT"]).splitlines(),1):
                s=normalizar(raw)
                if s=="SISTEMA CUSTO":
                    ativo=True
                    continue
                if ativo and raw.strip()=="999":
                    break
                m=re.match(rf"^\s*(\d+)\s+({NUM})\s*$",raw)
                if ativo and m:
                    codigo=int(m.group(1))
                    nome=ree_nomes.get(codigo)
                    if nome and nome not in do_pmo:
                        v=numero(m.group(2))
                        f=Fonte(v,f"CURVA.DAT: linha {n}, REE={nome}; identificação em REE.DAT",v,ree=nome)
                        if nome in self.curvas and self.curvas[nome].valor!=v:
                            f=ausente(f"CURVA.DAT: custos conflitantes para {nome}.")
                        self.curvas[nome]=f

    def produtividade(self, grandeza: str, d: date) -> Fonte:
        config=self.configs.get((d.year,d.month))
        if config is not None and (grandeza,config) in self.produtos:
            return self.produtos[(grandeza,config)]
        return ausente(f"{grandeza} não estabelecida por fonte NEWAVE explícita para {d:%Y-%m}. A composição da grandeza exige comprovação; não foi inferida dos custos do novo modelo.")

    def periodica(self, campo: str, d: date, ree: str | None = None) -> Fonte:
        if campo in self.erros:
            return ausente(self.erros[campo])
        ano=d.year
        chave=(campo,ano,d.month)
        if chave not in self.periodicas and self.ultimo_ano is not None and ano>self.ultimo_ano:
            chave=(campo,"POS",d.month)
        refs=self.periodicas.get(chave,[])
        if ree:
            refs=[f for f in refs if f.ree in ("SIN",ree)]
        if refs:
            return consenso(refs,"Referência periódica sem correspondência inequívoca de REE/faixa.")
        # Não usar uma base quando há uma matriz, porém falta o período pedido.
        if any(k[0]==campo for k in self.periodicas):
            return ausente(f"Não há coeficiente periódico para {d:%Y-%m}; nenhuma extensão temporal foi presumida.")
        chave_base={"water_withdrawal_violation_cost":"DESVIO","outflow_violation_below_cost":"VAZMIN",
                    "turbined_violation_below_cost":"TURBMN","outflow_violation_above_cost":"TURBMX"}.get(campo)
        if chave_base:
            fs=self.bases.get(chave_base,[])
            if ree:
                fs=[f for f in fs if f.ree in (ree,"SIN")]
            base=consenso(fs,f"Penalidade-base {chave_base} ausente ou sem correspondência de REE/faixa.")
            if base.valor is None:
                return base
            if base.unidade_original=="(R$/hm³)·(mês/h)":
                return replace(base,valor=base.valor*FATOR,formula=f"{base.valor} × {FATOR}")
            if base.unidade_original!="R$/MWh":
                return ausente("Unidade da penalidade-base não estabelecida.")
            grandeza="MAX_PRODTACUM_SIN" if chave_base=="DESVIO" else "PROD_MEDIA_SIN"
            prod=self.produtividade(grandeza,d)
            if prod.valor is None:
                return prod
            return Fonte(base.valor*prod.valor,base.origem+"; "+prod.origem,base.valor,base.unidade_original,
                         f"{base.valor} × {prod.valor} = {base.valor*prod.valor}", f"{grandeza}={prod.valor}",ree=base.ree,faixa=base.faixa)
        if campo=="evaporation_violation_cost":
            costs=[f.valor for fs in self.deficits.values() for f in fs]
            prod=self.produtividade("MAX_PRODTACUM_SIN",d)
            if not costs or any(v is None for v in costs) or prod.valor is None:
                return ausente("Faltam custo máximo de déficit ou MAX_PRODTACUM_SIN demonstrável para calcular a evaporação.")
            val=Decimal(10)*max(costs)*prod.valor
            return Fonte(val,"Manual NEWAVE, fórmula da evaporação; "+prod.origem,None,"Fórmula",f"10 × {max(costs)} × {prod.valor} = {val}","MAX_CUSTO_DEFICIT obtido do NEWAVE")
        return ausente("Referência periódica não encontrada.")
