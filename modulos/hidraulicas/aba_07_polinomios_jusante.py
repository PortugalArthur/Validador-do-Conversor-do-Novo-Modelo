"""Comparação independente POLINJUS × tailrace_curves, sem cálculos hidráulicos."""
from __future__ import annotations

from app_unificada.integracao import entrada_compartilhada, arquivos_compartilhados, estado, widget
import csv
import hashlib
import io
import json
import math
import tempfile
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

import numpy as np
import pandas as pd


COINCIDENTE = "Coincidente"
DIVERGENTE = "Divergente"
AUSENTE = "Ausente no Novo Modelo"
SOMENTE = "Somente no Novo Modelo"
NAO_MAPEADA = "Usina não mapeada"
STATUS = [COINCIDENTE, DIVERGENTE, AUSENTE, SOMENTE, NAO_MAPEADA]
STATUS_RESUMO = [COINCIDENTE, DIVERGENTE, AUSENTE, SOMENTE]
MOTIVO_AUSENTE_COBRE = "Nome sem correspondência no hydros.json"
CAMPOS = ["outflow_min_m3s", "outflow_max_m3s", *[f"coefficient_{i}" for i in range(5)]]
CHAVE = ["hydro_id", "family_id", "segment_id"]
REF = "downstream_reference_level_m"
REG_FAMILIA = "HIDRELETRICA-CURVAJUSANTE"
REG_SEGMENTO = REG_FAMILIA + "-POLINOMIOPORPARTES-SEGMENTO"


class ErroAba07(ValueError):
    """Entrada inválida para uma comparação segura."""


@dataclass
class ResultadoAba07:
    segmentos: pd.DataFrame
    familias: pd.DataFrame
    mapeamento: pd.DataFrame
    tolerancia: float
    exclusoes: pd.DataFrame = field(default_factory=pd.DataFrame)
    total_usinas_elegiveis: int = 0

    @property
    def usinas_ausentes_no_cobre(self) -> pd.DataFrame:
        """Usinas NEWAVE elegíveis sem correspondente no deck Novo Modelo."""
        return self.mapeamento[
            self.mapeamento.newave_code.notna()
            & self.mapeamento.hydro_id.isna()
            & self.mapeamento.mapping_reason.eq(MOTIVO_AUSENTE_COBRE)
        ].copy()

    @property
    def outros_problemas_de_mapeamento(self) -> pd.DataFrame:
        """Problemas de identificação que não representam mera ausência no Novo Modelo."""
        ausencias = self.usinas_ausentes_no_cobre
        return self.mapeamento[
            self.mapeamento.mapping_status.ne("Mapeada")
            & ~self.mapeamento.index.isin(ausencias.index)
        ].copy()

    @property
    def total_segmentos_comparados(self) -> int:
        """Segmentos avaliáveis, sem os de usinas inteiramente ausentes no Novo Modelo."""
        segmentos_de_usinas_ausentes = (
            self.segmentos.status.eq(NAO_MAPEADA)
            & self.segmentos.newave_code.notna()
            & self.segmentos.hydro_id.isna()
            & self.segmentos.mapping_reason.eq(MOTIVO_AUSENTE_COBRE)
        )
        return int((~segmentos_de_usinas_ausentes).sum())

    @property
    def aprovada(self) -> bool:
        # A presença das usinas já é validada pela Aba 1. Na Aba 7, uma usina
        # elegível ausente do Novo Modelo é mantida na auditoria, mas não reprova
        # isoladamente a comparação dos polinômios que de fato existem.
        def comparacoes_validas(tabela: pd.DataFrame) -> bool:
            ausencia_tolerada = (
                tabela.status.eq(NAO_MAPEADA)
                & tabela.newave_code.notna()
                & tabela.hydro_id.isna()
                & tabela.mapping_reason.eq(MOTIVO_AUSENTE_COBRE)
            )
            return bool(tabela.loc[~ausencia_tolerada, "status"].eq(COINCIDENTE).all())

        return bool(
            not self.segmentos.empty
            and comparacoes_validas(self.segmentos)
            and comparacoes_validas(self.familias)
            and self.outros_problemas_de_mapeamento.empty
        )


