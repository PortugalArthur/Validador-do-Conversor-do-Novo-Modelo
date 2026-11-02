"""Disponibilidade aplicada somente à referência independente de potência."""
from io import BytesIO
import json
from types import SimpleNamespace
from unittest import TestCase

import pandas as pd
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from modulos.hidraulicas import potencia_maxima_por_estagio as m
from modulos.hidraulicas.aba_05_alteracoes import Horizonte, construir_calendario


def deck(*, status="EX", teif=10., ip=20., exph=None):
    cad = pd.DataFrame([dict(numero_conjuntos_maquinas=1, maquinas_conjunto_1=2,
                             potencia_nominal_conjunto_1=100., teif=teif, ip=ip)], index=[20])
    return SimpleNamespace(cadastro_original=cad, exph=exph,
                           confhd=pd.DataFrame([dict(codigo_usina=20, usina_existente=status)]),
                           horizonte=Horizonte(2026, 8, 5, 17, 1))


DEPARA = pd.DataFrame([dict(codigo_usina=20, hydro_id=93, nome_usina_newave="USINA A")])


def reconstruir(d=None, **kwargs):
    d = deck() if d is None else d
    return m.reconstruir(d, DEPARA, construir_calendario(d.horizonte),
                        modif_bytes=kwargs.pop("modif_bytes", b""), **kwargs)


def modelo(valor=144., *, coluna=True):
    hydros = json.dumps(dict(hydros=[dict(id=93, name="USINA A",
                                          generation=dict(max_generation_mw=200.))])).encode()
    data = dict(hydro_id=[93] * 17, stage_id=list(range(17)))
    if coluna:
        data[m.GRANDEZA] = [valor] * 17
    out = BytesIO()
    pq.write_table(pa.table(data), out)
    return hydros, out.getvalue()


def expansao(*, nova=False):
    registros = [dict(codigo_usina=20, data_entrada_operacao=pd.Timestamp("2026-09-01"),
                       maquina_entrada=1 if nova else 3, conjunto_maquina_entrada=1,
                       potencia_instalada=100., data_inicio_enchimento=pd.NaT,
                       duracao_enchimento=float("nan"))]
    if nova:
        registros[0].update(data_inicio_enchimento=pd.Timestamp("2026-08-01"), duracao_enchimento=2.)
        registros.append(dict(codigo_usina=20, data_entrada_operacao=pd.Timestamp("2026-10-01"),
                              maquina_entrada=2, conjunto_maquina_entrada=1, potencia_instalada=100.,
                              data_inicio_enchimento=pd.NaT, duracao_enchimento=float("nan")))
    raw = ["cabecalho 1", "cabecalho 2", "cabecalho 3"]
    for row in registros:
        linha = list(" " * 68)
        linha[:4] = f"{row['codigo_usina']:4d}"
        linha[44:51] = row["data_entrada_operacao"].strftime("%m/%Y")
        linha[52:58] = f"{row['potencia_instalada']:6.1f}"
        linha[60:62] = f"{row['maquina_entrada']:2d}"
        linha[64] = "1"
        raw.append("".join(linha))
    return pd.DataFrame(registros), ("\n".join(raw) + "\n").encode()


