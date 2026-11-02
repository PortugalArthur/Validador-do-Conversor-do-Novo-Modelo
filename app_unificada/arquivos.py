"""Índice de arquivos, resolução de nomes e precedência sem alterar os decks."""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import cached_property
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path, PurePosixPath
import re
import stat
from tempfile import TemporaryDirectory
from zipfile import ZipFile, BadZipFile


COMPLEMENTOS = (
    "HIDR.DAT", "DGER.DAT", "CONFHD.DAT", "MODIF.DAT", "EXPH.DAT", "GHMIN.DAT",
    "DSVAGUA.DAT", "VOLREF_SAZ.DAT", "VAZPAST.DAT", "VAZOES.DAT", "POSTOS.DAT",
    "SISTEMA.DAT", "C_ADIC.DAT", "PATAMAR.DAT", "polinjus.csv", "fpha_eco.csv",
    "CONFT.DAT", "CLAST.DAT", "AGRINT.DAT", "PENALID.DAT", "CURVA.DAT", "REE.DAT",
    "TERM.DAT", "EXPT.DAT", "MANUTT.DAT",
)
ALIASES = {"VOLREF_SAZ.DAT": ("VOLREFSAZ.DAT",)}
ROTULOS_ARQUIVOS = {
    "DADOS GERAIS": "DGER.DAT", "DADOS DOS SUBSISTEMAS": "SISTEMA.DAT",
    "CONFIGURACAO HIDRAULICA": "CONFHD.DAT", "ALTERACAO DADOS USINAS HIDRO": "MODIF.DAT",
    "DADOS DE EXPANSAO HIDRAULICA": "EXPH.DAT", "ARQUIVO DSVAGUA": "DSVAGUA.DAT",
    "ARQUIVO GER. HIDR. MIN": "GHMIN.DAT", "ARQ. C/ VOLUME REF. SAZONAL": "VOLREF_SAZ.DAT",
    "ARQUIVO C/ VOLUME REF. SAZONAL": "VOLREF_SAZ.DAT",
    "ARQUIVO DE PATAMARES MERCADO": "PATAMAR.DAT", "ARQUIVO C/CARGAS ADICIONAIS": "C_ADIC.DAT",
    "ARQUIVO C/TEND. HIDROLOGICA": "VAZPAST.DAT",
    "CONFIGURACAO TERMICA": "CONFT.DAT", "ARQUIVO AGRUPAMENTO LIVRE": "AGRINT.DAT",
    "DADOS DAS CLASSES TERMICAS": "CLAST.DAT",
    "DADOS DAS USINAS TERMICAS": "TERM.DAT",
    "ARQUIVO DE EXPANSAO TERMICA": "EXPT.DAT",
    "ARQUIVO DE MANUT.PROG. UTE'S": "MANUTT.DAT",
    "ARQUIVO P/PENALID. POR DESV.": "PENALID.DAT",
    "ARQUIVO C.GUIA / PENAL.VMINT": "CURVA.DAT",
    "DADOS DOS RESER.EQ.ENERGIA": "REE.DAT",
}


class ErroEntrada(ValueError):
    pass


