# PDF 0.8 · Preservação das funções e limites da verificação

A referência desta revisão é a árvore pública `18e8e5c7bc6238842a1e6278f6a1d3402f17a163` da versão 0.7. O [inventário de requisitos](REQUISITOS.md), a [matriz das 71 ferramentas e do leitor](MATRIZ-0.7.md), as [dez melhorias](MELHORIAS.md) e as [17 ampliações](AMPLIACOES-2026-10.md) continuam em vigor. Há sobreposição entre esses conjuntos. Somar suas quantidades duplicaria funções.

## O que a comparação mostrou

A [auditoria de preservação](../diagnostics/test_preservacao_08.py) lê a versão de referência pelo histórico local do Git. Os oito testes passaram na revisão de código de 31 de dezembro de 2026. A contagem compara a árvore pública de origem e a implementação em avaliação. Instalação, desempenho e comportamento visual exigem evidências próprias da compilação correspondente.

| Item | Resultado desta revisão |
|---|---|
| Catálogo e leitor | Permanecem os 71 identificadores anteriores, na mesma ordem relativa e na mesma categoria. O catálogo passou a 73 cartões com **Novo PDF em branco** e **Propriedades e privacidade**. O leitor continua com entrada própria. |
| Acesso às ferramentas | A análise de código conferiu os destinos das 33 rotas específicas anteriores e o vínculo das 38 restantes com o painel de ferramentas e o motor. Conferiu também a abertura dos dois painéis novos. |
| Motor e automação | Permanecem as 68 operações anteriores e seus contratos de entrada e saída. Há quatro operações adicionais para documentos e privacidade. Permanecem os 22 tipos de etapa do editor de fluxos e as 25 ferramentas com predefinições. |
| Compatibilidade com comandos anteriores | Um PDF sintético criado pela função nova passou pelos oito nomes alternativos da API. A sequência cobriu substituição de texto, criação e preenchimento de campo, extração, exclusão e comparação visual. A análise de propriedades encontrou o campo preenchido e identificou a cópia pelo SHA-256. |
| Testes da versão anterior | Permanecem os nomes e módulos dos 887 métodos Python anteriores, distribuídos entre núcleo (510), integração (60), scripts (187) e diagnóstico (130). Esta verificação mede a preservação do inventário. O resultado de execução de cada método deve ser consultado no respectivo relatório. |
| Identidade do aplicativo | O nome, o identificador, o executável, os tipos de arquivo e os serviços do Finder permanecem compatíveis com a referência. O número da compilação aumentou. A versão do pacote coincide com a do motor. |

## O que mudou na prática

- **Novo PDF em branco** permite escolher entre cinco formatos de papel, duas orientações e 1 a 500 páginas. A criação preserva os arquivos já existentes.
- **Propriedades e privacidade** permite conferir dados antes de compartilhar, editar quatro campos e salvar uma cópia. O motor recusa a edição se o documento mudou desde a análise. A [cópia visual](../tests/test_document_properties.py) mantém o que estiver visível, inclusive dados pessoais. Remova esses dados com **Ocultar PDF** antes de compartilhar. A cópia visual perde pesquisa, estrutura de acessibilidade, formulários interativos e validade das assinaturas.
- **Arquivamento** oferece PDF/A-1b, 2b e 3b, inclusive no [editor de fluxos](../Sources/PDF/WorkflowView.swift). Os modelos antigos sem perfil explícito usam 2b. O [motor](../engine/archive_output.py) confere a geometria, a camada de texto e a aprovação do arquivo pelo veraPDF antes de publicar a cópia. Na revisão em Linux, um fluxo em lote de numeração seguido de conversão produziu uma cópia por perfil. A validação independente de cada saída confirmou o perfil e a identidade dos bytes. As palavras e o número pesquisados foram encontrados nas três cópias.
- **Edição de vetores** inclui [polígonos e curvas fechadas](../tests/test_vector_editing.py) com geometria verificável. O motor recusa caminhos ambíguos, sobreposição indevida e áreas insuficientes.
- **Pesquisa local** usa um [modelo temático em português](../engine/models/DocumentTopic.json) como sinal adicional de ordenação. As oito categorias foram avaliadas com exemplos sintéticos. A recuperação de trechos e a conferência das citações continuam separadas da classificação.

- **Leitura sem modelo generativo** permite selecionar trechos para o resumo, localizar passagens relacionadas à pergunta e criar exercícios de completar frases. Cada referência é comparada ao texto original. O aplicativo identifica o modo de leitura. A tradução continua dependendo da disponibilidade do Apple Intelligence e dos idiomas.
- **Assinatura** mantém o uso de arquivo PKCS#12 e oferece também uma identidade local do Acesso às Chaves. O painel exige seleção explícita. A integração compara o certificado antes de pedir a assinatura e verifica a resposta. Não exporta a chave privada e não libera esse modo para fluxos desassistidos.

## Verificações que exigem evidência adicional

| Área | Limite |
|---|---|
| Compatibilidade entre versões | A comparação é específica da referência Git indicada. Uma contagem de funções de outra linha do produto exige o inventário original e a correspondência de cada comportamento. |
| Instalação e atualização | O [instalador de binário](../scripts/install-binary.sh) atende Macs Apple Silicon com macOS 26 ou posterior sem exigir conta paga de desenvolvedor. A assinatura local ad hoc mantém as políticas do sistema. É preciso verificar o mesmo arquivo em ambos os sistemas e conferir o recibo do teste cruzado antes de aprovar a distribuição. |
| Hardware e interface | Os [tempos do processamento local](../Sources/PDF/ComputeEvidence.swift) distinguem inferência e GPU. A disponibilidade do Neural Engine não demonstra sua ocupação física. Uso nos chips de destino, energia, VoiceOver, scanner e câmera de continuidade requerem testes próprios. |
| Documentos heterogêneos | Edição de conteúdo complexo, substituição de fontes, tabelas, OCR e tradução podem alterar a aparência ou exigir revisão. Os testes com documentos controlados não asseguram fidelidade para qualquer arquivo. |
| Padrões profissionais | A verificação de um perfil PDF/A se refere aos bytes examinados. A [triagem de PDF/E-1](../engine/engineering_preflight.py) e as [verificações de PDF/X-3](../engine/print_inspection.py) cobrem itens enumerados. Certificação integral, conferência do conteúdo 3D, prova de cor e revisão humana de acessibilidade permanecem avaliações específicas. |
| Assinaturas e serviços | A [validação de assinaturas](../engine/signature_validation.py) depende dos certificados, das raízes de confiança e das evidências de tempo e revogação. Testes sintéticos não comprovam a confiança pública de uma identidade pessoal ou a entrega efetiva de uma solicitação por um serviço externo. |

## Reprodução

Com o histórico completo do repositório e as dependências de `requirements.txt`, execute na raiz do projeto

```sh
python3 -m unittest discover -s diagnostics -p 'test_preservacao_08.py' -v
```

O teste não acessa a rede. A compilação nativa, as integrações com softwares externos, os testes de instalação e o diagnóstico de compatibilidade entre sistemas são executados separadamente.
