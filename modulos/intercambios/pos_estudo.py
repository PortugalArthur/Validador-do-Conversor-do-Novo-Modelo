"""Consistência dos limites pós-estudo com o último ano do próprio Novo Modelo."""
from dataclasses import dataclass
import math

import pandas as pd


@dataclass(frozen=True)
class ResultadoPosEstudo:
    tabela: pd.DataFrame
    meses_pos: int
    ano_referencia: int

    @property
    def aplicavel(self):
        return self.meses_pos > 0

    @property
    def total(self):
        return len(self.tabela)

    def _contar(self, status):
        return int(self.tabela.resultado.eq(status).sum()) if self.total else 0

    @property
    def iguais(self):
        return self._contar("IGUAL")

    @property
    def divergentes(self):
        return self._contar("DIVERGENTE")

    @property
    def nao_comparados(self):
        return self._contar("NAO_COMPARADO")

    @property
    def aprovada(self):
        return self.aplicavel and self.total > 0 and self.iguais == self.total


def _numero(registro, campo, contexto, motivos):
    if registro is None:
        motivos.append(contexto + ": REGISTRO_AUSENTE")
        return None
    valor = registro[campo]
    if pd.isna(valor):
        motivos.append(contexto + ": VALOR_AUSENTE")
        return None
    try:
        if pd.api.types.is_bool(valor):
            raise ValueError
        n = float(valor)
        if not math.isfinite(n):
            raise ValueError
        return n
    except (TypeError, ValueError, OverflowError):
        motivos.append(contexto + ": VALOR_INVALIDO")
        return None


