"""Referência independente: calendário, precedência, cobertura e imutabilidade."""
from io import BytesIO
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch, Mock, MagicMock
from zipfile import ZipFile

import pandas as pd

from app_unificada.arquivos import Caso
from modulos.termicas import fontes_geracao_maxima as f, comparador as c


def linha(tamanho, campos):
    chars = list(" " * tamanho)
    for inicio, largura, valor in campos:
        s = str(valor).rjust(largura)
        if len(s) != largura:
            raise ValueError("Campo do fixture excede o layout.")
        chars[inicio:inicio + largura] = s
    return "".join(chars)


def arquivo(*registros):
    return ("cabecalho\nlayout\n" + "\n".join(registros) + "\n").encode()


def term(pot=100, fc=100, teif=0, ip=10, minimo=0, codigo=42):
    return linha(135, [(1, 3, codigo), (5, 12, "USINA"), (19, 5, pot), (25, 4, fc),
                       (31, 6, teif), (38, 6, ip)] + [(45 + 7 * i, 6, minimo) for i in range(13)])


def conft(situacao="EX", codigo=42):
    return linha(39, [(1, 4, codigo), (6, 12, "USINA"), (30, 2, situacao), (35, 4, codigo)])


def expt(tipo, valor, inicio="1 2026", fim="", codigo=42):
    return linha(35, [(0, 4, codigo), (5, 5, tipo), (11, 8, valor), (20, 7, inicio), (28, 7, fim)])


def manut(inicio="01012026", dias=5, pot=30, unidade=1, codigo=42):
    return linha(62, [(17, 3, codigo), (37, 2, unidade), (40, 8, inicio),
                     (49, 3, dias), (55, 7, pot)])


def reconstruir(*, cadastro=None, situacao="EX", expansoes=(), manutencoes=(), anos=2, mes=1, anos_manut=1):
    horizonte = dict(ano_inicial=2026, mes_inicial=mes, anos_estudo=anos, anos_manutencao=anos_manut)
    return f.reconstruir(f.ler_term(arquivo(term() if cadastro is None else cadastro)),
                        f.ler_conft(arquivo(conft(situacao))), f.ler_expt(arquivo(*expansoes)),
                        f.ler_manutt(arquivo(*manutencoes)), horizonte)


def registro(df, data="2026-01-01"):
    return df[df.Data.eq(pd.Timestamp(data))].iloc[0]


def dados_modelo(ref, pos=2):
    datas = list(sorted(ref.Data.unique()))
    for _ in range(pos):
        datas.append(datas[-1] + pd.offsets.MonthBegin(1))
    valores = ref.set_index("Data").Valor
    dezembro = max(valores.index)
    calendario = pd.DataFrame(dict(stage_id=range(len(datas)), Data=datas))
    bounds = pd.DataFrame([dict(thermal_id=7, stage_id=i, min_generation_mw=0.,
                               max_generation_mw=valores.get(data, valores[dezembro]), cost_per_mwh=0.)
                           for i, data in enumerate(datas)])
    cadastro = pd.DataFrame([dict(thermal_id=7, Usina="USINA", bus_id=1,
                                  **{"CVU cadastro": 123., "Ger. mínima cadastro (MW)": 0.,
                                     "Ger. máxima cadastro (MW)": 999.})])
    from modulos.termicas.validador_CB_NW import montar_cobre_termicas
    return dict(df_thermals=cadastro, df_bounds=bounds, df_stages=calendario,
                df_cobre=montar_cobre_termicas(cadastro, bounds, calendario),
                df_referencia=ref, fonte_referencia=f.FONTE,
                horizonte_referencia=dict(ano_inicial=2026, mes_inicial=datas[0].month,
                                          anos_estudo=dezembro.year - 2025),
                colunas_auditoria_referencia=f.AUDITORIA)


def upload_zip(entradas):
    buffer = BytesIO()
    with ZipFile(buffer, "w") as z:
        for nome, conteudo in entradas.items():
            z.writestr(nome, conteudo)
    buffer.seek(0)
    buffer.name = "deck.zip"
    return buffer


