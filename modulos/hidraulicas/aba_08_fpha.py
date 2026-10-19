"""Validação independente do modelo de produção e da janela volumétrica FPHA."""
from __future__ import annotations

from app_unificada.integracao import entrada_compartilhada, arquivos_compartilhados, estado, widget
import hashlib
import io
import json
import re
import tempfile
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zipfile import BadZipFile, ZipFile

import pandas as pd

from .aba_07_polinomios_jusante import ler_universo_pmo, montar_mapeamento


IGUAL = "Coincidente"
DIVERGENTE = "Divergente"
NAO_MAPEADA = "Usina não mapeada"
AUSENTE = "Ausente no Novo Modelo"
SOMENTE = "Somente no Novo Modelo"
NC = "Não comparável"
NA = "Não se aplica"
STATUS = [IGUAL, DIVERGENTE, NAO_MAPEADA, AUSENTE, SOMENTE, NC, NA]
FPHA = "fpha"
CONSTANTE = "constant_productivity"
MODELOS = {FPHA, CONSTANTE, "linearized_head"}


class ErroAba08(ValueError):
    """Erro que impede interpretar com segurança um arquivo de entrada."""


@dataclass
class ResultadoAba08:
    resumo: pd.DataFrame
    periodos: pd.DataFrame
    mapeamento: pd.DataFrame
    diagnosticos: pd.DataFrame
    exclusoes: pd.DataFrame
    arquivos_usados: pd.DataFrame
    tolerancia: float
    resolucoes_csv: tuple[str, ...]
    total_elegiveis: int

    @property
    def aprovada(self):
        return (not self.resumo.empty and self.resumo.status_geral.eq(IGUAL).all()
                and not self.diagnosticos.bloqueante.any())


def _decimal(valor, contexto):
    try:
        if isinstance(valor, bool):
            raise ValueError
        n = Decimal(str(valor).strip())
        if not n.is_finite():
            raise ValueError
        return n
    except (ValueError, InvalidOperation, TypeError) as exc:
        raise ErroAba08(f"{contexto}: número inválido ({valor!r}).") from exc


def _inteiro(valor, contexto):
    n = _decimal(valor, contexto)
    if n != n.to_integral_value() or n < 0:
        raise ErroAba08(f"{contexto}: esperado inteiro não negativo ({valor!r}).")
    return int(n)


def _nome(valor):
    return " ".join(valor.upper().split()) if isinstance(valor, str) else ""


def _texto(conteudo):
    try:
        return conteudo.decode("utf-8-sig")
    except UnicodeDecodeError:
        return conteudo.decode("latin-1")


def _json(conteudo, fonte):
    if not conteudo or not conteudo.strip():
        raise ErroAba08(f"{fonte} está vazio.")
    def objeto(pares):
        d = {}
        for k, v in pares:
            if k in d:
                raise ValueError(f"campo JSON duplicado: {k}.")
            d[k] = v
        return d
    try:
        j = json.loads(conteudo.decode("utf-8-sig"), parse_float=Decimal, object_pairs_hook=objeto)
        if not isinstance(j, dict):
            raise ValueError("a raiz deve ser um objeto")
        return j
    except (UnicodeDecodeError, ValueError) as exc:
        raise ErroAba08(f"{fonte}: {exc}") from exc


