"""Regressao dos meses vazios, sem decks reais ou arquivos temporarios.

Execucao: python -m unittest discover -s tests -v
"""
import unittest

import pandas as pd

from modulos.carga import valida_CNSP as carga


READERS = (
    carga.parse_patamar_load_factors,
    carga.parse_patamar_non_controllable_factors,
)


def linha(ano, valores):
    prefixo = f"   {ano:04d} " if ano is not None else " " * 8
    return prefixo + " ".join(" " * 6 if v is None else f"{v:6.4f}" for v in valores)


def arquivo(reader, valores, *, seguinte=None, blocos=3):
    nao_simulada = reader is READERS[1]
    titulo = ("BLOCO DE USINAS NAO SIMULADAS (P.U. MONTANTE MED.)"
              if nao_simulada else "CARGA(P.U.DEMANDA MED.)")
    linhas = [titulo, "   XXXX " + " ".join(["X.XXXX"] * 12),
              "   1  1" if nao_simulada else "   1"]
    for ano, valores_ano in ((2026, valores), (2027, seguinte)):
        if valores_ano is None:
            continue
        for bloco in range(blocos):
            dados = [None if v is None else v + bloco / 10 for v in valores_ano]
            linhas.append(linha(ano if bloco == 0 else None, dados))
    return "\n".join([*linhas, "9999"]).encode()


def sistema(inicio=9):
    meses = [(2026, m) for m in range(inicio, 13)] + [(2027, m) for m in range(1, 13)]
    return carga.ParsedSistema(pd.DataFrame([
        dict(codigo_submercado=1, tipo_periodo="ESTUDO", ano=a, mes=m, valor_mw=1.)
        for a, m in meses
    ]), {1: "TESTE"})


def comparar(reader, patamar, modelo, *, mercado=None):
    mercado = sistema() if mercado is None else mercado
    if reader is READERS[0]:
        return carga.build_factor_comparison(mercado, patamar, modelo, 0).detail
    geracao = pd.DataFrame([dict(codigo_submercado=1, indice_fonte=1, tipo_fonte="TESTE")])
    return carga.build_non_controllable_factor_comparison(
        mercado, geracao, patamar, modelo, 0,
    ).detail


