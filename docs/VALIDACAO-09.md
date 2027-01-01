# PDF 0.9.0 para Mac

A compilação 9 corresponde à [revisão b365874](https://github.com/vibracall-beep/PDF-/tree/b3658747cd2efe6dc4616df58666c196f55b6812). Ela mantém as 73 ferramentas e o leitor da [compilação 8](VALIDACAO-08.md). O pacote é nativo para Apple Silicon, com macOS 26 ou posterior.

## Instalação em cada Mac

1. Entre na conta do GitHub que administra as versões do projeto. Abra o rascunho **PDF · pacote para instalação · 53076401816**. Baixe somente `Instalar-PDF-Mac.zip` (1.455.994.246 bytes). Os demais arquivos guardam as evidências e os materiais para recuperação.
2. Feche o aplicativo PDF e reserve 15 GB livres além do download. Antes de extrair, compare o SHA-256 do ZIP com o valor abaixo. Para o local e nome padrão, use o comando indicado no Terminal.
3. Extraia a pasta **PDF-Mac** inteira e mantenha juntos os três arquivos. Abra **Instalar-PDF.command**. O instalador inclui o aplicativo e os componentes de execução. Dispensa Xcode, Homebrew, instalação separada de Python e conta paga de desenvolvedor Apple.
4. Aguarde a conclusão e abra `~/Applications/PDF.app`. Na atualização, preserve a cópia anterior do aplicativo e os originais dos documentos. Repita o procedimento no segundo Mac com o mesmo ZIP.

```bash
/usr/bin/shasum -a 256 "$HOME/Downloads/Instalar-PDF-Mac.zip"
```

**SHA-256 do ZIP**

```text
c1de00506e950f9d5ee77a45dddbfb237118b43b4c36f2924d9dfc2d2d8b9d7d
```

A assinatura é local, ad hoc, sem notarização da Apple. Mantenha as proteções de segurança ligadas. Se o sistema solicitar autorização, confira a origem, o código de integridade e a [orientação da Apple](https://support.apple.com/pt-br/102445). Interrompa diante de alerta de malware, arquivo danificado ou divergência no código.

## O que mudou para quem trabalha com PDFs

- **Desempenho do Mac** mostra os recursos disponíveis, a condição térmica, o modo de economia e os avisos de pressão de memória. É possível priorizar a resposta do Mac, o equilíbrio ou o processamento. A política dimensiona processos e threads no início das tarefas externas. A pesquisa local revê os limites entre grupos de inferência. A amostra de desempenho aceita 100, 500 ou 1.000 páginas ou um PDF escolhido pelo usuário.
- **Busca por assunto** agrupa até 32 entradas no Core ML. Vetores de termos repetidos são processados uma vez por consulta e mantêm a posição original de cada trecho. Se a execução agrupada falhar, o aplicativo tenta o processamento individual. O filtro de contraste pode usar Metal ou CPU. O relatório separa a disponibilidade do dispositivo e a operação efetivamente medida.
- **Tradução** oferece 12 idiomas para seleção com os pacotes já instalados no macOS, além da opção Apple Intelligence. A disponibilidade depende do par escolhido. Por padrão, as duas rotas sinalizam alterações em números, ordem, datas, sinais, moedas, parênteses contábeis e percentuais. A tela permite comparar os trechos originais e traduzidos. A confirmação do layout usa os mesmos blocos e a mesma cópia privada conferida, sem nova tradução. Ao descartar ou mudar de documento a cópia pendente é removida. O controle é uma ajuda à revisão, pois mudanças legítimas de formato podem ser sinalizadas e o sentido de uma frase pode mudar sem alterar os valores.
- **Biblioteca** permite verificar os PDFs do histórico e comparar as trocas antes da sincronização manual entre Macs. A aprovação perde a validade se a origem, o destino ou as configurações mudarem. Em caso de divergência, o aplicativo mostra uma das versões mais recentes de cada ramificação para escolha e mantém o histórico. Se faltar o índice de um acervo preenchido, interrompe a operação. A recuperação automática se limita ao estado inicial vazio conferido.
- **Edição e conversão** ampliam a edição de parágrafos justificados e a preservação de mesclas, cores, alinhamento e estilos em tabelas editáveis. PowerPoint usa caixas de texto editáveis nas páginas giradas. A comparação após reconversão examina ordem das palavras e diferenças de cor a 96 dpi. O documento gerado ainda deve ser revisto, principalmente se houver fontes incorporadas, células complexas ou blocos apertados.
- **OCR e produção** tratam iluminação desigual em uma imagem de trabalho para preservar a aparência da página. A amostra em português conservou os pixels originais e as quatro linhas pesquisáveis. A inspeção de impressão examina as caixas de página, os limites de corte e sangria, os perfis de cor e elementos interativos. A de engenharia identifica referências 3D para revisão em CAD. As verificações de PDF/X e PDF/E não certificam conformidade ISO.

## Auditoria da compilação

A [comparação com a compilação 8](../diagnostics/test_preservacao_09.py) verificou os 73 cartões anteriores, as 72 operações do motor e a presença dos 940 métodos Python de teste da referência. O leitor permanece separado. A [revisão de preservação de dezembro](REVISAO-ESCOPO-08.md), os [pedidos iniciais](REQUISITOS.md), as [dez melhorias](MELHORIAS.md) e as [17 ampliações](AMPLIACOES-2026-10.md) continuam disponíveis. Esses conjuntos se sobrepõem. A contagem de ferramentas preservadas não mede a cobertura de todos os casos de uso.

Somando os quatro conjuntos automatizados, foram **980 testes distintos** aprovados em pelo menos um dos ambientes. As repetições entre sistemas não entram na soma. Os 45 grupos nativos de cada sistema foram apurados à parte.

### Erros encontrados durante os ensaios

- Duas conversões do Excel foram interrompidas quando várias suítes rodavam ao mesmo tempo no ambiente local. A repetição sequencial das 72 integrações passou. Os testes independentes no Mac incluíram planilhas XLS e XLSX.
- A [primeira conversão no Mac](https://github.com/vibracall-beep/PDF-/actions/runs/53073809160) dividiu uma palavra em dois fragmentos ao reconverter DOCX e PPTX, nos dois sistemas. A [correção](https://github.com/vibracall-beep/PDF-/commit/b3658747cd2efe6dc4616df58666c196f55b6812) usa Arial para os trechos corridos em Helvetica nesses formatos. A conferência de cada palavra e do número de ocorrências passou sem afrouxar a comparação.
- O layout traduzido podia perder as edições ao exigir revisão e recusar notas menores de 8 pontos. O teste sintético agora cobre sete tamanhos de 4 a 9 pontos, incluindo acentos, valores e recusa quando o texto não cabe. A auditoria do aplicativo também verifica revisão única da mesma cópia e descarte.
- Uma biblioteca sem referência ativa podia parecer vazia e um histórico divergente podia apresentar um ancestral como atual. Os ensaios cobrem índices ausentes, links simbólicos, substituição durante a gravação, revisão desatualizada e conflitos entre dois acervos independentes.

### Medições e disponibilidade

Três repetições por ambiente, em Apple M1 virtual com documento sintético de 100 páginas. As medidas abaixo são medianas e servem para conferir as rotas usadas. Não estimam a velocidade em outro hardware.

| Verificação | macOS 26.7.3 | macOS 27.0.1 |
|---|---|---|
| Processamento de contraste | Metal nas 3 amostras | Metal nas 3 amostras |
| Core ML com oito temas, sequencial | 0,635 ms | 0,782 ms |
| Core ML com oito temas, em grupos | 0,498 ms | 0,669 ms |
| OCR na primeira página em inglês | Apple Vision, 1,557 s | Tesseract local, 1,986 s |
| Apple Vision isolado | Passou | Indisponível após falha do motor nativo |
| Modelo generativo e pacotes inglês–português | Indisponíveis | Indisponíveis |
| Neural Engine | Indisponível | Indisponível |

A política de processamento foi exercitada em 4.032 combinações simuladas de núcleos, memória, temperatura, pressão, preferência e economia de energia. O teste com Core ML confirmou oito entradas distintas e duas repetições reaproveitadas. Os resultados não demonstram uso do Neural Engine, consumo de energia ou ganho físico em M4 e posteriores. Em **Automatizar → Desempenho do Mac**, use **Medir desempenho** e **Avaliar IA local** para consultar o próprio equipamento.

Cada sistema gerou 37 capturas e 11 relatórios de acessibilidade. Foram inspecionados 3.892 nós no macOS 26 e 3.747 no macOS 27. Todos os identificadores obrigatórios estavam presentes. Houve 109 alertas por sistema em controles de rolagem, janelas e ajustes nativos. No macOS 27, os cinco menus adicionais sinalizados na árvore interna tinham nome no cliente público de acessibilidade. A conferência automática não substitui a navegação humana com VoiceOver.

## O que ainda exige um ambiente diferente

A avaliação em M4 ou superior, o uso do scanner e da câmera de Continuidade, a abertura pelo Finder após download pelo navegador, a geração pela IA da Apple, a tradução com os idiomas instalados, certificados particulares e os serviços de terceiros dependem dos equipamentos, pacotes, identidades ou contas correspondentes. Nenhuma mensagem ou pedido de assinatura foi enviado. Busca, leitura por trechos, exercícios e OCR podem funcionar localmente sem o modelo generativo. A tradução exige ao menos um dos dois mecanismos compatíveis. A auditoria cobre a linha pública de dezembro e os documentos controlados do projeto. Não comprova equivalência integral com aplicativos de outras linhas nem ausência de erros em qualquer PDF.

## Evidências verificáveis

| Etapa | Execução | Resultado |
|---|---|---|
| Diagnóstico independente | [53076401789](https://github.com/vibracall-beep/PDF-/actions/runs/53076401789) | 151 testes aprovados no Linux do GitHub, incluindo a comunicação por soquete que o ambiente de desenvolvimento local bloqueou. |
| Aplicativo no macOS 26 e 27 | [53076401816](https://github.com/vibracall-beep/PDF-/actions/runs/53076401816) | Por sistema, 567 testes do motor, 72 integrações, 189 dos 190 testes de scripts e 45 grupos nativos aprovados. O teste específico de `/dev/full` passou no Linux. O teste de assinatura com identidade temporária passou nos dois Macs virtuais. O ensaio da biblioteca fez 123 verificações em cada sistema. |
| Instalação e atualização | [53076401816](https://github.com/vibracall-beep/PDF-/actions/runs/53076401816) | Instalação inicial, recusa de código de integridade incorreto, atualização transacional, preservação de preferência e execução isolada sem rede e sem dependências do computador de testes. Conferência dos hashes dos 14 arquivos de evidência de execução, interface, OCR, IA e desempenho. |
| Compatibilidade do mesmo arquivo | [53083471851](https://github.com/vibracall-beep/PDF-/actions/runs/53083471851) | O pacote arm64 do macOS 26 foi instalado no macOS 27 sem recompilação. Conferência de 57.078 entradas no manifesto, janela, operações locais, 33 capturas, sete relatórios de acessibilidade e dois arquivos de OCR. O ZIP teve instalação limpa e assinatura local verificadas. |
| Guarda no GitHub | [53087690530](https://github.com/vibracall-beep/PDF-/actions/runs/53087690530) | O arquivo montado novamente no Linux coincidiu com o ZIP testado no macOS 27. Foram conferidos os 77 arquivos do rascunho, incluindo o instalador de download único. |

O código SHA-256 do arquivo interno `PDF-arm64.tar.gz` é `568944b5af2c97bd9d738b0fd707136eb86801c768ae5d046634fdb9a413dcfa`. Para conferir o download use o código do **ZIP** no início desta página. A distribuição permanece em rascunho, acessível às contas autorizadas a administrar as versões.
