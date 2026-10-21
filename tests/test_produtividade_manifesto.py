"""Número de versão não bloqueia; referências e integridade continuam verificadas."""
from copy import deepcopy
from datetime import date
from hashlib import sha256
from io import BytesIO
import json
from unittest import TestCase
from unittest.mock import patch

import pandas as pd

from modulos.hidraulicas import produtividade_pelas_entradas as motor


def fontes():
    return {nome: motor.FonteEntrada(b"fixture", nome=nome) for nome in motor.FONTES}


def manifesto(versao="0.19.0"):
    doc = {"input_files": [dict(field=n.removesuffix(".DAT").lower(),
                               sha256=sha256(f.conteudo).hexdigest())
                           for n, f in fontes().items()]}
    if versao is not None:
        doc["bridge_version"] = versao
    return doc


def executar(versao="0.19.0", valor=.33, *, hash_invalido=False):
    cadastro = pd.DataFrame([dict(
        volume_minimo=100., volume_maximo=300., volume_referencia=180.,
        produtibilidade_especifica=.01, canal_fuga_medio=40., tipo_perda=0,
        perdas=0., tipo_regulacao="M", a0_volume_cota=50., a1_volume_cota=.1,
        a2_volume_cota=0., a3_volume_cota=0., a4_volume_cota=0.)], index=[20])
    confhd = pd.DataFrame([dict(codigo_usina=20, nome_usina="USINA A", posto=45,
                               codigo_usina_jusante=0, usina_existente="EE")])
    calendario = [date(2026, 8, 1), date(2026, 9, 1)]
    deck = motor.DeckProdutividade(confhd, cadastro.copy(), cadastro, calendario,
                                   False, set(), meses_estudo=2)
    stages = {"stages": [dict(id=i, start_date=d.isoformat(),
                               end_date=date(d.year, d.month + 1, 1).isoformat())
                           for i, d in enumerate(calendario)]}
    hydros = {"hydros": [dict(id=93, name="USINA A")]}
    parquet = BytesIO()
    pd.DataFrame({"hydro_id": [93], "stage_id": [None],
                  motor.CAMPO_PARQUET: [valor]}).to_parquet(parquet, index=False)
    doc = manifesto(versao)
    if hash_invalido:
        doc["input_files"][0]["sha256"] = "0" * 64
    with patch.object(motor, "ler_deck", return_value=deck):
        return motor.executar_validacao_produtividade_entradas(
            fontes(), json.dumps(hydros).encode(), json.dumps(stages).encode(),
            parquet.getvalue(), manifesto_bytes=json.dumps(doc).encode())


class TestManifestoProdutividade(TestCase):
    def test_versoes_nao_bloqueiam_e_fontes_nao_sao_alteradas(self):
        for versao in ("0.17.0", "0.18.0", "0.19.0", "0.99.0", None):
            with self.subTest(versao=versao):
                doc = manifesto(versao)
                original = deepcopy(doc)
                entradas = fontes()
                diagnosticos = []
                motor.conferir_manifesto(json.dumps(doc).encode(), entradas, False, diagnosticos)
                self.assertEqual(diagnosticos, [])
                self.assertEqual(doc, original)
                self.assertTrue(all(f.conteudo == b"fixture" for f in entradas.values()))

    def test_hash_incorreto_continua_bloqueante_na_versao_nova(self):
        doc = manifesto()
        doc["input_files"][0]["sha256"] = "0" * 64
        diagnosticos = []
        motor.conferir_manifesto(json.dumps(doc).encode(), fontes(), False, diagnosticos)
        self.assertEqual(len(diagnosticos), 1)
        self.assertTrue(diagnosticos[0]["bloqueante"])
        self.assertEqual(diagnosticos[0]["categoria"], "PROVENIÊNCIA")
        self.assertIn("HIDR.DAT", diagnosticos[0]["mensagem"])

    def test_fontes_duplicadas_continuam_bloqueantes(self):
        doc = manifesto()
        doc["input_files"].append(deepcopy(doc["input_files"][0]))
        diagnosticos = []
        motor.conferir_manifesto(json.dumps(doc).encode(), fontes(), False, diagnosticos)
        self.assertTrue(any(d["bloqueante"] for d in diagnosticos))

    def test_estrutura_invalida_do_manifesto_continua_rejeitada(self):
        for conteudo in (b"broken", b'{"bridge_version":"0.19.0"}'):
            with self.subTest(conteudo=conteudo), self.assertRaises(ValueError):
                motor.conferir_manifesto(conteudo, fontes(), False, [])

    def test_ausencia_do_manifesto_mantem_regra_de_proveniencia(self):
        diagnosticos = []
        motor.conferir_manifesto(None, fontes(), False, diagnosticos)
        self.assertTrue(diagnosticos[0]["bloqueante"])
        diagnosticos = []
        motor.conferir_manifesto(None, fontes(), True, diagnosticos)
        self.assertFalse(diagnosticos[0]["bloqueante"])

    def test_resultados_numericos_e_tolerancia_nao_dependem_da_versao(self):
        antigo = executar("0.17.0")
        novo = executar("0.19.0")
        self.assertEqual(antigo.conclusao, "Aprovada")
        self.assertEqual(novo.conclusao, "Aprovada")
        pd.testing.assert_frame_equal(antigo.comparacao, novo.comparacao)
        self.assertEqual(antigo.metricas, novo.metricas)

    def test_divergencia_numerica_continua_reprovada_na_versao_nova(self):
        resultado = executar(valor=.4)
        self.assertTrue(resultado.conclusao.startswith("Reprovada"))
        self.assertEqual(resultado.metricas["Divergências"], 2)
        self.assertTrue((resultado.comparacao.tolerancia == .0001).all())
        self.assertTrue((resultado.comparacao.lido_parquet_mw_por_m3s == .4).all())

    def test_hash_diferente_impede_aprovacao_mesmo_com_valores_coincidentes(self):
        resultado = executar(hash_invalido=True)
        self.assertEqual(resultado.conclusao, "Inconclusiva")
        self.assertEqual(resultado.metricas["Coincidentes"], 2)
        self.assertTrue(resultado.diagnosticos.bloqueante.any())