def caso(entradas):
    pmo = BytesIO(b"pmo auxiliar"); pmo.name = "pmo.dat"
    return Caso.preparar(upload_zip(entradas), upload_zip({"dummy": ""}), pmo)


class TestLeitura(TestCase):
    def test_campos_lidos_sem_arredondamento_e_vazio_valido(self):
        df = f.ler_expt(arquivo(expt("POTEF", "1593.20")))
        self.assertEqual(df.iloc[0].modificacao, 1593.20)
        self.assertTrue(pd.isna(df.iloc[0].data_fim))
        self.assertTrue(f.ler_expt(arquivo()).empty)
        self.assertTrue(f.ler_manutt(arquivo()).empty)

    def test_campo_ausente_nao_vira_zero_e_data_parcial_nao_vira_aberta(self):
        for conteudo in (arquivo(expt("TEIFT", "")), arquivo(expt("POTEF", "nan")),
                         arquivo(expt("POTEF", 20, fim="2027")), arquivo(expt("POTEF", 20, fim="1 2025")),
                         arquivo(expt("OUTRO", 20))):
            with self.subTest(conteudo=conteudo), self.assertRaises(ValueError):
                f.ler_expt(conteudo)
        with self.assertRaises(ValueError):
            f.ler_term(arquivo(term()[:38]))
        with self.assertRaises(ValueError):
            f.ler_manutt(arquivo(manut(dias=0)))

    def test_linha_vazia_nao_apaga_registros_posteriores_e_duplicata_nao_e_escolhida(self):
        df = f.ler_expt(arquivo(expt("POTEF", 20), "", expt("TEIFT", 0)))
        self.assertEqual(len(df), 2)
        self.assertEqual(df.Linha.tolist(), [3, 5])
        with self.assertRaises(ValueError):
            f.ler_term(arquivo(term(), term()))
        with self.assertRaises(ValueError):
            f.ler_conft(arquivo(conft(), conft()))

    def test_data_de_manutencao_aceita_inteiros_com_espacos_no_layout(self):
        df = f.ler_manutt(arquivo(manut(inicio=" 6 42026")))
        self.assertEqual(df.iloc[0].data_inicio, pd.Timestamp("2026-04-06"))

    def test_cabecalho_ausente_nao_descarta_as_primeiras_alteracoes(self):
        conteudo = (expt("POTEF", 200) + "\n" + expt("TEIFT", 0) + "\n").encode()
        with self.assertRaisesRegex(ValueError, "cabeçalho"):
            f.ler_expt(conteudo)

    def test_resolvedor_usa_nomes_declarados_sem_novo_upload(self):
        fontes = {"arquivos.dat": "DADOS DAS USINAS TERMICAS: cadastro.txt\nARQUIVO DE EXPANSAO TERMICA: alteracoes.txt\nARQUIVO DE MANUT.PROG. UTE'S: paradas.txt\n",
                  "CADASTRO.TXT": arquivo(term()), "alteracoes.txt": arquivo(), "paradas.txt": arquivo()}
        cse = caso(fontes)
        for papel, nome in (("TERM.DAT", "CADASTRO.TXT"), ("EXPT.DAT", "alteracoes.txt"), ("MANUTT.DAT", "paradas.txt")):
            self.assertEqual(cse.obter(papel).nome, nome)
            self.assertNotEqual(cse.obter(papel).origem, "Upload separado")

    def test_arquivo_condicional_ausente_so_e_aceito_com_nao_utilizacao_explicita(self):
        base = {"term.dat": arquivo(term()), "conft.dat": arquivo(conft()), "dger.dat": "dger"}
        with patch.object(f, "ler_dger", return_value=dict(anos_manutencao=0)):
            self.assertEqual(f.faltantes(caso(base)), [])
            declarado = caso({**base, "arquivos.dat": "ARQUIVO DE EXPANSAO TERMICA: nao_existe.txt\n"})
            self.assertTrue(any("EXPT" in s for s in f.faltantes(declarado)))
            alternativa = caso({**base, "arquivos.dat": "ARQUIVO DE EXPANSAO TERMICA: nao_existe.txt\n", "expt.dat": arquivo()})
            self.assertTrue(any("declarado" in s for s in f.faltantes(alternativa)))
            expansao = caso({**base, "conft.dat": arquivo(conft("EE"))})
            self.assertTrue(any("EXPT" in s for s in f.faltantes(expansao)))
        with patch.object(f, "ler_dger", return_value=dict(anos_manutencao=1)):
            self.assertTrue(any("MANUTT" in s for s in f.faltantes(caso(base))))


