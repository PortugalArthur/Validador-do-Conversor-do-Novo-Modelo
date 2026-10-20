"""Ajustes visuais sem alteração dos dados, formatos, controles ou exports."""
from copy import deepcopy
from decimal import Decimal
from inspect import signature
import re
from unittest import TestCase
from unittest.mock import Mock

import pandas as pd
import streamlit

from app_unificada.apresentacao import _Apresentacao, alinhar_colunas


class TestApresentacaoEstetica(TestCase):
    def test_cabecalho_reserva_espaco_e_permite_quebra_de_linha(self):
        from app_unificada.aplicacao import CSS

        regras = re.findall(r'\[data-testid="stMainBlockContainer"\]\s*\{([^}]+)\}', CSS)
        self.assertEqual(len(regras), 2)  # Desktop e telas estreitas.
        for regra in regras:
            topo = re.search(r'padding-top:\s*([\d.]+)rem', regra)
            self.assertIsNotNone(topo)
            self.assertGreaterEqual(float(topo.group(1)), 4.5)
        titulo = re.search(r'\.st-key-cabecalho_app h1\s*\{([^}]+)\}', CSS).group(1)
        for declaracao in ("white-space:normal", "overflow-wrap:anywhere", "height:auto",
                           "max-height:none", "overflow:visible"):
            self.assertIn(declaracao, titulo)

    def test_alinhamento_nao_altera_dados_ordem_precisao_ou_exportacao(self):
        tabela = pd.DataFrame({"Usina": ["A"], "valor": [1.234567891234],
                               "stage_id": [0], "Status": ["DIVERGENTE"]})
        original = tabela.copy(deep=True)
        csv = tabela.to_csv(index=False).encode()
        config = alinhar_colunas(tabela)
        self.assertEqual(config.get("Usina", {}).get("alignment", "left"), "left")
        self.assertEqual(config["valor"]["alignment"], "right")
        self.assertEqual(config["stage_id"]["alignment"], "right")
        pd.testing.assert_frame_equal(tabela, original)
        self.assertEqual(tabela.to_csv(index=False).encode(), csv)

    def test_configuracoes_explicitas_ocultacao_e_formatos_preservados(self):
        tabela = pd.DataFrame({"oculta": [1], "a": [1.234567891234], "b": [2],
                               "decimal": [Decimal("1.234567891234")], "Usina": ["A"]})
        config = {"oculta": None, "a": {"label": "Referência", "width": "large",
                  "type_config": {"type": "number", "format": "%.8f"}},
                  "b": {"alignment": "center"},
                  "decimal": {"type_config": {"type": "number", "format": "%.8f"}},
                  "Usina": "Nome"}
        original = deepcopy(config)
        nova = alinhar_colunas(tabela, config)
        self.assertEqual(config, original)
        self.assertIsNone(nova["oculta"])
        self.assertEqual(nova["a"]["type_config"], config["a"]["type_config"])
        self.assertEqual(nova["a"]["width"], "large")
        self.assertEqual(nova["b"]["alignment"], "center")
        self.assertEqual(nova["decimal"]["alignment"], "right")
        self.assertEqual(nova["Usina"], {"label": "Nome", "alignment": "left"})

    def test_styler_conserva_dados_cores_e_formatacao(self):
        tabela = pd.DataFrame({"valor": [1.234567891234], "Status": ["DIVERGENTE"]})
        estilo = tabela.style.format({"valor": "{:.8f}"}).map(lambda _: "color: red")
        original = estilo.to_html()
        self.assertEqual(alinhar_colunas(estilo)["valor"]["alignment"], "right")
        self.assertEqual(estilo.to_html(), original)
        pd.testing.assert_frame_equal(estilo.data, tabela)

    def test_esquemas_especiais_e_booleanos_nao_recebem_regras(self):
        for colunas in (["a", "a"], [2026, 2027], pd.MultiIndex.from_tuples([("a", "b")])):
            config = {"preservar": None}
            self.assertIs(alinhar_colunas(pd.DataFrame(columns=colunas), config), config)
        self.assertIsNone(alinhar_colunas(pd.DataFrame({"flag": [True]})))
        self.assertIsNone(alinhar_colunas([1, 2, 3]))

    def test_dataframe_preserva_objeto_callbacks_selecao_e_ordem_explicita(self):
        tabela = pd.DataFrame({"Usina": ["A"], "valor": [1.234567891234]})
        alvo = Mock()
        alvo.dataframe = lambda *args, **kwargs: (args, kwargs)
        callback = lambda: None
        args, kwargs = _Apresentacao(alvo).dataframe(
            tabela, column_order=["valor", "Usina"], key="tabela",
            on_select=callback, selection_mode="single-row", row_height=41)
        self.assertIs(args[0], tabela)
        self.assertIs(kwargs["on_select"], callback)
        self.assertEqual(kwargs["column_order"], ["valor", "Usina"])
        self.assertEqual(kwargs["selection_mode"], "single-row")
        self.assertEqual(kwargs["key"], "tabela")
        self.assertEqual(kwargs["row_height"], 41)

    def test_botao_muda_somente_tipo_visual_quando_nao_declarado(self):
        alvo = Mock()
        alvo.button = lambda *args, **kwargs: (args, kwargs)
        proxy = _Apresentacao(alvo)
        callback = lambda: None
        args, kwargs = proxy.button("Executar validação", key="executar", disabled=True,
                                    on_click=callback, args=(1,))
        self.assertEqual(args, ("Executar validação",))
        self.assertEqual(kwargs["type"], "primary")
        self.assertEqual(kwargs["key"], "executar")
        self.assertTrue(kwargs["disabled"])
        self.assertIs(kwargs["on_click"], callback)
        self.assertEqual(kwargs["args"], (1,))
        self.assertEqual(proxy.button("Executar validação", type="secondary")[1]["type"], "secondary")
        self.assertNotIn("type", proxy.button("Mostrar metodologia")[1])
        self.assertEqual(signature(proxy.button), signature(alvo.button))

    def test_download_bytes_chave_e_alertas_preservados(self):
        alvo = Mock()
        alvo.download_button = lambda *args, **kwargs: (args, kwargs)
        alvo.warning = lambda *args, **kwargs: (args, kwargs)
        alvo.error = lambda *args, **kwargs: (args, kwargs)
        proxy = _Apresentacao(alvo)
        conteudo = b"valor;status\n1.234567891234;DIVERGENTE"
        args, kwargs = proxy.download_button("Baixar CSV", data=conteudo,
                                             file_name="dados.csv", key="download")
        self.assertIs(kwargs["data"], conteudo)
        self.assertEqual(kwargs["key"], "download")
        self.assertEqual(kwargs["file_name"], "dados.csv")
        self.assertNotIn("type", kwargs)
        for metodo in (proxy.warning, proxy.error):
            self.assertEqual(metodo("Arquivo ausente"), (("Arquivo ausente",), {}))
        self.assertTrue(streamlit.dataframe.__module__.startswith("streamlit."))
