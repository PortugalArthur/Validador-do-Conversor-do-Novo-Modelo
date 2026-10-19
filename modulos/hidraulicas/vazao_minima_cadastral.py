"""Referência independente da vazão cadastral; VAZMINT não altera a base."""
from __future__ import annotations

from dataclasses import dataclass, field
import math
from numbers import Real
from pathlib import Path
import re
import tempfile
from typing import Any, Iterable

from .aba_01_usinas_hidraulicas import decodificar_texto


@dataclass(frozen=True)
class ReferenciaVazao:
    historica: float
    cadastral: float
    esperado: float
    vazmin: float | None
    linha_modif: int | None
    habilitada: bool
    fonte_habilitacao: str

    @property
    def detalhe(self) -> str:
        origem = "HIDR.DAT"
        if self.vazmin is not None:
            origem += f" + VAZMIN do MODIF.DAT (linha {self.linha_modif})"
        return (
            f"Origem: {origem}. Histórico: {self.historica:g} m³/s; "
            f"cadastro após VAZMIN: {self.cadastral:g} m³/s. "
            f"Restrição {'habilitada' if self.habilitada else 'desabilitada'} "
            f"({self.fonte_habilitacao}). Esperado: {self.esperado:g} m³/s. "
            "VAZMINT não substitui o valor cadastral nesta comparação."
        )


@dataclass
class ReferenciasVazao:
    referencias: dict[int, ReferenciaVazao] = field(default_factory=dict)
    pendencias: dict[int, str] = field(default_factory=dict)


def numero_nao_negativo(valor: Any, rotulo: str) -> float:
    if isinstance(valor, bool) or not isinstance(valor, Real):
        raise ValueError(f"{rotulo}: valor numérico inválido.")
    numero = float(valor)
    if not math.isfinite(numero) or numero < 0:
        raise ValueError(f"{rotulo}: valor não finito ou negativo.")
    return numero


def _opcao_pmo(conteudo: bytes) -> bool | None:
    texto = decodificar_texto(conteudo).upper()
    opcoes = re.findall(
        r"DESCONSIDERA\s+VAZAO\s+MINIMA\s+(SIM|NAO)\b",
        texto,
    )
    declaracoes = re.findall(r"DESCONSIDERA\s+VAZAO\s+MINIMA[^\r\n]*", texto)
    if len(declaracoes) != len(opcoes):
        raise ValueError("PMO apresenta opção inválida de vazão mínima.")
    if len(set(opcoes)) > 1:
        raise ValueError("PMO apresenta opções contraditórias de vazão mínima.")
    return opcoes[0] == "NAO" if opcoes else None


def habilitacao(pmo_bytes: bytes, dger: Any | None) -> tuple[bool, str]:
    pmo = _opcao_pmo(pmo_bytes)
    if dger is None:
        if pmo is None:
            raise ValueError("DGER.DAT ausente e PMO sem opção inequívoca de vazão mínima.")
        return pmo, "pmo.dat"
    mes = getattr(dger, "mes_inicio_estudo", None)
    ano = getattr(dger, "ano_inicio_estudo", None)
    if mes is None or ano is None or not 1 <= int(mes) <= 12 or int(ano) < 1900:
        raise ValueError("DGER.DAT inválido: início do estudo não identificado.")
    flag = getattr(dger, "desconsidera_vazao_minima", None)
    if flag is not None and flag not in (0, 1):
        raise ValueError("Opção desconsidera_vazao_minima inválida no DGER.DAT.")
    ligada = flag is None or flag == 0
    if pmo is not None and pmo != ligada:
        raise ValueError("DGER.DAT e pmo.dat apresentam opções incompatíveis de vazão mínima.")
    origem = "DGER.DAT" if flag is not None else "DGER.DAT (opção ausente: padrão habilitado)"
    return ligada, origem