class TestCalculo(TestCase):
    def test_sem_manutencao_percentuais_em_sequencia_e_sem_json(self):
        df, erros = reconstruir(cadastro=term(fc=80, teif=10, ip=20), anos_manut=0)
        self.assertAlmostEqual(registro(df).Valor, 57.6)
        self.assertEqual(registro(df)["IP aplicada (%)"], 20)
        self.assertTrue(pd.isna(registro(df)["IP derivada manutenção (%)"]))
        self.assertTrue(erros.empty)

    def test_manutencao_substitui_ip_cadastral_e_retorna_apos_janela(self):
        df, _ = reconstruir(manutencoes=[manut(dias=31, pot=30)])
        self.assertEqual(registro(df).Valor, 70)
        self.assertEqual(registro(df)["IP aplicada (%)"], 0)
        self.assertEqual(registro(df, "2027-01-01").Valor, 90)

    def test_dias_reais_e_ano_bissexto(self):
        for data, dias, esperado in [("2026-02-01", 28, 10), ("2028-02-01", 29, 10),
                                     ("2026-04-01", 30, 10), ("2026-01-01", 31, 10)]:
            with self.subTest(data=data):
                inicio = pd.Timestamp(data)
                r = f.ler_manutt(arquivo(manut(inicio=inicio.strftime("%d%m%Y"), dias=dias, pot=10))).to_dict("records")
                reducao, _, erros = f.manutencao_mensal(r, inicio)
                self.assertEqual(reducao, esperado)
                self.assertEqual(erros, [])

    def test_manutencao_atravessa_mes_e_ano_sem_contar_o_dia_final(self):
        r = f.ler_manutt(arquivo(manut(inicio="30122026", dias=5, pot=31))).to_dict("records")
        self.assertEqual(f.manutencao_mensal(r, pd.Timestamp("2026-12-01"))[0], 2)
        self.assertEqual(f.manutencao_mensal(r, pd.Timestamp("2027-01-01"))[0], 3)
        r = f.ler_manutt(arquivo(manut(inicio="27022026", dias=2, pot=28))).to_dict("records")
        self.assertEqual(f.manutencao_mensal(r, pd.Timestamp("2026-03-01"))[0], 0)

    def test_manutencao_soma_unidades_distintas_mas_denuncia_sobreposicao(self):
        df, _ = reconstruir(manutencoes=[manut(dias=31, pot=20, unidade=1), manut(dias=31, pot=30, unidade=2)])
        self.assertEqual(registro(df).Valor, 50)
        df, _ = reconstruir(manutencoes=[manut(dias=31, pot=20), manut(dias=31, pot=30)])
        self.assertTrue(pd.isna(registro(df).Valor))
        self.assertIn("sobrepostas", registro(df)["Motivo referência"])

    def test_estudo_fora_de_janeiro_nao_estende_ano_de_manutencao(self):
        df, _ = reconstruir(mes=9, manutencoes=[manut(inicio="01012027", dias=31, pot=50)])
        self.assertEqual(registro(df, "2026-09-01").Valor, 100)
        self.assertEqual(registro(df, "2027-01-01").Valor, 90)

    def test_expansao_anula_potencia_base_fora_das_janelas_potef(self):
        for situacao in ("EE", "NE"):
            df, _ = reconstruir(situacao=situacao, expansoes=[expt("POTEF", 50, "3 2026", "4 2026")])
            self.assertEqual(registro(df).Valor, 0)
            self.assertEqual(registro(df, "2026-03-01").Valor, 50)
            self.assertEqual(registro(df, "2026-05-01").Valor, 0)
        df, _ = reconstruir(situacao="NC")
        self.assertTrue(df.empty)

    def test_alteracoes_vigentes_expiram_e_nao_dependem_da_ordem_das_linhas(self):
        alteracoes = [expt("POTEF", 200, "2 2026", "3 2026"), expt("FCMAX", 50, "2 2026", "3 2026"),
                      expt("TEIFT", 10, "2 2026", "3 2026"), expt("IPTER", 20, "2 2026", "3 2026")]
        df, _ = reconstruir(expansoes=alteracoes, anos_manut=0)
        self.assertEqual(registro(df).Valor, 90)
        self.assertEqual(registro(df, "2026-02-01").Valor, 72)
        self.assertEqual(registro(df, "2026-04-01").Valor, 90)
        outro, _ = reconstruir(expansoes=list(reversed(alteracoes)), anos_manut=0)
        pd.testing.assert_series_equal(df.Valor, outro.Valor)

    def test_zero_e_aberto_sao_validos_e_conflito_nao_escolhe_o_ultimo(self):
        df, _ = reconstruir(expansoes=[expt("POTEF", 0, "2 2026")])
        self.assertEqual(registro(df, "2027-01-01").Valor, 0)
        self.assertTrue(pd.isna(registro(df, "2026-02-01")["IP derivada manutenção (%)"]))
        df, _ = reconstruir(expansoes=[expt("POTEF", 50), expt("POTEF", 60)])
        self.assertIn("conflitantes", registro(df)["Motivo referência"])
        self.assertTrue(pd.isna(registro(df).Valor))

    def test_ipter_e_manutencao_simultaneas_nao_recebem_regra_inventada(self):
        df, _ = reconstruir(expansoes=[expt("IPTER", 20)], manutencoes=[manut(dias=31)])
        self.assertIn("precedência não comprovada", registro(df)["Motivo referência"])
        self.assertTrue(pd.isna(registro(df).Valor))
        df, _ = reconstruir(expansoes=[expt("IPTER", 0)], manutencoes=[manut(dias=31)])
        self.assertEqual(registro(df).Valor, 70)

    def test_reducao_maior_que_potencia_e_percentual_invalido_nao_sao_corrigidos(self):
        df, _ = reconstruir(manutencoes=[manut(dias=31, pot=101)])
        self.assertIn("superior à potência", registro(df)["Motivo referência"])
        df, _ = reconstruir(expansoes=[expt("TEIFT", 101)])
        self.assertTrue(pd.isna(registro(df).Valor))

    def test_gtmin_eleva_maximo_preservando_capacidade_e_observacao(self):
        df, _ = reconstruir(expansoes=[expt("GTMIN", 110)])
        r = registro(df)
        self.assertEqual(r["Máximo físico calculado (MW)"], 100)
        self.assertEqual(r["Geração mínima vigente (MW)"], 110)
        self.assertEqual(r.Valor, 110)
        self.assertTrue(r["Máximo elevado até GTMIN"])
        self.assertIn("elevado", r["Observação referência"])
        self.assertEqual(r["Motivo referência"], "")
        dados = dados_modelo(df, pos=0)
        dados["df_bounds"].loc[0, "max_generation_mw"] = 110
        resultado = c.validar(dados, "maxima", 0.)
        self.assertEqual(resultado.tabela.iloc[0]["Valor de referência"], 110)
        self.assertEqual(resultado.tabela.iloc[0]["Erro absoluto"], 0)
        self.assertEqual(resultado.tabela.iloc[0].Resultado, c.APROVADO)
        dados["df_bounds"].loc[0, "max_generation_mw"] = 120
        self.assertEqual(c.validar(dados, "maxima", .06).tabela.iloc[0].Resultado, c.REPROVADO)
        df, _ = reconstruir(expansoes=[expt("GTMIN", 50)])
        self.assertEqual(registro(df).Valor, 100)
        self.assertFalse(registro(df)["Máximo elevado até GTMIN"])

    def test_caso_sergipe_reconstruido_sem_percentual_arredondado(self):
        df, _ = reconstruir(cadastro=term(pot=1593, fc=100, teif=13.91, ip=1.45), situacao="EE",
                            expansoes=[expt("POTEF", 1593.2), expt("FCMAX", 99.99, fim="4 2026"), expt("TEIFT", 0, fim="4 2026")],
                            manutencoes=[manut(inicio=d, dias=5, pot=358.58, unidade=u)
                                         for d, u in [("06042026", 1), ("13042026", 2), ("20042026", 3)]])
        r = registro(df, "2026-04-01")
        self.assertAlmostEqual(r.Valor, 1413.768609, places=10)
        self.assertAlmostEqual(r["Redução manutenção (MW)"], 179.29, places=12)
        self.assertNotEqual(r["IP derivada manutenção (%)"], 11.25)


