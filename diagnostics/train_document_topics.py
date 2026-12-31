"""Offline training and reproducible model export. Never runs on an end user's files.

Development dependencies: numpy, scikit-learn 1.8, coremltools 9.0.
Use a single BLAS thread. The training vocabulary and all examples below are
original, synthetic and deliberately limited to Portuguese document retrieval.
"""
from __future__ import annotations
import hashlib, json, math, random, re, unicodedata
from pathlib import Path
import numpy as np
from sklearn.neural_network import MLPClassifier
from coremltools.models import datatypes
from coremltools.models.neural_network import NeuralNetworkBuilder
from coremltools.proto import Model_pb2

ROOT = Path(__file__).resolve().parents[1]
CLASSES = {
    'Contrato': ['contrato cláusula condições aditivo objeto acordo','contratante contratada prestação serviços fornecimento contratual',
                 'rescisão vigência prazo prorrogação renovação distrato','obrigações multa descumprimento partes foro inadimplemento'],
    'Ata': ['ata assembleia reunião sessão conselho ordinária','acionistas diretoria presentes presidente secretário participantes',
            'quórum votação deliberaram aprovação voto deliberações','pauta ordem trabalhos convocação encerramento extraordinária'],
    'Cobrança': ['boleto fatura cobrança duplicata parcelas parcela','vencimento pagar pagamento atraso juros vencida',
                 'beneficiário pagador cedente sacado recebedor emissor','código barras digitável banco agência linha'],
    'Balanço': ['balanço patrimonial ativo passivo patrimônio circulante','demonstração contábil resultado exercício receita despesas',
                'lucro caixa líquido provisões estoques dívidas','prejuízo saldos capital patrimônio contas imobilizado'],
    'Nota fiscal': ['nota fiscal nfe danfe emissão emitente','icms imposto tributos alíquota base tributação',
                    'mercadorias produtos quantidade destinatário frete unitário','cfop chave acesso série protocolo autorização'],
    'Procuração': ['procuração mandato instrumento mandato outorga cartório','outorgante outorgado mandatário procurador representante representado',
                   'poderes representar nomear substabelecer representar autoriza','assinar reconhecer firma lavrado tabelião comparecer'],
    'Laudo técnico': ['laudo vistoria inspeção avaliação parecer perícia','técnico responsável engenheiro profissional projeto engenharia',
                       'medições equipamentos condições ensaio materiais método','conclusão recomendações relatório conformidade defeitos resultados'],
    'Folha de pagamento': ['folha pagamento contracheque holerite remuneração recibo','empregado empregador funcionário matrícula admissão cargo',
                           'salário proventos descontos férias horas adicionais','inss fgts irrf contribuição previdência benefícios']
}
# Hand-written phrases and mutations, never included in fitting.
CASES = [
    ['Contrato','O que consta na cláusula de rescisão do contrato?'],
    ['Contrato','Há multa por descumprimento das obrigações da contratada?'],
    ['Contrato','Qual a vigência da prestação de serviços?'],
    ['Ata','A assembleia deliberou a pauta com quórum suficiente?'],
    ['Ata','O conselho marcou reunião extraordinária.'],
    ['Ata','Em votação, os acionistas presentes deliberaram manter a proposta.'],
    ['Cobrança','Quando será o vencimento do boleto?'],
    ['Cobrança','Qual o código de barras da fatura?'],
    ['Cobrança','Mostre a linha digitável para pagar a parcela.'],
    ['Balanço','Compare o valor do ativo circulante com o passivo.'],
    ['Balanço','O que a demonstração contábil diz sobre o lucro líquido?'],
    ['Balanço','Qual o saldo de caixa no balanço patrimonial?'],
    ['Nota fiscal','Qual é o ICMS da nota fiscal?'],
    ['Nota fiscal','Protocolo de autorização do DANFE e chave de acesso.'],
    ['Nota fiscal','Qual a alíquota usada nos produtos da NF-e pelo emitente?'],
    ['Procuração','O outorgante conferiu poderes ao procurador?'],
    ['Procuração','O mandato permite substabelecer a terceiros?'],
    ['Procuração','O instrumento nomeia o outorgado para representar a sociedade.'],
    ['Laudo técnico','Quais as recomendações do laudo de inspeção?'],
    ['Laudo técnico','Como o engenheiro responsável fez as medições?'],
    ['Laudo técnico','O ensaio dos materiais respeitou o projeto de engenharia?'],
    ['Folha de pagamento','Quais foram os descontos de INSS e FGTS?'],
    ['Folha de pagamento','Quais proventos compõem o salário do empregado?'],
    ['Folha de pagamento','Consulte as horas do funcionário no holerite.']
]
NEGATIVES = ['Qual é o objetivo?', 'Um passeio pelo parque.', 'Bom dia!', 'carro e combustível', 'Contrato', 'Um técnico', 'Saldo', 'Data de pagamento', 'A comissão se reuniu ontem.', 'Índice de precipitação regional em janeiro.']

