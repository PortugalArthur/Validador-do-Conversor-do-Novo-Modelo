"""Fixtures sintéticas: testam a leitura direta, não homologam decks reais."""
from contextlib import contextmanager
from copy import deepcopy
from datetime import date
from hashlib import sha256
from io import BytesIO
import json
import math
from unittest import TestCase
from unittest.mock import patch

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from modulos.hidraulicas import comparacao_prodt_armazenamento as novo
from modulos.hidraulicas import aba_04_produtividade_hidraulica as antigo


def parquet(linhas=None, *, antiga=9.0, nova=True):
    if linhas is None:
        linhas = [dict(hydro_id=93, stage_id=None, **{novo.CAMPO: 0.5})]
    linhas = deepcopy(linhas)
    for item in linhas:
        item[antigo.CAMPO_PRODUTIVIDADE] = antiga
        if not nova:
            item.pop(novo.CAMPO, None)
    tabela = pa.Table.from_pylist(linhas) if linhas else pa.table({
        "hydro_id": pa.array([], type=pa.int64()), "stage_id": pa.array([], type=pa.int64()),
        novo.CAMPO: pa.array([], type=pa.float64())})
    dados = BytesIO()
    pq.write_table(tabela, dados)
    return dados.getvalue()


def pmo(*, mes=9, valores=None):
    valores = valores if valores is not None else {9: {"USINA A": .5}, 10: {"USINA A": .5}}
    nomes_meses = {1: "JANEIRO", 8: "AGOSTO", 9: "SETEMBRO"}
    configs = [0] * (mes - 1) + [9 if m < mes + 2 else 10 for m in range(mes, 13)]
    linhas = [f"CASO : PMO - {nomes_meses[mes]} - 2026",
              "CONFIGURACOES POR QUALQUER MODIFICACAO NA EXPANSAO",
              "2026 " + " ".join(map(str, configs)), "***OUTRA SECAO***", "***PRODUTIBILIDADE***"]
    for config, usinas in valores.items():
        linhas.extend([f"CONFIGURACAO : {config}", "USINA PRODT", "X-------------------X"])
        linhas.extend(f"{nome} {valor:.8f}" for nome, valor in usinas.items())
        linhas.extend(["X-------------------X", "USINA PRODTM PDTMIN PDTMED PDTMAX",
                       "X-------------------X", "USINA A 3.0 4.0 9.0 11.0", "X-------------------X"])
    linhas.append("***PROXIMA SECAO***")
    return "\n".join(linhas).encode()


