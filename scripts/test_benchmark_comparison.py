import copy
import json
from pathlib import Path
import tempfile
import unittest
from compare_benchmarks import compare


class BenchmarkComparisonTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.report = dict(schemaVersion=1, sourceSHA256='1' * 64, sourceBytes=100, pageCount=5,
                           processor='Apple M4', architecture='arm64', operatingSystem='Test OS',
                           activeProcessorCount=10, physicalMemoryBytes=16 * 1024**3,
                           graphicsDevice='Test GPU', virtualization='not established', fixture=None,
                           repetitions=3, methodology='same input warmed once',
                           metrics=[dict(id='open', detail='Abrir e resolver primeira e última página.', samplesMilliseconds=[10, 12, 14], error=None)])

    def tearDown(self):
        self.temporary.cleanup()

    def run_comparison(self, after):
        a, b = self.root / 'a.json', self.root / 'b.json'
        a.write_text(json.dumps(self.report)); b.write_text(json.dumps(after))
        return compare(a, b)

    def test_rejects_hardware_and_source_changes(self):
        for key, value in [('processor', 'Apple M5'), ('sourceSHA256', '2' * 64), ('repetitions', 2), ('methodology', 'cold')]:
            after = copy.deepcopy(self.report); after[key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.run_comparison(after)

    def test_compares_actual_medians_and_retains_samples(self):
        after = copy.deepcopy(self.report); after['metrics'][0]['samplesMilliseconds'] = [6, 7, 5]
        result = self.run_comparison(after)
        self.assertEqual(result['results'][0]['change_percent'], -50)
        self.assertEqual(result['results'][0]['baseline_samples_ms'], [10, 12, 14])
        self.assertNotEqual(result['baseline_report_sha256'], result['candidate_report_sha256'])

    def test_zero_negative_nonfinite_missing_and_boolean_samples_fail(self):
        for samples in ([0, 1, 2], [True, 1, 2], [float('nan'), 1, 2], [-1, 1, 2], [1, 2]):
            after = copy.deepcopy(self.report); after['metrics'][0]['samplesMilliseconds'] = samples
            with self.subTest(samples=samples), self.assertRaises(ValueError):
                self.run_comparison(after)

    def test_failed_or_duplicate_operations_are_not_speedups(self):
        after = copy.deepcopy(self.report); after['metrics'][0]['error'] = 'Failed'
        with self.assertRaises(ValueError): self.run_comparison(after)
        after = copy.deepcopy(self.report); after['metrics'].append(copy.deepcopy(after['metrics'][0]))
        with self.assertRaises(ValueError): self.run_comparison(after)

    def test_operation_scope_change_is_not_a_speedup(self):
        after = copy.deepcopy(self.report)
        after['metrics'][0]['detail'] = 'Abrir somente o cabeçalho sem resolver páginas.'
        with self.assertRaisesRegex(ValueError, 'alcance'): self.run_comparison(after)
        del after['metrics'][0]['detail']
        with self.assertRaises(ValueError): self.run_comparison(after)

    def test_thermal_and_power_conditions_must_match_and_remain_stable(self):
        self.report.update(thermalLevelAtStart=0, thermalLevelAtEnd=0,
                           lowPowerMode=False, lowPowerModeAtStart=False, lowPowerModeAtEnd=False)
        for change in [dict(thermalLevelAtStart=1, thermalLevelAtEnd=1),
                       dict(thermalLevelAtEnd=1), dict(lowPowerModeAtEnd=True),
                       dict(lowPowerMode=True, lowPowerModeAtStart=True, lowPowerModeAtEnd=True)]:
            after = copy.deepcopy(self.report); after.update(change)
            with self.subTest(change=change), self.assertRaises(ValueError): self.run_comparison(after)
        self.assertEqual(len(self.run_comparison(copy.deepcopy(self.report))['results']), 1)

    def test_invalid_or_partial_condition_evidence_is_refused(self):
        for change in [dict(thermalLevelAtStart=0), dict(thermalLevelAtStart=True, thermalLevelAtEnd=True),
                       dict(thermalLevelAtStart=4, thermalLevelAtEnd=4), dict(lowPowerMode='false'),
                       dict(lowPowerModeAtEnd=False), dict(lowPowerModeAtStart=0, lowPowerModeAtEnd=0)]:
            after = copy.deepcopy(self.report); after.update(change)
            with self.subTest(change=change), self.assertRaises(ValueError): self.run_comparison(after)

    def test_user_file_with_omitted_swift_optional_remains_comparable_by_bytes(self):
        self.report.pop('fixture')
        self.report['sourceName'] = 'Um arquivo.pdf'
        after = copy.deepcopy(self.report)
        after['sourceName'] = 'Mesmo arquivo com outro nome.pdf'
        result = self.run_comparison(after)
        self.assertEqual(result['results'][0]['change_percent'], 0)
        self.assertNotIn('Um arquivo.pdf', json.dumps(result))
        for change in (dict(fixture='text-and-vector-v1'), dict(sourceBytes=True), dict(pageCount=0),
                       dict(sourceSHA256='3' * 64), dict(sourceSHA256=None), dict(fixture=[])):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.run_comparison(dict(after, **change))

    def test_memory_policy_must_be_complete_and_stable(self):
        initial = dict(memoryPressure='normal', inferenceBatchSize=16)
        self.report.update(resourcePolicy=initial, resourcePolicyAtStart=initial)
        self.assertEqual(self.run_comparison(copy.deepcopy(self.report))['results'][0]['change_percent'], 0)
        with self.assertRaisesRegex(ValueError, 'mudou'):
            self.run_comparison(dict(self.report, resourcePolicy=dict(memoryPressure='critical', inferenceBatchSize=1)))
        for policy in (dict(memoryPressure='normal'), dict(inferenceBatchSize=32),
                       dict(memoryPressure='elevated', inferenceBatchSize=2),
                       dict(memoryPressure='normal', inferenceBatchSize=True),
                       dict(memoryPressure='normal', inferenceBatchSize=33)):
            with self.subTest(policy=policy), self.assertRaises(ValueError):
                self.run_comparison(dict(self.report, resourcePolicy=policy, resourcePolicyAtStart=policy))

    def test_contrast_comparison_checks_warmup_and_every_context(self):
        metal, cpu = dict(renderer='metal'), dict(renderer='cpu', reason='Memória limitada')
        self.report['metrics'][0].update(id='contrast', detail='Mesma imagem', contrastWarmup=metal,
                                         contrastSamples=[metal] * 3)
        self.assertEqual(self.run_comparison(copy.deepcopy(self.report))['results'][0]['change_percent'], 0)
        for warm, frames in ((cpu, [metal] * 3), (metal, [metal, cpu, metal]), (cpu, [cpu] * 3),
                             (None, [metal] * 3), (metal, [metal] * 2), (dict(renderer='cpu'), [cpu] * 3),
                             (dict(renderer='metal', reason='inconsistente'), [metal] * 3)):
            with self.subTest(warm=warm, frames=frames), self.assertRaises(ValueError):
                after = copy.deepcopy(self.report)
                after['metrics'][0].update(contrastWarmup=warm, contrastSamples=frames)
                self.run_comparison(after)
        self.report['metrics'][0].update(contrastWarmup=cpu, contrastSamples=[cpu] * 3)
        self.assertEqual(self.run_comparison(copy.deepcopy(self.report))['results'][0]['change_percent'], 0)

    def test_large_inputs_require_pagewise_method_and_fixed_block_size(self):
        self.report.update(ioBlockBytes=1_048_576, readerMode='pdfkit')
        for change in (dict(ioBlockBytes=True), dict(ioBlockBytes=2_097_152),
                       dict(readerMode='pagewise'), dict(pageCount=2001), dict(sourceBytes=1_073_741_825)):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, 'leitura'):
                self.run_comparison(dict(self.report, **change))
        old = copy.deepcopy(self.report)
        old.pop('readerMode'); old.pop('ioBlockBytes')
        with self.assertRaisesRegex(ValueError, 'leitura'):
            self.run_comparison(old)
        for change in (dict(pageCount=10000), dict(pageCount=1, sourceBytes=5*1024**3+2032)):
            self.report.update(change, readerMode='pagewise')
            self.assertEqual(self.run_comparison(copy.deepcopy(self.report))['results'][0]['change_percent'],0)

    def test_metal4_probe_is_separate_from_support_and_regular_gpu_timing(self):
        self.report['computeEvidence'] = dict(metal4Supported=True, metal4QueueCreated=False)
        self.assertEqual(len(self.run_comparison(copy.deepcopy(self.report))['results']),1)
        for probe in (dict(metal4Supported=False,metal4QueueCreated=True), dict(metal4Supported=True),
                      dict(metal4Supported=1,metal4QueueCreated=False), dict(metal4Supported=True,metal4QueueCreated=True), {}):
            with self.subTest(probe=probe), self.assertRaisesRegex(ValueError,'Metal 4'):
                self.run_comparison(dict(self.report,computeEvidence=probe))

    def test_luminance_profile_must_match_every_recorded_input(self):
        profile = dict(blackPoint=0, whitePoint=255, gain=1, offset=0)
        self.report['contrastSampling'] = dict(algorithm='vImage-gray8-512-p005-p995-v1',
                                               profile=profile, milliseconds=[1,3,2])
        after = copy.deepcopy(self.report)
        after['contrastSampling']['milliseconds']=[1.5,0.5,0.25]
        pair = self.run_comparison(after)['luminance_sampling']
        self.assertEqual((pair['baseline_median_ms'],pair['candidate_median_ms']),(2,0.5))
        for change in (dict(algorithm='unknown'),dict(milliseconds=[1,2]),dict(milliseconds=[1,True,3]),
                       dict(profile=dict(profile,gain=1.3)),dict(profile=dict(profile,whitePoint=256)),
                       dict(profile=dict(profile,offset=float('nan'))), dict(profile=dict(profile,blackPoint=3))):
            bad = copy.deepcopy(self.report)
            bad['contrastSampling'].update(change)
            with self.subTest(change=change), self.assertRaisesRegex(ValueError,'luminosidade'):
                self.run_comparison(bad)