def referencias_do_cadastro(
    cadastro: Any, modif: Any | None, codigos: Iterable[int],
    habilitada: bool, fonte: str,
    linhas_vazmin: dict[int, list[int]] | None = None,
) -> ReferenciasVazao:
    resultado = ReferenciasVazao()
    for codigo in codigos:
        try:
            if codigo not in cadastro.index:
                raise ValueError("Código NEWAVE ausente do HIDR.DAT.")
            if not cadastro.index.is_unique:
                raise ValueError("Códigos duplicados no cadastro do HIDR.DAT.")
            historica = numero_nao_negativo(
                cadastro.loc[codigo, "vazao_minima_historica"], "Vazão histórica"
            )
            permanentes = [] if modif is None else [
                r for r in (modif.modificacoes_usina(codigo) or [])
                if type(r).__name__.upper() == "VAZMIN"
            ]
            linhas = (linhas_vazmin or {}).get(codigo, [])
            if linhas_vazmin is not None and len(linhas) != len(permanentes):
                raise ValueError("Registros VAZMIN não foram integralmente interpretados.")
            base = historica
            vazmin = None
            for registro in permanentes:
                vazmin = numero_nao_negativo(registro.vazao, "VAZMIN")
                base = vazmin
            resultado.referencias[codigo] = ReferenciaVazao(
                historica, base, base if habilitada else 0.0, vazmin,
                linhas[-1] if linhas else None, habilitada, fonte,
            )
        except (ValueError, TypeError, KeyError, OverflowError) as exc:
            resultado.pendencias[codigo] = str(exc)
    return resultado


def _linhas_vazmin(conteudo: bytes) -> dict[int, list[int]]:
    linhas: dict[int, list[int]] = {}
    codigo = None
    texto = decodificar_texto(conteudo)
    if not texto.strip():
        raise ValueError("MODIF.DAT vazio.")
    reconhecido = False
    for numero, linha in enumerate(texto.splitlines(), 1):
        usina = re.match(r"^\s*USINA\s+(\d+)\b", linha, re.I)
        if re.match(r"^\s*USINA(?:\s|$)", linha, re.I) and not usina:
            raise ValueError(f"Código de usina inválido no MODIF.DAT, linha {numero}.")
        if usina:
            codigo = int(usina[1])
            reconhecido = True
        if re.match(r"^\s*P\.CHAVE\b", linha, re.I):
            reconhecido = True
        if re.match(r"^\s*VAZMIN(?:\s|$)", linha, re.I):
            if codigo is None:
                raise ValueError(f"VAZMIN sem identificação de usina na linha {numero}.")
            linhas.setdefault(codigo, []).append(numero)
    if not reconhecido:
        raise ValueError("MODIF.DAT sem estrutura reconhecível.")
    return linhas


def reconstruir_referencias(
    codigos: Iterable[int], pmo_bytes: bytes, *,
    hidr_bytes: bytes | None = None, modif_bytes: bytes | None = None,
    dger_bytes: bytes | None = None, modif_nao_utilizado: bool = False,
    erros_fontes: dict[str, str] | None = None,
) -> ReferenciasVazao:
    codigos = tuple(int(c) for c in codigos)
    try:
        if erros_fontes:
            raise ValueError("; ".join(f"{p}: {m}" for p, m in sorted(erros_fontes.items())))
        if hidr_bytes is None:
            raise ValueError("HIDR.DAT não disponível.")
        if modif_bytes is None and not modif_nao_utilizado:
            raise ValueError("MODIF.DAT não disponível; ausência de modificações não comprovada.")
        from inewave.newave import Dger, Hidr, Modif
        with tempfile.TemporaryDirectory(prefix="validador_vazao_cadastral_") as tmp:
            raiz = Path(tmp)
            def ler(nome: str, dados: bytes, classe: Any) -> Any:
                if not dados:
                    raise ValueError(f"{nome} vazio.")
                caminho = raiz / nome
                caminho.write_bytes(dados)
                try:
                    return classe.read(str(caminho))
                except Exception as exc:
                    raise ValueError(f"Não foi possível ler {nome}: {exc}") from exc
            cadastro = ler("HIDR.DAT", hidr_bytes, Hidr).cadastro
            modif = ler("MODIF.DAT", modif_bytes, Modif) if modif_bytes is not None else None
            dger = ler("DGER.DAT", dger_bytes, Dger) if dger_bytes is not None else None
            if dger is not None and re.search(
                r"^\s*DESCONSIDERA\s+VAZMIN\b", decodificar_texto(dger_bytes), re.M | re.I
            ) and getattr(dger, "desconsidera_vazao_minima", None) is None:
                raise ValueError("Opção presente mas ilegível no DGER.DAT.")
            if cadastro.empty or "vazao_minima_historica" not in cadastro:
                raise ValueError("HIDR.DAT não contém cadastro de vazão mínima válido.")
            ligada, fonte = habilitacao(pmo_bytes, dger)
            linhas = _linhas_vazmin(modif_bytes) if modif_bytes is not None else {}
            return referencias_do_cadastro(cadastro, modif, codigos, ligada, fonte, linhas)
    except Exception as exc:
        return ReferenciasVazao(pendencias={c: str(exc) for c in codigos})
