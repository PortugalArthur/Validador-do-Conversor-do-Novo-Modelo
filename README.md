# Validador NEWAVE × Novo Modelo

Aplicação local em Streamlit para comparar dados dos decks NEWAVE e Novo Modelo. Os arquivos fornecidos são consultados, não alterados pelo validador.

## Iniciar no Windows

1. Baixe e extraia todos os arquivos deste projeto em uma pasta. Se usar o GitHub, use **Code → Download ZIP** e extraia o ZIP antes de executar.
2. Abra `Iniciar_Validador.bat`.
3. Aguarde a preparação do ambiente e a abertura da aplicação no navegador. Mantenha a janela do inicializador aberta enquanto utilizar o programa.

É necessário Windows de 64 bits. Na primeira execução, é necessária conexão à internet para baixar o Python 3.14 e as dependências. O inicializador usa um ambiente próprio em `%LOCALAPPDATA%\ValidadorNewaveNovoModelo`, sem exigir Python previamente instalado nem modificar sua instalação global. Depois de preparado, o ambiente pode ser reutilizado sem internet, desde que as dependências não precisem de atualização.

Para encerrar, pressione `Ctrl+C` na janela do inicializador. Para preparar o ambiente sem abrir o programa, execute `Iniciar_Validador.bat -SomentePreparar`. Os registros do inicializador ficam em `%LOCALAPPDATA%\ValidadorNewaveNovoModelo\logs`.

## Entrada dos dados

Na tela inicial, envie:

- O deck NEWAVE em ZIP, com os arquivos necessários às validações desejadas.
- O deck Novo Modelo em ZIP, preservando sua estrutura de diretórios.
- O relatório `pmo.dat` separado.

O envio complementar de `fpha_eco.csv`, na seção **Envio do fpha.eco**, é opcional e tem prioridade sobre o arquivo do ZIP. O `clast.dat`, utilizado no custo de geração térmica, é lido do próprio deck NEWAVE, sem envio separado.

Clique em **Preparar dados** e escolha uma ferramenta. A disponibilidade de cada comparação depende dos arquivos encontrados; a interface informa as dependências ausentes.

## Ferramentas

- Topologia.
- Hidráulicas.
- Intercâmbios.
- Condições iniciais e vazões.
- Mecanismos de aversão ao risco.
- Custos das penalidades.
- Carga e Geração Não Simulada.
- Térmicas.
- Visualizador de parquet.

As validações mantêm seus controles de tolerância, filtros e exportações. Ajuste as tolerâncias conforme o critério do teste; diferenças não devem ser ocultadas por ajustes nos dados comparados. O visualizador de parquet é somente de consulta.

## Executar todas as validações

Na tela inicial, o botão **Executar todas as validações disponíveis** permite executar as comparações do caso preparado e consultar um resumo das aprovações e reprovações, com a localização das validações reprovadas. As tolerâncias ajustadas nas abas individuais são utilizadas também na execução geral; quando não houver ajuste, são utilizados os respectivos padrões. Falta de arquivos ou de referência suficiente é informada separadamente.

Na aba 4 de Hidráulicas, a execução geral utiliza somente a validação do Novo Modelo pelas entradas NEWAVE. A comparação com o `pmo.dat` permanece disponível na execução individual. Em Térmicas, a geração máxima utiliza as entradas NEWAVE e o ajuste do máximo até a geração mínima vigente quando necessário; as comparações principal e auxiliar usam os mesmos valores. Seu padrão de tolerância é 0,01 MW.

## Instalação manual

Como alternativa ao inicializador, instale Python 3.14 e execute os comandos abaixo na pasta do projeto.

Windows PowerShell:

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m streamlit run main.py --server.address=127.0.0.1
```

Linux ou macOS, com Python 3.14 disponível:

```sh
python3.14 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m streamlit run main.py --server.address=127.0.0.1
```

O inicializador automático é específico para Windows. A verificação desta distribuição foi realizada no Windows.

## Estrutura

```text
main.py                     Entrada da aplicação
Iniciar_Validador.bat        Inicializador Windows
iniciar_validador.ps1        Preparação do ambiente e execução
requirements.txt            Dependências da aplicação
.streamlit/config.toml      Tema e limites de upload
app_unificada/              Interface, integração e utilitários compartilhados
modulos/                    Comparadores e recursos visuais
```

## Cuidados ao publicar no GitHub

Esta distribuição contém o código e os recursos necessários para execução. Não inclui decks, resultados de validação, apresentações, relatórios internos, testes internos ou ambientes virtuais da pasta de trabalho.

Inclui testes automatizados de regressão dos comparadores, do reconhecimento dos arquivos, da interface e da execução geral, sem distribuir decks reais. Após a instalação manual, execute no Windows:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Não publique dados de casos, credenciais ou arquivos sigilosos. O `.gitignore` contém exclusões preventivas para ambientes, segredos, arquivos de decks e resultados usuais, mas não substitui a revisão do conteúdo antes de publicar. Preserve o recurso visual em `modulos/hidraulicas/assets/`, necessário à interface.

Não há decks de exemplo nesta distribuição; eles devem ser fornecidos pelo usuário na aplicação. A aplicação não precisa do conversor instalado para consultar os decks já convertidos.
