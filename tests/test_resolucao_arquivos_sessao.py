"""Atualizar o catálogo não conserva ausências antigas nem muda dados/resultados."""
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from app_unificada import arquivos as a


PAPEIS_NOVOS = {"TERM.DAT", "EXPT.DAT", "MANUTT.DAT"}


def zip_upload(entradas, nome="deck.zip"):
    obj = BytesIO()
    with ZipFile(obj, "w") as z:
        for caminho, conteudo in entradas.items():
            z.writestr(caminho, conteudo)
    obj.name = nome
    obj.seek(0)
    return obj


def preparar(entradas, cls=a.Caso, extras=(), modelo=None):
    pmo = BytesIO(b"pmo.dat original"); pmo.name = "pmo.dat"
    return cls.preparar(zip_upload(entradas, "NEWAVE.zip"),
                       zip_upload(modelo or {"arquivo": "modelo"}, "Modelo.zip"), pmo, extras)


def caso_antigo(entradas):
    regras = {k: v for k, v in a.ROTULOS_ARQUIVOS.items() if v not in PAPEIS_NOVOS}
    with patch.object(a, "COMPLEMENTOS", tuple(p for p in a.COMPLEMENTOS if p not in PAPEIS_NOVOS)), \
         patch.object(a, "ROTULOS_ARQUIVOS", regras):
        caso = preparar(entradas)
        for papel in PAPEIS_NOVOS:
            caso.obter(papel)
    return caso


class TestAtualizacaoCatalogo(TestCase):
    def test_reproduz_e_recupera_busca_negativa_da_sessao_antiga(self):
        entradas = {"P01/term.dat": b"cadastro original", "P01/EXPT.DAT": b"expansao",
                    "P01/manutt.dat": b"manutencao"}
        antigo = caso_antigo(entradas)
        assinatura = antigo.assinatura
        self.assertIsNone(antigo.obter("TERM.DAT"))
        novo = a.atualizar_resolucao(antigo)
        self.assertIsNot(novo, antigo)
        self.assertEqual(novo.assinatura, assinatura)
        self.assertEqual(novo.newave.conteudo, antigo.newave.conteudo)
        self.assertEqual(novo.cobre.conteudo, antigo.cobre.conteudo)
        self.assertEqual(novo.pmo.conteudo, antigo.pmo.conteudo)
        for papel in PAPEIS_NOVOS:
            self.assertIsNotNone(novo.obter(papel))
        self.assertEqual(novo.obter("TERM.DAT").conteudo, b"cadastro original")

    def test_reconstroi_mapa_de_nomes_alternativos_que_nao_existia(self):
        antigo = caso_antigo({"arquivos.dat": b"DADOS DAS USINAS TERMICAS: cadastro.txt\n",
                              "pasta/CADASTRO.TXT": b"term original"})
        self.assertNotIn("TERM.DAT", antigo.mapa)
        novo = a.atualizar_resolucao(antigo)
        self.assertEqual(novo.mapa["TERM.DAT"], "cadastro.txt")
        self.assertEqual(novo.obter("TERM.DAT").conteudo, b"term original")

    def test_sem_mudanca_no_catalogo_nao_recria_caso_ou_cache(self):
        caso = preparar({"term.dat": b"term"})
        arquivo = caso.obter("TERM.DAT")
        self.assertIs(a.atualizar_resolucao(caso), caso)
        self.assertIs(caso.obter("TERM.DAT"), arquivo)
        self.assertIsNone(a.atualizar_resolucao(None))

    def test_sessao_sem_marcador_anterior_e_classe_antiga_sao_atualizadas(self):
        caso = preparar({"term.dat": b"term"})
        del caso._revisao_resolucao
        caso.resolvidos["TERM.DAT"] = None
        novo = a.atualizar_resolucao(caso)
        self.assertEqual(novo.obter("TERM.DAT").conteudo, b"term")
        class CasoLegado(a.Caso):
            pass
        legado = preparar({"term.dat": b"term"}, cls=CasoLegado)
        legado.resolvidos["TERM.DAT"] = None
        novo = a.atualizar_resolucao(legado)
        self.assertIs(type(novo), a.Caso)
        self.assertEqual(novo.obter("TERM.DAT").conteudo, b"term")

    def test_preserva_temporario_usado_por_outras_abas(self):
        antigo = caso_antigo({"term.dat": b"term"})
        alvo = antigo.materializar_pmo()
        conteudo = alvo.read_bytes()
        temporario = antigo._temporario
        novo = a.atualizar_resolucao(antigo)
        try:
            self.assertIs(novo._temporario, temporario)
            self.assertIsNone(antigo._temporario)
            antigo.fechar()
            self.assertTrue(alvo.exists())
            self.assertEqual(novo.materializar_pmo(), alvo)
            self.assertEqual(alvo.read_bytes(), conteudo)
        finally:
            novo.fechar()

    def test_preserva_prioridade_conteudo_e_nome_dos_complementos(self):
        extra = BytesIO(b"hidr substituido"); extra.name = "hidr.dat"
        caso = preparar({"hidr.dat": b"hidr zip", "term.dat": b"term"}, extras=[extra])
        caso._revisao_resolucao = "catalogo anterior"
        novo = a.atualizar_resolucao(caso)
        self.assertEqual(novo.assinatura, caso.assinatura)
        self.assertEqual(novo.obter("HIDR.DAT").conteudo, b"hidr substituido")
        self.assertEqual(novo.obter("HIDR.DAT").origem, "Upload separado")
        self.assertEqual(novo.extras["HIDR.DAT"].nome, "hidr.dat")

    def test_ausencia_real_e_ambiguidade_nao_sao_escondidas(self):
        antigo = caso_antigo({"outro.dat": b"ausencia real"})
        novo = a.atualizar_resolucao(antigo)
        self.assertIsNone(novo.obter("TERM.DAT"))
        self.assertIn("Não encontrado", novo.motivo("TERM.DAT"))
        antigo = caso_antigo({"a/term.dat": b"a", "b/TERM.DAT": b"b"})
        novo = a.atualizar_resolucao(antigo)
        self.assertIsNone(novo.obter("TERM.DAT"))
        self.assertIn("candidatos diferentes", novo.motivo("TERM.DAT"))

    def test_nao_busca_term_dat_no_deck_do_novo_modelo(self):
        caso = preparar({"outro.dat": b"sem term"}, modelo={"TERM.DAT": b"arquivo no zip errado"})
        caso._revisao_resolucao = "anterior"
        novo = a.atualizar_resolucao(caso)
        self.assertIsNone(novo.obter("TERM.DAT"))


