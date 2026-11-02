"""Grade derivada das entradas; alterações de geometria continuam detectáveis."""
from copy import deepcopy
from io import BytesIO
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from app_unificada.arquivos import Arquivo, Caso, IndiceZip
from modulos.hidraulicas import aba_06_geometria_hidraulica as m


def cadastro(tipo="M", *, vmin=100., vmax=200., vref=150.):
    row = dict(nome_usina="USINA A", posto=45, produtibilidade_especifica=.01,
               volume_minimo=vmin, volume_maximo=vmax, volume_referencia=vref,
               tipo_regulacao=tipo)
    row.update({c: (10. if i == 0 else 1. if i == 1 else 0.)
                for i, c in enumerate(m.COEF_VOLUME_COTA)})
    row.update({c: (2. if i == 0 else .01 if i == 1 else 0.)
                for i, c in enumerate(m.COEF_COTA_AREA)})
    return pd.DataFrame([row], index=[20])


def depara():
    return pd.DataFrame([dict(codigo_newave=20, hydro_id=93, nome_usina="USINA A")])


def efetivo(tipo="M", *, referencias=(), **kwargs):
    base, _, _ = m.montar_cadastro_efetivo(cadastro(tipo, **kwargs), depara(), [])
    base["volumes_referencia_hm3"] = [tuple(referencias)]
    base["origem_referencias"] = "CSV de teste, linha 2"
    return base


def csv_referencias(*, valor=80, fim="2026/12", tipo=1):
    return (f"VOLUME-REFERENCIAL-TIPO-PADRAO;{tipo};;;\n"
            f"CADH-VOL-REF-PER;20;2026/09;{fim};{valor}\n").encode()


def arquivos(csv=None, *, nome="referencias/outro.csv", indice=True):
    files = {"HIDR.DAT": b"hidr", "CONFHD.DAT": b"confhd", "MODIF.DAT": b"",
             "DGER.DAT": b"dger"}
    if indice:
        files["indices.csv"] = f"HIDRELETRICA-CADASTRO-RESERVATORIO;;{nome}\n".encode()
    if csv is not None:
        files[nome] = csv
    return files


def dger(*, fpha=0, pos=0):
    return SimpleNamespace(funcao_producao_uhe=fpha, ano_inicio_estudo=2026,
                           mes_inicio_estudo=9, num_anos_estudo=1,
                           num_anos_pos_estudo=pos)


def parquet(volumes, *, cotas=None, areas=None):
    volumes = np.asarray(volumes, dtype=float)
    cotas = 10 + volumes if cotas is None else np.asarray(cotas, dtype=float)
    areas = 2 + .01 * cotas if areas is None else np.asarray(areas, dtype=float)
    table = pa.table({"hydro_id": pa.array([93] * len(volumes), type=pa.int32()),
                      "volume_hm3": volumes, "height_m": cotas, "area_km2": areas})
    out = BytesIO()
    pq.write_table(table, out)
    return out.getvalue()


def validar(files, observed, *, cad=None, funcao=0):
    cad = cadastro() if cad is None else cad
    conf = pd.DataFrame([dict(codigo_usina=20, nome_usina="USINA A", posto=45,
                             usina_existente="EX")])
    model = {"hydros.json": b'{"hydros":[{"id":93,"name":"USINA A"}]}',
             "hydro_geometry.parquet": observed}
    with patch("inewave.newave.Hidr.read", return_value=SimpleNamespace(cadastro=cad)), \
         patch("inewave.newave.Confhd.read", return_value=SimpleNamespace(usinas=conf)), \
         patch("inewave.newave.Dger.read", return_value=dger(fpha=funcao)):
        return m.executar_validacao(files, model)