def ler_fpha_eco(conteudo: bytes) -> pd.DataFrame:
    """Lê o relatório de 15 campos, verificando os dois níveis de cabeçalho."""
    if not conteudo or not conteudo.strip():
        raise ErroAba08("fpha_eco.csv está vazio.")
    topo = janela = False
    linhas = []
    for linha, bruto in enumerate(_texto(conteudo).splitlines(), 1):
        if ";" not in bruto:
            if topo and janela and re.match(r"^\s*[+\-]?\d", bruto):
                raise ErroAba08(f"fpha_eco.csv linha {linha}: registro sem delimitador ponto e vírgula.")
            continue
        campos = [c.strip() for c in bruto.split(";")]
        if campos[-1] == "":
            campos.pop()
        upper = [c.upper() for c in campos]
        if upper[0] == "USIH":
            if len(campos) != 15 or upper[1:3] != ["IPER", "NOME"]:
                raise ErroAba08(f"fpha_eco.csv linha {linha}: cabeçalho USIH/IPER/Nome incompatível.")
            topo, janela = True, False
            if upper[11:13] == ["VMIN", "VMAX"]:
                if upper[8:10] != ["QMIN", "QMAX"]:
                    raise ErroAba08(f"fpha_eco.csv linha {linha}: layout de colunas incompatível.")
                janela = True
            continue
        if "VMIN" in upper or "VMAX" in upper:
            if not topo or len(campos) != 15 or upper[11:13] != ["VMIN", "VMAX"] or upper[8:10] != ["QMIN", "QMAX"]:
                raise ErroAba08(f"fpha_eco.csv linha {linha}: posições de Vmin/Vmax incompatíveis.")
            janela = True
            continue
        if not campos[0] and len(campos) > 1 and campos[1].isdigit():
            raise ErroAba08(f"fpha_eco.csv linha {linha}: USIH ausente em registro de dados.")
        if not campos[0] or campos[0].startswith(("-", "&", "*")) and not re.match(r"^[+-]?\d", campos[0]):
            continue
        # Não descarta linha com IPER numérico ou uma linha de tabela após o cabeçalho.
        candidata = bool(re.match(r"^[+\-\d.]", campos[0])) or (len(campos) > 1 and campos[1].isdigit())
        if not candidata and not (topo and janela and len(campos) >= 3):
            continue
        if not (topo and janela) or len(campos) != 15:
            raise ErroAba08(f"fpha_eco.csv linha {linha}: registro inválido ou sem cabeçalho reconhecido.")
        code = _inteiro(campos[0], f"CSV linha {linha}, USIH")
        iper = _inteiro(campos[1], f"CSV linha {linha}, IPER")
        if iper < 1 or not campos[2]:
            raise ErroAba08(f"CSV linha {linha}: IPER deve ser positivo e o nome não pode estar vazio.")
        motivo = ""
        try:
            vmin = _decimal(campos[11], f"CSV linha {linha}, Vmin")
            vmax = _decimal(campos[12], f"CSV linha {linha}, Vmax")
            if vmin > vmax:
                raise ErroAba08(f"CSV linha {linha}: VMIN maior que VMAX.")
        except ErroAba08 as exc:
            vmin = vmax = None
            motivo = str(exc)
        linhas.append(dict(newave_code=code, newave_name=campos[2], iper=iper,
                           newave_volume_min_hm3=float(vmin) if vmin is not None else None,
                           newave_volume_max_hm3=float(vmax) if vmax is not None else None,
                           vmin_texto=campos[11], vmax_texto=campos[12], linha_csv=linha, erro_csv=motivo))
    df = pd.DataFrame(linhas)
    if df.empty:
        raise ErroAba08("fpha_eco.csv não contém registros válidos identificáveis.")
    duplicadas = df[df.duplicated(["newave_code", "iper"], keep=False)]
    if not duplicadas.empty:
        raise ErroAba08(f"CSV: chave (USIH, IPER) duplicada nas linhas {duplicadas.linha_csv.head(8).tolist()}.")
    return df


def ler_dger(conteudo: bytes) -> tuple[pd.Timestamp, int, str]:
    if not conteudo:
        raise ErroAba08("DGER.DAT/ZIP está vazio.")
    nome = "DGER.DAT"
    if conteudo.startswith(b"PK"):
        try:
            with ZipFile(io.BytesIO(conteudo)) as z:
                candidatos = [n for n in z.namelist() if not n.endswith("/") and n.replace("\\", "/").split("/")[-1].lower() == "dger.dat"]
                if len(candidatos) != 1:
                    raise ErroAba08(f"ZIP NEWAVE: esperado um único DGER.DAT; encontrados {len(candidatos)}: {candidatos}.")
                nome = candidatos[0]
                conteudo = z.read(nome)
        except BadZipFile as exc:
            raise ErroAba08("ZIP NEWAVE corrompido.") from exc
    try:
        from inewave.newave import Dger
        with tempfile.TemporaryDirectory(prefix="aba8_dger_") as tmp:
            p = Path(tmp) / "DGER.DAT"
            p.write_bytes(conteudo)
            d = Dger.read(str(p))
        ano, mes = int(d.ano_inicio_estudo), int(d.mes_inicio_estudo)
        anos, pos = int(d.num_anos_estudo), int(d.num_anos_pos_estudo or 0)
        inicio = pd.Timestamp(year=ano, month=mes, day=1)
        horizonte = anos * 12 - mes + 1 + pos * 12
        if horizonte <= 0:
            raise ValueError("horizonte inválido")
        return inicio, horizonte, nome
    except Exception as exc:
        raise ErroAba08(f"Não foi possível ler DGER.DAT: {exc}") from exc