def _numero(valor, contexto: str, *, inteiro: bool = False):
    try:
        if isinstance(valor, (bool, np.bool_)):
            raise ValueError
        if inteiro:
            numero = Decimal(str(valor).strip())
            if not numero.is_finite() or numero != numero.to_integral_value():
                raise ValueError
            return int(numero)
        numero = float(valor)
        if not math.isfinite(numero):
            raise ValueError
        return numero
    except (ValueError, TypeError, OverflowError, InvalidOperation) as exc:
        raise ErroAba07(f"{contexto}: valor {'inteiro ' if inteiro else ''}numérico inválido ({valor!r}).") from exc


def _duplicadas(tabela: pd.DataFrame, chave: list[str], fonte: str) -> None:
    repetidas = tabela[tabela.duplicated(chave, keep=False)]
    if not repetidas.empty:
        amostra = repetidas[chave].head(5).to_dict("records")
        raise ErroAba07(f"{fonte}: chave duplicada {chave}: {amostra}.")


def ler_polinjus(conteudo: bytes) -> tuple[pd.DataFrame, pd.DataFrame]:
    if not conteudo or not conteudo.strip():
        raise ErroAba07("polinjus.csv está vazio.")
    try:
        texto = conteudo.decode("utf-8-sig")
    except UnicodeDecodeError:
        texto = conteudo.decode("latin-1")
    segmentos, familias = [], []
    for linha, bruto in enumerate(texto.splitlines(), 1):
        if not bruto.strip() or bruto.lstrip().startswith("&"):
            continue
        itens = [v.strip() for v in next(csv.reader([bruto], delimiter=";"))]
        registro = itens[0].upper()
        if registro not in (REG_SEGMENTO, REG_FAMILIA):
            continue
        # Um separador final é permitido; campos numéricos vazios não são.
        tamanho = 11 if registro == REG_SEGMENTO else 4
        if len(itens) == tamanho + 1 and not itens[-1]:
            itens.pop()
        if len(itens) != tamanho:
            raise ErroAba07(f"polinjus.csv linha {linha}: registro inválido; esperados {tamanho - 1} campos após o identificador.")
        def numero(i, inteiro=False):
            return _numero(itens[i], f"polinjus.csv linha {linha}, campo {i}", inteiro=inteiro)
        base = {"newave_code": numero(1, True), "family_id": numero(2, True)}
        if registro == REG_SEGMENTO:
            base["segment_id"] = numero(3, True)
            base.update({f"newave_{campo}": numero(i) for i, campo in enumerate(CAMPOS, 4)})
            segmentos.append(base)
        else:
            base[f"newave_{REF}"] = numero(3)
            familias.append(base)
    seg = pd.DataFrame(segmentos, columns=["newave_code", "family_id", "segment_id", *[f"newave_{c}" for c in CAMPOS]])
    fam = pd.DataFrame(familias, columns=["newave_code", "family_id", f"newave_{REF}"])
    if seg.empty:
        raise ErroAba07("polinjus.csv não contém registros de segmento válidos.")
    _duplicadas(seg, ["newave_code", "family_id", "segment_id"], "polinjus.csv")
    _duplicadas(fam, ["newave_code", "family_id"], "polinjus.csv — famílias")
    referencias = set(map(tuple, fam[["newave_code", "family_id"]].to_numpy()))
    sem_ref = set(map(tuple, seg[["newave_code", "family_id"]].to_numpy())) - referencias
    if sem_ref:
        raise ErroAba07(f"polinjus.csv: família sem registro HjusRef: {sorted(sem_ref)[:5]}.")
    return seg, fam