class TestPotenciaDisponivel(TestCase):
    def test_formula_multiplicativa_e_memoria_preservam_nominal_e_fontes(self):
        d = deck()
        original = d.cadastro_original.copy(deep=True)
        refs, audit = reconstruir(d)
        np.testing.assert_allclose(refs.valor_newave, 144., rtol=0, atol=1e-12)
        np.testing.assert_allclose(refs.base_newave, 144., rtol=0, atol=1e-12)
        self.assertTrue(audit.potencia_nominal_calculada_newave.eq(200.).all())
        np.testing.assert_allclose(audit.potencia_disponivel_calculada_newave, 144., rtol=0, atol=1e-12)
        np.testing.assert_allclose(audit.fator_disponibilidade, .72, rtol=0, atol=1e-15)
        self.assertTrue(audit.teif_hidr_pct.eq(10.).all())
        self.assertTrue(audit.ip_hidr_pct.eq(20.).all())
        self.assertTrue(audit.origem_teif_ip.eq("HIDR.DAT").all())
        pd.testing.assert_frame_equal(d.cadastro_original, original)

    def test_taxas_zero_e_cem_sao_valores_validos(self):
        for teif, ip, esperado in [(0., 0., 200.), (100., 0., 0.), (0., 100., 0.)]:
            with self.subTest(teif=teif, ip=ip):
                refs, _ = reconstruir(deck(teif=teif, ip=ip))
                self.assertTrue(refs.valor_newave.eq(esperado).all())
                self.assertTrue(refs.motivo.eq("").all())

    def test_taxas_ausentes_invalidas_nao_recebem_zero_ou_limitador(self):
        for campo in ("teif", "ip"):
            for invalido in (None, float("nan"), float("inf"), -1., 100.1, True):
                with self.subTest(campo=campo, valor=invalido):
                    refs, _ = reconstruir(deck(**{campo: invalido}))
                    self.assertTrue(refs.valor_newave.isna().all())
                    self.assertTrue(refs.motivo.str.len().gt(0).all())
        d = deck()
        d.cadastro_original = d.cadastro_original.drop(columns="ip")
        refs, _ = reconstruir(d)
        self.assertTrue(refs.valor_newave.isna().all())

    def test_potefe_e_nummaq_continuam_determinando_nominal(self):
        refs, audit = reconstruir(modif_bytes=b"USINA 20\nPOTEFE 50 1\nNUMMAQ 1 1\n")
        np.testing.assert_allclose(refs.valor_newave, 36., rtol=0, atol=1e-12)
        self.assertTrue(audit.potencia_nominal_calculada_newave.eq(50.).all())
        self.assertTrue(audit.potencia_nominal_original.eq(100.).all())
        self.assertTrue(audit.origem_potencia_nominal.eq("MODIF_POTEFE").all())

    def test_expansao_e_pos_estudo_preservam_cronograma(self):
        exph, raw = expansao()
        refs, audit = reconstruir(deck(status="EE", exph=exph), exph_bytes=raw)
        self.assertAlmostEqual(refs.valor_newave.iloc[0], 144., places=12)
        np.testing.assert_allclose(refs.valor_newave.iloc[1:], 216., rtol=0, atol=1e-12)
        np.testing.assert_allclose(refs[refs.pos_estudo].valor_newave, 216., rtol=0, atol=1e-12)
        self.assertTrue(audit[audit.stage_id.ge(1)].potencia_nominal_calculada_newave.eq(300.).all())

    def test_usina_nova_nao_gera_antes_do_enchimento(self):
        exph, raw = expansao(nova=True)
        refs, _ = reconstruir(deck(status="NE", exph=exph), exph_bytes=raw)
        self.assertEqual(refs.valor_newave.iloc[:2].tolist(), [0., 0.])
        np.testing.assert_allclose(refs.valor_newave.iloc[2:], 144., rtol=0, atol=1e-12)

    def test_comparacao_completa_usa_taxas_independentes_do_modelo(self):
        d = deck()
        hydros, bounds = modelo()
        original = (bytes(hydros), bytes(bounds))
        r = m.validar_potencia(d, DEPARA, construir_calendario(d.horizonte), hydros, bounds, modif_bytes=b"")
        self.assertTrue(r.completa)
        self.assertFalse(r.falha)
        self.assertTrue(r.comparacao.status.eq("IGUAL").all())
        self.assertEqual((hydros, bounds), original)

    def test_parquet_adulterado_continua_reprovado(self):
        d = deck()
        hydros, bounds = modelo(valor=145.)
        r = m.validar_potencia(d, DEPARA, construir_calendario(d.horizonte), hydros, bounds, modif_bytes=b"")
        self.assertTrue(r.falha)
        self.assertTrue(r.comparacao.status.eq("DIVERGENTE").all())
        np.testing.assert_allclose(r.comparacao.valor_newave, 144., rtol=0, atol=1e-12)
        self.assertTrue(r.comparacao.valor_cobre.eq(145.).all())
        self.assertTrue(r.comparacao.tolerancia.eq(.0001).all())

    def test_taxa_ausente_impede_aprovacao_mesmo_se_saida_coincidir(self):
        d = deck(ip=None)
        hydros, bounds = modelo()
        r = m.validar_potencia(d, DEPARA, construir_calendario(d.horizonte), hydros, bounds, modif_bytes=b"")
        self.assertFalse(r.completa)
        self.assertTrue(r.comparacao.status.eq(m.NAO_VERIFICAVEL).all())
        self.assertFalse(r.problemas.empty)

    def test_json_nominal_nao_e_transformado_para_aprovar_ausencia_do_override(self):
        d = deck()
        hydros, bounds = modelo(coluna=False)
        r = m.validar_potencia(d, DEPARA, construir_calendario(d.horizonte), hydros, bounds, modif_bytes=b"")
        np.testing.assert_allclose(r.comparacao.valor_newave, 144., rtol=0, atol=1e-12)
        self.assertTrue(r.comparacao.valor_cobre.eq(200.).all())
        self.assertTrue(r.falha)
