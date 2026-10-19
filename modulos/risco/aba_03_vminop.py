"""Aba 3 — validação do VMINOP NEWAVE (pmo.dat) → Novo Modelo."""

from __future__ import annotations

from app_unificada.integracao import entrada_compartilhada, arquivos_compartilhados, estado, widget
import json
import re
import unicodedata
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any, BinaryIO

import pandas as pd


class ErroLeitura(ValueError):
    """Erro de estrutura ou conteúdo em um arquivo de entrada."""


@dataclass(frozen=True)
class ResultadoValidacao:
    tabela: pd.DataFrame
    configuracao: pd.DataFrame
    total: int
    iguais: int
    divergentes: int


def _bytes(fonte: bytes | BinaryIO | Path | str) -> bytes:
    if isinstance(fonte, bytes):
        return fonte
    if isinstance(fonte, (str, Path)):
        return Path(fonte).read_bytes()
    fonte.seek(0)
    return fonte.read()


def _texto(fonte: bytes | BinaryIO | Path | str) -> str:
    bruto = _bytes(fonte)
    for codificacao in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return bruto.decode(codificacao)
        except UnicodeDecodeError:
            pass
    raise ErroLeitura("Não foi possível ler o pmo.dat.")


def _json(fonte: bytes | BinaryIO | Path | str) -> dict[str, Any]:
    try:
        return json.loads(_texto(fonte))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ErroLeitura(f"JSON inválido: {exc}") from exc


def _normalizar(valor: str) -> str:
    valor = unicodedata.normalize("NFKD", valor.upper())
    return "".join(c for c in valor if not unicodedata.combining(c)).strip()


def ler_curvas_pmo(fonte: bytes | BinaryIO | Path | str) -> tuple[dict[tuple[str, int, int], float], dict[str, float], bool]:
    """Lê percentuais e penalidades do bloco DADOS DE CURVA GUIA do PMO."""
    linhas = _texto(fonte).splitlines()
    inicio = next((i for i, x in enumerate(linhas) if "***DADOS DE CURVA GUIA***" in _normalizar(x)), None)
    if inicio is None:
        raise ErroLeitura("Bloco 'DADOS DE CURVA GUIA' não encontrado no pmo.dat.")
    fim = next((i for i in range(inicio + 1, len(linhas)) if linhas[i].strip().startswith("***") and i > inicio + 3), len(linhas))
    trecho = linhas[inicio:fim]
    sazonais = any("PERIODOS ESTATICOS: SIM" in _normalizar(x) for x in trecho)
    curvas: dict[tuple[str, int, int], float] = {}
    penalidades: dict[str, float] = {}
    ree: str | None = None
    for linha in trecho:
        m_ree = re.match(r"\s*REE:\s*(.+?)\s*$", linha, re.I)
        if m_ree:
            ree = _normalizar(m_ree.group(1))
            continue
        m_ano = re.match(r"\s*(\d{4})\s+((?:[-+]?\d+(?:[.,]\d+)?\s+){11}[-+]?\d+(?:[.,]\d+)?)\s*$", linha)
        if ree and m_ano:
            valores = [float(x.replace(",", ".")) for x in m_ano.group(2).split()]
            for mes, valor in enumerate(valores, 1):
                curvas[(ree, int(m_ano.group(1)), mes)] = valor
            continue
        m_pen = re.search(r"PENALIDADE POR VIOLACAO DA CURVA.*?:\s*([-+]?\d+(?:[.,]\d+)?)", _normalizar(linha))
        if ree and m_pen:
            penalidades[ree] = float(m_pen.group(1).replace(",", "."))
    if not curvas:
        raise ErroLeitura("Nenhum percentual de VMINOP foi encontrado no bloco de curva guia do PMO.")
    return curvas, penalidades, sazonais


def _percentual(curvas: dict[tuple[str, int, int], float], ree: str, ano: int, mes: int, sazonais: bool) -> float:
    chave = (ree, ano, mes)
    if chave in curvas:
        return curvas[chave]
    anos = sorted({a for r, a, _ in curvas if r == ree})
    if not anos:
        raise ErroLeitura(f"REE {ree!r} do Novo Modelo não encontrado na curva guia do PMO.")
    ultimo = anos[-1]
    mes_ref = mes if sazonais else 12
    return curvas[(ree, ultimo, mes_ref)]