def ler_tailrace(conteudo: bytes) -> pd.DataFrame:
    if not conteudo:
        raise ErroAba07("tailrace_curves.parquet está vazio.")
    try:
        tabela = pd.read_parquet(io.BytesIO(conteudo))
    except Exception as exc:
        raise ErroAba07(f"Não foi possível ler tailrace_curves.parquet: {exc}") from exc
    colunas = [*CHAVE, REF, *CAMPOS]
    faltantes = set(colunas) - set(tabela.columns)
    if faltantes:
        raise ErroAba07(f"tailrace_curves.parquet: colunas obrigatórias ausentes: {', '.join(sorted(faltantes))}.")
    if tabela.empty:
        raise ErroAba07("tailrace_curves.parquet não contém registros.")
    tabela = tabela[colunas].copy()
    for coluna in colunas:
        tabela[coluna] = [
            _numero(v, f"tailrace_curves.parquet, linha {i + 1}, {coluna}", inteiro=coluna in CHAVE)
            for i, v in enumerate(tabela[coluna])
        ]
    _duplicadas(tabela, CHAVE, "tailrace_curves.parquet")
    return tabela


def ler_hidr(conteudo: bytes) -> pd.DataFrame:
    if not conteudo:
        raise ErroAba07("HIDR.DAT está vazio.")
    from inewave.newave import Hidr
    try:
        with tempfile.TemporaryDirectory(prefix="aba7_hidr_") as diretorio:
            caminho = Path(diretorio) / "HIDR.DAT"
            caminho.write_bytes(conteudo)
            cadastro = Hidr.read(str(caminho)).cadastro
        nomes = cadastro[["nome_usina"]].rename(columns={"nome_usina": "newave_name"})
        nomes = nomes.rename_axis("newave_code").reset_index()
        if nomes.empty:
            raise ValueError("cadastro sem usinas")
        _duplicadas(nomes, ["newave_code"], "HIDR.DAT")
        return nomes
    except Exception as exc:
        raise ErroAba07(f"Não foi possível ler HIDR.DAT: {exc}") from exc


def ler_hydros(conteudo: bytes) -> pd.DataFrame:
    try:
        objeto = json.loads(conteudo.decode("utf-8-sig"))
        registros = objeto["hydros"] if isinstance(objeto, dict) else objeto
        if not isinstance(registros, list) or not registros:
            raise ValueError("lista de usinas ausente ou vazia")
        linhas = []
        for i, r in enumerate(registros):
            linhas.append({"hydro_id": _numero(r["id"], f"hydros.json, usina {i + 1}, id", inteiro=True),
                           "cobre_name": r.get("name")})
        tabela = pd.DataFrame(linhas)
        _duplicadas(tabela, ["hydro_id"], "hydros.json")
        return tabela
    except (ValueError, TypeError, KeyError, UnicodeDecodeError) as exc:
        raise ErroAba07(f"hydros.json inválido: {exc}") from exc


def _normalizar(nome) -> str:
    return " ".join(nome.upper().split()) if isinstance(nome, str) else ""