def ler_stages(conteudo: bytes) -> pd.DataFrame:
    j = _json(conteudo, "stages.json")
    defs = j.get("season_definitions", {})
    if not isinstance(defs, dict) or defs.get("cycle_type") != "monthly":
        raise ErroAba08("stages.json: necessário calendário de estações mensais.")
    seasons = defs.get("seasons")
    if not isinstance(seasons, list) or len(seasons) != 12:
        raise ErroAba08("stages.json: necessárias 12 definições mensais de estação.")
    meses = {}
    for s in seasons:
        if not isinstance(s, dict):
            raise ErroAba08("stages.json: estação inválida.")
        ident = _inteiro(s.get("id"), "ID da estação")
        mes = _inteiro(s.get("month_start"), "Mês da estação")
        if ident in meses or mes not in range(1, 13) or mes in meses.values():
            raise ErroAba08("stages.json: ID ou mês de estação duplicado/inválido.")
        meses[ident] = mes
    registros = j.get("stages")
    if not isinstance(registros, list) or not registros:
        raise ErroAba08("stages.json: lista de estágios ausente ou vazia.")
    saida = []
    for r in registros:
        if not isinstance(r, dict):
            raise ErroAba08("stages.json: registro inválido.")
        ident = _inteiro(r.get("id"), "stage_id")
        sid = _inteiro(r.get("season_id"), f"season_id do estágio {ident}")
        try:
            ini, fim = pd.Timestamp(r["start_date"]), pd.Timestamp(r["end_date"])
            if pd.isna(ini) or pd.isna(fim) or ini.day != 1 or ini.tz is not None or fim != ini + pd.offsets.MonthBegin(1):
                raise ValueError("datas não representam um mês completo")
        except (ValueError, KeyError, TypeError) as exc:
            raise ErroAba08(f"stages.json: datas inválidas no estágio {ident}: {exc}") from exc
        erro = "" if meses.get(sid) == ini.month else "season_id incompatível com o mês do estágio"
        saida.append(dict(stage_id=ident, season_id=sid, data=ini, periodo=ini.strftime("%Y-%m"), erro_calendario=erro))
    df = pd.DataFrame(saida)
    if df.stage_id.duplicated().any() or df.data.duplicated().any():
        raise ErroAba08("stages.json: ID ou data de estágio duplicado.")
    if not df.stage_id.is_monotonic_increasing or not df.data.is_monotonic_increasing:
        raise ErroAba08("stages.json: estágios fora de ordem por ID ou data.")
    df.attrs["season_ids"] = set(meses)
    return df


def ler_hydros(conteudo):
    j = _json(conteudo, "hydros.json")
    registros = j.get("hydros")
    if not isinstance(registros, list) or not registros:
        raise ErroAba08("hydros.json: lista hydros ausente ou vazia.")
    por_id, nomes = {}, []
    for r in registros:
        if not isinstance(r, dict):
            raise ErroAba08("hydros.json: registro inválido.")
        ident = _inteiro(r.get("id"), "hydros.json: id")
        nomes.append(dict(hydro_id=ident, cobre_name=r.get("name")))
        if ident in por_id:
            por_id[ident] = {"erro": f"hydros.json: hydro_id duplicado {ident}"}
        else:
            por_id[ident] = r
    return por_id, pd.DataFrame(nomes)


def ler_modelos(conteudo):
    j = _json(conteudo, "hydro_production_models.json")
    registros = j.get("production_models")
    if not isinstance(registros, list) or not registros:
        raise ErroAba08("hydro_production_models.json: lista production_models ausente ou vazia.")
    modelos = {}
    for r in registros:
        if not isinstance(r, dict):
            raise ErroAba08("hydro_production_models.json: registro inválido.")
        ident = _inteiro(r.get("hydro_id"), "production_models: hydro_id")
        modelos[ident] = {"erro": f"hydro_id {ident} duplicado em production_models"} if ident in modelos else r
    return modelos


