#!/usr/bin/env python3
"""Compare measured benchmark reports only when the experiment is comparable.

This does not drive or certify competitor applications. It compares reports
produced with the same machine, input bytes and measurement methodology.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import math
from pathlib import Path
import re
from statistics import median


def load(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 8 * 1024**2:
        raise ValueError('O relatório precisa ser um arquivo regular de até 8 MiB.')
    raw = path.read_bytes()
    value = json.loads(raw)
    if not isinstance(value, dict) or type(value.get('schemaVersion')) is not int or value['schemaVersion'] != 1:
        raise ValueError('Formato de benchmark incompatível.')
    if not isinstance(value.get('sourceSHA256'), str) or not re.fullmatch(r'[a-f0-9]{64}', value['sourceSHA256']):
        raise ValueError('O benchmark não identifica os bytes da origem.')
    # Swift's synthesized encoder omits nil optionals on user-supplied PDFs.
    # Keep the SHA, page count, input byte size and hardware checks mandatory.
    if 'fixture' not in value and isinstance(value.get('sourceName'), str) and value['sourceName'].strip():
        value['fixture'] = None
    if value.get('fixture') is not None and (not isinstance(value['fixture'], str) or not value['fixture'].strip()):
        raise ValueError('A identificação da amostra de medição é inválida.')
    for key in ('sourceBytes', 'pageCount', 'activeProcessorCount', 'physicalMemoryBytes'):
        if type(value.get(key)) is not int or value[key] <= 0:
            raise ValueError('O tamanho da amostra ou a capacidade informada é inválida.')
    if 'resourcePolicyAtStart' in value and value.get('resourcePolicy') != value['resourcePolicyAtStart']:
        raise ValueError('A política de recursos mudou durante a execução.')
    for key in ('resourcePolicyAtStart', 'resourcePolicy'):
        if key not in value:
            continue
        policy = value[key]
        if not isinstance(policy, dict):
            raise ValueError('Política de recursos inválida.')
        if ('memoryPressure' in policy) != ('inferenceBatchSize' in policy):
            raise ValueError('O registro de pressão de memória está incompleto.')
        if 'memoryPressure' in policy:
            if (policy['memoryPressure'] not in ('unobserved', 'normal', 'warning', 'critical')
                    or type(policy['inferenceBatchSize']) is not int or not 1 <= policy['inferenceBatchSize'] <= 32):
                raise ValueError('A pressão de memória ou o tamanho de lote é inválido.')
    repetitions = value.get('repetitions')
    if type(repetitions) is not int or not 2 <= repetitions <= 100:
        raise ValueError('Exija ao menos duas medições, sem contar aquecimento.')
    if 'readerMode' in value or 'ioBlockBytes' in value:
        expected_mode = 'pagewise' if value['sourceBytes'] > 1_073_741_824 or value['pageCount'] > 2000 else 'pdfkit'
        if (value.get('readerMode') != expected_mode or type(value.get('ioBlockBytes')) is not int
                or value.get('ioBlockBytes') != 1_048_576):
            raise ValueError('Método de leitura ou tamanho do bloco incompatível com a amostra.')
    evidence = value.get('computeEvidence', {})
    if not isinstance(evidence, dict):
        raise ValueError('O registro de processamento não é um objeto.')
    if 'metal4Supported' in evidence or 'metal4QueueCreated' in evidence:
        supports = evidence.get('metal4Supported')
        queue = evidence.get('metal4QueueCreated')
        if type(supports) is not bool or type(queue) is not bool or (queue and not supports):
            raise ValueError('Evidência inconsistente de compatibilidade com Metal 4.')
    if 'contrastSampling' in value:
        sampling = value['contrastSampling']
        if not isinstance(sampling, dict) or sampling.get('algorithm') != 'vImage-gray8-512-p005-p995-v1':
            raise ValueError('Método de luminosidade desconhecido.')
        profile = sampling.get('profile')
        times = sampling.get('milliseconds')
        if (not isinstance(profile, dict) or type(profile.get('blackPoint')) is not int
                or type(profile.get('whitePoint')) is not int
                or not 0 <= profile['blackPoint'] <= profile['whitePoint'] <= 255
                or type(profile.get('gain')) not in (float, int) or not 1 <= profile['gain'] <= 1.65
                or type(profile.get('offset')) not in (float, int) or not 0 <= profile['offset'] <= 0.09
                or not isinstance(times, list) or len(times) != repetitions
                or any(type(t) not in (float, int) or not math.isfinite(t) or t <= 0 for t in times)):
            raise ValueError('Amostra de luminosidade incompleta ou inválida.')
        span = profile['whitePoint'] - profile['blackPoint']
        gain = 1 if span < 12 else min(1.65, max(1, 188 / span))
        offset = 0 if span < 12 else min(0.09, max(0, (220 - profile['whitePoint']) / 800))
        if not math.isclose(gain, profile['gain']) or not math.isclose(offset, profile['offset']):
            raise ValueError('Os parâmetros de luminosidade não correspondem aos quantis registrados.')
    metrics = value.get('metrics')
    if not isinstance(metrics, list) or not metrics:
        raise ValueError('Não há medições.')
    identifiers = set()
    for key in ('thermalLevelAtStart', 'thermalLevelAtEnd'):
        if key in value and (type(value[key]) is not int or not 0 <= value[key] <= 3):
            raise ValueError('O estado térmico do benchmark é inválido.')
    for key in ('lowPowerMode', 'lowPowerModeAtStart', 'lowPowerModeAtEnd'):
        if key in value and type(value[key]) is not bool:
            raise ValueError('O modo de energia do benchmark é inválido.')
    for start, end in [('thermalLevelAtStart', 'thermalLevelAtEnd'), ('lowPowerModeAtStart', 'lowPowerModeAtEnd')]:
        if (start in value) != (end in value):
            raise ValueError('O benchmark não informa as duas condições de início e fim.')
        if start in value and value[start] != value[end]:
            raise ValueError('As condições de temperatura ou energia mudaram durante o benchmark. Repita em condições estáveis.')
    for metric in metrics:
        if not isinstance(metric, dict) or not isinstance(metric.get('id'), str) or not metric['id'] or metric['id'] in identifiers:
            raise ValueError('Operação ausente ou repetida no relatório.')
        identifiers.add(metric['id'])
        if not isinstance(metric.get('detail'), str) or not metric['detail'].strip():
            raise ValueError('Uma operação não descreve o método e o alcance da medição.')
        if 'contrastSamples' in metric or 'contrastWarmup' in metric:
            frames = metric.get('contrastSamples')
            if metric['id'] != 'contrast' or not isinstance(frames, list) or len(frames) != repetitions:
                raise ValueError('As amostras de contraste estão incompletas.')
            for frame in [metric.get('contrastWarmup'), *frames]:
                if not isinstance(frame, dict) or frame.get('renderer') not in ('metal', 'cpu'):
                    raise ValueError('Contexto de contraste inválido.')
                reason = frame.get('reason')
                if ((frame['renderer'] == 'cpu' and (not isinstance(reason, str) or not reason.strip())) or
                        (frame['renderer'] == 'metal' and reason is not None)):
                    raise ValueError('A justificativa do modo de contraste é inconsistente.')
                if frame != frames[0]:
                    raise ValueError('O modo de contraste mudou durante a execução.')
        samples = metric.get('samplesMilliseconds')
        if metric.get('error') or not isinstance(samples, list) or len(samples) != repetitions or any(type(x) not in (float, int) or not math.isfinite(x) or x <= 0 for x in samples):
            raise ValueError('Uma operação falhou ou não contém amostras positivas completas.')
    return value, hashlib.sha256(raw).hexdigest()


def compare(baseline, candidate):
    first, first_hash = load(baseline)
    second, second_hash = load(candidate)
    required = ('sourceSHA256', 'sourceBytes', 'pageCount', 'processor', 'architecture',
                'operatingSystem', 'activeProcessorCount', 'physicalMemoryBytes',
                'graphicsDevice', 'virtualization', 'fixture', 'repetitions', 'methodology')
    for key in required:
        if key not in first or key not in second or first[key] != second[key]:
            raise ValueError('Comparação recusada: entradas, hardware ou método diferem em ' + key + '.')
    for key in ('readerMode', 'ioBlockBytes'):
        if first.get(key) != second.get(key):
            raise ValueError('Comparação recusada por diferença no método de leitura.')
    for key in ('metal4Supported', 'metal4QueueCreated'):
        if first.get('computeEvidence', {}).get(key) != second.get('computeEvidence', {}).get(key):
            raise ValueError('A disponibilidade registrada de Metal 4 não coincide.')
    luminance = None
    if 'contrastSampling' in first or 'contrastSampling' in second:
        a, b = first.get('contrastSampling', {}), second.get('contrastSampling', {})
        if a.get('algorithm') != b.get('algorithm') or a.get('profile') != b.get('profile'):
            raise ValueError('Os métodos ou perfis de luminosidade não coincidem.')
        luminance = dict(algorithm=a['algorithm'], baseline_median_ms=median(a['milliseconds']),
                         candidate_median_ms=median(b['milliseconds']))
    for key in ('resourcePolicy', 'resourcePolicyAtStart', 'lowPowerMode', 'lowPowerModeAtStart', 'lowPowerModeAtEnd',
                'thermalLevelAtStart', 'thermalLevelAtEnd'):
        if first.get(key) != second.get(key):
            raise ValueError('Comparação recusada: a política de processamento difere em ' + key + '.')
    initial = {item['id']: item for item in first['metrics']}
    if set(initial) != {item['id'] for item in second['metrics']}:
        raise ValueError('As operações medidas são diferentes.')
    results = []
    for current in second['metrics']:
        previous = initial[current['id']]
        if previous['detail'] != current['detail']:
            raise ValueError('Comparação recusada: o método ou alcance da operação ' + current['id'] + ' mudou.')
        if previous.get('contrastSamples') != current.get('contrastSamples'):
            raise ValueError('Os contextos de contraste dos relatórios são diferentes.')
        before, after = median(previous['samplesMilliseconds']), median(current['samplesMilliseconds'])
        different_backend = previous.get('ocrSamples') != current.get('ocrSamples')
        results.append(dict(operation=current['id'], baseline_median_ms=before, candidate_median_ms=after,
                            change_percent=(after / before - 1) * 100,
                            baseline_samples_ms=previous['samplesMilliseconds'], candidate_samples_ms=current['samplesMilliseconds'],
                            backend_evidence_changed=different_backend))
    return dict(schema_version=1, baseline_report_sha256=first_hash, candidate_report_sha256=second_hash,
                source_sha256=first['sourceSHA256'], processor=first['processor'], results=results,
                luminance_sampling=luminance,
                scope='Comparação descritiva de amostras com método por operação e condições registradas equivalentes. A identidade física do Mac não é atestada pelos nomes do processador/GPU; relatórios antigos podem não conter todas as condições de energia. Não comprova significância estatística, qualidade equivalente, consumo de energia ou superioridade de mercado.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline'); parser.add_argument('candidate'); parser.add_argument('--output', required=True)
    args = parser.parse_args()
    report = compare(args.baseline, args.candidate)
    with Path(args.output).open('x', encoding='utf-8') as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
    print('Comparação salva; amostras originais e procedência preservadas.')


if __name__ == '__main__':
    main()