def montar_mapeamento(nomes_nw: pd.DataFrame, nomes_cb: pd.DataFrame,
                      codigos: set[int], ids_cobre: set[int]) -> pd.DataFrame:
    """Nomes exatos; qualquer ambiguidade impede a associação em ambos os lados."""
    nw, cb = nomes_nw.copy(), nomes_cb.copy()
    nw["normalizado"] = nw.newave_name.map(_normalizar)
    cb["normalizado"] = cb.cobre_name.map(_normalizar)
    cont_nw, cont_cb = nw.normalizado.value_counts(), cb.normalizado.value_counts()
    pares = []
    for code in sorted(codigos):
        candidatos = nw[nw.newave_code.eq(code)]
        nome = candidatos.iloc[0].newave_name if len(candidatos) == 1 else ""
        normalizado = _normalizar(nome)
        razao, ident, nome_cb = "", pd.NA, ""
        if len(candidatos) != 1 or not normalizado:
            razao = "Código ausente ou nome ausente no HIDR.DAT"
        elif cont_nw.get(normalizado, 0) > 1:
            razao = "Nome duplicado no HIDR.DAT"
        elif cont_cb.get(normalizado, 0) > 1:
            razao = "Nome duplicado no hydros.json"
        elif cont_cb.get(normalizado, 0) == 0:
            razao = MOTIVO_AUSENTE_COBRE
        else:
            parceiro = cb[cb.normalizado.eq(normalizado)].iloc[0]
            ident, nome_cb = int(parceiro.hydro_id), parceiro.cobre_name
        pares.append(dict(newave_code=code, hydro_id=ident, hydro_name=nome or str(code),
                          newave_name=nome, cobre_name=nome_cb, normalized_name=normalizado,
                          mapping_status=NAO_MAPEADA if razao else "Mapeada", mapping_reason=razao))
    usados = {int(r["hydro_id"]) for r in pares if pd.notna(r["hydro_id"])}
    for ident in sorted(ids_cobre - usados):
        candidatos = cb[cb.hydro_id.eq(ident)]
        nome = candidatos.iloc[0].cobre_name if len(candidatos) == 1 else ""
        normalizado = _normalizar(nome)
        code, razao, nome_nw = pd.NA, "", ""
        if not normalizado:
            razao = "hydro_id ausente ou nome ausente no hydros.json"
        elif cont_cb.get(normalizado, 0) > 1:
            razao = "Nome duplicado no hydros.json"
        elif cont_nw.get(normalizado, 0) > 1:
            razao = "Nome duplicado no HIDR.DAT"
        elif cont_nw.get(normalizado, 0) == 0:
            razao = "Nome sem correspondência no HIDR.DAT"
        else:
            parceiro = nw[nw.normalizado.eq(normalizado)].iloc[0]
            code, nome_nw = int(parceiro.newave_code), parceiro.newave_name
        pares.append(dict(newave_code=code, hydro_id=ident, hydro_name=nome or str(ident),
                          newave_name=nome_nw, cobre_name=nome, normalized_name=normalizado,
                          mapping_status=NAO_MAPEADA if razao else "Mapeada", mapping_reason=razao))
    return pd.DataFrame(pares)