def preparar_modelo(registro, calendario):
    if registro is None:
        return {"erro": "Usina sem entrada em hydro_production_models.json", "ausente": True}
    if "erro" in registro:
        return registro
    modo = registro.get("selection_mode")
    try:
        if modo == "stage_ranges":
            faixas = registro.get("stage_ranges")
            if not isinstance(faixas, list) or not faixas:
                raise ErroAba08("stage_ranges ausente ou vazio")
            anteriores, preparadas = None, []
            for i, r in enumerate(faixas):
                if not isinstance(r, dict):
                    raise ErroAba08("faixa inválida")
                ini = _inteiro(r.get("start_stage_id"), "Início da faixa")
                fim = int(calendario.stage_id.max()) if r.get("end_stage_id") is None else _inteiro(r["end_stage_id"], "Fim da faixa")
                if fim < ini or anteriores is not None and ini <= anteriores:
                    raise ErroAba08("Faixa inválida, fora de ordem ou sobreposta (extremos inclusivos)")
                anteriores = fim
                preparadas.append((ini, fim, r, f"stage_ranges[{i}]"))
            return {"modo": modo, "faixas": preparadas}
        if modo == "seasonal":
            seasons = registro.get("seasons")
            if not isinstance(seasons, list) or not isinstance(registro.get("default_model"), str) or registro["default_model"] not in MODELOS:
                raise ErroAba08("seasons ou default_model inválido")
            por_estacao = {}
            for i, r in enumerate(seasons):
                if not isinstance(r, dict):
                    raise ErroAba08("Configuração de estação inválida")
                sid = _inteiro(r.get("season_id"), "season_id da configuração")
                if sid in por_estacao:
                    raise ErroAba08(f"season_id duplicado {sid}")
                if sid not in set(calendario.season_id):
                    # A estação pode estar fora de um horizonte menor que um ano;
                    # a lista completa de definições é conservada pelo calendário.
                    if sid not in calendario.attrs.get("season_ids", set(calendario.season_id)):
                        raise ErroAba08(f"season_id desconhecido {sid}")
                por_estacao[sid] = (r, f"seasons[{i}]")
            return {"modo": modo, "seasons": por_estacao, "default_model": registro["default_model"]}
        raise ErroAba08(f"selection_mode desconhecido: {modo!r}")
    except ErroAba08 as exc:
        return {"erro": str(exc), "modo": modo}


def resolver_modelo(preparado, stage_id, season_id):
    if preparado.get("erro"):
        return None, "", preparado["erro"]
    if preparado["modo"] == "stage_ranges":
        for ini, fim, r, origem in preparado["faixas"]:
            if ini <= stage_id <= fim:
                return r, origem, ""
        return None, "", "Estágio sem cobertura em stage_ranges"
    return (*preparado["seasons"].get(season_id, ({"model": preparado["default_model"]}, "default_model")), "")


def _janela(config):
    f = config.get("fpha_config") if isinstance(config, dict) else None
    w = f.get("fitting_window") if isinstance(f, dict) else None
    if not isinstance(w, dict) or w.get("volume_min_hm3") is None or w.get("volume_max_hm3") is None:
        raise ErroAba08("Janela explícita ausente")
    if w.get("volume_min_percentile") is not None or w.get("volume_max_percentile") is not None:
        raise ErroAba08("Janela ambígua: limites absolutos e percentis simultâneos")
    lo, hi = _decimal(w["volume_min_hm3"], "VMIN Novo Modelo"), _decimal(w["volume_max_hm3"], "VMAX Novo Modelo")
    if lo > hi:
        raise ErroAba08("VMIN Novo Modelo maior que VMAX Novo Modelo")
    return lo, hi


def _consolidar(status):
    ordem = {NA: 0, IGUAL: 1, NC: 2, DIVERGENTE: 3, AUSENTE: 4, SOMENTE: 4, NAO_MAPEADA: 5}
    return max(status, key=lambda x: ordem[x]) if status else NC