class TestGradeGeometria(TestCase):
    def test_diaria_semanal_um_ponto_vref_interno_externo_e_zero(self):
        for tipo in ("D", "S"):
            for vref in (150., 80., 250., 0.):
                with self.subTest(tipo=tipo, vref=vref):
                    base = efetivo(tipo, vref=vref, referencias=(-100., 999.))
                    original = base.copy(deep=True)
                    memoria, estrutura, erros, _ = m.gerar_geometria_esperada(base)
                    self.assertTrue(erros.empty)
                    self.assertEqual(memoria.volume_hm3.tolist(), [vref])
                    self.assertEqual(memoria.height_m.tolist(), [10 + vref])
                    self.assertEqual(estrutura.iloc[0].vmin_efetivo, 100.)
                    self.assertEqual(estrutura.iloc[0].vmax_efetivo, 200.)
                    pd.testing.assert_frame_equal(base, original)

    def test_vref_invalido_nao_tem_substituto(self):
        for vref in (float("nan"), float("inf")):
            with self.subTest(vref=vref):
                memoria, estrutura, erros, _ = m.gerar_geometria_esperada(efetivo("D", vref=vref))
                self.assertTrue(memoria.empty)
                self.assertIn("VREF", erros.iloc[0].mensagem)
                self.assertTrue(estrutura.iloc[0].erro_cadastro)

    def test_mensal_grade_cadastral_interna_ou_ampliada(self):
        for refs, low, high in [((), 100., 200.), ((120., 180.), 100., 200.),
                                ((80.,), 80., 200.), ((250.,), 100., 250.),
                                ((80., 250.), 80., 250.)]:
            with self.subTest(refs=refs):
                memoria, estrutura, erros, _ = m.gerar_geometria_esperada(efetivo(referencias=refs))
                self.assertTrue(erros.empty)
                np.testing.assert_array_equal(memoria.volume_hm3, np.linspace(low, high, 100))
                self.assertEqual(estrutura.iloc[0].vmin_efetivo, 100.)

    def test_mensal_degenerada_e_polinomio_nulo_preservados(self):
        memoria, _, erros, _ = m.gerar_geometria_esperada(efetivo(vmin=100., vmax=100., referencias=(80., 250.)))
        self.assertEqual(memoria.volume_hm3.tolist(), [100.])
        self.assertTrue(erros.empty)
        base = efetivo("D")
        for c in m.COEF_VOLUME_COTA:
            base[c + "_efetivo"] = 0.
        memoria, estrutura, erros, _ = m.gerar_geometria_esperada(base)
        self.assertTrue(memoria.empty)
        self.assertTrue(erros.empty)
        self.assertIn("nulo", estrutura.iloc[0].aviso_esperado)

    def test_modif_efetivo_preserva_coeficientes_originais(self):
        cad = cadastro()
        original = cad.copy(deep=True)
        alts = m.parsear_modif_geometrico(b"USINA 20\nVOLMIN 90\nVOLMAX 220\nVOLCOTA 20 2 0 0 0\nCOTAREA 3 .02 0 0 0\n")
        base, auditoria, erros = m.montar_cadastro_efetivo(cad, depara(), alts)
        memoria, _, problemas, _ = m.gerar_geometria_esperada(base)
        self.assertTrue(erros.empty and problemas.empty)
        self.assertTrue(auditoria.aplicada.all())
        self.assertEqual(memoria.iloc[0].volume_hm3, 90.)
        self.assertEqual(memoria.iloc[-1].volume_hm3, 220.)
        self.assertEqual(memoria.iloc[0].height_m, 200.)
        self.assertEqual(memoria.iloc[0].area_km2, 7.)
        pd.testing.assert_frame_equal(cad, original)