def revisao_resolucao():
    """Identifica o catálogo de leitura, independentemente dos bytes do caso."""
    regras = (COMPLEMENTOS, ALIASES, ROTULOS_ARQUIVOS)
    return sha256(json.dumps(regras, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Arquivo:
    papel: str
    nome: str
    conteudo: bytes
    origem: str
    substitui: str = ""

    @cached_property
    def assinatura(self):
        return sha256(self.conteudo).hexdigest()

    def upload(self, nome=None):
        obj = BytesIO(self.conteudo)
        obj.name = nome or PurePosixPath(self.papel).name
        obj.size = len(self.conteudo)
        return obj


class IndiceZip:
    def __init__(self, nome: str, conteudo: bytes):
        self.nome = nome
        self.conteudo = conteudo
        self.assinatura = sha256(conteudo).hexdigest()
        self._cache = {}
        self.entradas = {}
        try:
            with ZipFile(BytesIO(conteudo)) as z:
                for item in z.infolist():
                    path = item.filename.replace("\\", "/")
                    p = PurePosixPath(path)
                    if p.is_absolute() or ".." in p.parts or re.match(r"^[A-Za-z]:", path):
                        raise ErroEntrada(f"{nome}: caminho inseguro no ZIP: {path}")
                    if item.is_dir():
                        continue
                    tipo = stat.S_IFMT(item.external_attr >> 16)
                    if tipo not in (0, stat.S_IFREG) or item.flag_bits & 1:
                        raise ErroEntrada(f"{nome}: entrada não suportada: {path}")
                    key = p.as_posix().casefold()
                    if key in self.entradas:
                        raise ErroEntrada(f"{nome}: caminho duplicado no ZIP: {path}")
                    self.entradas[key] = (p.as_posix(), item.filename)
        except BadZipFile as exc:
            raise ErroEntrada(f"{nome} não é um ZIP válido.") from exc

    def ler(self, path: str) -> bytes:
        key = path.casefold()
        if key not in self._cache:
            with ZipFile(BytesIO(self.conteudo)) as z:
                self._cache[key] = z.read(self.entradas[key][1])
        return self._cache[key]

    def localizar(self, papel: str, nome_base=False):
        key = papel.replace("\\", "/").casefold()
        candidatos = [p for p, _ in self.entradas.values()
                      if (PurePosixPath(p).name.casefold() == PurePosixPath(key).name.casefold()
                          if nome_base else p.casefold() == key or p.casefold().endswith("/" + key))]
        if not candidatos:
            return None
        if len(candidatos) > 1:
            conteudos = {sha256(self.ler(p)).hexdigest() for p in candidatos}
            if len(conteudos) > 1:
                raise ErroEntrada(f"{papel}: candidatos diferentes em {self.nome}: {', '.join(candidatos)}")
        p = sorted(candidatos, key=lambda x: (len(x), x))[0]
        return Arquivo(papel, p, self.ler(p), f"{self.nome}:{p}")


@dataclass
class Caso:
    newave: IndiceZip
    cobre: IndiceZip
    pmo: Arquivo
    extras: dict[str, Arquivo] = field(default_factory=dict)
    mapa: dict[str, str] = field(default_factory=dict)
    resolvidos: dict[str, Arquivo | None] = field(default_factory=dict)
    erros: dict[str, str] = field(default_factory=dict)
    _temporario: TemporaryDirectory | None = field(default=None, repr=False)
    _revisao_resolucao: str = field(default_factory=revisao_resolucao, init=False, repr=False)

    @classmethod
    def preparar(cls, zip_newave, zip_cobre, pmo, complementos=()):
        if not all(x is not None for x in (zip_newave, zip_cobre, pmo)):
            raise ErroEntrada("Envie os dois ZIPs e o pmo.dat separado.")
        if not pmo.getvalue():
            raise ErroEntrada("O pmo.dat separado está vazio.")
        nw = IndiceZip(zip_newave.name, zip_newave.getvalue())
        cb = IndiceZip(zip_cobre.name, zip_cobre.getvalue())
        caso = cls(nw, cb, Arquivo("pmo.dat", pmo.name, pmo.getvalue(), "Upload separado"))
        try:
            arq = nw.localizar("ARQUIVOS.DAT", nome_base=True)
            if arq:
                for linha in arq.conteudo.decode("latin-1").splitlines():
                    if ":" in linha:
                        rotulo, nome = linha.split(":", 1)
                        rotulo = " ".join(rotulo.strip().upper().split())
                        if rotulo in ROTULOS_ARQUIVOS:
                            caso.mapa[ROTULOS_ARQUIVOS[rotulo]] = nome.strip()
        except ErroEntrada as exc:
            # Ambiguidade de catálogo impede inferir nomes com segurança.
            caso.erros["ARQUIVOS.DAT"] = str(exc)
        for upload in complementos or ():
            base = PurePosixPath(upload.name.replace("\\", "/")).name.casefold()
            candidatos = [p for p in COMPLEMENTOS if base in
                          {p.casefold(), *(a.casefold() for a in ALIASES.get(p, ())),
                           PurePosixPath(caso.mapa.get(p, "")).name.casefold()}]
            if len(candidatos) != 1:
                raise ErroEntrada(f"Complemento {upload.name}: nome não reconhecido ou ambíguo. Use um nome da lista de complementos.")
            papel = candidatos[0]
            if papel in caso.extras:
                raise ErroEntrada(f"Dois uploads separados para {papel}. Mantenha somente um.")
            if not upload.getvalue():
                raise ErroEntrada(f"O complemento separado {upload.name} está vazio.")
            caso.extras[papel] = Arquivo(papel, upload.name, upload.getvalue(), "Upload separado")
        return caso

    @cached_property
    def assinatura(self):
        h = sha256()
        for valor in (self.newave.assinatura, self.cobre.assinatura, self.pmo.assinatura,
                      *(p + a.assinatura for p, a in sorted(self.extras.items()))):
            h.update(valor.encode("utf-8"))
            h.update(b"\0")
        return h.hexdigest()

    def _arquivo_newave(self, papel):
        if papel in self.mapa:
            achado = self.newave.localizar(self.mapa[papel], nome_base=True)
            if achado:
                return Arquivo(papel, achado.nome, achado.conteudo, achado.origem)
        for nome in (papel, *ALIASES.get(papel, ())):
            achado = self.newave.localizar(nome, nome_base=True)
            if achado:
                return Arquivo(papel, achado.nome, achado.conteudo, achado.origem)
        return None

    def obter(self, papel):
        if papel == "pmo.dat":
            return self.pmo
        if papel in self.resolvidos:
            return self.resolvidos[papel]
        arquivo = None
        try:
            if papel in COMPLEMENTOS:
                if papel in self.extras:
                    novo = self.extras[papel]
                    try:
                        antigo = self._arquivo_newave(papel)
                        substitui = antigo.origem if antigo else ""
                    except ErroEntrada:
                        substitui = "Candidatos ambíguos no ZIP substituídos pelo upload separado"
                    arquivo = Arquivo(papel, novo.nome, novo.conteudo, novo.origem, substitui)
                else:
                    arquivo = self._arquivo_newave(papel)
            else:
                arquivo = self.cobre.localizar(papel)
                if arquivo and papel.endswith(".json"):
                    json.loads(arquivo.conteudo.decode("utf-8-sig"))
                elif arquivo and papel.endswith(".parquet"):
                    import pyarrow.parquet as pq
                    pq.read_schema(BytesIO(arquivo.conteudo))
        except (ErroEntrada, ValueError, UnicodeError, OSError, BadZipFile) as exc:
            self.erros[papel] = str(exc)
            arquivo = None
        self.resolvidos[papel] = arquivo
        return arquivo

    def motivo(self, papel):
        if self.obter(papel) is not None:
            return ""
        return self.erros.get(papel, f"Não encontrado: {papel}")

    def arquivos_newave(self, papeis=None):
        # Leitores recebem nomes convencionais já resolvidos. ARQUIVOS.DAT é
        # consumido pelo resolvedor central, não reintroduz nomes antigos.
        return [a.upload(p) for p in (papeis or COMPLEMENTOS) if (a := self.obter(p)) is not None]

    def proveniencia(self, papeis):
        linhas = []
        for papel in sorted(set(papeis)):
            a = self.obter(papel)
            linhas.append({"Arquivo": papel, "Situação": "Encontrado" if a else "Indisponível",
                "Origem": a.origem if a else self.motivo(papel),
                "Substitui": a.substitui if a else "", "SHA256": a.assinatura if a else ""})
        return linhas

    @property
    def parquets(self):
        return sorted(p for p, _ in self.cobre.entradas.values() if p.lower().endswith(".parquet"))

    def _raiz_temporaria(self):
        if self._temporario is None:
            self._temporario = TemporaryDirectory(prefix="validador_unificado_")
        return Path(self._temporario.name)

    def materializar_cobre(self):
        raiz = self._raiz_temporaria() / "cobre"
        for papel in ("system/thermals.json", "constraints/thermal_bounds.parquet", "stages.json"):
            a = self.obter(papel)
            if a:
                alvo = raiz / papel
                if not alvo.exists():
                    alvo.parent.mkdir(parents=True, exist_ok=True)
                    alvo.write_bytes(a.conteudo)
        return raiz if raiz.exists() else None

    def materializar_pmo(self):
        alvo = self._raiz_temporaria() / "pmo.dat"
        if not alvo.exists():
            alvo.write_bytes(self.pmo.conteudo)
        return alvo

    def fechar(self):
        if self._temporario:
            self._temporario.cleanup()
            self._temporario = None


def atualizar_resolucao(caso):
    """Reindexa sessões anteriores ao catálogo atual, mantendo os dados originais.

    O Streamlit pode conservar instâncias da classe anterior após recarregar os
    módulos. Não reaproveitar buscas negativas nem mapas feitos por essa classe.
    A assinatura dos dados e os arquivos temporários usados pelas abas persistem.
    """
    if caso is None or (type(caso) is Caso and
                        getattr(caso, "_revisao_resolucao", None) == revisao_resolucao()):
        return caso
    novo = Caso.preparar(
        Arquivo("newave.zip", caso.newave.nome, caso.newave.conteudo, "Caso ativo").upload(caso.newave.nome),
        Arquivo("modelo.zip", caso.cobre.nome, caso.cobre.conteudo, "Caso ativo").upload(caso.cobre.nome),
        caso.pmo.upload(caso.pmo.nome),
        [a.upload(a.nome) for a in caso.extras.values()])
    if novo.assinatura != caso.assinatura:
        raise ErroEntrada("A atualização do catálogo não preservou a identidade dos dados do caso.")
    novo._temporario, caso._temporario = caso._temporario, None
    return novo