def comparar(csv_df, modelos, hydros, nomes_cb, universo, calendario, inicio, horizonte,
             tolerancia=0.05, tolerancia_referencia=1e-6):
    # O último argumento é mantido somente para compatibilidade com chamadas
    # existentes; a referência e o modo de seleção não são mais comparados.
    tol = _decimal(tolerancia, "Tolerância da janela")
    if tol < 0:
        raise ErroAba08("A tolerância não pode ser negativa.")
    elegiveis = set(universo.loc[universo.elegivel, "codigo_newave"].astype(int))
    if not elegiveis:
        raise ErroAba08("O PMO não possui usinas elegíveis pela regra da Aba 1.")
    nomes_nw = universo[["codigo_newave", "nome_usina"]].rename(columns={"codigo_newave": "newave_code", "nome_usina": "newave_name"})
    mapa = montar_mapeamento(nomes_nw, nomes_cb, elegiveis, set(hydros) | set(modelos))
    mapa["mapping_reason"] = mapa.mapping_reason.str.replace("HIDR.DAT", "pmo.dat", regex=False)
    ids_ambiguos = set(nomes_cb.loc[nomes_cb.hydro_id.duplicated(keep=False), "hydro_id"])
    ambiguos = mapa.hydro_id.isin(ids_ambiguos)
    mapa.loc[ambiguos, "mapping_status"] = NAO_MAPEADA
    mapa.loc[ambiguos, "mapping_reason"] = "hydro_id duplicado no hydros.json"
    excl = []
    for code, grupo in csv_df[~csv_df.newave_code.isin(elegiveis)].groupby("newave_code"):
        excl.append(dict(origem="NEWAVE", newave_code=code, hydro_id=None, hydro_name=grupo.iloc[0].newave_name,
                         registros=len(grupo), motivo="Fora do universo elegível da Aba 1"))
    fora = mapa.newave_code.notna() & ~mapa.newave_code.isin(elegiveis) & mapa.mapping_status.eq("Mapeada")
    for r in mapa[fora].itertuples():
        excl.append(dict(origem="Novo Modelo", newave_code=r.newave_code, hydro_id=r.hydro_id, hydro_name=r.hydro_name,
                         registros=1, motivo="Fora do universo elegível da Aba 1"))
    mapa = mapa[~fora].copy()
    dados = csv_df[csv_df.newave_code.isin(elegiveis)].copy()
    if dados.empty:
        raise ErroAba08("O CSV não possui registros FPHA de usinas elegíveis; confirme se os arquivos pertencem ao mesmo estudo.")
    iper_inicial = inicio.month
    iper_min = int(dados.iper.min())
    iper_max = int(dados.iper.max())
    iper_final = iper_inicial + horizonte - 1
    if iper_min < iper_inicial or iper_max > iper_final:
        raise ErroAba08(
            f"Faixa IPER {iper_min}–{iper_max} ultrapassa o horizonte do DGER "
            f"({iper_inicial}–{iper_final}, {horizonte} meses)."
        )
    # O IPER é numerado a partir de janeiro do primeiro ano, mesmo quando o
    # estudo começa em outro mês. Inclui as lacunas desde o primeiro IPER
    # esperado pelo DGER; nunca preenche janelas NEWAVE ausentes.
    datas = [
        (i, inicio + pd.offsets.MonthBegin(i - iper_inicial))
        for i in range(iper_inicial, iper_max + 1)
    ]
    por_data = {r.data: r for r in calendario.itertuples()}
    diag = []
    def aviso(motivo, code=None, ident=None, iper=None, bloqueante=True):
        diag.append(dict(newave_code=code, hydro_id=ident, iper=iper, motivo=motivo, bloqueante=bloqueante))
    for i, data in datas:
        if data not in por_data:
            aviso(f"Mês {data:%Y-%m} ausente de stages.json", iper=i)
        elif por_data[data].erro_calendario:
            aviso(por_data[data].erro_calendario, iper=i)
    for r in calendario.itertuples():
        if r.data < inicio:
            aviso(f"Estágio {r.stage_id} anterior ao início do DGER")
        elif r.data > datas[-1][1]:
            aviso(f"Estágio {r.stage_id} ({r.periodo}) fora da cobertura do CSV; janela não avaliada")
    presentes = set(dados.newave_code)
    presentes_validos = set(dados.loc[dados.erro_csv.eq(""), "newave_code"])
    indice = {(r.newave_code, r.iper): r for r in dados.itertuples()}
    resumos, linhas = [], []
    for m in mapa.itertuples():
        code = int(m.newave_code) if pd.notna(m.newave_code) else None
        ident = int(m.hydro_id) if pd.notna(m.hydro_id) else None
        elegivel = code in elegiveis
        esperado = FPHA if code in presentes_validos else CONSTANTE if elegivel and code not in presentes else None
        base = dict(newave_code=code, hydro_id=ident, hydro_name=m.hydro_name, elegivel=elegivel,
                    presente_fpha_eco=code in presentes, modelo_esperado=esperado)
        if not elegivel or m.mapping_status != "Mapeada":
            somente = code is None and ident is not None and m.mapping_reason == "Nome sem correspondência no pmo.dat"
            st = SOMENTE if somente else NAO_MAPEADA
            motivo = m.mapping_reason or "Usina somente no Novo Modelo"
            aviso(motivo, code, ident)
            resumos.append(dict(**base, modelo_cobre=None, status_modelo=st, status_janela=NC,
                                periodos_com_janela_divergente=0, status_geral=st, motivo=motivo))
            continue
        hydro = hydros[ident]
        registro = modelos.get(ident)
        preparado = preparar_modelo(registro, calendario)
        declaracao = hydro.get("generation") or {}
        declarado = declaracao.get("model") if isinstance(declaracao, dict) else None
        motivos, bloco, modelos_encontrados = [], [], set()
        for iper, data in datas:
            nw = indice.get((code, iper))
            stage = por_data.get(data)
            config, _, erro = (None, "", "Mês ausente de stages.json")
            if stage is not None:
                config, _, erro = resolver_modelo(preparado, stage.stage_id, stage.season_id)
                if stage.erro_calendario:
                    config, erro = None, stage.erro_calendario
            efetivo = config.get("model") if config else None
            if efetivo:
                modelos_encontrados.add(str(efetivo))
            motivos_linha = [erro] if erro else []
            status_modelo = AUSENTE if preparado.get("ausente") else NC if erro else IGUAL
            if not erro:
                if esperado is None:
                    status_modelo = NC
                    motivos_linha.append("Não há registro CSV válido para determinar o modelo esperado")
                elif not isinstance(efetivo, str) or not isinstance(declarado, str) or efetivo not in MODELOS or declarado not in MODELOS:
                    status_modelo = NC
                    motivos_linha.append("Modelo ausente ou desconhecido na configuração ou em generation.model")
                elif efetivo != esperado or declarado != esperado or efetivo != declarado:
                    status_modelo = DIVERGENTE
                    motivos_linha.append("Modelo efetivo ou generation.model difere do modelo esperado")
            r = dict(newave_code=code, hydro_id=ident, hydro_name=m.hydro_name, iper=iper,
                     periodo=data.strftime("%Y-%m"), stage_id=stage.stage_id if stage else None,
                     season_id=stage.season_id if stage else None, modelo_esperado=esperado,
                     modelo_cobre=efetivo, modelo_hydros=declarado,
                     status_modelo=status_modelo, linha_csv=nw.linha_csv if nw else None,
                     newave_volume_min_hm3=nw.newave_volume_min_hm3 if nw else None,
                     newave_volume_max_hm3=nw.newave_volume_max_hm3 if nw else None,
                     cobre_volume_min_hm3=None, cobre_volume_max_hm3=None,
                     diferenca_vmin_hm3=None, diferenca_vmax_hm3=None,
                     vmin_texto=nw.vmin_texto if nw else "", vmax_texto=nw.vmax_texto if nw else "",
                     status_vmin=NA, status_vmax=NA, status_janela=NA)
            if esperado != CONSTANTE:
                r.update(status_vmin=NC, status_vmax=NC, status_janela=NC)
                erro_nw = ("Registro FPHA ausente nesse IPER" if nw is None else nw.erro_csv)
                if nw is not None and _nome(nw.newave_name) != _nome(m.newave_name):
                    erro_nw = "Nome do CSV não corresponde ao código/nome no PMO"
                if erro_nw:
                    motivos_linha.append(erro_nw)
                try:
                    if efetivo != FPHA:
                        raise ErroAba08("Janela não comparável: modelo efetivo não é FPHA")
                    lo, hi = _janela(config)
                    r.update(cobre_volume_min_hm3=float(lo), cobre_volume_max_hm3=float(hi))
                    if not erro_nw:
                        diflo = abs(_decimal(nw.vmin_texto, "VMIN NEWAVE") - lo)
                        difhi = abs(_decimal(nw.vmax_texto, "VMAX NEWAVE") - hi)
                        r.update(diferenca_vmin_hm3=float(diflo), diferenca_vmax_hm3=float(difhi),
                                 status_vmin=IGUAL if diflo <= tol else DIVERGENTE,
                                 status_vmax=IGUAL if difhi <= tol else DIVERGENTE)
                        r["status_janela"] = _consolidar([r["status_vmin"], r["status_vmax"]])
                        if r["status_janela"] == DIVERGENTE:
                            motivos_linha.append("VMIN ou VMAX fora da tolerância")
                except ErroAba08 as exc:
                    motivos_linha.append(str(exc))
            r["status_geral"] = _consolidar([status_modelo, r["status_janela"]])
            r["motivo"] = " | ".join(dict.fromkeys(motivos_linha))
            if motivos_linha:
                aviso(r["motivo"], code, ident, iper)
                motivos.extend(motivos_linha)
            bloco.append(r)
        sm = _consolidar([r["status_modelo"] for r in bloco])
        sj = _consolidar([r["status_janela"] for r in bloco])
        resumos.append(dict(**base, modelo_cobre=" | ".join(sorted(modelos_encontrados)), status_modelo=sm,
                            status_janela=sj,
                            periodos_com_janela_divergente=sum(r["status_janela"] == DIVERGENTE for r in bloco),
                            status_geral=_consolidar([sm, sj]), motivo=" | ".join(dict.fromkeys(motivos))))
        linhas.extend(bloco)
    resumo, periodos = pd.DataFrame(resumos), pd.DataFrame(linhas)
    for df in (resumo, periodos, mapa):
        for col in ("newave_code", "hydro_id", "stage_id", "season_id", "iper", "linha_csv"):
            if col in df:
                df[col] = df[col].astype("Int64")
    resolucoes = tuple(sorted({str(Decimal(1).scaleb(_decimal(v, "Volume CSV").as_tuple().exponent))
                              for col in ("vmin_texto", "vmax_texto") for v in dados.loc[dados.erro_csv.eq(""), col]}))
    return ResultadoAba08(resumo, periodos, mapa,
                           pd.DataFrame(diag, columns=["newave_code", "hydro_id", "iper", "motivo", "bloqueante"]),
                           pd.DataFrame(excl, columns=["origem", "newave_code", "hydro_id", "hydro_name", "registros", "motivo"]),
                           pd.DataFrame(), float(tol), resolucoes, len(elegiveis))