class TestComparacaoIntegracao(TestCase):
    def test_pos_estudo_repete_dezembro_e_preserva_valores_raw(self):
        ref, _ = reconstruir(anos=1, expansoes=[expt("POTEF", 50, "12 2026")])
        dados = dados_modelo(ref)
        antes = dados["df_bounds"].copy(deep=True)
        r = c.validar(dados, "maxima", 0.)
        self.assertTrue(r.aprovado())
        pos = r.tabela[r.tabela.Horizonte.eq("Pós-estudo")]
        self.assertEqual(pos["Valor de referência"].tolist(), [50., 50.])
        self.assertEqual(pos["Competência de referência"].unique().tolist(), ["2026-12"])
        pd.testing.assert_frame_equal(antes, dados["df_bounds"])
        dados["df_bounds"].loc[0, "max_generation_mw"] += 1
        r = c.validar(dados, "maxima", .01)
        self.assertFalse(r.aprovado())
        self.assertEqual(r.tabela.iloc[0].Resultado, c.REPROVADO)

    def test_dezembro_ausente_nao_e_preenchido_pelo_modelo(self):
        ref, _ = reconstruir(anos=1)
        dados = dados_modelo(ref)
        dados["df_referencia"] = ref.iloc[:-1].copy()
        r = c.validar(dados, "maxima")
        self.assertFalse(r.aprovado())
        self.assertTrue(r.tabela[r.tabela.Horizonte.eq("Pós-estudo")]["Valor de referência"].isna().all())

    def test_usina_ausente_no_modelo_nao_some_e_associacao_ambigua_reprova(self):
        ref, _ = reconstruir(anos=1)
        dados = dados_modelo(ref)
        extra = ref.assign(**{"Numero NEWAVE": 99, "Usina": "OUTRA"})
        dados["df_referencia"] = pd.concat([ref, extra], ignore_index=True)
        r = c.validar(dados, "maxima")
        self.assertFalse(r.aprovado())
        self.assertIn("OUTRA", r.tabela.Usina.tolist())
        dados["df_referencia"] = pd.concat([ref, ref.assign(**{"Numero NEWAVE": 99})], ignore_index=True)
        self.assertFalse(c.validar(dados, "maxima").aprovado())

    def test_auxiliar_reutiliza_valores_resultados_tolerancia_e_recorte(self):
        from modulos.termicas import interface as ui
        ref, _ = reconstruir(anos=1)
        dados = dados_modelo(ref)
        dados["df_bounds"].loc[0, "max_generation_mw"] += 1
        resultado = c.validar(dados, "maxima", .031)
        antes = resultado.tabela.copy(deep=True)
        recorte = resultado.tabela.iloc[[0, -1]].copy()
        with patch.object(ui, "st", MagicMock()) as tela, patch.object(ui, "widget") as widget:
            ui.conferencia_maxima(resultado, recorte)
        pd.testing.assert_frame_equal(tela.dataframe.call_args.args[0], recorte)
        self.assertEqual(widget.call_args_list[0].kwargs["data"], c.csv(resultado.tabela))
        self.assertEqual(widget.call_args_list[1].kwargs["data"], c.csv(recorte))
        pd.testing.assert_frame_equal(resultado.tabela, antes)

    def test_carregador_nao_le_pmo_nem_para_auxiliar(self):
        ref, _ = reconstruir(anos=1)
        modelo = dados_modelo(ref)
        case = SimpleNamespace(obter=Mock(side_effect=AssertionError("Não ler pmo.dat")), proveniencia=Mock(return_value=[]))
        with patch.object(f, "carregar_referencia", return_value={k: v for k, v in modelo.items() if k in
                {"df_referencia", "fonte_referencia", "horizonte_referencia", "colunas_auditoria_referencia"}}), \
             patch("modulos.termicas.validador_CB_NW._render_carregar_termicas", return_value=modelo.copy()) as loader:
            dados = f.carregar_maxima(case)
        loader.assert_called_once_with(case, True, False)
        case.obter.assert_not_called()
        self.assertNotIn("pmo.dat", case.proveniencia.call_args.args[0])
        self.assertNotIn("df_pmo", dados)
        self.assertTrue(c.validar(dados, "maxima").aprovado())

    def test_minima_e_custo_mantem_contratos_anteriores(self):
        ref, _ = reconstruir(anos=1)
        dados = dados_modelo(ref, pos=0)
        dados.pop("fonte_referencia")
        dados["horizonte_pmo"] = dados["horizonte_referencia"]
        dados["df_pmo"] = ref.assign(**{"Variável": "Ger. Mínima", "Valor": 0.})
        self.assertTrue(c.validar(dados, "minima").aprovado())
        dados["fonte_referencia"] = "CLAST.DAT"
        dados["df_referencia"] = ref.assign(**{"Variável": "CVU", "Valor": 0.})
        r = c.validar(dados, "custo")
        self.assertTrue(r.aprovado())
        self.assertTrue(r.tabela["Fonte Novo Modelo"].str.contains("thermal_bounds").all())
        dados["df_bounds"]["cost_per_mwh"] = None
        dados["df_referencia"]["Valor"] = 123.
        self.assertTrue(c.validar(dados, "custo").aprovado())

    def test_executor_global_usa_mesmo_carregador_apenas_na_maxima(self):
        from app_unificada import validacao_global as g
        loader, legacy, cost = Mock(return_value="max"), Mock(return_value="min"), Mock(return_value="custo")
        motor = Mock(validar=Mock(return_value="resultado"))
        modulos = {"modulos.termicas.validador_CB_NW": SimpleNamespace(_render_carregar_termicas=legacy),
                   "modulos.termicas.comparador": motor,
                   "modulos.termicas.fontes_geracao_maxima": SimpleNamespace(carregar_maxima=loader),
                   "modulos.termicas.fontes_clast": SimpleNamespace(carregar_custo=cost)}
        case = object()
        with patch.object(g, "import_module", side_effect=modulos.__getitem__):
            for chave, esperado in (("maxima", "max"), ("minima", "min"), ("custo", "custo")):
                e = next(e for e in g.registro() if e.id == "termicas." + chave)
                self.assertEqual(g.executar_motor(e, case, {"tolerancia": .003}), "resultado")
                motor.validar.assert_called_with(esperado, chave, .003)
        loader.assert_called_once_with(case)
        legacy.assert_called_once_with(case, True, True)
        cost.assert_called_once_with(case)

    def test_excel_inclui_calculo_e_conferencia_separados(self):
        from openpyxl import load_workbook
        ref, _ = reconstruir(anos=1)
        dados = dados_modelo(ref)
        dados.update(df_term=pd.DataFrame(), df_conft=pd.DataFrame(), df_expt=pd.DataFrame(),
                     df_manutt=pd.DataFrame(), proveniencia=[])
        r = c.validar(dados, "maxima")
        wb = load_workbook(BytesIO(c.excel(r, r.tabela, dados)))
        self.assertIn("Referência NEWAVE", wb.sheetnames)
        self.assertIn("Comparação auxiliar", wb.sheetnames)
        self.assertEqual(list(wb["Comparação completa"].values), list(wb["Comparação auxiliar"].values))
        self.assertNotIn("Conferência pmo.dat", wb.sheetnames)

    def test_dependencias_do_lote_nao_exigem_pmo_para_maxima(self):
        from app_unificada import validacao_global as g
        e = next(e for e in g.registro() if e.id == "termicas.maxima")
        case = SimpleNamespace(obter=lambda p: None if p == "pmo.dat" else object(), motivo=lambda p: p)
        with patch.object(f, "faltantes", return_value=[]):
            self.assertEqual(g.dependencias(e, case, {}), [])
        with patch.object(f, "faltantes", return_value=["manutt.dat ausente"]):
            self.assertEqual(g.dependencias(e, case, {}), ["manutt.dat ausente"])

    def test_auxiliar_preserva_conflitos_sem_aprovar_por_tolerancia(self):
        from modulos.termicas import interface as ui
        ref, _ = reconstruir(anos=1, expansoes=[expt("TEIFT", 101), expt("GTMIN", 110)])
        resultado = c.validar(dados_modelo(ref), "maxima", 20.)
        with patch.object(ui, "st", MagicMock()) as tela, patch.object(ui, "widget"):
            ui.conferencia_maxima(resultado, resultado.tabela)
        auxiliar = tela.dataframe.call_args.args[0]
        pd.testing.assert_frame_equal(auxiliar, resultado.tabela)
        self.assertTrue(auxiliar.Resultado.eq(c.REPROVADO).all())

    def test_tela_executa_filtra_exporta_e_nao_recalcula_sozinha(self):
        from pathlib import Path
        from streamlit.testing.v1 import AppTest
        fonte = '''
import sys
from types import SimpleNamespace
from unittest.mock import patch
import pandas as pd
from app_unificada.apresentacao import st
from app_unificada.integracao import escopo
from modulos.termicas import interface as ui, fontes_geracao_maxima as f
sys.path.insert(0, TESTES)
from test_termicas_geracao_maxima import reconstruir, dados_modelo
ref, _ = reconstruir(anos=1)
dados = dados_modelo(ref)
dados.update(df_term=pd.DataFrame(), df_conft=pd.DataFrame(), df_expt=pd.DataFrame(),
             df_manutt=pd.DataFrame(), proveniencia=[])
case = SimpleNamespace(assinatura='maxima-ui', obter=lambda p: SimpleNamespace(conteudo=b'fonte'), motivo=lambda p: p)
def carregar(caso):
    st.session_state['execucoes_maxima'] = st.session_state.get('execucoes_maxima', 0) + 1
    return dados
with patch.object(f, 'faltantes', return_value=[]), patch.object(f, 'carregar_maxima', side_effect=carregar):
    with escopo(case, 'termicas', 'maxima'):
        ui.mostrar_grandeza(case, 'maxima')
'''.replace("TESTES", repr(str(Path(__file__).parent.resolve())))
        app = AppTest.from_string(fonte).run(timeout=25)
        self.assertEqual(len(app.exception), 0)
        self.assertEqual(app.number_input[0].value, .01)
        next(b for b in app.button if b.label == "Executar validação").click().run(timeout=25)
        self.assertEqual(len(app.exception), 0)
        self.assertEqual(app.session_state["execucoes_maxima"], 1)
        self.assertTrue(any("Referência calculada" in m.value for m in app.markdown))
        app.run(timeout=25)
        self.assertEqual(len(app.exception), 0)
        self.assertEqual(app.session_state["execucoes_maxima"], 1)
        next(b for b in app.button if b.label == "Preparar exportação Excel").click().run(timeout=25)
        self.assertEqual(len(app.exception), 0)
        self.assertEqual(app.session_state["execucoes_maxima"], 1)