def tokens(text):
    normal = unicodedata.normalize('NFKD',text.lower()).encode('ascii','ignore').decode()
    return set(re.findall('[a-z0-9]+',normal))
VOCAB = sorted(tokens(' '.join(v for parts in CLASSES.values() for v in parts)))
def vector(text):
    words = tokens(text)
    return np.array([float(t in words) for t in VOCAB],dtype=np.float32)
def train():
    randomizer = random.Random(20261231)
    features,targets = [],[]
    for label,groups in enumerate(CLASSES.values()):
        sections = [sorted(tokens(g)) for g in groups]
        for _ in range(600):
            words = [randomizer.choice(g) for g in randomizer.sample(sections,randomizer.randint(2,4))]
            if randomizer.random() < 0.55:
                words += randomizer.sample(sorted(set(sum(sections,[]))),randomizer.randint(1,4))
            if randomizer.random() < 0.4: words.append(randomizer.choice(VOCAB))
            features.append(vector(' '.join(words)));targets.append(label)
    model=MLPClassifier(hidden_layer_sizes=(24,),activation='relu',solver='adam',
                        learning_rate_init=.007,max_iter=180,random_state=8,batch_size=128)
    model.fit(np.stack(features),np.array(targets))
    builder=NeuralNetworkBuilder([('terms',datatypes.Array(len(VOCAB)))],
                     [('embedding',datatypes.Array(24)),('probabilities',datatypes.Array(len(CLASSES)))])
    for n,(before,after) in enumerate([('terms','hidden'),('embedding','logits')]):
        weights=model.coefs_[n].T.copy()
        builder.add_inner_product('dense'+str(n),weights,model.intercepts_[n],weights.shape[1],weights.shape[0],True,before,after)
        if n==0:builder.add_activation('relu','RELU','hidden','embedding')
    builder.add_softmax('probability','logits','probabilities')
    spec=builder.spec
    spec.description.metadata.shortDescription='Classificação e vetor temático local para reordenar documentos em português'
    spec.description.metadata.versionString='1'
    meta=spec.description.metadata.userDefined
    meta['terms']=' '.join(VOCAB)
    meta['topics']='|'.join(CLASSES)
    raw=spec.SerializeToString(deterministic=True)
    # Read the actual serialized network and compare every reference score on
    # separate phrases. Native Core ML inference is exercised by SemanticAudit.
    parsed=Model_pb2.Model.FromString(raw)
    network=parsed.neuralNetwork.layers
    assert [v.WhichOneof('layer') for v in network]==['innerProduct','activation','innerProduct','softmax']
    assert network[1].activation.WhichOneof('NonlinearityType')=='ReLU'
    def predict(text):
        x=vector(text)
        if sum(x)<2:return None
        value=x.astype(float)
        for n in (0,2):
            layer=network[n].innerProduct
            value=np.array(layer.weights.floatValue).reshape(layer.outputChannels,layer.inputChannels)@value+np.array(layer.bias.floatValue)
            if n==0:value=np.maximum(value,0)
        exp=np.exp(value-value.max());probs=exp/exp.sum()
        assert np.max(np.abs(model.predict_proba(x[None,:])[0]-probs))<.00001
        return list(CLASSES)[probs.argmax()] if probs.max()>=0.7 else None
    results=[(label,predict(text)) for label,text in CASES]
    hits=sum(a==b for a,b in results)
    refusals=sum(predict(text) is None for text in NEGATIVES)
    assert hits>=22 and refusals==len(NEGATIVES),(hits,refusals,results)
    report=dict(training_rows=len(targets),synthetic=True,test_phrases=len(CASES),correct=hits,
                rejected_outside_sample=refusals,negative_phrases=len(NEGATIVES),vocabulary=len(VOCAB),
                topics=list(CLASSES),embedding_size=24,sha256=hashlib.sha256(raw).hexdigest(),
                scope='Testes sintéticos de ordenação em português. O modelo não comprova o conteúdo de um documento.')
    print(json.dumps(report,ensure_ascii=False))
    (ROOT/'engine/models/DocumentTopic.mlmodel').write_bytes(raw)
    (ROOT/'engine/models/DocumentTopic.json').write_text(json.dumps(report,indent=2,ensure_ascii=False)+'\n')
if __name__=='__main__':train()
