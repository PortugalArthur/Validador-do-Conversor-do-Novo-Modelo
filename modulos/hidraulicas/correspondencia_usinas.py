"""Identidade das usinas; não consulta valores físicos nem importa Streamlit."""
from dataclasses import dataclass
import json
import math
from numbers import Integral, Real
from pathlib import Path
import unicodedata

import pandas as pd


ASSOCIADA = "Associada"
SEM_PAR = "Correspondência não estabelecida"
SOMENTE_NOVO = "Somente no Novo Modelo"
COLUNAS_COBERTURA = [
    "codigo_newave", "nome_newave_original", "status_confhd", "hydro_id_real",
    "nome_novo_modelo_original", "chave_normalizada", "criterio_associacao",
    "situacao_correspondencia", "motivo",
]


class ErroCorrespondencia(ValueError):
    """Fonte de identidade inválida, sem inferência de causa da conversão."""


def normalizar_nome(nome):
    """Somente acentos, caixa e espaços; preserva pontuação e números."""
    if not isinstance(nome, str):
        return ""
    texto = unicodedata.normalize("NFKD", nome)
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return " ".join(texto.upper().split())


def inteiro_valido(valor, campo="hydro_id"):
    if isinstance(valor, bool) or not isinstance(valor, (Integral, Real)):
        raise ErroCorrespondencia(f"{campo} deve ser um inteiro não negativo: {valor!r}.")
    if not 0 <= valor <= 2**63 - 1 or not math.isfinite(valor) or int(valor) != valor:
        raise ErroCorrespondencia(f"{campo} deve ser um inteiro não negativo: {valor!r}.")
    return int(valor)


def ler_documento(conteudo):
    if isinstance(conteudo, bytes):
        texto = conteudo.decode("utf-8-sig")
    elif isinstance(conteudo, Path):
        texto = conteudo.read_text(encoding="utf-8-sig")
    elif isinstance(conteudo, str):
        if conteudo.lstrip().startswith(("{", "[")):
            texto = conteudo
        else:
            texto = Path(conteudo).read_text(encoding="utf-8-sig")
    else:
        raise ErroCorrespondencia("hydros.json: conteúdo de identidade ausente ou inválido.")
    try:
        return json.loads(texto)
    except (ValueError, TypeError) as exc:
        raise ErroCorrespondencia(f"hydros.json inválido: {exc}") from exc


def ler_identidades(conteudo):
    documento = ler_documento(conteudo)
    hydros = documento.get("hydros") if isinstance(documento, dict) else None
    if not isinstance(hydros, list):
        raise ErroCorrespondencia("hydros.json não contém uma lista em 'hydros'.")
    registros = []
    for planta in hydros:
        if not isinstance(planta, dict) or "id" not in planta:
            raise ErroCorrespondencia("hydros.json: registro sem identidade 'id'.")
        nome = planta.get("name")
        if not isinstance(nome, str) or not nome.strip():
            raise ErroCorrespondencia("hydros.json: nome de usina ausente ou inválido.")
        registros.append({"hydro_id": inteiro_valido(planta["id"], "id"),
                          "nome_usina_cobre": nome.strip(), "chave": normalizar_nome(nome)})
    tabela = pd.DataFrame(registros, columns=["hydro_id", "nome_usina_cobre", "chave"])
    if tabela.hydro_id.duplicated().any():
        raise ErroCorrespondencia("hydros.json contém IDs de usina duplicados.")
    return tabela


@dataclass(frozen=True)
class Correspondencia:
    depara: pd.DataFrame
    cobertura: pd.DataFrame
    identidades: pd.DataFrame

    @property
    def completa(self):
        return bool(not self.depara.empty and not self.cobertura.empty
                    and self.cobertura.situacao_correspondencia.eq(ASSOCIADA).all())