def ler_earmx_pmo(fonte: bytes | BinaryIO | Path | str) -> dict[tuple[int, str], float]:
    """Lê a EARMX consolidada por configuração e REE impressa no PMO."""
    linhas = _texto(fonte).splitlines()
    inicio = next(
        (i for i, x in enumerate(linhas) if "ENERGIA ARMAZENAVEL MAXIMA POR REE E POR CONFIGURACAO" in _normalizar(x)),
        None,
    )
    if inicio is None:
        raise ErroLeitura("Tabela de EARMX por REE e configuração não encontrada no pmo.dat.")
    indice_cabecalho = next(
        (i for i in range(inicio + 1, min(inicio + 15, len(linhas))) if "CONFIG." in _normalizar(linhas[i])),
        None,
    )
    if indice_cabecalho is None:
        raise ErroLeitura("Cabeçalho da tabela de EARMX não encontrado no pmo.dat.")
    colunas = [_normalizar(x) for x in linhas[indice_cabecalho].split()[1:]]
    resultado: dict[tuple[int, str], float] = {}
    for linha in linhas[indice_cabecalho + 1 :]:
        campos = linha.split()
        if not campos or not campos[0].isdigit():
            if resultado:
                break
            continue
        if len(campos) != len(colunas) + 1:
            if resultado:
                break
            continue
        configuracao = int(campos[0])
        for ree, valor in zip(colunas, campos[1:]):
            resultado[(configuracao, ree)] = float(valor.replace(",", "."))
    if not resultado:
        raise ErroLeitura("Nenhum valor de EARMX foi lido do pmo.dat.")
    return resultado


def validar_vminop(
    pmo: bytes | BinaryIO | Path | str,
    restricoes: bytes | BinaryIO | Path | str,
    limites: bytes | BinaryIO | Path | str,
    estagios: bytes | BinaryIO | Path | str,
) -> ResultadoValidacao:
    curvas, penas_pmo, sazonais = ler_curvas_pmo(pmo)
    earmx_pmo = ler_earmx_pmo(pmo)
    cons = _json(restricoes).get("constraints", [])
    vmin = [c for c in cons if str(c.get("name", "")).upper().startswith("VMINOP_")]
    if not vmin:
        raise ErroLeitura("Nenhuma restrição VminOP encontrada em generic_constraints.json.")
    bounds = pd.read_parquet(BytesIO(_bytes(limites)))
    stages = {int(s["id"]): s for s in _json(estagios).get("stages", [])}
    linhas: list[dict[str, Any]] = []
    configs: list[dict[str, Any]] = []
    for c in vmin:
        desc = str(c.get("description", ""))
        m_codigo = re.search(r"REE\s+(\d+)", desc, re.I)
        ree = _normalizar(str(c["name"])[len("VminOP_"):])
        usinas = re.findall(r"hydro_storage_final\((\d+)\)", c.get("expression", ""))
        if not usinas:
            raise ErroLeitura(f"Expressão de {c['name']} não contém armazenamento hidráulico.")
        pen_cobre = float(c.get("slack", {}).get("penalty", float("nan")))
        pen_pmo = penas_pmo.get(ree)
        configs.append({
            "REE": ree, "Código REE": int(m_codigo.group(1)) if m_codigo else None,
            "Penalidade PMO": pen_pmo, "Penalidade Novo Modelo": pen_cobre,
            "Status penalidade": "Igual" if pen_pmo == pen_cobre else "Divergente",
            "Usinas na expressão": len(usinas),
        })
        sub = bounds[(bounds["constraint_id"] == int(c["id"])) & bounds["block_id"].isna()]
        for b in sub.itertuples(index=False):
            sid = int(b.stage_id)
            if sid not in stages:
                raise ErroLeitura(f"Estágio {sid} não encontrado em stages.json.")
            data = pd.Timestamp(stages[sid]["start_date"])
            pct = _percentual(curvas, ree, data.year, data.month, sazonais)
            configuracao = sid + 1
            try:
                earmx = earmx_pmo[(configuracao, ree)]
            except KeyError as exc:
                raise ErroLeitura(f"EARMX do REE {ree}, configuração {configuracao}, ausente no PMO.") from exc
            esperado = (pct / 100.0) * earmx
            cobre = float(b.bound_lower)
            diferenca = cobre - esperado
            linhas.append({
                "REE": ree, "Código REE": int(m_codigo.group(1)) if m_codigo else None,
                "Estágio": sid + 1, "Configuração PMO": configuracao, "Data": data.date(),
                "VminOP PMO (%)": pct, "EARMX PMO (MWmês)": earmx,
                "Valor NEWAVE (MWmês)": esperado, "Valor Novo Modelo (MWmês)": cobre,
                "Diferença (MWmês)": diferenca,
                "Status": "Igual" if cobre == esperado else "Divergente",
            })
    tabela = pd.DataFrame(linhas).sort_values(["Código REE", "Estágio"]).reset_index(drop=True)
    iguais = int((tabela["Status"] == "Igual").sum())
    return ResultadoValidacao(tabela, pd.DataFrame(configs), len(tabela), iguais, len(tabela) - iguais)