class TestSessaoInterface(TestCase):
    def test_atualiza_automaticamente_e_reprepara_sem_perder_resultados_ou_tolerancia(self):
        from streamlit.testing.v1 import AppTest
        fonte = '''
from unittest.mock import patch
from app_unificada import aplicacao as app
with patch.object(app, 'menu'), patch('app_unificada.validacao_global.mostrar_resumo'):
    app.entrada()
'''
        antigo = caso_antigo({"term.dat": b"term original", "expt.dat": b"expansao", "manutt.dat": b"manut"})
        chave_tol = f"parametro.modulo.{antigo.assinatura}.termicas.maxima.tolerancia"
        chave_resultado = f"modulo.{antigo.assinatura}.hidraulicas.aba03.resultado"
        app = AppTest.from_string(fonte)
        app.session_state["caso"] = antigo
        app.session_state[chave_tol] = .031
        app.session_state[chave_resultado] = {"resultado": "preservado"}
        app.session_state["lote_validacoes"] = {"resultados": ["preservado"]}
        app.run(timeout=25)
        self.assertEqual(len(app.exception), 0)
        novo = app.session_state["caso"]
        self.assertEqual(novo.obter("TERM.DAT").conteudo, b"term original")
        self.assertEqual(novo.assinatura, antigo.assinatura)
        self.assertEqual(app.session_state[chave_tol], .031)
        self.assertEqual(app.session_state[chave_resultado], {"resultado": "preservado"})
        self.assertEqual(app.session_state["lote_validacoes"], {"resultados": ["preservado"]})
        # Uma busca antiga negativa também é renovada ao preparar os mesmos bytes.
        novo.resolvidos["TERM.DAT"] = None
        next(b for b in app.button if b.label == "Preparar dados").click().run(timeout=25)
        self.assertEqual(len(app.exception), 0)
        self.assertEqual(app.session_state["caso"].obter("TERM.DAT").conteudo, b"term original")
        self.assertEqual(app.session_state[chave_tol], .031)
        self.assertEqual(app.session_state[chave_resultado], {"resultado": "preservado"})
        self.assertEqual(app.session_state["lote_validacoes"], {"resultados": ["preservado"]})