def executar_validacao(fpha_eco, production_models, hydros, pmo, dger, stages,
                       tolerancia=0.05, tolerancia_referencia=1e-6):
    csv_df = ler_fpha_eco(fpha_eco)
    modelos = ler_modelos(production_models)
    cad, nomes = ler_hydros(hydros)
    universo = ler_universo_pmo(pmo)
    inicio, horizonte, nome_dger = ler_dger(dger)
    calendario = ler_stages(stages)
    r = comparar(csv_df, modelos, cad, nomes, universo, calendario, inicio, horizonte,
                 tolerancia, tolerancia_referencia)
    r.arquivos_usados = pd.DataFrame({"arquivo": ["fpha_eco.csv", "hydro_production_models.json", "hydros.json", "pmo.dat", nome_dger, "stages.json"]})
    return r


def gerar_csv(tabela):
    return tabela.to_csv(index=False, sep=";", decimal=",", float_format="%.17g").encode("utf-8-sig")


def usinas_incompletas(resultado):
    """Uma divergência em outro mês não encobre uma lacuna de comparação."""
    estados = [NC, NAO_MAPEADA, AUSENTE, SOMENTE]
    mascara = resultado.resumo[["status_modelo", "status_janela"]].isin(estados).any(axis=1)
    if not resultado.periodos.empty:
        incompletos = resultado.periodos[["status_modelo", "status_janela"]].isin(estados).any(axis=1)
        codigos = resultado.periodos.loc[incompletos, "newave_code"].dropna()
        mascara |= resultado.resumo.newave_code.isin(codigos)
    return mascara


