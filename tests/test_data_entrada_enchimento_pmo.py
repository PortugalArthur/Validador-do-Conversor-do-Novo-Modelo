"""A aba 3 valida o estágio de entrada, sem comparar a data operacional do JSON."""
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import pandas as pd

from modulos.hidraulicas import aba_03_parametros_hidraulicos as m


TOLERANCIAS = dict(volume_hm3=.51, potencia_mw=.15, produtividade=.000001,
                   perda_cfmed=.051, evaporacao_mm=0., volref_hm3=.51,
                   vazao_enchimento_m3s=.1, vazao_minima_m3s=.01)


def pmo(mes=11, ano=2026, duracao=2, maquina_ano=2028):
    return (
        "MES INICIAL DO PERIODO DE ESTUDO 1\n"
        "ANO INICIAL DO PERIODO DE ESTUDO 2026\n"
        "C R O N O G R A M A  DE  E X P A N S A O\n"
        f"USINA A {mes} {ano} {duracao}\n"
        f"1 {maquina_ano} 1 1 10.0\n"
        "SAZONALIZACAO\n"
    ).encode()


SEM_DATA = object()


def executar(raw, data_json="2027-01-01", pinst=0., estagio=12):
    # Isolar somente as leituras cadastrais não envolvidas nesta alteração;
    # cronograma, associação aos parâmetros e comparação seguem o fluxo real.
    cadastro = pd.DataFrame([dict(codigo_newave=20, nome_usina="USINA A",
                                   nome_normalizado="USINA A", posto=45)])
    parametros = pd.DataFrame([dict(nome_normalizado="USINA A", nome_pmo="USINA A",
        posto=45, vmin_hm3=0., vmax_hm3=0., vref_hm3=0., pinst_base_mw=pinst,
        prod_esp=0., perda_hidraulica=0., unidade_perda="m", cfmed_m=0., regulacao="M")])
    identificacao = SimpleNamespace(
        de_para=pd.DataFrame([dict(codigo_newave=20, id_cobre=93)]),
        ausentes=pd.DataFrame())
    ref = SimpleNamespace(esperado=0., detalhe="Referência sintética de vazão.")
    vazao = SimpleNamespace(referencias={20: ref}, pendencias={})
    hydro = dict(id=93, name="USINA A", operational_start_date=data_json,
        reservoir=dict(min_storage_hm3=0., max_storage_hm3=0.),
        generation=dict(max_generation_mw=pinst+10.),
        outflow=dict(min_outflow_m3s=0.), specific_productivity_mw_per_m3s_per_m=0.,
        entry_stage_id=estagio, filling=dict(start_stage_id=10, filling_min_rate_m3s=0.))
    if data_json is SEM_DATA:
        del hydro["operational_start_date"]
    original = deepcopy(hydro)
    hydros = json.dumps(dict(hydros=[hydro])).encode()
    with patch.object(m, "validar_usinas", return_value=identificacao), \
         patch.object(m, "ler_pmo", return_value=(cadastro, 1, None)), \
         patch.object(m, "ler_parametros_cadastro_pmo", return_value=parametros), \
         patch.object(m, "ler_evaporacao_pmo", return_value={20: [0.]*12}), \
         patch.object(m, "reconstruir_referencias", return_value=vazao):
        resultado = m.validar_parametros(raw, hydros, None, TOLERANCIAS)
    assert json.loads(hydros)["hydros"][0] == original
    return resultado


class TestEstagioEntradaSemDataOperacional(TestCase):
    def test_data_operacional_nao_interfere_nos_resultados(self):
        referencia = executar(pmo())
        for valor in ("2028-01-01", "1900-01-01", "data-invalida", None, "", SEM_DATA):
            with self.subTest(data_json=valor):
                r = executar(pmo(), data_json=valor)
                pd.testing.assert_frame_equal(r.comparacao, referencia.comparacao)
                pd.testing.assert_frame_equal(r.resumo_variaveis, referencia.resumo_variaveis)
                self.assertTrue(r.aprovada)
                self.assertEqual(r.total_divergencias, 0)
                self.assertEqual(r.avisos, referencia.avisos)
                self.assertFalse(r.comparacao.variavel.eq("Data de entrada em operação").any())

    def test_estagio_de_entrada_e_demais_grandezas_continuam_validados(self):
        r = executar(pmo())
        estagio = r.comparacao.loc[r.comparacao.variavel.eq("Estágio de entrada")].iloc[0]
        self.assertEqual(estagio.valor_newave, 12.)
        self.assertEqual(estagio.valor_cobre, 12.)
        self.assertEqual(estagio.resultado, "Coincidente")
        self.assertEqual(estagio.tolerancia, 0.)
        potencia = r.comparacao.loc[r.comparacao.variavel.eq("Potência instalada final")].iloc[0]
        self.assertEqual(potencia.valor_newave, 10.)
        inicio = r.comparacao.loc[r.comparacao.variavel.eq("Estágio inicial do enchimento")].iloc[0]
        self.assertEqual(inicio.valor_newave, 10.)
        self.assertEqual(inicio.resultado, "Coincidente")
        self.assertEqual(r.total_divergencias, 0)

    def test_estagio_incorreto_reprova_independentemente_da_data_operacional(self):
        for valor in ("2027-01-01", "2028-01-01", None, SEM_DATA):
            with self.subTest(data_json=valor):
                r = executar(pmo(), data_json=valor, estagio=24)
                self.assertFalse(r.aprovada)
                self.assertEqual(r.total_divergencias, 1)
                self.assertEqual(r.divergencias.iloc[0].variavel, "Estágio de entrada")
                self.assertEqual(r.divergencias.iloc[0].diferenca_absoluta, 12.)

    def test_sem_enchimento_preserva_referencia_anterior_do_estagio(self):
        r = executar(pmo(mes=0, ano=0), data_json=SEM_DATA, estagio=24)
        estagio = r.comparacao.loc[r.comparacao.variavel.eq("Estágio de entrada")].iloc[0]
        self.assertEqual(estagio.valor_newave, 24.)
        self.assertEqual(estagio.resultado, "Coincidente")
        self.assertTrue(r.aprovada)

    def test_usina_com_pinst_positivo_preserva_escopo(self):
        r = executar(pmo(), pinst=100., data_json=SEM_DATA)
        self.assertFalse(r.comparacao.variavel.eq("Estágio de entrada").any())
        self.assertFalse(r.comparacao.variavel.eq("Data de entrada em operação").any())
        self.assertTrue(r.aprovada)

    def test_metodologia_mantem_apenas_o_estagio(self):
        self.assertIn("entry_stage_id", m.METODOLOGIA_PARAMETROS)
        self.assertIn("início do enchimento + duração", m.METODOLOGIA_PARAMETROS)
        self.assertNotIn("operational_start_date", m.METODOLOGIA_PARAMETROS)
        self.assertNotIn("**Data de entrada:", m.METODOLOGIA_PARAMETROS)