class TestPatamarFatores(unittest.TestCase):
    def test_qualquer_mes_inicial_preserva_posicao_e_patamar(self):
        for reader in READERS:
            for inicio in range(1, 13):
                with self.subTest(reader=reader.__name__, inicio=inicio):
                    valores = [None if m < inicio else m / 100 for m in range(1, 13)]
                    df = reader(arquivo(reader, valores))
                    self.assertEqual(len(df), 36)
                    self.assertEqual(sorted(df.block_id.unique()), [0, 1, 2])
                    self.assertTrue(df.loc[df.mes < inicio, "fator_newave"].isna().all())
                    for item in df[df.mes >= inicio].itertuples():
                        self.assertEqual(item.fator_newave, float(f"{item.mes / 100 + item.block_id / 10:.4f}"))

    def test_vazios_internos_e_finais_nao_viram_zero(self):
        valores = [0., None, .3, .4, None, .6, .7, .8, .9, 1., 1.1, None]
        for reader in READERS:
            with self.subTest(reader=reader.__name__):
                bruto = arquivo(reader, valores)
                df = reader(bruto)
                self.assertEqual(int(df.fator_newave.isna().sum()), 9)
                self.assertTrue(df.loc[df.mes.isin([2, 5, 12]), "fator_newave"].isna().all())
                self.assertEqual(df[(df.mes == 1) & (df.block_id == 0)].iloc[0].fator_newave, 0.)
                sem_espacos_finais = "\n".join(l.rstrip() for l in bruto.decode().splitlines()).encode()
                pd.testing.assert_frame_equal(df, reader(sem_espacos_finais))

    def test_ano_explicitamente_vazio_permanece_ausente(self):
        for reader in READERS:
            with self.subTest(reader=reader.__name__):
                df = reader(arquivo(reader, [None] * 12, blocos=1))
                self.assertEqual(len(df), 12)
                self.assertTrue(df.fator_newave.isna().all())

    def test_calendario_completo_compacto_permanece_aceito(self):
        for reader in READERS:
            with self.subTest(reader=reader.__name__):
                bruto = arquivo(reader, [.1] * 12)
                linhas = bruto.decode().splitlines()
                linhas[3:6] = ["2026 " + " ".join(["0.1"] * 12),
                               " " + " ".join(["0.2"] * 12),
                               " " + " ".join(["0.3"] * 12)]
                pd.testing.assert_frame_equal(reader(bruto), reader("\n".join(linhas).encode()))

    def test_parcial_compacto_sem_posicao_mensal_e_rejeitado(self):
        for reader in READERS:
            with self.subTest(reader=reader.__name__):
                linhas = arquivo(reader, [.1] * 12).decode().splitlines()
                linhas[3] = "2026 0.1 0.2 0.3 0.4"
                with self.assertRaisesRegex(ValueError, "nenhum mes foi inferido"):
                    reader("\n".join(linhas).encode())

    def test_campo_invalido_nao_desaparece_da_leitura(self):
        for reader in READERS:
            with self.subTest(reader=reader.__name__):
                linhas = arquivo(reader, [.1] * 12).decode().splitlines()
                linhas[3] = linhas[3][:8] + " ERRO " + linhas[3][14:]
                with self.assertRaises(ValueError):
                    reader("\n".join(linhas).encode())

    def test_mais_de_doze_valores_e_rejeitado(self):
        for reader in READERS:
            with self.subTest(reader=reader.__name__):
                linhas = arquivo(reader, [.1] * 12).decode().splitlines()
                linhas[3] += " 0.9"
                with self.assertRaises(ValueError):
                    reader("\n".join(linhas).encode())

    def test_chave_duplicada_continua_rejeitada(self):
        for reader in READERS:
            with self.subTest(reader=reader.__name__):
                linhas = arquivo(reader, [.1] * 12).decode().splitlines()
                linhas[-1:-1] = linhas[3:6]
                with self.assertRaisesRegex(ValueError, "duplicados"):
                    reader("\n".join(linhas).encode())

    def test_estudo_parcial_e_pos_estudo_sem_ajuste_dos_valores(self):
        mercado = sistema()
        datas = [(2026, m) for m in range(9, 13)] + [(2027, m) for m in range(1, 13)]
        datas += [(2028, m) for m in range(1, 13)]
        for reader in READERS:
            with self.subTest(reader=reader.__name__):
                patamar = reader(arquivo(reader, [None] * 8 + [.09, .10, .11, .12],
                                          seguinte=[.5 + m / 100 for m in range(1, 13)]))
                identificador = "bus_id" if reader is READERS[0] else "ncs_id"
                modelo = pd.DataFrame([
                    {identificador: 0, "stage_id": s, "block_id": b,
                     "fator_cobre": float(f"{(m / 100 if ano == 2026 else .5 + m / 100) + b / 10:.4f}")}
                    for s, (ano, m) in enumerate(datas) for b in range(3)
                ])
                original = modelo.copy(deep=True)
                detalhe = comparar(reader, patamar, modelo, mercado=mercado)
                self.assertEqual(len(detalhe), 84)
                self.assertTrue(detalhe.resultado.eq("OK").all())
                self.assertEqual(int(detalhe.tipo_periodo.eq("POS").sum()), 36)
                pd.testing.assert_frame_equal(modelo, original)
                modelo.loc[0, "fator_cobre"] += .1
                divergente = comparar(reader, patamar, modelo, mercado=mercado)
                self.assertEqual(int(divergente.resultado.ne("OK").sum()), 1)

    def test_vazio_dentro_do_estudo_nao_e_aprovado(self):
        mercado = sistema()
        for reader in READERS:
            with self.subTest(reader=reader.__name__):
                valores = [None] * 8 + [.09, None, .11, .12]
                patamar = reader(arquivo(reader, valores, seguinte=[.5] * 12))
                identificador = "bus_id" if reader is READERS[0] else "ncs_id"
                datas = [(2026, m) for m in range(9, 13)] + [(2027, m) for m in range(1, 13)]
                modelo = pd.DataFrame([
                    {identificador: 0, "stage_id": s, "block_id": b,
                     "fator_cobre": float(f"{(m / 100 if ano == 2026 else .5) + b / 10:.4f}")}
                    for s, (ano, m) in enumerate(datas) for b in range(3)
                ])
                detalhe = comparar(reader, patamar, modelo)
                vazios = detalhe[detalhe.fator_newave.isna()]
                self.assertEqual(len(vazios), 3)
                self.assertTrue(vazios.resultado.ne("OK").all())


if __name__ == "__main__":
    unittest.main()