def comparar(segmentos: pd.DataFrame, familias: pd.DataFrame, cobre: pd.DataFrame,
             mapeamento: pd.DataFrame, tolerancia: float = 1e-6) -> ResultadoAba07:
    tolerancia = _numero(tolerancia, "Tolerância")
    if tolerancia < 0:
        raise ErroAba07("A tolerância absoluta não pode ser negativa.")
    # Não se faz merge por hydro_id nulo: cada lado não mapeado permanece isolado.
    por_codigo = {int(r.newave_code): r for r in mapeamento.itertuples()
                  if pd.notna(r.newave_code) and (r.mapping_status == "Mapeada" or pd.isna(r.hydro_id))}
    por_id = {int(r.hydro_id): r for r in mapeamento.itertuples() if pd.notna(r.hydro_id)}
    def mapear(tabela, lado):
        linhas = []
        for r in tabela.to_dict("records"):
            m = por_codigo[int(r["newave_code"])] if lado == "nw" else por_id[int(r["hydro_id"])]
            r.update(newave_code=m.newave_code, hydro_id=m.hydro_id, hydro_name=m.hydro_name,
                     mapping_reason=m.mapping_reason)
            r["_usina"] = f"id:{int(m.hydro_id)}" if m.mapping_status == "Mapeada" else f"{lado}:{r['newave_code'] if lado == 'nw' else r['hydro_id']}"
            linhas.append(r)
        return linhas
    nw_seg, cb_seg = mapear(segmentos, "nw"), mapear(cobre, "cb")
    chave_seg = lambda r: (r["_usina"], r["family_id"], r["segment_id"])
    nw_idx, cb_idx = {chave_seg(r): r for r in nw_seg}, {chave_seg(r): r for r in cb_seg}
    def identidade(r):
        return {c: r[c] for c in ("newave_code", "hydro_id", "hydro_name", "family_id", "mapping_reason")}
    def status_estrutura(n, c):
        if (n or c)["mapping_reason"]:
            return NAO_MAPEADA
        return AUSENTE if c is None else SOMENTE if n is None else COINCIDENTE
    linhas = []
    for chave in sorted(nw_idx.keys() | cb_idx.keys()):
        n, c = nw_idx.get(chave), cb_idx.get(chave)
        r = identidade(n or c)
        r["segment_id"] = (n or c)["segment_id"]
        r["status"] = status_estrutura(n, c)
        difs, divergentes = [], []
        for campo in CAMPOS:
            vn, vc = n[f"newave_{campo}"] if n else np.nan, c[campo] if c else np.nan
            r[f"newave_{campo}"], r[f"cobre_{campo}"] = vn, vc
            dif = abs(vn - vc) if n and c else np.nan
            r[f"abs_difference_{campo}"] = dif
            if n and c:
                difs.append(dif)
                if dif > tolerancia:
                    divergentes.append(campo)
        r["max_abs_difference"] = max(difs) if difs else np.nan
        r["divergent_fields"] = " | ".join(divergentes)
        if divergentes:
            r["status"] = DIVERGENTE
        linhas.append(r)

    # Outer join de famílias, inclusive famílias NEWAVE sem nenhum segmento.
    nw_fam = {(r["_usina"], r["family_id"]): r for r in mapear(familias, "nw")}
    grupos_nw, grupos_cb = {}, {}
    for linhas_lado, grupos in ((nw_seg, grupos_nw), (cb_seg, grupos_cb)):
        for r in linhas_lado:
            grupos.setdefault((r["_usina"], r["family_id"]), []).append(r)
    saida_fam = []
    for chave in sorted(nw_fam.keys() | grupos_cb.keys()):
        n, registros = nw_fam.get(chave), grupos_cb.get(chave, [])
        c = registros[0] if registros else None
        r = identidade(n or c)
        r["status"] = status_estrutura(n, c)
        r["newave_segment_count"] = len(grupos_nw.get(chave, []))
        r["cobre_segment_count"] = len(registros)
        vn = n[f"newave_{REF}"] if n else np.nan
        valores = [item[REF] for item in registros]
        r[f"newave_{REF}"] = vn
        # Expõe os extremos caso o Parquet declare referências distintas na família.
        r[f"cobre_{REF}"] = valores[0] if valores and min(valores) == max(valores) else np.nan
        r["cobre_reference_min_m"] = min(valores) if valores else np.nan
        r["cobre_reference_max_m"] = max(valores) if valores else np.nan
        r["max_abs_difference"] = max(abs(vn - v) for v in valores) if n and c else np.nan
        diferentes = []
        if n and c:
            if r["max_abs_difference"] > tolerancia:
                diferentes.append(REF)
            if max(valores) - min(valores) > tolerancia:
                diferentes.append("referências Novo Modelo inconsistentes na família")
            if r["newave_segment_count"] != r["cobre_segment_count"]:
                diferentes.append("segment_count")
        if diferentes:
            r["status"] = DIVERGENTE
        r["divergent_fields"] = " | ".join(diferentes)
        saida_fam.append(r)
    seg, fam = pd.DataFrame(linhas), pd.DataFrame(saida_fam)
    for tabela in (seg, fam):
        for coluna in ("newave_code", "hydro_id", "family_id", "segment_id"):
            if coluna in tabela:
                tabela[coluna] = tabela[coluna].astype("Int64")
    return ResultadoAba07(seg, fam, mapeamento, tolerancia)


def ler_universo_pmo(conteudo: bytes) -> pd.DataFrame:
    """Reutiliza a leitura e classificação da Aba 1, sem acessar seu estado."""
    from .aba_01_usinas_hidraulicas import ErroLeitura, STATUS_CONSIDERADOS, ler_pmo
    if not conteudo or not conteudo.strip():
        raise ErroAba07("pmo.dat está vazio; necessário para definir o universo da Aba 1.")
    try:
        universo, _, _ = ler_pmo(conteudo)
    except ErroLeitura as exc:
        raise ErroAba07(f"pmo.dat: {exc}") from exc
    universo = universo.copy()
    universo["elegivel"] = universo.status_newave.isin(STATUS_CONSIDERADOS) & ~universo.eh_ficticia
    return universo


