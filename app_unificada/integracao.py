"""Adaptadores explícitos de entrada, widgets e estado das cópias integradas.

Não altera nenhuma função global do Streamlit. O escopo usa ContextVar para
isolar sessões/threads e a assinatura do caso impede reapresentar resultados antigos.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from collections.abc import MutableMapping
import inspect
from hashlib import sha256
import pickle
from pathlib import PurePath
import streamlit as st
from .parametros_validacao import padrao

_escopo = ContextVar("validador_escopo", default=None)


@contextmanager
def escopo(caso, ferramenta, aba):
    token = _escopo.set((caso, f"{caso.assinatura}.{ferramenta}.{aba}",
                        {"parametros": {}, "antes_execucao": True}))
    try:
        yield
    finally:
        _escopo.reset(token)


def caso_atual():
    contexto = _escopo.get()
    if contexto is None:
        raise RuntimeError("Abra a ferramenta pelo main.py para fornecer o caso compartilhado.")
    return contexto[0]


def entrada_compartilhada(papel):
    arquivo = caso_atual().obter(papel)
    return arquivo.upload() if arquivo else None


def arquivos_compartilhados(modelo):
    if modelo != "newave":
        raise ValueError(modelo)
    identificador = _escopo.get()[1]
    if identificador.endswith(".hidraulicas.aba05"):
        papeis = ("DGER.DAT", "CONFHD.DAT", "HIDR.DAT", "MODIF.DAT", "EXPH.DAT", "GHMIN.DAT", "DSVAGUA.DAT", "VOLREF_SAZ.DAT")
    elif identificador.endswith(".hidraulicas.aba06"):
        papeis = ("CONFHD.DAT", "HIDR.DAT", "MODIF.DAT", "EXPH.DAT")
    else:
        papeis = None
    return caso_atual().arquivos_newave(papeis)


def _prefixo():
    contexto = _escopo.get()
    return "modulo." + contexto[1] + "." if contexto else "individual."


class EstadoModulo(MutableMapping):
    def __getitem__(self, chave):
        return st.session_state[_prefixo() + str(chave)]

    def __setitem__(self, chave, valor):
        st.session_state[_prefixo() + str(chave)] = valor

    def __delitem__(self, chave):
        del st.session_state[_prefixo() + str(chave)]

    def __iter__(self):
        prefixo = _prefixo()
        return iter(k[len(prefixo):] for k in st.session_state if k.startswith(prefixo))

    def __len__(self):
        return sum(1 for _ in self)

    def __getattr__(self, chave):
        try:
            return self[chave]
        except KeyError as exc:
            raise AttributeError(chave) from exc

    def __setattr__(self, chave, valor):
        self[chave] = valor


estado = EstadoModulo()
_PERSISTENTES = {"number_input", "text_input", "text_area", "multiselect", "selectbox",
                "radio", "checkbox", "toggle", "slider", "date_input", "segmented_control", "pills"}


def widget(funcao, *args, preservar_rotulo=False, **kwargs):
    """Qualifica chaves e conserva parâmetros de widgets ocultos pela navegação."""
    nome = getattr(funcao, "__name__", "widget")
    contexto = _escopo.get()
    rotulo = args[0] if args else kwargs.get("label", "")
    if nome == "button" and isinstance(rotulo, str) and rotulo.startswith("Executar"):
        if not preservar_rotulo:
            if args:
                args = ("Executar validação", *args[1:])
            else:
                kwargs["label"] = "Executar validação"
        if contexto:
            configuracao = contexto[2]
            assinatura = sha256(pickle.dumps(sorted(configuracao["parametros"].items()))).hexdigest()
            if estado.get("__configuracao_validacao") != assinatura:
                for item in list(estado):
                    if any(p in item.casefold() for p in ("resultado", "assinatura", "cache", "erro")):
                        del estado[item]
                estado["__configuracao_validacao"] = assinatura
            configuracao["antes_execucao"] = False
    chave = kwargs.get("key")
    if chave is None:
        frame = inspect.currentframe().f_back
        chave = f"{PurePath(frame.f_code.co_filename).name}:{frame.f_lineno}:{args[0] if args else nome}"
    chave_widget = "widget." + _prefixo() + str(chave)
    chave_parametro = "parametro." + _prefixo() + str(chave)
    kwargs["key"] = chave_widget
    if nome == "number_input" and chave == "aba1_tolerancia" and chave_parametro not in st.session_state:
        # Migração localizada da antiga chave automática, mantendo a escolha atual.
        frame = inspect.currentframe().f_back
        antiga = f"parametro.{_prefixo()}{PurePath(frame.f_code.co_filename).name}:{frame.f_lineno}:{rotulo}"
        if antiga in st.session_state:
            st.session_state[chave_parametro] = st.session_state[antiga]
    if nome in _PERSISTENTES:
        if chave_parametro in st.session_state and chave_widget not in st.session_state:
            salvo = st.session_state[chave_parametro]
            # Multiselect/selectbox podem ter opções que dependem de outros filtros.
            opcoes = kwargs.get("options", args[1] if len(args) > 1 else None)
            if opcoes is not None and nome == "multiselect":
                salvo = [v for v in salvo if v in opcoes]
            parametros = inspect.signature(funcao).bind_partial(*args, **kwargs).arguments
            if nome in {"selectbox", "radio"}:
                if opcoes is not None and salvo in opcoes:
                    parametros["index"] = list(opcoes).index(salvo)
            elif nome in {"multiselect", "segmented_control", "pills"}:
                parametros["default"] = salvo
            else:
                parametros["value"] = salvo
            valor = funcao(**parametros)
            st.session_state[chave_parametro] = valor
            if contexto and contexto[2]["antes_execucao"]:
                contexto[2]["parametros"][str(chave)] = valor
            return valor
        valor = funcao(*args, **kwargs)
        st.session_state[chave_parametro] = valor
        if contexto and contexto[2]["antes_execucao"]:
            contexto[2]["parametros"][str(chave)] = valor
        return valor
    return funcao(*args, **kwargs)


def resultado_sob_demanda(chave, calcular, *, disabled=False):
    """Calcula só ao clicar; conserva resultados e invalida parâmetros alterados."""
    cache = "__resultado_manual." + chave
    clicou = widget(st.button, "Executar validação", type="primary",
                    disabled=disabled, key="executar." + chave)
    if clicou:
        estado.pop(cache, None)
        resultado = calcular()
        if resultado is not None:
            estado[cache] = resultado
        return resultado
    resultado = estado.get(cache)
    if resultado is None:
        st.info("Clique em Executar validação para processar esta aba.")
    return resultado
