# PDF 0.8.0 para Mac

A compilação 8 corresponde à [revisão 01f6d40](https://github.com/vibracall-beep/PDF-/tree/01f6d40578ebb3da4d29609263839e14465c6b55). A base para comparação é a revisão de dezembro `18e8e5c`. A [comparação do catálogo](REVISAO-ESCOPO-08.md) preservou os 71 cartões anteriores, o leitor, 68 operações do motor, 22 tipos de etapa de automação, oito comandos alternativos e os 887 testes de referência. O catálogo agora tem **73 cartões mais o leitor** e o motor tem 72 operações. Os [pedidos originais](REQUISITOS.md), as [dez melhorias](MELHORIAS.md) e as [17 ampliações](AMPLIACOES-2026-10.md) continuam registrados.

## Instalação em um Mac Apple Silicon

O arquivo `Instalar-PDF-Mac.zip` fica no rascunho de distribuição reservado às contas autorizadas a gerir as versões do repositório. Tem 1.455.745.331 bytes. Basta esse ZIP. O aplicativo inclui os componentes de execução e requer macOS 26 ou posterior. Dispensa Xcode, Homebrew, Python pré-instalado e assinatura paga de desenvolvedor. A assinatura é local, ad hoc, sem notarização Apple.

1. Feche o PDF se estiver aberto. Reserve cerca de 15 GB livres além do download para a extração, a cópia de trabalho e a instalação. O instalador verifica o espaço novamente antes de extrair o pacote interno.
2. Confira o SHA-256 do arquivo ainda compactado. Se o nome e o local forem os padrões, use o comando abaixo no Terminal.
3. Extraia a pasta inteira e abra `PDF-Mac/Instalar-PDF.command`. Também é possível digitar `/bin/bash` seguido de um espaço no Terminal, arrastar o comando extraído para essa janela e pressionar Return. Aguarde o fim das verificações.
4. Abra `PDF.app` em Aplicativos na pasta pessoal. Em caso de atualização bem-sucedida, a instalação anterior é mantida com o nome `PDF.previous.<identificador>.app`. Guarde a cópia anterior e os documentos originais.

```bash
/usr/bin/shasum -a 256 "$HOME/Downloads/Instalar-PDF-Mac.zip"
```

**SHA-256 do ZIP externo**

```text
ded56084a37eb12b921ca7467f6566c20384b33491f39655028a40fd8be3407e
```

Mantenha as proteções do macOS ativas. O sistema pode solicitar autorização de abertura em cada Mac. Confira a origem e o hash antes de autorizar qualquer abertura. Interrompa se houver aviso de malware ou dano, divergência de integridade ou dúvida sobre a origem. Consulte a [orientação da Apple](https://support.apple.com/pt-br/102445).

## Como foi feita a verificação

| Etapa | Evidência | Resultado |
|---|---|---|
| Diagnósticos independentes | [53046272991](https://github.com/vibracall-beep/PDF-/actions/runs/53046272991) | 144 aprovações no Linux do GitHub, incluindo comunicação por soquete local. O ambiente de desenvolvimento bloqueou esse teste por permissão. |
| Motor e integrações | [53046272963](https://github.com/vibracall-beep/PDF-/actions/runs/53046272963) | 544 testes do motor e 65 integrações em cada sistema. O teste de assinatura do Security.framework usou uma identidade temporária em memória. |
| Instalação | Mesma execução nativa | Em cada sistema passaram 186 de 187 testes de scripts. O caso específico de `/dev/full` passou no Linux. Houve ainda testes no Mac com volume cheio, isolamento sem rede, instalação limpa, atualização transacional, recusa de checksum incorreto e preservação de uma preferência de controle. |
| Interface | Mesma execução nativa | 45 grupos nativos por sistema. Os 14 arquivos de evidências foram conferidos pelo hash fornecido pelo GitHub. Cada sistema gerou 35 capturas e nove relatórios de acessibilidade, incluindo as telas novas em um arquivo separado. |
| Mesmo binário entre sistemas | [53053789882](https://github.com/vibracall-beep/PDF-/actions/runs/53053789882) | O pacote criado no macOS 26 foi instalado no macOS 27 sem recompilação. Foram verificados o manifesto, a abertura de janela, o processamento isolado e a interface do aplicativo instalado. A instalação do ZIP em pasta limpa e a assinatura local do aplicativo resultante foram verificadas no macOS 27. |
| Conferência da distribuição | [53060852272](https://github.com/vibracall-beep/PDF-/actions/runs/53060852272) | O ZIP recriado em Linux coincidiu com o testado no macOS 27. Foram conferidos os 77 arquivos do rascunho. Os demais arquivos permitem auditoria e recuperação. |

A [primeira execução da distribuição](https://github.com/vibracall-beep/PDF-/actions/runs/53058243193) foi interrompida durante a espera por um Mac. Após os testes nos dois sistemas, o GitHub recusou a gravação de metadados. Uma espera posterior por um Mac também expirou. A nova tentativa concluiu os dois testes em macOS. A revisão de distribuição passou nos [147 diagnósticos](https://github.com/vibracall-beep/PDF-/actions/runs/53060852238), incluindo três casos adicionais sobre a vinculação do rascunho e o tratamento de falhas. O rascunho aponta para [37cd02b](https://github.com/vibracall-beep/PDF-/tree/37cd02b323f5f9e0daca3fc87a79bd44978a5c33). O controle comparou as árvores Git e aceitou apenas diferenças nos arquivos de distribuição e diagnóstico. O aplicativo, o comando de instalação e o ZIP continuam vinculados à mesma revisão de origem e aos mesmos testes. Os acionamentos de uso único foram retirados após a conferência dos arquivos. A execução manual permanece disponível.

O SHA-256 do arquivo **interno** `PDF-arm64.tar.gz` é `f4a960e688141dbe768cc66de6588aa8862d012f0db0979e8b58d987ecf16718`. Use o valor do ZIP externo para a conferência do download. O teste da atualização utilizou reinstalação controlada da mesma compilação. A migração de todas as configurações pessoais de versões passadas e a abertura no Finder sob quarentena de um download real permanecem sem comprovação.

## Correções verificadas

- A comparação das primeiras capturas revelou que o cliente de acessibilidade encontrava três seletores da Biblioteca sem nome. O cliente do macOS agora confirma os identificadores e os nomes **Filtro inteligente**, **Coleção** e **Etiqueta**, além dos botões **Criar PDF** e **Analisar**. Foram examinados 3599 nós de acessibilidade no macOS 26 e 3482 no 27. A barra do leitor adapta o tamanho dos controles à largura disponível e permite rolagem nas janelas menores.
- A amostra de revisão de OCR em português usava configuração em inglês. Após a correção, as nove palavras acentuadas escolhidas foram encontradas em ambos os sistemas. O instalador passou a testar o reconhecimento de todas as palavras de outra imagem com duas fontes já incluídas, dispensando o arquivo Arial do Mac.
- A criação de PDF em branco, as propriedades, a privacidade, as operações por lote e o arquivamento foram testados com documentos controlados. A cópia visual preserva inclusive os dados visíveis e perde a camada de texto, os campos interativos, a estrutura de acessibilidade e a validade de assinaturas. Para remover dados visíveis, use **Ocultar PDF** e confira o resultado.

## Como interpretar os testes

As repetições de uma mesma operação durante a instalação, atualização e validação cruzada exercitam contextos diferentes. As contagens da tabela têm sobreposição e devem ser lidas separadamente. A comparação com o catálogo da versão anterior identifica funções preservadas e a execução das amostras confirma o comportamento nesses casos. Outros documentos podem apresentar falhas.

## Limites que permanecem

- **Hardware.** Os testes usaram Apple M1 virtual, macOS 26.7.3 e 27.0.1. A amostra de desempenho de 100 páginas registrou GPU virtual e inferência Core ML. O Neural Engine estava indisponível. Desempenho em M4 ou superior, consumo de energia, scanner, câmera de continuidade, uso humano com VoiceOver e máquinas com outras versões do sistema exigem verificações próprias.
- **Idioma e IA.** O Apple Vision passou no macOS 26 e falhou no 27 virtual. As três medições de OCR no 27 usaram Tesseract local. A busca, a recuperação de trechos, os resumos por seleção de passagens e os exercícios de completar frases têm caminho local. O classificador Core ML em português usa categorias limitadas. O modelo generativo da Apple estava indisponível nos dois ambientes. A geração livre e a tradução dependem desse modelo e do idioma.
- **Documentos e serviços.** A edição do conteúdo original depende da estrutura do PDF e das fontes. Conversões complexas podem alterar a diagramação. A conferência automática de PDF/A e PDF/UA vale para o perfil e arquivo avaliados. PDF/X-3 e PDF/E-1 têm verificações específicas com alcance limitado. Certificados particulares e envios por serviços externos não foram usados. Os resultados se referem à base de dezembro. A equivalência integral com outras linhas de produto requer auditoria própria.