def _assinatura(arquivo: Any) -> tuple[Any, ...]:
    return (getattr(arquivo, "file_id", None), getattr(arquivo, "name", None), getattr(arquivo, "size", None))


def mostrar_aba() -> None:
    from app_unificada.apresentacao import st

    st.subheader("VminOP — volume mínimo operativo por REE")
    st.caption("Referência NEWAVE: dados efetivamente impressos no pmo.dat.")
    with st.expander("Como o VminOP é declarado e convertido"):
        st.markdown(
            """
            O PMO informa a curva guia em **% da energia armazenável máxima (EARMX)**.
            A comparação calcula o valor NEWAVE com os dois dados consolidados do próprio
            `pmo.dat`:

            `valor NEWAVE = (% VminOP / 100) × EARMX do PMO`

            No lado Novo Modelo não é feita nenhuma conta: a aba lê diretamente o `bound_lower`
            de `generic_constraint_bounds.parquet`. O `generic_constraints.json` é usado
            apenas para identificar qual restrição pertence a cada REE. Não há
            arredondamento nem tolerância.
            """
        )
    st.info("O CURVA.DAT é a declaração de entrada; ele não é necessário para a validação porque o próprio pmo.dat repete a curva que entrou na rodada e sua penalidade.")

    c1, c2 = st.columns(2)
    pmo = entrada_compartilhada('pmo.dat')
    cons = entrada_compartilhada('constraints/generic_constraints.json')
    c3, c4 = st.columns(2)
    bounds = entrada_compartilhada('constraints/generic_constraint_bounds.parquet')
    stages = entrada_compartilhada('stages.json')
    arquivos = (pmo, cons, bounds, stages)
    if not all(arquivos):
        st.info("Envie os quatro arquivos para iniciar a validação.")
        return
    assinatura = tuple(_assinatura(x) for x in arquivos)
    if widget(st.button, "Executar validação", type="primary", key="aba3_executar"):
        try:
            with st.spinner("Lendo o PMO e reconstruindo os limites VminOP..."):
                estado["aba3_resultado"] = validar_vminop(*(x.getvalue() for x in arquivos))
            estado["aba3_assinatura"] = assinatura
            estado.pop("aba3_erro", None)
        except Exception as exc:
            estado["aba3_erro"] = str(exc)
            estado["aba3_assinatura"] = assinatura
            estado.pop("aba3_resultado", None)
    if estado.get("aba3_assinatura") != assinatura:
        st.info("Clique em Executar validação para processar estes arquivos.")
        return
    if "aba3_erro" in estado:
        st.error(estado["aba3_erro"])
        return
    resultado = estado.get("aba3_resultado")
    if resultado is None:
        return
    m1, m2, m3 = st.columns(3)
    m1.metric("Valores comparados", resultado.total)
    m2.metric("Iguais", resultado.iguais)
    m3.metric("Divergentes", resultado.divergentes)
    st.success("Todos os limites coincidem.") if not resultado.divergentes else st.error(f"Foram encontrados {resultado.divergentes} limites divergentes.")
    st.markdown("#### Configuração e penalidade por REE")
    st.dataframe(resultado.configuracao, hide_index=True, use_container_width=True)
    f1, f2 = st.columns(2)
    so_div = widget(f1.toggle, "Mostrar somente divergentes", key="aba3_so_div")
    opcoes = sorted(resultado.tabela["REE"].unique())
    rees = widget(f2.multiselect, "REE", opcoes, default=opcoes, key="aba3_rees")
    tabela = resultado.tabela[resultado.tabela["REE"].isin(rees)]
    if so_div:
        tabela = tabela[tabela["Status"] == "Divergente"]
    def cor(linha: pd.Series) -> list[str]:
        estilo = "background-color: #ffe0e0; color: #8b0000" if linha["Status"] == "Divergente" else ""
        return [estilo] * len(linha)
    st.dataframe(tabela.style.apply(cor, axis=1), hide_index=True, use_container_width=True, height=560)
    widget(st.download_button, "Baixar comparação completa em CSV", resultado.tabela.to_csv(index=False, sep=";").encode("utf-8-sig"), "validacao_vminop.csv", "text/csv")