def limitar_ao_universo(segmentos, familias, cobre, nomes_nw, nomes_cb, universo):
    """Retira apenas usinas comprovadamente fora do universo NEWAVE esperado."""
    elegiveis = set(universo.loc[universo.elegivel, "codigo_newave"].astype(int))
    mapa_completo = montar_mapeamento(nomes_nw, nomes_cb, set(familias.newave_code), set(cobre.hydro_id))
    fora_nw = familias[~familias.newave_code.isin(elegiveis)]
    # IDs desconhecidos/ambíguos não são descartados: continuam como ocorrências.
    fora_cb = mapa_completo[
        mapa_completo.mapping_status.eq("Mapeada")
        & mapa_completo.newave_code.notna()
        & ~mapa_completo.newave_code.isin(elegiveis)
    ]
    por_codigo = universo.set_index("codigo_newave")
    def motivo(code):
        if code not in por_codigo.index:
            return "Fora da configuração do PMO"
        linha = por_codigo.loc[code]
        if linha.eh_ficticia:
            return "Usina fictícia pela regra da Aba 1"
        return f"Status {linha.status_newave} não elegível pela regra da Aba 1"
    exclusoes = []
    for code in sorted(set(fora_nw.newave_code)):
        registros = mapa_completo[mapa_completo.newave_code.eq(code)]
        exclusoes.append(dict(origem="NEWAVE", newave_code=code, hydro_id=pd.NA,
                              hydro_name=registros.iloc[0].hydro_name,
                              segment_count=int(segmentos.newave_code.eq(code).sum()),
                              family_count=int(fora_nw.newave_code.eq(code).sum()), motivo=motivo(code)))
    for m in fora_cb.itertuples():
        registros = cobre[cobre.hydro_id.eq(m.hydro_id)]
        if not registros.empty:
            exclusoes.append(dict(origem="Novo Modelo", newave_code=m.newave_code, hydro_id=m.hydro_id,
                                  hydro_name=m.hydro_name, segment_count=len(registros),
                                  family_count=registros.family_id.nunique(), motivo=motivo(m.newave_code)))
    seg = segmentos[segmentos.newave_code.isin(elegiveis)].copy()
    fam = familias[familias.newave_code.isin(elegiveis)].copy()
    cb = cobre[~cobre.hydro_id.isin(fora_cb.hydro_id)].copy()
    if seg.empty and cb.empty:
        raise ErroAba07("Nenhum segmento pertence ao universo de usinas elegíveis da Aba 1.")
    mapa = montar_mapeamento(nomes_nw[nomes_nw.newave_code.isin(elegiveis)], nomes_cb,
                             set(fam.newave_code), set(cb.hydro_id))
    exclusoes = pd.DataFrame(exclusoes, columns=["origem", "newave_code", "hydro_id", "hydro_name",
                                                "segment_count", "family_count", "motivo"])
    return seg, fam, cb, mapa, exclusoes


def executar_validacao(polinjus: bytes, tailrace: bytes, hidr: bytes, hydros: bytes,
                       tolerancia: float = 1e-6, *, pmo: bytes) -> ResultadoAba07:
    seg, fam = ler_polinjus(polinjus)
    cb = ler_tailrace(tailrace)
    universo = ler_universo_pmo(pmo)
    seg, fam, cb, mapa, exclusoes = limitar_ao_universo(seg, fam, cb, ler_hidr(hidr), ler_hydros(hydros), universo)
    resultado = comparar(seg, fam, cb, mapa, tolerancia)
    resultado.exclusoes = exclusoes
    resultado.total_usinas_elegiveis = int(universo.elegivel.sum())
    return resultado


def gerar_csv(tabela: pd.DataFrame) -> bytes:
    return tabela.to_csv(index=False, sep=";", decimal=",", float_format="%.17g").encode("utf-8-sig")