def resolver_correspondencia(ativos, hydros_json):
    """Relaciona nomes únicos a IDs reais sem usar ordenação ou valores físicos.

    O formato atual não declara um código NEWAVE de origem; nenhum campo ou
    significado de ID é presumido. A cobertura inclui os dois universos.
    """
    identidades = ler_identidades(hydros_json)
    base = ativos.copy()
    if "codigo_usina" not in base or "nome_usina" not in base:
        raise ErroCorrespondencia("Seleção NEWAVE sem código/nome de usina.")
    base["codigo_usina"] = base.codigo_usina.map(lambda x: inteiro_valido(x, "codigo_newave"))
    if base.codigo_usina.duplicated().any():
        raise ErroCorrespondencia("CONFHD.DAT contém códigos de usina duplicados.")
    # Um eventual ID recebido não participa da associação.
    base = base.drop(columns=["hydro_id", "nome_usina_cobre"], errors="ignore")
    base["chave"] = base.nome_usina.map(normalizar_nome)
    cont_nw = base.chave.value_counts()
    cont_nm = identidades.chave.value_counts()
    vinculados = []
    auditados = []
    usados = set()
    for _, row in base.iterrows():
        chave = row.chave
        candidatos = identidades[identidades.chave == chave]
        motivo = ""
        if not chave:
            motivo = "Nome NEWAVE vazio."
        elif cont_nw[chave] != 1 or len(candidatos) > 1:
            motivo = "Nome normalizado ambíguo; nenhuma associação automática."
        elif candidatos.empty:
            motivo = "Nenhum nome único correspondente no cadastro do Novo Modelo."
        audit = {"codigo_newave": row.codigo_usina, "nome_newave_original": row.nome_usina,
                 "status_confhd": row.get("usina_existente", ""), "hydro_id_real": pd.NA,
                 "nome_novo_modelo_original": "", "chave_normalizada": chave,
                 "criterio_associacao": "", "situacao_correspondencia": SEM_PAR, "motivo": motivo}
        if not motivo:
            destino = candidatos.iloc[0]
            hid = int(destino.hydro_id)
            usados.add(hid)
            audit.update(hydro_id_real=hid, nome_novo_modelo_original=destino.nome_usina_cobre,
                         criterio_associacao="NOME_NORMALIZADO_UNICO", situacao_correspondencia=ASSOCIADA)
            registro = row.drop(labels="chave").to_dict()
            registro.update(hydro_id=hid, nome_usina_cobre=destino.nome_usina_cobre,
                            criterio_associacao="NOME_NORMALIZADO_UNICO")
            vinculados.append(registro)
        auditados.append(audit)
    for _, row in identidades.iterrows():
        if row.hydro_id not in usados:
            ambiguo = cont_nm[row.chave] > 1 or cont_nw.get(row.chave, 0) > 1
            auditados.append({"codigo_newave": pd.NA, "nome_newave_original": "", "status_confhd": "",
                              "hydro_id_real": row.hydro_id, "nome_novo_modelo_original": row.nome_usina_cobre,
                              "chave_normalizada": row.chave, "criterio_associacao": "",
                              "situacao_correspondencia": SEM_PAR if ambiguo else SOMENTE_NOVO,
                              "motivo": "Nome normalizado ambíguo." if ambiguo else "Sem associação no universo NEWAVE selecionado."})
    colunas = [*base.drop(columns="chave").columns, "hydro_id", "nome_usina_cobre", "criterio_associacao"]
    depara = pd.DataFrame(vinculados, columns=colunas).sort_values("codigo_usina").reset_index(drop=True)
    cobertura = pd.DataFrame(auditados, columns=COLUNAS_COBERTURA)
    cobertura["hydro_id_real"] = pd.array(cobertura.hydro_id_real, dtype="Int64")
    cobertura["codigo_newave"] = pd.array(cobertura.codigo_newave, dtype="Int64")
    return Correspondencia(depara, cobertura, identidades)


def referencias_orfas(tabela, identidades, arquivo):
    ids = tabela.hydro_id.map(inteiro_valido)
    orfaos = sorted(set(ids) - set(identidades.hydro_id))
    return pd.DataFrame([
        {"categoria": "IDENTIDADE_ORFA", "hydro_id": hid,
         "mensagem": f"{arquivo}: hydro_id {hid} ausente do hydros.json; não foi associado a outra usina."}
        for hid in orfaos
    ], columns=["categoria", "hydro_id", "mensagem"])
