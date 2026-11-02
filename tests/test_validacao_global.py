"""O lote chama os motores, respeita parâmetros e não aprova falta de evidência."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import pandas as pd

from app_unificada import validacao_global as g
from app_unificada.catalogo import FERRAMENTAS
from app_unificada.parametros_validacao import padrao


def executor(ident):
    return next(e for e in g.registro() if e.id == ident)


def caso():
    return SimpleNamespace(assinatura="caso-a", erros={}, mapa={},
        obter=lambda p: SimpleNamespace(conteudo=p.encode()), motivo=lambda p: "Ausente: " + p)


class TestRegistroParametros(TestCase):
    def test_catalogo_inteiro_e_so_teste_novo_modelo_da_aba4_sem_visualizador(self):
        reg = g.registro()
        alvos = {(e.ferramenta.id, e.aba.id) for e in reg}
        esperado = {(f.id, a.id) for f in FERRAMENTAS for a in f.abas if f.id != "parquet"}
        self.assertEqual(alvos, esperado)
        self.assertEqual(len(reg), len(esperado))
        self.assertEqual(len({e.id for e in reg}), len(reg))
        self.assertEqual(sum(e.aba.id == "aba04" and e.ferramenta.id == "hidraulicas" for e in reg), 1)
        self.assertNotIn("hidraulicas.aba04", {e.id for e in reg})
        self.assertEqual(executor("hidraulicas.aba04.entradas").modo, "entradas")
        self.assertFalse(any("vminop" in e.id.lower() for e in reg))

    def test_padroes_e_parametros_salvos_mesmo_sem_abrir_abas(self):
        c = caso()
        e = executor("hidraulicas.aba03")
        self.assertEqual(g.parametros(e, c, {})["aba03_tol_potencia"], .15)
        ss = {"parametro.modulo.caso-a.hidraulicas.aba03.aba03_tol_potencia": 0.}
        self.assertEqual(g.parametros(e, c, ss)["aba03_tol_potencia"], 0.)
        ss["parametro.modulo.caso-a.hidraulicas.aba03.aba03_tol_potencia"] = .025
        self.assertEqual(g.parametros(e, c, ss)["aba03_tol_potencia"], .025)
        self.assertEqual(padrao("aba03_tol_potencia"), .15)

    def test_escopos_historicos_e_filtros_nao_mudam_parametros(self):
        c = caso()
        ss = {"parametro.modulo.caso-a.risco.aba02.custos_relativa": .01,
              "parametro.modulo.caso-a.hidraulicas.aba09_prodt_armazenamento.tolerancia": .2}
        self.assertEqual(g.parametros(executor("penalidades.aba02"), c, ss)["custos_relativa"], .01)
        self.assertEqual(g.parametros(executor("hidraulicas.aba09"), c, ss)["tolerancia"], .2)
        antes = g.configuracao(c, ss)
        ss["parametro.modulo.caso-a.hidraulicas.aba05.aba05_estagios"] = (1, 1)
        ss["parametro.modulo.caso-a.risco.aba02.custos_so_reprovados"] = True
        self.assertEqual(antes, g.configuracao(c, ss))

    def test_migracao_termica_e_chave_automatica_intercambios(self):
        c = caso()
        self.assertEqual(g.parametros(executor("termicas.maxima"), c, {})["tolerancia"], .01)
        self.assertEqual(g.parametros(executor("termicas.minima"), c, {})["tolerancia"], 0.)
        self.assertEqual(g.parametros(executor("termicas.custo"), c, {})["tolerancia"], 0.)
        self.assertEqual(g.parametros(executor("termicas.maxima"), c,
            {"parametro.modulo.caso-a.termicas.maxima.tolerancia": .003})["tolerancia"], .003)
        ss = {"parametro.modulo.caso-a.termicas.comparacao.comparacao_tolerancia": .12,
              "parametro.modulo.caso-a.intercambios.aba01.aba_01_intercambios_subsistemas.py:725:Tolerância absoluta (MW)": .75}
        self.assertEqual(g.parametros(executor("termicas.custo"), c, ss)["tolerancia"], .12)
        self.assertEqual(g.parametros(executor("intercambios.aba01"), c, ss)["aba1_tolerancia"], .75)
        ss["parametro.modulo.caso-a.termicas.custo.tolerancia"] = .2
        self.assertEqual(g.parametros(executor("termicas.custo"), c, ss)["tolerancia"], .2)

    def test_tolerancia_invalida_nao_recebe_valor_substituto(self):
        for invalido in (-1., float("nan"), float("inf"), True, "0.1"):
            with self.subTest(valor=invalido):
                ss = {"parametro.modulo.caso-a.hidraulicas.aba03.aba03_tol_potencia": invalido}
                p = g.configuracao(caso(), ss)
                self.assertIn("erro_parametros", p["hidraulicas.aba03"])

    def test_manifesto_ausente_nao_confirma_premissas_automaticamente(self):
        c = caso()
        c.obter = lambda p: None if p == "conversion_manifest.json" else SimpleNamespace(conteudo=b"fonte")
        e = executor("hidraulicas.aba04.entradas")
        p = g.parametros(e, c, {})
        self.assertFalse(p["perfil_confirmado"])
        self.assertTrue(g.dependencias(e, c, p))
        p["perfil_confirmado"] = True
        self.assertEqual(g.dependencias(e, c, p), [])

    def test_motor_parametros_recebe_mesmos_bytes_e_tolerancias_por_nome(self):
        e = executor("hidraulicas.aba03"); c = caso()
        p = dict(reversed(list(g.parametros(e, c, {}).items())))
        motor = SimpleNamespace(validar_parametros=Mock(return_value="nativo"))
        with patch.object(g, "import_module", return_value=motor):
            self.assertEqual(g.executar_motor(e, c, p), "nativo")
        args, kw = motor.validar_parametros.call_args
        self.assertEqual(args[:3], (b"pmo.dat", b"system/hydros.json", b"VOLREF_SAZ.DAT"))
        self.assertEqual(args[3]["potencia_mw"], .15)
        self.assertEqual(args[3]["volume_hm3"], .51)
        self.assertEqual(kw["hidr_bytes"], b"HIDR.DAT")

    def test_motor_fpha_recebe_fontes_e_tolerancia_da_aba(self):
        c = caso(); e = executor("hidraulicas.aba08")
        motor = SimpleNamespace(executar_validacao=Mock(return_value="nativo"))
        with patch.object(g, "import_module", return_value=motor):
            self.assertEqual(g.executar_motor(e, c, g.parametros(e, c, {})), "nativo")
        self.assertEqual(motor.executar_validacao.call_args.args, tuple(p.encode() for p in (
            "fpha_eco.csv", "system/hydro_production_models.json", "system/hydros.json", "pmo.dat", "DGER.DAT", "stages.json")))
        self.assertEqual(motor.executar_validacao.call_args.kwargs, {"tolerancia": .05})


class TestResumoExecucao(TestCase):
    def test_conta_validacoes_e_lista_apenas_reprovadas_uma_vez(self):
        specs = g.registro()[:3]; c = caso()
        with patch.object(g, "dependencias", return_value=[]), \
             patch.object(g, "executar_motor", return_value=object()), \
             patch.object(g, "resumir", side_effect=[(g.APROVADA, "ok"), (g.REPROVADA, "10000 divergências"), (g.PENDENTE, "sem referência")]):
            r = g.executar_lote(c, g.configuracao(c, {}, specs), executores=specs)
        tabela = g.tabela_reprovadas(r)
        self.assertEqual(list(tabela.columns), ["Validação", "Menu", "Aba"])
        self.assertEqual(len(tabela), 1)
        self.assertEqual(tabela.iloc[0]["Aba"], specs[1].aba.titulo)
        self.assertEqual(r["estado"], "Concluída")

    def test_excecao_isolada_e_arquivo_ausente_nao_reprovam_deck(self):
        specs = g.registro()[:3]; c = caso(); callback = Mock()
        with patch.object(g, "dependencias", side_effect=[[], [], ["falta arquivo"]]), \
             patch.object(g, "executar_motor", side_effect=[ValueError("arquivo ilegível"), object()]) as motor, \
             patch.object(g, "resumir", return_value=(g.APROVADA, "ok")):
            r = g.executar_lote(c, g.configuracao(c, {}, specs), callback, specs)
        self.assertEqual([x["conclusao"] for x in r["resultados"]], [g.FALHA, g.APROVADA, g.INDISPONIVEL])
        self.assertEqual(motor.call_count, 2)
        self.assertTrue(g.tabela_reprovadas(r).empty)
        self.assertEqual(callback.call_args.args[:2], (3, 3))

    def test_sem_executores_nao_aprova_nada_e_repetir_nao_acumula(self):
        c = caso()
        r1 = g.executar_lote(c, {}, executores=[])
        r2 = g.executar_lote(c, {}, executores=[])
        self.assertEqual(r1["resultados"], [])
        self.assertEqual(r2["resultados"], [])
        self.assertNotEqual(r1["id"], r2["id"])

    def test_resultado_vazio_nunca_e_aprovacao(self):
        r = SimpleNamespace(detail=pd.DataFrame())
        self.assertEqual(g.resumir(executor("carga.aba01"), r)[0], g.PENDENTE)
        r = SimpleNamespace(tabela=pd.DataFrame())
        self.assertEqual(g.resumir(executor("termicas.minima"), r)[0], g.PENDENTE)
        r = SimpleNamespace(aprovada=True, total_composicoes=0, total_limites=0)
        self.assertEqual(g.resumir(executor("intercambios.aba02"), r)[0], g.PENDENTE)

    def test_pos_estudo_termico_e_intercambios_contam_no_veredito(self):
        r = SimpleNamespace(tabela=pd.DataFrame([{"valor": 1}]), aprovado=Mock(return_value=False))
        self.assertEqual(g.resumir(executor("termicas.maxima"), r)[0], g.REPROVADA)
        r.aprovado.assert_called_once_with()
        r = SimpleNamespace(total=1, aprovada=True, aprovada_integral=False)
        self.assertEqual(g.resumir(executor("intercambios.aba01"), r)[0], g.REPROVADA)

    def test_fatores_ncs_aceitam_o_mesmo_ajuste_minimo_da_aba_individual(self):
        e = executor("carga.aba04")
        r = SimpleNamespace(detail=pd.DataFrame({"resultado": ["OK", "OK — AJUSTE MÍNIMO Novo Modelo"]}))
        self.assertEqual(g.resumir(e, r)[0], g.APROVADA)
        r.detail.loc[2] = ["DIVERGENTE"]
        self.assertEqual(g.resumir(e, r)[0], g.REPROVADA)
        r.detail.at[2, "resultado"] = None
        self.assertEqual(g.resumir(e, r)[0], g.REPROVADA)
        r.detail = r.detail.iloc[:0]
        self.assertEqual(g.resumir(e, r)[0], g.PENDENTE)
        r.detail = pd.DataFrame({"resultado": ["OK — AJUSTE MÍNIMO Novo Modelo"]})
        self.assertEqual(g.resumir(executor("carga.aba03"), r)[0], g.REPROVADA)

    def test_prodt_indisponivel_e_cobertura_incompleta_nao_aprovam(self):
        e = executor("hidraulicas.aba09")
        self.assertEqual(g.resumir(e, SimpleNamespace(conclusao="Indisponível"))[0], g.INDISPONIVEL)
        self.assertEqual(g.resumir(e, SimpleNamespace(conclusao="Não concluído"))[0], g.PENDENTE)
        e = executor("hidraulicas.aba03")
        self.assertEqual(g.resumir(e, SimpleNamespace(aprovada=True, vazao_minima_validada=False))[0], g.PENDENTE)

    def test_produtividade_usa_apenas_conclusao_nativa_do_novo_modelo(self):
        e = executor("hidraulicas.aba04.entradas")
        r = SimpleNamespace(conclusao="Aprovada", comparacao=pd.DataFrame([
            dict(resultado="Divergente", problema_estrutural=True)]))
        self.assertEqual(g.resumir(e, r)[0], g.APROVADA)
        r.conclusao = "Não concluído"
        self.assertEqual(g.resumir(e, r)[0], g.PENDENTE)
        r.conclusao = "Reprovada"
        self.assertEqual(g.resumir(e, r)[0], g.REPROVADA)

    def test_produtividade_global_chama_somente_motor_do_novo_modelo_sem_pmo(self):
        e = executor("hidraulicas.aba04.entradas")
        c = caso()
        c.obter = Mock(side_effect=lambda p: (_ for _ in ()).throw(AssertionError("Não usar pmo.dat"))
                       if p == "pmo.dat" else SimpleNamespace(conteudo=p.encode()))
        tela = Mock()
        fontes = Mock()
        fontes.fontes_do_caso.return_value = {"fontes": "originais"}
        fontes.executar_validacao_produtividade_entradas.return_value = "resultado nativo"
        with patch.object(g, "import_module", side_effect=lambda n: fontes if n.endswith("validacao_produtividade_novo_modelo") else tela):
            self.assertEqual(g.executar_motor(e, c, {"tolerancia": .03, "perfil_confirmado": False}), "resultado nativo")
        tela.executar_comparacao.assert_not_called()
        fontes.executar_validacao_produtividade_entradas.assert_called_once_with(
            {"fontes": "originais"}, b"system/hydros.json", b"stages.json",
            b"system/hydro_energy_productivity.parquet", manifesto_bytes=b"conversion_manifest.json",
            tolerancia=.03, perfil_confirmado=False)


UI = '''
from types import SimpleNamespace
from unittest.mock import patch
from app_unificada.apresentacao import st
from app_unificada import validacao_global as g
c = SimpleNamespace(assinatura='caso') if st.session_state.get('preparado', True) else None
config = {'teste': {'tol': st.session_state.get('tol', .1)}}
def rodar(*args, **kwargs):
    st.session_state['execucoes'] = st.session_state.get('execucoes', 0) + 1
    return dict(assinatura=str(config), estado='Concluída', configuracao=config, resultados=[
        dict(validacao='A', menu='Hidráulicas', aba='1. Usinas', conclusao=g.APROVADA),
        dict(validacao='B', menu='Hidráulicas', aba='5. Alterações', conclusao=g.REPROVADA),
        dict(validacao='C', menu='Térmicas', aba='3. Custo', conclusao=g.INDISPONIVEL, motivo='CLAST ausente')])
with patch.object(g, 'configuracao', return_value=config), \
     patch.object(g, 'assinatura', return_value=str(config)), \
     patch.object(g, 'executar_lote', side_effect=rodar), \
     patch.object(g, 'registro', return_value=[SimpleNamespace(id='teste',nome='Teste')]):
    g.mostrar_resumo(c, entradas_pendentes=st.session_state.get('pendente', False))
'''


class TestInterfaceLote(TestCase):
    def test_tolerancia_intercambios_migra_chave_automatica_atual(self):
        import ast
        from pathlib import Path
        from streamlit.testing.v1 import AppTest
        arquivo = Path('modulos/intercambios/aba_01_intercambios_subsistemas.py')
        arvore = ast.parse(arquivo.read_text(encoding='utf-8'))
        linha = next(n.lineno for n in ast.walk(arvore) if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Name) and n.func.id == 'widget'
            and any(k.arg == 'key' and isinstance(k.value, ast.Constant)
                    and k.value.value == 'aba1_tolerancia' for k in n.keywords))
        fonte = '''
from types import SimpleNamespace
from app_unificada.apresentacao import st
from app_unificada.integracao import escopo
from modulos.intercambios.aba_01_intercambios_subsistemas import mostrar_aba
c=SimpleNamespace(assinatura='legado',obter=lambda p:None)
with escopo(c,'intercambios','aba01'):
    mostrar_aba()
'''
        app = AppTest.from_string(fonte)
        chave = f'parametro.modulo.legado.intercambios.aba01.{arquivo.name}:{linha}:Tolerância absoluta (MW)'
        app.session_state[chave] = .75
        app.run(timeout=20)
        self.assertEqual(len(app.exception), 0)
        self.assertEqual(app.number_input[0].value, .75)
        self.assertEqual(app.session_state['parametro.modulo.legado.intercambios.aba01.aba1_tolerancia'], .75)

    def test_clique_resumo_tres_colunas_e_rerun_sem_nova_execucao(self):
        from streamlit.testing.v1 import AppTest
        app = AppTest.from_string(UI).run(timeout=20)
        self.assertEqual(len(app.exception), 0)
        self.assertEqual(len(app.metric), 0)
        app.button[0].click().run(timeout=20)
        self.assertEqual(len(app.exception), 0)
        self.assertEqual([m.value for m in app.metric], ['1', '1'])
        self.assertEqual(list(app.dataframe[0].value.columns), ['Validação', 'Menu', 'Aba'])
        self.assertEqual(app.dataframe[0].value['Validação'].tolist(), ['B'])
        app.run(timeout=20)
        self.assertEqual(app.session_state['execucoes'], 1)
        app.session_state['pendente'] = True
        app.run(timeout=20)
        self.assertEqual(len(app.metric), 0)
        self.assertTrue(app.button[0].disabled)
        app.session_state['pendente'] = False
        app.session_state['tol'] = .2
        app.run(timeout=20)
        self.assertEqual(len(app.metric), 0)
        self.assertTrue(any('mudaram' in x.value for x in app.markdown))

    def test_sem_caso_e_upload_pendente_desabilitam_botao(self):
        from streamlit.testing.v1 import AppTest
        for chave in ('preparado', 'pendente'):
            app = AppTest.from_string(UI)
            app.session_state[chave] = chave == 'pendente'
            app.run(timeout=20)
            self.assertEqual(len(app.exception), 0)
            self.assertTrue(app.button[0].disabled)