class TestReferenciasNewave(TestCase):
    def refs(self, files, *, fpha=0, pos=0):
        with patch("inewave.newave.Dger.read", return_value=dger(fpha=fpha, pos=pos)):
            return m.referencias_da_grade(m.expandir_arquivos(files), {}, efetivo())

    def test_resolve_nome_declarado_e_audita_linha(self):
        refs, _, usados = self.refs(arquivos(csv_referencias()))
        self.assertEqual(refs[20][0], (80.,) * 4)
        self.assertIn("linha", refs[20][1])
        self.assertIn("referencias/outro.csv", refs[20][1])
        self.assertIn("OUTRO.CSV", usados)

    def test_sem_indice_ignora_csv_convencional(self):
        files = arquivos(csv_referencias(), nome="volumes-referencia.csv", indice=False)
        refs, _, usados = self.refs(files)
        self.assertEqual(refs, {})
        self.assertNotIn("VOLUMES-REFERENCIA.CSV", usados)

    def test_modo_desligado_e_sem_flag_nao_ampliam(self):
        for csv in (csv_referencias(tipo=0), b"CADH-VOL-REF-PER;20;2026/09;2026/12;80\n"):
            with self.subTest(csv=csv):
                refs, origem, _ = self.refs(arquivos(csv))
                self.assertEqual(refs, {})
                self.assertIn("desligado", origem)

    def test_fpha_desligada_nao_amplia(self):
        refs, origem, _ = self.refs(arquivos(csv_referencias()), fpha=1)
        self.assertEqual(refs, {})
        self.assertIn("não habilitada", origem)
        refs, _, _ = self.refs(arquivos(csv_referencias(valor="nan")), fpha=1)
        self.assertEqual(refs, {})

    def test_sem_registros_da_usina_usa_vref_cadastral(self):
        refs, _, _ = self.refs(arquivos(b"VOLUME-REFERENCIAL-TIPO-PADRAO;1;;;\n"))
        self.assertEqual(refs[20][0], (150.,))
        self.assertIn("HIDR.DAT", refs[20][1])

    def test_arquivo_declarado_ausente_e_dger_ausente_sao_erros(self):
        with self.assertRaisesRegex(m.ErroAba06, "não foi encontrado"):
            self.refs(arquivos())
        files = arquivos(csv_referencias())
        files.pop("DGER.DAT")
        with self.assertRaisesRegex(m.ErroAba06, "DGER"):
            self.refs(files)

    def test_lacunas_inclusive_no_pos_nao_sao_completadas(self):
        with self.assertRaisesRegex(m.ErroAba06, "série incompleta"):
            self.refs(arquivos(csv_referencias(fim="2026/11")))
        with self.assertRaisesRegex(m.ErroAba06, "2027/01"):
            self.refs(arquivos(csv_referencias()), pos=1)

    def test_periodos_externos_nao_ampliam_grade(self):
        csv = csv_referencias() + b"CADH-VOL-REF-PER;20;2025/01;2025/01;-1000\n"
        refs, _, _ = self.refs(arquivos(csv))
        self.assertEqual(min(refs[20][0]), 80.)

    def test_ambiguidades_datas_valores_e_sobreposicoes_rejeitados(self):
        for csv in (csv_referencias() + b"CADH-VOL-REF-PER;20;2026/09;2026/09;80\n",
                    csv_referencias(valor="nan"), csv_referencias(valor="inf"),
                    csv_referencias(fim="2026/13"), csv_referencias(fim="2026/08"),
                    csv_referencias(tipo=2), csv_referencias() + b"VOLUME-REFERENCIAL-TIPO-PADRAO;0;;;\n"):
            with self.subTest(csv=csv), self.assertRaises(m.ErroAba06):
                self.refs(arquivos(csv))
        for indice in (b"HIDRELETRICA-CADASTRO-RESERVATORIO;;a.csv\n" * 2,
                       b"HIDRELETRICA-CADASTRO-RESERVATORIO;;../a.csv\n",
                       b"HIDRELETRICA-CADASTRO-RESERVATORIO;;;\n"):
            with self.subTest(indice=indice), self.assertRaises(m.ErroAba06):
                m.nome_csv_referencias(indice)