def _assinatura(conteudos, tol):
    h = hashlib.sha256(f"aba8_v2_sem_selecao:{tol}".encode())
    for c in conteudos:
        h.update(len(c).to_bytes(8, "big"))
        h.update(c)
    return h.hexdigest()


def mostrar_aba():
    from app_unificada.apresentacao import st
    st.subheader("FPHA e janela de ajuste")
    st.write("Esta aba verifica quais usinas utilizam FPHA, compara os volumes mínimo e máximo "
            "da janela de ajuste e confere o modelo de produção efetivo em cada período. "
            "Não é necessário executar outra aba.")
    c1, c2 = st.columns(2)
    with c1:
        fpha = entrada_compartilhada('fpha_eco.csv')
        pmo = entrada_compartilhada('pmo.dat')
        dger = entrada_compartilhada('DGER.DAT')
    with c2:
        modelos = entrada_compartilhada('system/hydro_production_models.json')
        hydros = entrada_compartilhada('system/hydros.json')
        stages = entrada_compartilhada('stages.json')
    with st.expander("Critérios e tolerâncias", expanded=False):
        tol = widget(st.number_input, "Tolerância absoluta da janela (hm³)", min_value=0.0, value=0.05,
                              format="%.8f", key="aba8_tol")
        st.write("O relatório de referência imprime uma casa decimal: 0,05 hm³ é metade dessa resolução. "
                   "A comparação usa os valores completos, sem arredondar, e aceita tolerância zero.")
        st.write("A janela com VMIN = VMAX continua válida para FPHA. "
                    "Para usinas com produtibilidade constante, a comparação da janela não se aplica.")
    uploads = [fpha, modelos, hydros, pmo, dger, stages]
    conteudos = [u.getvalue() for u in uploads] if all(u is not None for u in uploads) else None
    if widget(st.button, "Executar validação", type="primary", key="aba8_executar"):
        estado.pop("aba8_resultado", None)
        if conteudos is None:
            st.error("Envie os seis arquivos da Aba 8.")
            return
        try:
            with st.spinner("Conferindo modelos e janelas por período..."):
                resultado = executar_validacao(*conteudos, tolerancia=tol)
            estado["aba8_resultado"] = resultado
            estado["aba8_assinatura"] = _assinatura(conteudos, tol)
        except Exception as exc:
            st.error(f"Não foi possível concluir a Aba 8: {exc}")
            return
    r = estado.get("aba8_resultado")
    if r is None:
        st.caption("Envie os seis arquivos e execute a validação.")
        return
    if conteudos is None or _assinatura(conteudos, tol) != estado.get("aba8_assinatura"):
        st.warning("Arquivos ou tolerâncias mudaram. Execute novamente para visualizar resultados atualizados.")
        return
    if r.aprovada:
        st.success("Validação aprovada no escopo de modelo de produção e janela volumétrica.")
    else:
        st.error("Validação reprovada ou incompleta: confira as ocorrências de modelo e janela.")
    elegiveis = r.resumo[r.resumo.elegivel]
    mascara_incompletas = usinas_incompletas(r)
    incompletos = mascara_incompletas.sum()
    metricas = [("Usinas elegíveis", r.total_elegiveis), ("FPHA esperadas", int(elegiveis.modelo_esperado.eq(FPHA).sum())),
                ("Constantes esperadas", int(elegiveis.modelo_esperado.eq(CONSTANTE).sum())),
                ("Usinas com divergência de modelo", int(r.resumo.status_modelo.eq(DIVERGENTE).sum())),
                ("Usinas com divergência de janela", int(r.resumo.status_janela.eq(DIVERGENTE).sum())),
                ("Usinas com comparação incompleta", int(incompletos))]
    for inicio in (0, 3):
        for coluna, (nome, valor) in zip(st.columns(3), metricas[inicio:inicio + 3]):
            coluna.metric(nome, valor)
    st.write(f"Registros por usina/período: {len(r.periodos)}. As categorias de ocorrência podem se sobrepor. "
               f"Resolução impressa detectada (hm³): {', '.join(r.resolucoes_csv)}. "
               f"Tolerância aplicada: {r.tolerancia:g} hm³.")
    f1, f2, f3 = st.columns(3)
    with f1:
        usinas = widget(st.multiselect, "Usina", sorted(r.resumo.hydro_name.unique()), key="aba8_usinas")
    with f2:
        status = widget(st.multiselect, "Status", STATUS, default=STATUS, key="aba8_status")
    with f3:
        ocorrencia = widget(st.selectbox, "Tipo de ocorrência", ["Todas", "Modelo", "Janela", "Incompletas"], key="aba8_ocorrencia")
    resumo = r.resumo[r.resumo.status_geral.isin(status)]
    if usinas:
        resumo = resumo[resumo.hydro_name.isin(usinas)]
    col_ocorrencia = {"Modelo": "status_modelo", "Janela": "status_janela"}.get(ocorrencia)
    if col_ocorrencia:
        resumo = resumo[~resumo[col_ocorrencia].isin([IGUAL, NA])]
    elif ocorrencia == "Incompletas":
        resumo = resumo[mascara_incompletas.loc[resumo.index]]
    periodos = r.periodos.copy()
    if not periodos.empty:
        ids = set(resumo.hydro_id.dropna().astype(int))
        periodos = periodos[periodos.hydro_id.isin(ids)]
        from app_unificada.filtros import intervalo_estagios, filtrar_estagios
        intervalo = intervalo_estagios(r.periodos.stage_id, key="aba8_estagios")
        periodos = filtrar_estagios(periodos, "stage_id", intervalo)
    abas = st.tabs(["Resumo por usina", "Janela por período", "Mapeamento e diagnóstico"])
    def tabela(df):
        configs = {c: st.column_config.NumberColumn(c, format="%.10g") for c in df if c.endswith("hm3")}
        st.dataframe(df, hide_index=True, use_container_width=True, column_config=configs)
    with abas[0]:
        tabela(resumo)
        widget(st.download_button, "Exportar resumo completo", gerar_csv(r.resumo), "aba_08_resumo.csv", "text/csv", key="aba8_csv_resumo")
        widget(st.download_button, "Exportar resumo filtrado", gerar_csv(resumo), "aba_08_resumo_filtrado.csv", "text/csv", key="aba8_csv_resumo_filtrado")
    with abas[1]:
        tabela(periodos)
        widget(st.download_button, "Exportar períodos completos", gerar_csv(r.periodos), "aba_08_periodos.csv", "text/csv", key="aba8_csv_periodos")
        widget(st.download_button, "Exportar períodos filtrados", gerar_csv(periodos), "aba_08_periodos_filtrados.csv", "text/csv", key="aba8_csv_periodos_filtrados")
    with abas[2]:
        st.markdown("**Mapeamento independente pelo universo da Aba 1**")
        tabela(r.mapeamento)
        st.markdown("**Ocorrências e cobertura**")
        tabela(r.diagnosticos)
        with st.expander("Registros fora do universo", expanded=False):
            tabela(r.exclusoes)
        st.dataframe(r.arquivos_usados, hide_index=True, use_container_width=True)
        for nome, df in (("mapeamento", r.mapeamento), ("diagnosticos", r.diagnosticos), ("exclusoes", r.exclusoes)):
            widget(st.download_button, f"Exportar {nome}", gerar_csv(df), f"aba_08_{nome}.csv", "text/csv", key=f"aba8_csv_{nome}")
