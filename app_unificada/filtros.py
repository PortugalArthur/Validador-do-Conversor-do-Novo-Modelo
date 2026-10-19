"""Filtros de exibição compartilhados; não alteram os dados da validação."""
import math
from numbers import Real

import streamlit as st

from .integracao import _prefixo, widget


LEGENDA_ESTAGIOS = (
    "O intervalo filtra apenas as linhas exibidas e os arquivos de recorte. "
    "Ocorrências sem estágio identificado continuam visíveis para auditoria."
)


def _id_estagio(valor):
    if isinstance(valor, bool) or not isinstance(valor, Real):
        return None
    if not math.isfinite(valor) or valor < 0 or int(valor) != valor:
        return None
    return int(valor)


def normalizar_intervalo(valor, minimo, maximo):
    """Conserva a seleção salva, limitada ao domínio atual do mesmo filtro."""
    if not isinstance(valor, (tuple, list)) or len(valor) != 2:
        return minimo, maximo
    a, b = (_id_estagio(v) for v in valor)
    if a is None or b is None or a > b:
        return minimo, maximo
    return max(minimo, min(a, maximo)), max(minimo, min(b, maximo))


def intervalo_estagios(valores, *, key, legenda=True):
    """Slider inteiro inclusivo de duas pontas, sem renumerar IDs esparsos."""
    ids = sorted({ident for v in valores if (ident := _id_estagio(v)) is not None})
    intervalo = None
    if len(ids) > 1:
        minimo, maximo = ids[0], ids[-1]
        # O widget pode ter ficado oculto ou seus limites ter mudado com a consulta.
        # Normalizar antes de recriá-lo evita restaurar valores fora do domínio.
        for prefixo in ("parametro.", "widget."):
            chave = prefixo + _prefixo() + str(key)
            if chave in st.session_state:
                antigo = st.session_state[chave]
                novo = normalizar_intervalo(antigo, minimo, maximo)
                if antigo != novo:
                    st.session_state[chave] = novo
        intervalo = widget(st.slider, "Intervalo de estágios", min_value=minimo, max_value=maximo,
                           value=(minimo, maximo), step=1, key=key)
    elif ids:
        intervalo = (ids[0], ids[0])
        st.caption(f"Intervalo de estágios: estágio único {ids[0]}.")
    else:
        st.caption("Nenhum estágio identificado; os registros permanecem disponíveis para auditoria.")
    if legenda:
        st.write(LEGENDA_ESTAGIOS)
    return intervalo


def filtrar_estagios(tabela, coluna, intervalo):
    """Recorta uma cópia, preservando registros sem um ID válido para auditoria."""
    if intervalo is None:
        return tabela.copy()
    ids = tabela[coluna].map(_id_estagio)
    return tabela.loc[ids.isna() | ids.between(*intervalo)].copy()