def validar_pos_estudo(horizonte, lines, buses, blocos, especificos, gerais,
                       resolver_limite, tolerancia_mw, epsilon):
    """Base pós = base de dezembro; limite pós = base dezembro × fator mensal final.

    O fator é reconstruído do limite efetivo e da base do mesmo mês do último
    ano de estudo. Ausência de sobrescrita de bloco representa fator unitário.
    Não são utilizados valores pós-estudo para produzir a referência.
    """
    ano_final = horizonte.fim_estudo.year
    if not horizonte.meses_pos:
        return ResultadoPosEstudo(pd.DataFrame(), 0, ano_final)
    nomes = buses.set_index("bus_id").nome_bus_cobre.to_dict()
    st_dez = horizonte.meses_estudo - 1
    linhas = []
    for linha in lines.itertuples(index=False):
        ident = int(linha.line_id)
        registro_dez = gerais.loc[(ident, st_dez)] if (ident, st_dez) in gerais.index else None
        for deslocamento in range(horizonte.meses_pos):
            stage_id = horizonte.meses_estudo + deslocamento
            data = horizonte.inicio_estudo + pd.DateOffset(months=stage_id)
            data_ref = pd.Timestamp(ano_final, data.month, 1)
            st_ref = (ano_final - horizonte.inicio_estudo.year) * 12 + data.month - horizonte.inicio_estudo.month
            registro_pos = gerais.loc[(ident, stage_id)] if (ident, stage_id) in gerais.index else None
            registro_mes = gerais.loc[(ident, st_ref)] if 0 <= st_ref < horizonte.meses_estudo and (ident, st_ref) in gerais.index else None
            for campo, origem, destino in (
                ("direct_mw", int(linha.source_bus_id), int(linha.target_bus_id)),
                ("reverse_mw", int(linha.target_bus_id), int(linha.source_bus_id)),
            ):
                comuns = dict(
                    line_id=ident, nome_linha_cobre=linha.nome_linha_cobre,
                    bus_origem_id=origem, bus_destino_id=destino,
                    nome_origem_cobre=nomes[origem], nome_destino_cobre=nomes[destino],
                    campo_cobre=campo, stage_id=stage_id, data=data,
                    ano=data.year, mes=data.month,
                    ano_referencia=ano_final, data_dezembro_referencia=horizonte.fim_estudo,
                    stage_id_dezembro_referencia=st_dez,
                    tolerancia_mw=tolerancia_mw,
                )
                for bloco in [None, *blocos]:
                    motivos = []
                    base_dez = _numero(registro_dez, campo, "BASE_DEZEMBRO_ESTUDO", motivos)
                    origem_ref = "block_id_nulo_mesmo_estagio"
                    origem_pos = "block_id_nulo_mesmo_estagio"
                    bloco_fonte = None
                    base_mes = limite_mes = fator = esperado = None
                    regra_fator = ""
                    if bloco is None:
                        tipo = "CAPACIDADE_BASE"
                        esperado = base_dez
                        efetivo = _numero(registro_pos, campo, "BASE_POS_ESTUDO", motivos)
                    else:
                        tipo = "LIMITE_POR_PATAMAR"
                        atual, origem_pos, bloco_fonte = resolver_limite(especificos, gerais, ident, stage_id, bloco)
                        efetivo = _numero(atual, campo, "LIMITE_POS_ESTUDO", motivos)
                        if st_ref < 0:
                            motivos.append("MES_REFERENCIA_FORA_DO_ESTUDO")
                            referencia = None
                            origem_ref = "sem_limite_aplicavel"
                        else:
                            referencia, origem_ref, _ = resolver_limite(especificos, gerais, ident, st_ref, bloco)
                        base_mes = _numero(registro_mes, campo, "BASE_MENSAL_ULTIMO_ANO", motivos)
                        limite_mes = _numero(referencia, campo, "LIMITE_MENSAL_ULTIMO_ANO", motivos)
                        if base_dez is not None and base_mes is not None and limite_mes is not None:
                            if origem_ref == "block_id_nulo_mesmo_estagio":
                                # Sem sobrescrita específica, a identidade é dada pela
                                # representação. Não se inventa um fator por divisão 0/0.
                                fator, regra_fator = 1.0, "SEM_SOBRESCRITA_DO_PATAMAR"
                                esperado = base_dez
                            elif base_mes != 0:
                                fator = limite_mes / base_mes
                                esperado = base_dez * fator
                                regra_fator = "LIMITE_MENSAL_DIVIDIDO_PELA_BASE_MENSAL"
                            elif limite_mes == 0 and base_dez == 0:
                                # Para qualquer fator finito, a base final zero
                                # determina limite zero, sem precisar estimar o fator.
                                esperado, regra_fator = 0.0, "BASE_FINAL_ZERO_SEM_ESTIMAR_FATOR"
                            else:
                                motivos.append("FATOR_NAO_IDENTIFICAVEL_BASE_MENSAL_ZERO")
                    if esperado is not None and not math.isfinite(esperado):
                        esperado = None
                        motivos.append("CAPACIDADE_ESPERADA_NAO_FINITA")
                    if fator is not None and not math.isfinite(fator):
                        fator = None
                        motivos.append("FATOR_NAO_FINITO")
                    dif = None
                    status = "NAO_COMPARADO"
                    if not motivos and esperado is not None and efetivo is not None:
                        dif = esperado - efetivo
                        status = "IGUAL" if abs(dif) <= tolerancia_mw + epsilon else "DIVERGENTE"
                    linhas.append(dict(
                        **comuns, tipo_verificacao=tipo, block_id=bloco,
                        patamar_newave=bloco + 1 if bloco is not None else None,
                        block_id_fonte_cobre=bloco_fonte,
                        origem_limite_cobre=origem_pos,
                        data_referencia=data_ref if bloco is not None else horizonte.fim_estudo,
                        stage_id_referencia=st_ref if bloco is not None and st_ref >= 0 else st_dez if bloco is None else None,
                        origem_limite_referencia=origem_ref,
                        base_dezembro_estudo_mw=base_dez, base_mensal_referencia_mw=base_mes,
                        limite_mensal_referencia_mw=limite_mes, fator_mensal_referencia=fator,
                        regra_fator=regra_fator, capacidade_esperada_mw=esperado,
                        capacidade_cobre_mw=efetivo, diferenca_mw=dif,
                        diferenca_absoluta_mw=abs(dif) if dif is not None else None,
                        resultado=status, observacao=" | ".join(motivos),
                    ))
    tabela = pd.DataFrame(linhas)
    for coluna in ("block_id", "patamar_newave", "block_id_fonte_cobre", "stage_id_referencia"):
        tabela[coluna] = tabela[coluna].astype("Int64")
    tabela = tabela.sort_values(["line_id", "stage_id", "tipo_verificacao", "block_id", "campo_cobre"], na_position="first").reset_index(drop=True)
    return ResultadoPosEstudo(tabela, horizonte.meses_pos, ano_final)
