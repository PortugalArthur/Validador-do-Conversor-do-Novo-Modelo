"""Interface da comparação dos 15 grupos de custos unitários de penalidades."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path

from app_unificada.integracao import entrada_compartilhada, estado, widget, caso_atual
from .comparador_custos_penalidades import (
    APROVADO, REPROVADO, ErroLeitura, GRUPOS, ResultadoValidacao, CONSTANTES_TEMPO, VARIANTES_ESTAGIO,
    validar_penalidades as _validar_penalidades, formatar_tabela, exportar_csv, julgar,
)
from .fontes_custos_penalidades import FATOR as FATOR_M3S_PARA_HM3_MENSAL, FontesNewave, conteudo


PAPEIS = (
    "pmo.dat", "penalties.json", "system/buses.json", "system/hydros.json", "stages.json",
    "constraints/penalty_overrides_hydro.parquet", "constraints/generic_constraints.json",
    "system/non_controllable_sources.json",
    "conversion_manifest.json", "SISTEMA.DAT", "PENALID.DAT", "CURVA.DAT", "REE.DAT",
)


def revisao_comparador():
    """Invalida resultados da sessão também quando a implementação é atualizada."""
    pasta=Path(__file__).resolve().parent
    nomes=("aba_02_penalidades_slack.py", "comparador_custos_penalidades.py",
           "fontes_custos_penalidades.py", "penalidades_restricoes_genericas.py")
    resumo=sha256()
    for nome in nomes:
        resumo.update(nome.encode("utf-8"))
        resumo.update(sha256((pasta/nome).read_bytes()).digest())
    return resumo.hexdigest()


def ler_penalidades_pmo(fonte, data_inicial=None):
    return FontesNewave(fonte,data_inicial)


def validar_penalidades(*args, **kwargs):
    return _validar_penalidades(*args,**kwargs)


def _metodologia(st, resultado):
    st.subheader("Como a comparação foi calculada")
    fator=str(FATOR_M3S_PARA_HM3_MENSAL).replace(".",",")
    st.caption(f"Referências calculadas exclusivamente com dados NEWAVE; custos do novo modelo preservados. Conversão nesta aba: {fator}, fator mensal arredondado na convenção NEWAVE.")
    st.write("Micropenalidades: constantes e fórmulas do manual. Demais custos: coeficiente final do PMO, seguido das fontes alternativas documentadas quando necessário.")
    st.write(f"Turbinamento máximo (TURBMX): custo da tabela de violação de turbinamento máximo do PMO × {fator}, comparado por estágio com hydro.outflow_violation_above_cost. Esta correspondência compara custos e não valida a equivalência física entre turbinamento e defluência.")
    st.write("PROD_MEDIA_SIN é calculada por configuração NEWAVE: soma da coluna PRODT dividida pelo número de usinas. PRODT é a produtibilidade equivalente do volume mínimo ao máximo, também para reservatórios com volume variável. PDTMED e PRODTM não são usadas na conta. O universo completo impresso no PMO e os zeros válidos são preservados; a memória mostra todas as usinas, valores e linhas utilizadas.")
    st.write("A referência usa exclusivamente dados NEWAVE, sem recalcular ou ajustar custos do novo modelo. A escolha de PRODT não altera o universo de usinas nem aplica filtros do conversor. Para os custos hidráulicos, há uma comparação por penalidade e estágio, com entidade Todas as usinas. Usar o valor preenchido no parquet; na ausência dele, o valor específico da usina no JSON, quando declarado, ou o global de penalties.json. O global não gera uma comparação separada. Custos diferentes entre usinas reprovam a comparação, sem escolher um valor nem calcular média; o detalhamento preserva os IDs, valores e origens.")
    st.write("As subabas seguem a definição nas fontes, não a mudança numérica dos valores. Tabelas NEWAVE por período, cálculos por configuração e custos Novo Modelo declarados por estágio ficam em variantes por estágio, mesmo com valores repetidos. Entradas únicas nos dois lados ficam em constantes, sem estágio nem período e sem repetições temporais. Quando o NEWAVE é periódico e o Novo Modelo tem custo único, esse custo é repetido nos estágios, sem alteração; isso inclui retirada de água e evaporação quando apresentadas por período no PMO.")
    opcoes=list(resultado.tabela.index)
    def rotulo_comparacao(i):
        row=resultado.tabela.loc[i]
        complemento=f" · estágio {row['Estágio']}" if row["Comportamento temporal"]==VARIANTES_ESTAGIO and str(row["Estágio"]) else ""
        return f"{i+1}. {row['Penalidade']}{complemento}"
    indice=widget(st.selectbox,"Comparação",opcoes,format_func=rotulo_comparacao,key="custos_observacao")
    row=resultado.tabela.loc[indice]
    st.write(formatar_tabela(resultado.tabela.loc[[indice]]).iloc[0]["Entidade"])
    comportamento=resultado.metadados["comportamento_temporal"][row["Grupo"]]
    st.caption(comportamento["aba"]+": "+comportamento["motivo"])
    colunas=["Período","Representação NEWAVE","Representação Novo Modelo","Aplicação Novo Modelo","Fonte NEWAVE","Valor original NEWAVE","Unidade original NEWAVE",
             "Ingredientes NEWAVE","Fórmula e conversão","Valor NEWAVE","Unidade","Fonte Novo Modelo","Valor Novo Modelo",
             "Diferença","Erro absoluto","Tolerância absoluta","Tolerância relativa (%)","Tolerância efetiva","Resultado","Motivo"]
    vista=formatar_tabela(resultado.tabela.loc[[indice]])
    for coluna in colunas:
        valor=vista.iloc[0][coluna]
        if valor is not None and str(valor):
            if coluna=="Ingredientes NEWAVE":
                with st.expander("Memória detalhada dos ingredientes NEWAVE"):
                    st.text(str(valor))
                continue
            st.markdown(f"**{coluna}**")
            st.text(str(valor))
    if row["Detalhamento Novo Modelo"]:
        with st.expander("Seleção do custo efetivo do Novo Modelo"):
            st.text(row["Detalhamento Novo Modelo"])
    st.caption("Aprovação: |Novo Modelo − referência| ≤ máximo(tolerância absoluta, |referência| × tolerância relativa / 100). A tolerância não altera os coeficientes.")
    with st.expander("Proveniência da execução"):
        st.json(resultado.metadados)


def mostrar_aba():
    from app_unificada.apresentacao import st

    st.subheader("Custos das penalidades — NEWAVE × Novo Modelo")
    st.caption("Comparação dos coeficientes de custo unitário. As conversões e fórmulas são aplicadas à referência NEWAVE.")
    c1,c2=st.columns(2)
    absoluta=widget(c1.number_input,"Tolerância absoluta",min_value=0.0,value=0.0,format="%.12g",key="custos_absoluta")
    relativa=widget(c2.number_input,"Tolerância relativa (%)",min_value=0.0,value=0.0,format="%.12g",key="custos_relativa")
    st.caption("A tolerância absoluta usa a unidade indicada em cada comparação. Os valores iniciais são zero.")
    arquivos={p:entrada_compartilhada(p) for p in PAPEIS}
    revisao=revisao_comparador()
    st.caption(f"Revisão do comparador: {revisao[:12]}")
    assinatura=(revisao,str(absoluta),str(relativa),tuple((p,sha256(conteudo(f)).hexdigest()) for p,f in arquivos.items() if f is not None))
    clicou=widget(st.button,"Executar validação",type="primary",key="custos_executar")
    if clicou:
        estado.pop("custos_resultado",None)
        estado.pop("custos_erro",None)
        estado["custos_assinatura"]=assinatura
        try:
            necessarios=("penalties.json","system/buses.json","system/hydros.json","stages.json")
            faltam=[p for p in necessarios if arquivos[p] is None]
            if faltam:
                raise ErroLeitura("Faltam fontes necessárias: "+", ".join(faltam)+".")
            caso=caso_atual()
            erros=[f"{p}: {caso.erros[p]}" for p in PAPEIS if p in caso.erros]
            if erros:
                raise ErroLeitura("; ".join(erros))
            with st.spinner("Obtendo referências e comparando os custos..."):
                resultado=validar_penalidades(
                    arquivos["pmo.dat"],arquivos["penalties.json"],arquivos["system/buses.json"],arquivos["system/hydros.json"],arquivos["stages.json"],
                    arquivos["constraints/penalty_overrides_hydro.parquet"],generic_constraints_json=arquivos["constraints/generic_constraints.json"],
                    tolerancia_absoluta=absoluta,tolerancia_relativa=relativa,
                    arquivos_newave={p:arquivos[p] for p in ("SISTEMA.DAT","PENALID.DAT","CURVA.DAT","REE.DAT") if arquivos[p] is not None},
                    ncs_json=arquivos["system/non_controllable_sources.json"],
                    manifest_json=arquivos["conversion_manifest.json"])
                resultado.metadados["arquivos_resolvidos"]=caso.proveniencia(PAPEIS)
                resultado.metadados["revisao_codigo_penalidades"]=revisao
            estado["custos_resultado"]=resultado
        except Exception as exc:
            estado["custos_erro"]=str(exc)
    if estado.get("custos_assinatura")!=assinatura:
        st.info("Clique em Executar validação para processar este caso com as tolerâncias atuais.")
        return
    if estado.get("custos_erro"):
        st.error(REPROVADO)
        st.write(estado["custos_erro"])
        return
    resultado=estado.get("custos_resultado")
    if resultado is None:
        return
    a,b,c=st.columns(3)
    a.metric("Comparações",resultado.total)
    b.metric("Testes aprovados",resultado.aprovados)
    c.metric("Testes reprovados",resultado.reprovados)
    if resultado.aprovada:
        st.success(APROVADO)
    else:
        st.error(REPROVADO)
    chave_abas="custos_penalidades_abas."+caso_atual().assinatura
    if widget(st.button,"Como a comparação foi calculada",key="custos_metodologia"):
        st.session_state[chave_abas]="Metodologia"
    tabs=st.tabs(["Comparação","Metodologia"],default="Comparação",key=chave_abas,on_change="rerun")
    with tabs[0]:
        x,y=st.columns(2)
        grupos=widget(x.multiselect,"Penalidade",list(GRUPOS.values()),default=list(GRUPOS.values()),key="custos_grupos")
        somente=widget(y.toggle,"Mostrar somente testes reprovados",value=False,key="custos_so_reprovados")
        tabela=resultado.tabela
        filtrada=tabela[tabela.Penalidade.isin(grupos)]
        if somente:
            filtrada=filtrada[filtrada.Resultado==REPROVADO]
        cols=["Penalidade","Entidade","Estágio","Período","Unidade","Valor NEWAVE","Valor Novo Modelo","Diferença","Erro absoluto","Tolerância efetiva","Resultado","Motivo"]
        st.caption("A separação segue a definição nas fontes: um custo declarado por período/configuração continua temporal mesmo que se repita. Custos únicos nos dois lados ficam em constantes, sem estágio nem período. A classificação não depende da tolerância ou da aprovação.")
        subabas=st.tabs([CONSTANTES_TEMPO,VARIANTES_ESTAGIO],key="custos_temporalidade."+caso_atual().assinatura)
        for aba,rotulo,sufixo in zip(subabas,(CONSTANTES_TEMPO,VARIANTES_ESTAGIO),("constantes","variantes")):
            with aba:
                recorte=filtrada[filtrada["Comportamento temporal"]==rotulo]
                if rotulo==VARIANTES_ESTAGIO:
                    # Limites do resultado completo: os outros filtros não mudam
                    # o calendário nem fazem a seleção saltar entre intervalos.
                    temporais=tabela[tabela["Comportamento temporal"]==rotulo]
                    from app_unificada.filtros import intervalo_estagios, filtrar_estagios
                    intervalo=intervalo_estagios(temporais["Estágio"],key="custos_intervalo_estagios")
                    recorte=filtrar_estagios(recorte,"Estágio",intervalo)
                    manter=(filtrada["Comportamento temporal"]!=rotulo)|filtrada.index.isin(recorte.index)
                    filtrada=filtrada[manter]
                st.caption(f"{len(recorte)} comparações · {recorte.Grupo.nunique()} penalidades")
                incompletas=[GRUPOS[campo] for campo in recorte.Grupo.unique()
                             if resultado.metadados["comportamento_temporal"][campo]["evidencia_incompleta"]]
                if incompletas:
                    st.caption("Referências ou custos ausentes em: "+", ".join(incompletas)+". A classificação segue a definição da fonte; a falta de evidência reprova a comparação.")
                if recorte.empty:
                    st.info("Nenhuma comparação nesta subaba com os filtros atuais.")
                if rotulo==CONSTANTES_TEMPO:
                    colunas_aba=[col for col in cols if col not in ("Estágio","Período")]
                    recorte=recorte.drop(columns=["Estágio","Período"])
                else:
                    colunas_aba=cols
                    st.caption("Retirada de água e evaporação: quando a referência NEWAVE é por período e o custo do Novo Modelo é único, o mesmo custo declarado é aplicado a todos os estágios. Não há ajuste de valores.")
                st.dataframe(formatar_tabela(recorte[colunas_aba]),hide_index=True,width="stretch",height=540)
                widget(st.download_button,"Baixar esta subaba em CSV",data=exportar_csv(recorte),
                       file_name=f"custos_penalidades_{sufixo}.csv",mime="text/csv",key=f"custos_csv_{sufixo}")
        widget(st.download_button,"Baixar comparação completa em CSV",data=exportar_csv(tabela),file_name="custos_penalidades_completo.csv",mime="text/csv",key="custos_csv_completo")
        widget(st.download_button,"Baixar recorte das duas subabas em CSV",data=exportar_csv(filtrada),file_name="custos_penalidades_recorte.csv",mime="text/csv",key="custos_csv_recorte")
        widget(st.download_button,"Baixar proveniência da execução",data=json.dumps(resultado.metadados,ensure_ascii=False,indent=2,default=str).encode("utf-8"),file_name="custos_penalidades_proveniencia.json",mime="application/json",key="custos_proveniencia")
    with tabs[1]:
        _metodologia(st,resultado)