def _assinatura(conteudos, tolerancia):
    resumo = hashlib.sha256(b"aba7_universo_pmo_v1" + repr(tolerancia).encode())
    for conteudo in conteudos:
        resumo.update(len(conteudo).to_bytes(8, "big"))
        resumo.update(conteudo)
    return resumo.hexdigest()


def mostrar_aba() -> None:
    from app_unificada.apresentacao import st
    st.subheader("Polinômios de jusante")
    st.write("Esta aba compara os segmentos dos polinômios de jusante declarados no "
            "polinjus.csv do NEWAVE com os valores convertidos para o "
            "tailrace_curves.parquet do Novo Modelo. HIDR.DAT e hydros.json "
            "são usados apenas para identificar as usinas por nome exato. O pmo.dat "
            "define o mesmo universo da Aba 1: usinas EX, EE e NE, excluídas as fictícias "
            "pela regra estrutural. Não é necessário executar a Aba 1.")
    colunas = st.columns(2)
    with colunas[0]:
        polinjus = entrada_compartilhada('polinjus.csv')
        hidr = entrada_compartilhada('HIDR.DAT')
        pmo = entrada_compartilhada('pmo.dat')
    with colunas[1]:
        tailrace = entrada_compartilhada('system/tailrace_curves.parquet')
        hydros = entrada_compartilhada('system/hydros.json')
    with st.expander("Tolerância", expanded=False):
        tol = widget(st.number_input, "Tolerância absoluta", min_value=0.0, value=1e-6,
                              format="%.12f", key="aba7_tolerancia")
        st.write("Coincidente quando |NEWAVE − Novo Modelo| ≤ tolerância, sem arredondar. "
                   "Zero exige igualdade exata. A tolerância vale para cada campo numérico.")
    uploads = (polinjus, tailrace, hidr, hydros, pmo)
    conteudos = [u.getvalue() for u in uploads] if all(u is not None for u in uploads) else None
    if widget(st.button, "Executar validação", type="primary", key="aba7_executar"):
        estado.pop("aba7_resultado", None)
        if conteudos is None:
            st.error("Envie os cinco arquivos da Aba 7, incluindo o pmo.dat.")
            return
        try:
            with st.spinner("Comparando polinômios de jusante..."):
                estado["aba7_resultado"] = executar_validacao(*conteudos[:4], tolerancia=tol, pmo=conteudos[4])
                estado["aba7_assinatura"] = _assinatura(conteudos, tol)
        except ErroAba07 as exc:
            st.error(str(exc))
            return
        except Exception as exc:
            st.error(f"Não foi possível concluir a validação da Aba 7: {exc}")
            return
    resultado = estado.get("aba7_resultado")
    if resultado is not None and not hasattr(resultado, "exclusoes"):
        estado.pop("aba7_resultado", None)
        resultado = None
    if resultado is None:
        st.caption("Envie os cinco arquivos e execute a validação.")
        return
    if conteudos is None or _assinatura(conteudos, tol) != estado.get("aba7_assinatura"):
        st.warning("Arquivos ou tolerância mudaram. Execute novamente a validação; os resultados abaixo são da execução anterior.")
    usinas_ausentes = resultado.usinas_ausentes_no_cobre
    if not usinas_ausentes.empty:
        total_ausentes = len(usinas_ausentes)
        st.warning(
            f"Aviso: {total_ausentes} usina(s) não fictícia(s) esperada(s) não está(ão) "
            "presente(s) no deck Novo Modelo. Essa ausência já é verificada na Aba 1 e, "
            "sozinha, não reprova a validação da Aba 7."
        )
        with st.expander("Usinas ausentes no deck Novo Modelo", expanded=False):
            st.dataframe(
                usinas_ausentes[["newave_code", "newave_name", "mapping_reason"]],
                use_container_width=True,
                hide_index=True,
            )
    if resultado.aprovada:
        st.success(
            "Validação aprovada: nas usinas presentes no Novo Modelo, segmentos, famílias "
            "e níveis de referência coincidem."
        )
    else:
        st.error(
            "Validação reprovada: há divergências nos polinômios, segmentos ou famílias "
            "ausentes, ou problemas de mapeamento diferentes da mera ausência de usina no Novo Modelo."
        )
    st.write(f"Tolerância absoluta utilizada: {resultado.tolerancia:.12g}. "
               "Coeficientes e diferenças são exibidos em notação científica. "
               "max_abs_difference é o maior desvio absoluto entre os campos da linha, não um percentual.")
    contagem = resultado.segmentos.status.value_counts()
    metricas = [("Total de segmentos", resultado.total_segmentos_comparados),
                *[(s, int(contagem.get(s, 0))) for s in STATUS_RESUMO]]
    for inicio in (0, 3):
        for coluna, (nome, valor) in zip(st.columns(3), metricas[inicio:inicio + 3]):
            coluna.metric(nome, valor)
    problemas_fam = int(resultado.familias.status.ne(COINCIDENTE).sum())
    st.write(f"Famílias avaliadas: {len(resultado.familias)} · Famílias com ocorrência: {problemas_fam}")
    st.write(f"Universo elegível da Aba 1: {resultado.total_usinas_elegiveis} usinas. "
               "Registros fora desse universo não entram nas contagens, no resultado ou nos CSVs de comparação.")
    filtros = st.columns(2)
    with filtros[0]:
        status = widget(st.multiselect, "Status", STATUS, default=STATUS, key="aba7_status")
    with filtros[1]:
        nomes = sorted(set(resultado.segmentos.hydro_name) | set(resultado.familias.hydro_name))
        usinas = widget(st.multiselect, "Usina", nomes, key="aba7_usinas")
    def filtrar(tabela):
        saida = tabela[tabela.status.isin(status)]
        return saida[saida.hydro_name.isin(usinas)] if usinas else saida
    def exibir(tabela):
        formatos = {c: st.column_config.NumberColumn(c, format="%.10e") for c in tabela
                    if "coefficient" in c or "difference" in c}
        st.dataframe(tabela, use_container_width=True, hide_index=True, column_config=formatos)
    abas = st.tabs(["Segmentos", "Famílias e nível de referência", "Mapeamento"])
    with abas[0]:
        exibir(filtrar(resultado.segmentos))
        widget(st.download_button, "Exportar resultado completo", gerar_csv(resultado.segmentos),
                           "aba_07_segmentos.csv", "text/csv", key="aba7_csv_segmentos")
    with abas[1]:
        st.write("HjusRef é comparado com todos os níveis de referência da mesma família no Parquet. "
                   "As quantidades de segmentos são contadas diretamente em cada arquivo.")
        exibir(filtrar(resultado.familias))
        widget(st.download_button, "Exportar famílias e nível de referência", gerar_csv(resultado.familias),
                           "aba_07_familias.csv", "text/csv", key="aba7_csv_familias")
    with abas[2]:
        st.write("Normalização: letras maiúsculas e remoção de espaços extras, sem aproximação de nomes.")
        if not resultado.outros_problemas_de_mapeamento.empty:
            st.error("Há nomes ausentes, duplicados ou sem correspondência. Essas usinas não foram associadas automaticamente.")
        elif not usinas_ausentes.empty:
            st.warning(
                "As usinas listadas como ausentes no Novo Modelo permanecem neste de-para para "
                "auditoria, mas não reprovam isoladamente a Aba 7."
            )
        st.dataframe(resultado.mapeamento, use_container_width=True, hide_index=True)
        widget(st.download_button, "Exportar mapeamento", gerar_csv(resultado.mapeamento),
                           "aba_07_mapeamento.csv", "text/csv", key="aba7_csv_mapeamento")
        if not resultado.exclusoes.empty:
            with st.expander("Registros fora do universo da comparação", expanded=False):
                st.dataframe(resultado.exclusoes, use_container_width=True, hide_index=True)
                widget(st.download_button, "Exportar exclusões do universo", gerar_csv(resultado.exclusoes),
                                   "aba_07_exclusoes.csv", "text/csv", key="aba7_csv_exclusoes")
