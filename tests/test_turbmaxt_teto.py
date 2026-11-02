"""TURBMAXT limitado ao domínio declarado, com custo físico e alvo preservados."""
from unittest import TestCase
from datetime import date

import pandas as pd

from modulos.hidraulicas import aba_05_alteracoes as m


def entradas(*, declarado=1200., teto=1000., observado=1000., explicito=True):
    nw = dict(hydro_id=93, codigo_usina=20, nome_usina_newave="USINA DE TESTE",
              stage_id=0, data=date(2026, 8, 1), periodo="08/2026", pos_estudo=False)
    nm = dict(hydro_id=93, stage_id=0, nome_usina_cobre="USINA DE TESTE")
    for g in m.GRANDEZAS:
        nw.update({g: 1., "base__"+g: 1., "temporal__"+g: None, "origem__"+g: "HIDR"})
        nm.update({g: 1., "base__"+g: 1., "override__"+g: None, "origem__"+g: "HYDROS_JSON"})
    g = "max_turbined_m3s"
    nw.update({g: declarado, "base__"+g: 800., "temporal__"+g: declarado if explicito else None,
               "origem__"+g: "MODIF_TURBMAXT" if explicito else "HIDR_CALCULO_NEWAVE_65"})
    nm.update({g: observado, "base__"+g: teto, "override__"+g: observado, "origem__"+g: "HYDRO_BOUNDS"})
    return pd.DataFrame([nw]), pd.DataFrame([nm])


def comparar(**kwargs):
    nw, nm = entradas(**kwargs)
    result = m.normalizar_comparacao_longa(nw, nm)
    return result[result.grandeza == "max_turbined_m3s"].iloc[0]


class TestTetoTurbmaxt(TestCase):
    def test_superior_ao_teto_limita_e_registra_sem_modificar_fontes(self):
        nw, nm = entradas()
        original_nw, original_nm = nw.copy(deep=True), nm.copy(deep=True)
        comp = m.normalizar_comparacao_longa(nw, nm)
        row = comp[comp.grandeza == "max_turbined_m3s"].iloc[0]
        self.assertEqual(row.valor_newave, 1000.)
        self.assertEqual(row.temporal_newave, 1200.)
        self.assertEqual(row.base_newave, 800.)
        self.assertEqual(row.base_cobre, 1000.)
        self.assertEqual(row.valor_cobre, 1000.)
        self.assertEqual(row.status, "IGUAL")
        self.assertIn("limitado", row.observacao)
        self.assertIn("hydros.json", row.observacao)
        self.assertIn("1200", row.observacao)
        self.assertIn("1000", row.observacao)
        pd.testing.assert_frame_equal(nw, original_nw)
        pd.testing.assert_frame_equal(nm, original_nm)

    def test_abaixo_igual_e_zero_preservados_sem_aviso_de_limitacao(self):
        for valor in (800., 1000., 0.):
            with self.subTest(valor=valor):
                row = comparar(declarado=valor, observado=valor)
                self.assertEqual(row.valor_newave, valor)
                self.assertEqual(row.status, "IGUAL")
                self.assertEqual(row.observacao, "")

    def test_teto_zero_e_limite_valido(self):
        row = comparar(teto=0., observado=0.)
        self.assertEqual(row.valor_newave, 0.)
        self.assertEqual(row.status, "IGUAL")
        self.assertIn("limitado", row.observacao)

    def test_teto_do_json_nao_e_substituido_pelo_calculo_do_estagio(self):
        # 900 supera o cálculo físico do estágio (800), mas cabe no teto (1000).
        row = comparar(declarado=900., teto=1000., observado=900.)
        self.assertEqual(row.valor_newave, 900.)
        self.assertEqual(row.observacao, "")

    def test_valor_errado_no_parquet_continua_divergente_apos_limitacao(self):
        row = comparar(observado=999.)
        self.assertEqual(row.valor_newave, 1000.)
        self.assertEqual(row.valor_cobre, 999.)
        self.assertEqual(row.diferenca_absoluta, 1.)
        self.assertEqual(row.tolerancia, .0001)
        self.assertEqual(row.status, "DIVERGENTE")
        self.assertIn("limitado", row.observacao)

    def test_sem_turbmaxt_nao_altera_calculo_fisico(self):
        row = comparar(declarado=700., teto=600., observado=700., explicito=False)
        self.assertEqual(row.valor_newave, 700.)
        self.assertEqual(row.observacao, "")

    def test_teto_ausente_preserva_falha_de_correspondencia(self):
        row = comparar(teto=float("nan"), observado=float("nan"))
        self.assertEqual(row.valor_newave, 1200.)
        self.assertEqual(row.status, "DIVERGENTE")

    def test_teto_nao_finito_ou_negativo_nao_e_aceito(self):
        for teto in (float("inf"), -1.):
            with self.subTest(teto=teto), self.assertRaises(m.ErroAba05):
                comparar(teto=teto)

    def test_demais_grandezas_e_tolerancias_preservadas(self):
        nw, nm = entradas()
        comp = m.normalizar_comparacao_longa(nw, nm)
        outros = comp[comp.grandeza != "max_turbined_m3s"]
        self.assertTrue(outros.status.eq("IGUAL").all())
        self.assertTrue(outros.valor_newave.eq(1.).all())
        self.assertTrue(outros.valor_cobre.eq(1.).all())
        self.assertTrue(outros.observacao.eq("").all())
        for row in outros.itertuples():
            self.assertEqual(row.tolerancia, m.TOLERANCIAS_PADRAO[row.grandeza])

    def test_observacao_vai_ao_csv_e_metodologia_explica_escopo(self):
        nw, nm = entradas()
        comp = m.normalizar_comparacao_longa(nw, nm)
        csv = m.gerar_csv(comp).decode("utf-8-sig")
        self.assertIn("observacao", csv)
        self.assertIn("TURBMAXT limitado", csv)
        metodo = m.gerar_relatorio_metodologia_html().decode()
        self.assertIn("menor entre TURBMAXT e o teto declarado", metodo)
        self.assertIn("não certifica, por si só, o cálculo do teto", metodo)
        self.assertNotEqual(m.VERSAO_RESULTADO, "turbmax-cfuga-cmont-ano-efetivo-20261018-v3")