class TestIntegridadeEIntegracao(TestCase):
    def test_fluxo_completo_nao_modifica_fontes_e_preserva_tolerancias(self):
        files = arquivos(csv_referencias())
        original = deepcopy(files)
        observed = parquet(np.linspace(80., 200., 100))
        original_observed = bytes(observed)
        r = validar(files, observed)
        self.assertEqual(r.veredito, "Aprovada")
        self.assertTrue(r.completa)
        self.assertEqual(files, original)
        self.assertEqual(observed, original_observed)
        self.assertTrue((r.comparacao.tolerancia_limite == 1e-6 + 1e-9 * r.comparacao.valor_esperado.abs()).all())
        self.assertEqual(r.estrutura.iloc[0].vmin_cadastral_efetivo, 100.)
        self.assertEqual(r.estrutura.iloc[0].volume_minimo_esperado, 80.)

    def test_diaria_no_fluxo_completo(self):
        r = validar(arquivos(indice=False), parquet([150.]), cad=cadastro("D"))
        self.assertEqual(r.veredito, "Aprovada")
        self.assertEqual(r.total_pontos_esperados, 1)

    def test_cota_area_ou_grade_adulteradas_continuam_reprovadas(self):
        v = np.linspace(80., 200., 100)
        for observed in (parquet(v, cotas=11 + v), parquet(v, areas=3 + .01 * (10 + v)),
                         parquet(np.linspace(90., 200., 100)), parquet(v[:-1])):
            with self.subTest():
                self.assertEqual(validar(arquivos(csv_referencias()), observed).veredito, "Reprovada")

    def test_csv_nao_e_escolhido_por_coincidencia(self):
        r = validar(arquivos(csv_referencias(valor=70)), parquet(np.linspace(80., 200., 100)))
        self.assertEqual(r.veredito, "Reprovada")
        self.assertEqual(r.memoria_calculo.volume_hm3.min(), 70.)

    def test_csv_do_zip_incluido_sem_novo_upload_e_com_assinatura(self):
        from zipfile import ZipFile
        def zip_bytes(files):
            out = BytesIO()
            with ZipFile(out, "w") as z:
                for n, b in files.items():
                    z.writestr("deck/" + n, b)
            return out.getvalue()
        files = arquivos(csv_referencias())
        caso = Caso(IndiceZip("newave.zip", zip_bytes(files)), IndiceZip("modelo.zip", zip_bytes({})),
                    Arquivo("pmo.dat", "pmo.dat", b"pmo", "separado"))
        base = {n:files[n] for n in ("HIDR.DAT", "CONFHD.DAT", "MODIF.DAT")}
        original = deepcopy(base)
        merged = m.complementar_fontes_aba06(caso, base)
        self.assertEqual(base, original)
        self.assertEqual(merged["referencias/outro.csv"], files["referencias/outro.csv"])
        self.assertIn("indices.csv", merged)
        self.assertIn("DGER.DAT", merged)
        before = m._assinatura_arquivos(merged)
        merged["referencias/outro.csv"] = csv_referencias(valor=70)
        self.assertNotEqual(before, m._assinatura_arquivos(merged))

    def test_metodologia_download_e_cache_descrevem_as_regras(self):
        for token in ("VREF", "D/S", "100 volumes", "VMIN", "VMAX", "menor", "maior"):
            self.assertIn(token, m.METODOLOGIA_ABA_06)
        self.assertNotIn("CADH-VOL-REF-PER", m.METODOLOGIA_ABA_06)
        self.assertNotEqual(m.VERSAO_RESULTADO, "identidade-expansao-20261006")


UI_GEOMETRIA = '''
from io import BytesIO
from zipfile import ZipFile, ZipInfo
from types import SimpleNamespace
from unittest.mock import patch
from app_unificada.arquivos import Caso, Arquivo, IndiceZip
from app_unificada.integracao import escopo
from modulos.hidraulicas import aba_06_geometria_hidraulica as m
from test_geometria_vref_referencias import arquivos, csv_referencias, cadastro, dger, parquet
import pandas as pd
import numpy as np

def pacote(files):
    out = BytesIO()
    with ZipFile(out, "w") as z:
        for n, b in files.items():
            z.writestr(ZipInfo("deck/" + n, date_time=(2026, 1, 1, 0, 0, 0)), b)
    return out.getvalue()

nw = arquivos(csv_referencias())
nm = {"system/hydros.json": b'{"hydros":[{"id":93,"name":"USINA A"}]}',
      "system/hydro_geometry.parquet": parquet(np.linspace(80., 200., 100))}
caso = Caso(IndiceZip("nw.zip", pacote(nw)), IndiceZip("nm.zip", pacote(nm)),
            Arquivo("pmo.dat", "pmo.dat", b"pmo", "separado"))
conf = pd.DataFrame([dict(codigo_usina=20, nome_usina="USINA A", posto=45, usina_existente="EX")])
with patch("inewave.newave.Hidr.read", return_value=SimpleNamespace(cadastro=cadastro())), \\
     patch("inewave.newave.Confhd.read", return_value=SimpleNamespace(usinas=conf)), \\
     patch("inewave.newave.Dger.read", return_value=dger()):
    with escopo(caso, "hidraulicas", "aba06"):
        m.mostrar_aba()
'''


class TestInterfaceGeometria(TestCase):
    def test_interface_usa_csv_do_zip_executa_e_mantem_filtros(self):
        from streamlit.testing.v1 import AppTest
        app = AppTest.from_string(UI_GEOMETRIA).run(timeout=20)
        self.assertEqual(len(app.exception), 0)
        self.assertEqual([x.value for x in app.number_input], [1e-6, 1e-9])
        executar = next(b for b in app.button if b.label.startswith("Executar validação"))
        executar.click().run(timeout=20)
        self.assertEqual(len(app.exception), 0)
        self.assertTrue(any("aprovada" in s.value.lower() for s in app.success))
        self.assertEqual(len(app.tabs), 8)
        app.text_input[0].input("USINA A").run(timeout=20)
        self.assertEqual(len(app.exception), 0)
        self.assertTrue(any("aprovada" in s.value.lower() for s in app.success))