def stages(*, mes=9, pos=False):
    meses = [date(2026, m, 1) for m in range(mes, 13)]
    if pos:
        meses.append(date(2027, 1, 1))
    return json.dumps({"stages": [dict(
        id=40 + i * 13, start_date=d.isoformat(),
        end_date=date(d.year + d.month // 12, d.month % 12 + 1, 1).isoformat())
        for i, d in enumerate(meses)]}).encode()


def cadastro(nomes=("USINA A",)):
    return pd.DataFrame([dict(codigo_newave=20 + i, nome_usina=nome,
                              nome_normalizado=antigo.normalizar_nome(nome), posto=45 + i,
                              status_newave="EX", eh_ficticia=False,
                              produtibilidade_especifica=.01) for i, nome in enumerate(nomes)])


def hydros(nomes=("USINA A",)):
    return json.dumps({"hydros": [dict(id=93 + i * 50, name=n) for i, n in enumerate(nomes)]}).encode()


def executar(*, linhas=None, conteudo_pmo=None, conteudo_stages=None, conteudo_parquet=None,
             conteudo_hydros=None, base=None, tolerancia=.0001):
    with patch.object(antigo, "_universo_pmo", return_value=(cadastro() if base is None else base, ())):
        return novo.executar_comparacao(
            pmo() if conteudo_pmo is None else conteudo_pmo,
            hydros() if conteudo_hydros is None else conteudo_hydros,
            stages() if conteudo_stages is None else conteudo_stages,
            parquet(linhas) if conteudo_parquet is None else conteudo_parquet,
            tolerancia=tolerancia)


class TestProdtFontes(TestCase):
    def test_prodt_escolhida_mesmo_com_pdtmed_diferente(self):
        r = executar()
        self.assertEqual(r.conclusao, "Aprovado")
        self.assertEqual(r.metricas["Comparações"], 4)
        self.assertEqual(set(r.comparacao.valor_newave), {.5})
        self.assertEqual(set(r.comparacao.valor_novo_modelo), {.5})
        self.assertEqual(set(r.comparacao.campo_parquet), {novo.CAMPO})
        self.assertEqual(set(r.comparacao.unidade), {"MW/(m³/s)"})

    def test_sem_pdtmed_e_sem_coluna_antiga_novo_confronto_funciona(self):
        texto = pmo().decode()
        partes = texto.split("USINA PRODTM PDTMIN PDTMED PDTMAX")
        texto = partes[0] + "\nCONFIGURACAO : 10\nUSINA PRODT\nUSINA A 0.5\nX------X\n***FIM***"
        dados = BytesIO()
        pq.write_table(pa.table({"hydro_id": [93], "stage_id": [None], novo.CAMPO: [.5]}), dados)
        self.assertEqual(executar(conteudo_pmo=texto.encode(), conteudo_parquet=dados.getvalue()).conclusao, "Aprovado")

    def test_pdtmed_malformada_nao_e_lida_como_prodt(self):
        texto = pmo().replace(b"USINA A 3.0 4.0 9.0 11.0", b"OUTRA TABELA INVALIDA")
        self.assertEqual(executar(conteudo_pmo=texto).conclusao, "Aprovado")

    def test_sem_prodt_nao_usa_pdtmed(self):
        with self.assertRaisesRegex(novo.ErroProdt, "Nenhuma tabela USINA PRODT"):
            novo.ler_prodt(pmo().replace(b"USINA PRODT\n", b"USINA OUTRA\n"))

    def test_valor_lido_nao_e_arredondado_ou_convertido(self):
        valor = .5000123456789012
        r = executar(linhas=[dict(hydro_id=93, stage_id=None, **{novo.CAMPO: valor})], tolerancia=0)
        self.assertEqual(set(r.comparacao.valor_novo_modelo), {valor})
        self.assertEqual(r.conclusao, "Reprovado")
        self.assertEqual(set(r.comparacao.diferenca_absoluta), {valor - .5})

    def test_zero_nao_e_ausencia_e_nao_gera_percentual(self):
        texto = pmo(valores={9: {"USINA A": 0.}, 10: {"USINA A": 0.}})
        for valor, resultado in ((0., "Aprovado"), (.5, "Reprovado")):
            with self.subTest(valor=valor):
                r = executar(conteudo_pmo=texto,
                             linhas=[dict(hydro_id=93, stage_id=None, **{novo.CAMPO: valor})])
                self.assertEqual(r.conclusao, resultado)
                self.assertTrue(r.comparacao.diferenca_percentual.isna().all())
                self.assertEqual(len(r.comparacao), 4)

    def test_coluna_ausente_indisponivel_sem_escolher_antiga(self):
        r = executar(conteudo_parquet=parquet(nova=False))
        self.assertFalse(r.disponivel)
        self.assertEqual(r.conclusao, "Indisponível")
        self.assertEqual(r.metricas["Comparações"], 0)

    def test_coluna_antiga_invalida_nao_contamina_a_nova(self):
        self.assertEqual(executar(conteudo_parquet=parquet(antiga="inválida")).conclusao, "Aprovado")

    def test_prodt_malformada_ou_duplicada_nao_e_escolhida(self):
        for texto in (pmo().replace(b"USINA A 0.50000000", b"USINA A errado"),
                      pmo().replace(b"USINA A 0.50000000", b"USINA A 0.5\nUSINA A 0.5")):
            with self.subTest(texto=texto[:30]), self.assertRaises(novo.ErroProdt):
                novo.ler_prodt(texto)

    def test_repeticao_identica_e_conflitante(self):
        tabela = b"\nCONFIGURACAO : 9\nUSINA PRODT\nUSINA A 0.5\nX------X\n"
        texto = pmo().replace(b"***PROXIMA SECAO***", tabela + b"***PROXIMA SECAO***")
        r = executar(conteudo_pmo=texto)
        self.assertEqual(r.metricas["Comparações"], 4)
        self.assertTrue(r.avisos)
        with self.assertRaisesRegex(novo.ErroProdt, "conflitante"):
            novo.ler_prodt(texto.replace(tabela, tabela.replace(b"0.5", b"0.7")))


class TestProdtIdentidade(TestCase):
    def test_ids_arbitrarios_e_ordem_invertida(self):
        base = cadastro(("USINA A", "USINA B"))
        texto = pmo(valores={9: {"USINA B": 1., "USINA A": .5},
                             10: {"USINA B": 1., "USINA A": .5}})
        saida = json.dumps({"hydros": [dict(id=777, name="USINA B"), dict(id=93, name="USINA A")]}).encode()
        r = executar(base=base, conteudo_pmo=texto, conteudo_hydros=saida, linhas=[
            dict(hydro_id=777, stage_id=None, **{novo.CAMPO: 1.}),
            dict(hydro_id=93, stage_id=None, **{novo.CAMPO: .5})])
        self.assertEqual(r.conclusao, "Aprovado")
        self.assertEqual(set(r.comparacao.loc[r.comparacao.nome_usina.eq("USINA B"), "hydro_id"]), {777})

    def test_prodt_ausente_nao_desaparece_da_cobertura(self):
        r = executar(base=cadastro(("USINA A", "USINA B")), conteudo_hydros=hydros(("USINA A", "USINA B")))
        self.assertEqual(len(r.comparacao), 8)
        self.assertEqual(r.conclusao, "Não concluído")
        self.assertIn("PRODT ausente", " ".join(r.cobertura.mensagem))

    def test_ausencia_no_modelo_nao_seleciona_por_valor(self):
        r = executar(conteudo_hydros=hydros(("USINA DIFERENTE",)))
        self.assertEqual(r.conclusao, "Não concluído")
        self.assertEqual(r.metricas["Comparações"], 0)

    def test_nomes_duplicados_ambiguos(self):
        for nomes in (("USINA A", "USINA A"), ("USINA A", "  usina   a  ")):
            with self.subTest(nomes=nomes):
                r = executar(conteudo_hydros=hydros(nomes))
                self.assertEqual(r.conclusao, "Não concluído")
                self.assertEqual(r.metricas["Comparações"], 0)

    def test_ids_extras_e_linha_prodt_sem_cadastro(self):
        r = executar(linhas=[dict(hydro_id=93, stage_id=None, **{novo.CAMPO: .5}),
                            dict(hydro_id=999, stage_id=None, **{novo.CAMPO: .5})])
        self.assertEqual(r.conclusao, "Não concluído")
        self.assertIn(999, r.cobertura.hydro_id.dropna().tolist())
        texto = pmo(valores={9: {"USINA A": .5, "DESCONHECIDA": .5}, 10: {"USINA A": .5}})
        self.assertEqual(executar(conteudo_pmo=texto).conclusao, "Não concluído")

    def test_exclusao_estrutural_e_usina_real_zero(self):
        base = cadastro(("USINA A", "FICTICIA"))
        base.loc[1, "eh_ficticia"] = True
        r = executar(base=base)
        self.assertEqual(r.conclusao, "Aprovado")
        self.assertEqual(len(r.comparacao), 4)
        self.assertIn("Exclusão justificada", r.cobertura.categoria.tolist())

    def test_nao_soma_contribuicoes_de_outras_usinas(self):
        base = cadastro(("USINA A", "USINA B"))
        r = executar(base=base, conteudo_hydros=hydros(("USINA A", "USINA B")),
                     conteudo_pmo=pmo(valores={9: {"USINA A": .5, "USINA B": 1.},
                                              10: {"USINA A": .5, "USINA B": 1.}}),
                     linhas=[dict(hydro_id=93, stage_id=None, **{novo.CAMPO: 1.5}),
                             dict(hydro_id=143, stage_id=None, **{novo.CAMPO: 1.})])
        self.assertEqual(r.conclusao, "Reprovado")
        self.assertEqual(set(r.comparacao.loc[r.comparacao.hydro_id.eq(93), "valor_novo_modelo"]), {1.5})


class TestProdtCalendario(TestCase):
    def test_meses_iniciais_configuracao_repetida_e_ids_reais(self):
        for mes in (1, 8, 9):
            with self.subTest(mes=mes):
                r = executar(conteudo_pmo=pmo(mes=mes), conteudo_stages=stages(mes=mes))
                self.assertEqual(r.conclusao, "Aprovado")
                self.assertEqual(len(r.comparacao), 13 - mes)
                self.assertEqual(r.comparacao.stage_id.iloc[0], 40)
                self.assertEqual(r.comparacao.configuracao_pmo.iloc[0], 9)
                self.assertEqual(r.comparacao.periodo.iloc[0], f"2026-{mes:02}")

    def test_calendario_ausente_ou_incompativel_nao_e_inventado(self):
        casos = ((pmo().replace(b"CONFIGURACOES POR QUALQUER MODIFICACAO NA EXPANSAO", b"OUTRO"), stages()),
                 (pmo().replace(b"CASO : PMO - SETEMBRO - 2026", b"SEM DATA"), stages()),
                 (pmo(), stages(mes=8)))
        for a, b in casos:
            with self.subTest(a=a[:30]), self.assertRaises(novo.ErroProdt):
                executar(conteudo_pmo=a, conteudo_stages=b)

    def test_estagios_duplicados_e_fracionarios(self):
        for campo, valor in (("id", 1.5), ("id", True), ("start_date", "2026-08-01")):
            doc = json.loads(stages())
            doc["stages"][1][campo] = valor
            with self.subTest(campo=campo, valor=valor), self.assertRaises(novo.ErroProdt):
                executar(conteudo_stages=json.dumps(doc).encode())

    def test_sem_extensao_automatica_para_pos_estudo(self):
        r = executar(conteudo_stages=stages(pos=True), linhas=[
            dict(hydro_id=93, stage_id=None, **{novo.CAMPO: .5}),
            dict(hydro_id=93, stage_id=92, **{novo.CAMPO: .7})])
        self.assertEqual(r.conclusao, "Aprovado")
        self.assertEqual(len(r.comparacao), 4)
        self.assertIn("Fora da cobertura temporal", r.cobertura.categoria.tolist())
        self.assertNotIn("2027-01", r.comparacao.periodo.tolist())

    def test_estagio_desconhecido_e_configuracao_sem_periodo(self):
        r = executar(linhas=[dict(hydro_id=93, stage_id=None, **{novo.CAMPO: .5}),
                            dict(hydro_id=93, stage_id=999, **{novo.CAMPO: .5})])
        self.assertEqual(r.conclusao, "Não concluído")
        texto = pmo(valores={9: {"USINA A": .5}, 10: {"USINA A": .5}, 77: {"USINA A": .5}})
        self.assertEqual(executar(conteudo_pmo=texto).conclusao, "Não concluído")


class TestProdtParquet(TestCase):
    def test_especifico_zero_prevalece_e_padrao_aplica_restante(self):
        r = executar(linhas=[dict(hydro_id=93, stage_id=None, **{novo.CAMPO: .5}),
                            dict(hydro_id=93, stage_id=40, **{novo.CAMPO: 0.})])
        primeiro = r.comparacao.iloc[0]
        self.assertEqual(primeiro.valor_novo_modelo, 0.)
        self.assertEqual(primeiro.origem_parquet, "Específico por estágio")
        self.assertEqual(r.metricas["Divergências"], 1)
        self.assertEqual(r.conclusao, "Reprovado")

    def test_especifico_nulo_utiliza_padrao_contratual(self):
        r = executar(linhas=[dict(hydro_id=93, stage_id=40, **{novo.CAMPO: None}),
                            dict(hydro_id=93, stage_id=None, **{novo.CAMPO: .5})])
        self.assertEqual(r.conclusao, "Aprovado")
        self.assertEqual(r.comparacao.iloc[0].origem_parquet, "Padrão após campo específico nulo")
        self.assertEqual(r.comparacao.iloc[0].linha_especifica_parquet, 1)
        self.assertEqual(r.comparacao.iloc[0].linha_parquet, 2)
        self.assertEqual(r.comparacao.iloc[0].linha_padrao_parquet, 2)

    def test_nulos_sem_padrao_nao_sao_recalculados(self):
        for linhas in ([dict(hydro_id=93, stage_id=None, **{novo.CAMPO: None})], []):
            with self.subTest(linhas=linhas):
                r = executar(linhas=linhas)
                self.assertEqual(r.conclusao, "Não concluído")
                self.assertEqual(r.metricas["Comparações"], 0)

    def test_nan_infinito_booleano_e_texto_invalidos(self):
        for valor in (float("nan"), float("inf"), True, "0.5"):
            with self.subTest(valor=valor):
                linhas = [dict(hydro_id=93, stage_id=None, **{novo.CAMPO: valor})]
                r = executar(linhas=linhas)
                self.assertEqual(r.conclusao, "Não concluído")
                self.assertEqual(r.metricas["Comparações"], 0)

    def test_especifico_nan_nao_cai_no_padrao(self):
        r = executar(linhas=[dict(hydro_id=93, stage_id=40, **{novo.CAMPO: float("nan")} ),
                            dict(hydro_id=93, stage_id=None, **{novo.CAMPO: .5})])
        self.assertEqual(r.conclusao, "Não concluído")
        self.assertTrue(math.isnan(r.comparacao.iloc[0].valor_novo_modelo))
        self.assertEqual(r.metricas["Comparações"], 3)

    def test_duplicatas_inclusive_identicas_nao_sao_escolhidas(self):
        for sid in (None, 40):
            linha = dict(hydro_id=93, stage_id=sid, **{novo.CAMPO: .5})
            with self.subTest(sid=sid):
                r = executar(linhas=[linha, linha])
                self.assertEqual(r.conclusao, "Não concluído")
                self.assertIn("Duplicidade", r.cobertura.categoria.tolist())

    def test_ids_invalidos_nao_viram_chaves_validas(self):
        for hid, sid in ((1.5, None), (True, None), (-1, None), (93, -.5), (93, True)):
            with self.subTest(hid=hid, sid=sid):
                r = executar(linhas=[dict(hydro_id=hid, stage_id=sid, **{novo.CAMPO: .5})])
                self.assertEqual(r.conclusao, "Não concluído")
                self.assertEqual(r.metricas["Comparações"], 0)


class TestProdtPreservacao(TestCase):
    def test_percentual_informativo_nao_altera_criterio_absoluto(self):
        texto = pmo().replace(b"USINA A 0.50000000", b"USINA A 1e-310")
        r = executar(conteudo_pmo=texto, tolerancia=1.)
        self.assertEqual(r.conclusao, "Aprovado")
        self.assertTrue(r.comparacao.diferenca_percentual.isna().all())

    def test_usina_extra_no_cadastro_observado_sem_linha_parquet(self):
        r = executar(conteudo_hydros=hydros(("USINA A", "EXTRA")))
        self.assertEqual(r.conclusao, "Não concluído")
        self.assertIn("EXTRA", r.cobertura.nome_usina.tolist())

    def test_tolerancia_limite_e_divergencia(self):
        for valor, esperado in ((.5, "Aprovado"), (.5625, "Aprovado"),
                                (.625, "Aprovado"), (.75, "Reprovado")):
            with self.subTest(valor=valor):
                r = executar(linhas=[dict(hydro_id=93, stage_id=None, **{novo.CAMPO: valor})], tolerancia=.125)
                self.assertEqual(r.conclusao, esperado)
        for tol in (-1., float("inf"), float("nan"), True, ".01"):
            with self.subTest(tol=tol), self.assertRaises(novo.ErroProdt):
                executar(tolerancia=tol)

    def test_filtros_nao_alteram_valores_resultado_ou_export_completo(self):
        r = executar()
        antes = r.comparacao.copy(deep=True)
        csv = antigo.gerar_csv(r.comparacao)
        recorte = novo.filtrar_comparacao(r.comparacao, "usina a", "Coincidente", (53, 66))
        self.assertEqual(len(recorte), 2)
        self.assertEqual(set(recorte.stage_id), {53, 66})
        pd.testing.assert_frame_equal(r.comparacao, antes)
        self.assertEqual(antigo.gerar_csv(r.comparacao), csv)
        self.assertEqual(r.conclusao, "Aprovado")

    def test_cache_depende_de_todos_arquivos_tolerancia_e_motor(self):
        entradas = [pmo(), hydros(), stages(), parquet()]
        sig = novo.assinatura(entradas, .0001)
        for i in range(4):
            novos = entradas.copy()
            novos[i] += b" "
            self.assertNotEqual(sig, novo.assinatura(novos, .0001))
        self.assertNotEqual(sig, novo.assinatura(entradas, .0002))
        with patch.object(novo, "VERSAO", "outro motor"):
            self.assertNotEqual(sig, novo.assinatura(entradas, .0001))

    def test_proveniencia_preserva_hashes_e_entradas(self):
        entradas = [pmo(), hydros(), stages(), parquet()]
        hashes = [sha256(b).hexdigest() for b in entradas]
        r = executar()
        self.assertEqual(r.proveniencia.sha256.tolist(), hashes)
        self.assertEqual([sha256(b).hexdigest() for b in entradas], hashes)

    def test_confronto_antigo_preservado_com_coluna_nova(self):
        velho, aditivo = parquet(nova=False), parquet()
        with patch.object(antigo, "_universo_pmo", return_value=(cadastro(), ())):
            a = antigo.executar_comparacao(pmo(), velho, hydros())
            b = antigo.executar_comparacao(pmo(), aditivo, hydros())
        pd.testing.assert_frame_equal(a.comparacao, b.comparacao)
        self.assertEqual(a.metricas, b.metricas)
        self.assertEqual(antigo.gerar_csv(a.comparacao), antigo.gerar_csv(b.comparacao))

    def test_aba04_mantem_apenas_os_dois_blocos_originais(self):
        from app_unificada import integracao
        from modulos.hidraulicas import validacao_produtividade_novo_modelo as independente
        chamadas = []

        @contextmanager
        def escopo(caso, ferramenta, aba):
            chamadas.append(aba)
            yield

        with patch.object(integracao, "caso_atual", return_value=object()), \
             patch.object(integracao, "escopo", side_effect=escopo), \
             patch.object(antigo, "_mostrar_comparacao_pmo", side_effect=lambda: chamadas.append("antiga")), \
             patch.object(novo, "mostrar_comparacao_prodt", side_effect=lambda: chamadas.append("nova")) as render_prodt, \
             patch.object(independente, "mostrar_validacao_entradas", side_effect=lambda: chamadas.append("entradas")):
            antigo.mostrar_aba()
        self.assertEqual(chamadas, ["antiga", "aba04_entradas", "entradas"])
        render_prodt.assert_not_called()

    def test_aba09_chama_somente_prodt_em_escopo_proprio(self):
        from app_unificada import integracao
        from modulos.hidraulicas import aba_09_produtividade_acumulada as aba09
        chamadas = []

        @contextmanager
        def escopo(caso, ferramenta, aba):
            chamadas.append((ferramenta, aba))
            yield

        with patch.object(integracao, "caso_atual", return_value=object()), \
             patch.object(integracao, "escopo", side_effect=escopo), \
             patch.object(novo, "mostrar_comparacao_prodt") as render_prodt:
            aba09.mostrar_aba()
        render_prodt.assert_called_once_with()
        self.assertEqual(chamadas, [("hidraulicas", "aba09_prodt_armazenamento")])
        self.assertFalse(hasattr(aba09, "ler_pdtarm"))
        self.assertFalse(hasattr(aba09, "ler_rho_acum_per_stage"))

    def test_catalogo_da_aba09_exige_parquet_nao_parametros_genericos(self):
        from app_unificada.catalogo import FERRAMENTAS
        ferramenta = next(f for f in FERRAMENTAS if f.id == "hidraulicas")
        aba09 = ferramenta.abas[8]
        self.assertEqual(aba09.id, "aba09")
        self.assertEqual(aba09.titulo, "9. Produtividade própria — PRODT")
        self.assertEqual(set(aba09.necessarios), set(novo.ALVOS))

        class Caso:
            def __init__(self, ausente=None):
                self.ausente = ausente
            def obter(self, nome):
                if nome == "constraints/generic_parameters.json":
                    raise AssertionError("Aba 9 não deve consultar parâmetros genéricos.")
                return None if nome == self.ausente else object()
            def motivo(self, nome):
                return nome + " ausente"

        self.assertEqual(aba09.faltantes(Caso()), [])
        self.assertEqual(aba09.faltantes(Caso(novo.ALVOS[-1])), [novo.ALVOS[-1] + " ausente"])

    def test_titulos_e_downloads_identificam_aba09_sem_conversao_antiga(self):
        from inspect import getsource
        fonte = getsource(novo.mostrar_comparacao_prodt)
        self.assertIn("metodologia_aba09_prodt.html", fonte)
        self.assertIn("aba09_prodt_{nome}.csv", fonte)
        self.assertNotIn("aba04_prodt", fonte)
        self.assertNotIn("MWmês/hm³", novo.METODOLOGIA)
        self.assertIn("system/hydro_energy_productivity.parquet", novo.METODOLOGIA)
        self.assertIn("stage_id nulo", novo.METODOLOGIA)

    def test_metodologia_nao_confunde_prodt_com_acumulada(self):
        texto = novo.metodologia_html().decode()
        for termo in (novo.CAMPO, "sem conversão", "não acumulada", "PDTMED", "pmo.dat"):
            self.assertIn(termo, texto)
        self.assertNotIn("cobre", texto.lower())


UI_SINTETICA = '''
from types import SimpleNamespace
from unittest.mock import patch
import streamlit as st
from app_unificada.integracao import escopo, estado
from modulos.hidraulicas import comparacao_prodt_armazenamento as m
from modulos.hidraulicas import aba_09_produtividade_acumulada as aba09
from test_prodt_armazenamento import pmo, hydros, stages, parquet, cadastro

class Caso:
    assinatura = "prodt-fixture"
    def obter(self, nome):
        entradas = dict(zip(m.ALVOS, (pmo(), hydros(), stages(), parquet())))
        if st.session_state.get("modo") == "erro":
            entradas["pmo.dat"] = b"arquivo sem PRODT"
        if st.session_state.get("modo") == "antigo":
            entradas[m.ALVOS[-1]] = parquet(nova=False)
        return SimpleNamespace(conteudo=entradas[nome])
    def motivo(self, nome):
        return nome + " ausente"

caso = Caso()
with escopo(caso, "hidraulicas", "aba04"):
    if "cache" not in estado:
        estado["cache"] = {"resultado": "original preservado"}
with escopo(caso, "hidraulicas", "aba04_entradas"):
    if "cache" not in estado:
        estado["cache"] = {"resultado": "entradas preservadas"}
with escopo(caso, "hidraulicas", "aba09"):
    estado["aba09_cache"] = {"resultado": "produtividade acumulada antiga"}
    st.session_state["parametro.modulo.prodt-fixture.hidraulicas.aba09.aba09_tolerancia"] = 99.
with escopo(caso, "hidraulicas", "aba04_prodt_armazenamento"):
    estado["cache"] = {"resultado": "PRODT da localizacao anterior"}
with patch.object(m.anterior, "_universo_pmo", return_value=(cadastro(), ())):
    with escopo(caso, "hidraulicas", "aba09"):
        aba09.mostrar_aba()
st.write("Seção independente continua disponível")
'''


class TestProdtInterface(TestCase):
    def test_interface_executa_filtra_e_invalida_sem_limpar_outros_caches(self):
        from streamlit.testing.v1 import AppTest
        app = AppTest.from_string(UI_SINTETICA).run(timeout=20)
        self.assertEqual(len(app.exception), 0)
        self.assertEqual(app.number_input[0].value, .0001)
        self.assertEqual(len(app.success), 0)
        self.assertEqual([h.value for h in app.subheader], ["Produtividade própria para energia armazenada — PRODT"])
        app.button[0].click().run(timeout=20)
        self.assertEqual(len(app.exception), 0)
        self.assertTrue(any("APROVADO" in x.value for x in app.success))
        app.text_input[0].input("USINA A").run(timeout=20)
        self.assertTrue(any("APROVADO" in x.value for x in app.success))
        app.slider[0].set_range(53, 66).run(timeout=20)
        self.assertEqual(len(app.exception), 0)
        app.number_input[0].set_value(.0002).run(timeout=20)
        self.assertEqual(len(app.success), 0)
        for escopo, esperado in (("aba04", "original preservado"), ("aba04_entradas", "entradas preservadas")):
            self.assertEqual(app.session_state[f"modulo.prodt-fixture.hidraulicas.{escopo}.cache"]["resultado"], esperado)
        self.assertEqual(app.session_state["modulo.prodt-fixture.hidraulicas.aba09.aba09_cache"]["resultado"],
                         "produtividade acumulada antiga")
        self.assertEqual(app.session_state["modulo.prodt-fixture.hidraulicas.aba04_prodt_armazenamento.cache"]["resultado"],
                         "PRODT da localizacao anterior")

    def test_erro_local_e_deck_antigo_nao_impedem_secao_independente(self):
        from streamlit.testing.v1 import AppTest
        for modo in ("erro", "antigo"):
            with self.subTest(modo=modo):
                app = AppTest.from_string(UI_SINTETICA)
                app.session_state["modo"] = modo
                app.run(timeout=20)
                app.button[0].click().run(timeout=20)
                self.assertEqual(len(app.exception), 0)
                self.assertEqual(len(app.success), 0)
                self.assertTrue(any("Seção independente continua disponível" in x.value for x in app.markdown))
                self.assertEqual(app.session_state["modulo.prodt-fixture.hidraulicas.aba04.cache"]["resultado"],
                                 "original preservado")
