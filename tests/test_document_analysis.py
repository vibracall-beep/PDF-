"""Black-box and adversarial tests for a local, source-bound financial review."""
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import fitz
import openpyxl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'engine'))
import document_analysis
from analysis_values import amounts, date_mentions, printed_equation, written_amount
from pdf_engine import MULTI_INPUT, TOOLS, run


class BrazilianValueTests(unittest.TestCase):
    def test_writing_real_centavos_and_scaled_groups(self):
        fixtures = {
            'um real': '1.00', 'um centavo': '0.01', 'zero reais': '0.00', 'cinquenta centavos': '0.50',
            'CEM REAIS E DEZESSEIS CENTAVOS': '100.16',
            'menos quatro mil e cento e três reais e um centavo': '-4103.01',
            'um milhão de reais': '1000000.00',
            'dois bilhões, trezentos e vinte e um milhões, duzentos e vinte e quatro mil, '
            'quatrocentos e cinquenta e seis reais e setenta e oito centavos': '2321224456.78',
        }
        for text, expected in fixtures.items():
            with self.subTest(text=text):
                self.assertEqual(written_amount(text), Decimal(expected))

    def test_no_guess_for_incomplete_or_unsupported_phrases(self):
        for text in ['', 'cem', 'trinta e reais', 'mil mil reais', 'duzentos reais e cem centavos',
                     'cem reais e', 'cento reais', 'vinte dólares', 'um 1 real', 'menos reais', 'dois mil milhões de reais']:
            with self.subTest(text=text):
                self.assertIsNone(written_amount(text))

    def test_currency_signs_and_no_suffix_leaks(self):
        for text, expected in [('R$ 1.234,56', '1234.56'), ('- R$ 10,25', '-10.25'), ('BRL 150', '150'),
                               ('R$ − 2,05', '-2.05'), ('(R$ 34,10)', '-34.10'),
                               ('200,00 C', '200.00'), ('100,50D', '-100.50'), ('(3.500,00)', '-3500.00')]:
            with self.subTest(text=text):
                self.assertEqual([x.value for x in amounts(text)], [Decimal(expected)])
        for invalid in ['01/01/2027', '1.00,12', 'CNPJ 00.000.000/0001-00', '0,33%', '1,90 %',
                        'USD 10,15', '2,000.99', '01.05.2027', '1.000,123', '1.000.000', '2027']:
            with self.subTest(invalid=invalid):
                self.assertEqual(amounts(invalid), [])

    def test_trailing_sign_and_ambiguous_spacing(self):
        self.assertEqual(amounts('100,00-')[0].value, Decimal('-100.00'))
        for line in ['R$ 1 300,00', '1,00 EUR', 'EUR 1,00']:
            self.assertEqual(amounts(line), [])

    def test_printed_equations_accept_only_two_literals_and_one_supported_operator(self):
        for text, expected in [('2 x R$ 30,99 = R$ 61,98', '61.98'), ('10,00 - 1,50 = 8,50', '8.50'),
                               ('Custo: 3,75 + 4,23 = 7,98', '7.98'), ('0,50 × 0,01 = 0,01', '0.01')]:
            self.assertEqual(printed_equation(text), (Decimal(expected), Decimal(expected)))
        for text in ['A1 + B9 = 350', '2 + 3 + 4 = 9', '=SUM(1,2)', 'item 25 + 15 = 40', '2 * 100 USD = 200']:
            self.assertIsNone(printed_equation(text))

    def test_dates_preserve_invalid_calendar_entries(self):
        dates = list(date_mentions('31/02/2026, 1º de março de 2027 e 2028-02-29.'))
        self.assertEqual([item[1] for item in dates], [None, '2027-03-01', '2028-02-29'])


class AnalysisTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.serial = 0

    def source(self, *texts, name=None, protected=False, redact=False, metadata=''):
        self.serial += 1
        path = self.root/(name or f'document-{self.serial}.pdf')
        with fitz.open() as doc:
            for text in texts:
                page = doc.new_page(width=640, height=780)
                if text:
                    page.insert_text((30, 60), text, fontsize=10)
                if redact:
                    page.add_redact_annot(fitz.Rect(22, 42, 470, 70))
            if metadata:
                doc.set_metadata({'subject': metadata})
            if protected:
                doc.save(path, encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw='example-owner', user_pw='reader')
            else:
                doc.save(path)
        return path

    def review(self, *sources, query=''):
        self.serial += 1
        target = self.root/f'report-{self.serial}.json'
        before = [p.read_bytes() for p in sources]
        run('document-analysis', list(sources), target, {'query': query})
        self.assertEqual(before, [p.read_bytes() for p in sources])
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        r = json.loads(target.read_bytes())
        self.assertEqual(r['schema'], 1)
        self.assertTrue(r['review_required'])
        self.assertEqual([d['sha256'] for d in r['documents']], [hashlib.sha256(x).hexdigest() for x in before])
        self.assertEqual([x['id'] for x in r['rows']], list(range(1, len(r['rows'])+1)))
        self.assertNotIn(str(self.root), target.read_text())
        return r

    def selected(self, report, topic, title=None):
        return [item for item in report['rows'] if item['topic'] == topic and (title is None or item['title'] == title)]

    def export(self, files, report, query='', name='conferência.xlsx'):
        path = self.root/name
        run('document-analysis', files, path, dict(format='xlsx', receipt=report['receipt'], query=query))
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        return path

    def tearDown(self):
        self.assertFalse(list(self.root.glob('.pdf-output-*')))

    def test_operation_accepts_multiple_pdfs_with_page_and_line_references(self):
        self.assertIn('document-analysis', TOOLS)
        self.assertIn('document-analysis', MULTI_INPUT)
        a = self.source('Abertura', 'CLÁUSULA PRIMEIRA - Pagamento\nA parte deverá pagar R$ 500,00 até 31/12/2026.')
        b = self.source('CLÁUSULA PRIMEIRA - Pagamento\nA parte deverá pagar R$ 550,00 até 31/12/2026.')
        r = self.review(a, b, query='clausula primeira')
        self.assertEqual([(x['source']['document'], x['source']['page']) for x in self.selected(r, 'search')],
                         [(1, 2), (2, 1)])
        diff, = self.selected(r, 'comparison', 'Cláusula 1')
        self.assertEqual(diff['level'], 'different')
        self.assertIn('550,00', diff['source']['text'])
        self.assertEqual((diff['other']['document'], diff['other']['page'], diff['other']['line']), (1, 2, 2))
        self.assertIn('500,00', diff['other']['text'])
        self.assertTrue(self.selected(r, 'contract', 'Obrigação ou condição a conferir'))
        self.assertEqual(self.selected(r, 'deadline', 'Data')[0]['date'], '2026-12-31')
        self.assertEqual({entry['source']['document'] for entry in self.selected(r, 'summary')}, {1, 2})

    def test_duplicates_missing_and_unchanged_contract_sections(self):
        a = self.source('Cláusula 1 - Igual\nCláusula 2 - Só na base\nArt. 8º. Mesmo\nArt. 8º. Repetido')
        b = self.source('Cláusula 1 - Igual\nCláusula 3 - Só no segundo\nArt. 8º. Mesmo')
        result = self.review(a, b)
        self.assertEqual({x['title']: x['level'] for x in self.selected(result, 'comparison')},
                         {'Cláusula 1': 'matched', 'Cláusula 2': 'review', 'Cláusula 3': 'review', 'Artigo 8': 'review'})

    def test_written_amounts_match_diff_and_unknown(self):
        r = self.review(self.source('R$ 1.234,50 (mil duzentos e trinta e quatro reais e cinquenta centavos)\n'
                                    'R$ 100,01 (cem reais)\nR$ 50,00 (texto ilegível reais)'))
        checks = self.selected(r, 'check', 'Valor por extenso')
        self.assertEqual([x['level'] for x in checks], ['matched', 'different', 'review'])
        self.assertEqual(checks[1]['delta'], '0.01')
        self.assertNotIn('delta', checks[2])

    def test_two_period_income_statement_and_balance_sheet(self):
        source = self.source('DRE 2025 2026\nReceita líquida 1.000,00 2.000,00\n(-) CMV (50,00) (100,00)\n'
                             'Lucro bruto 950,00 1.890,00',
                             'Ativo circulante 500\nAtivo não circulante 200\nTotal do ativo 700\n'
                             'Passivo exigível 440\nPatrimônio líquido 280')
        r = self.review(source)
        checks = self.selected(r, 'check', 'Lucro bruto')
        self.assertEqual([(i['period'], i['delta']) for i in checks], [('2025', '0.00'), ('2026', '-10.00')])
        self.assertEqual([x['delta'] for x in self.selected(r, 'check', 'Ativo total')], ['0.00', '-20.00'])
        self.assertEqual(self.selected(r, 'comparison', 'Receita líquida')[0]['delta'], '1000.00')

    def test_column_mismatch_and_repeated_accounts_are_not_guessed(self):
        a = self.source('DRE 2025 2026\nReceita líquida 1.000,00\nCMV 500,00 600,00\n'
                        'CMV 950,00 1.890,00\nLucro bruto 500,00 1.400,00')
        b = self.source('DRE 2025 2026\nReceita líquida 1.000,00 2.000,00\nCMV 500,00 600,00')
        r = self.review(a, b)
        self.assertEqual(self.selected(r, 'statement', 'Receita líquida')[0]['level'], 'review')
        self.assertFalse(self.selected(r, 'check', 'Lucro bruto'))
        duplicates = [x for x in self.selected(r, 'comparison', 'Custo das vendas') if 'other' in x]
        self.assertEqual([x['level'] for x in duplicates], ['review', 'review'])

    def test_financial_comparison_keeps_the_order_of_files(self):
        a = self.source('DRE 2026\nReceita líquida 200,00')
        b = self.source('DRE 2026\nReceita líquida 199,99')
        for pair, expected in [((a, b), '-0.01'), ((b, a), '0.01')]:
            r = self.review(*pair)
            cell, = self.selected(r, 'comparison', 'Receita líquida')
            self.assertEqual((cell['delta'], cell['source']['document'], cell['other']['document']), (expected, 2, 1))

    def test_running_balance_records_real_signs_and_separate_differences(self):
        r = self.review(self.source('Extrato bancário\nSaldo anterior 1.000,00\n'
                                    '13/02/2026 PIX recebido 125,32 C 1.125,32\n'
                                    '15/02/2026 PIX enviado 25,32 D 1.099,90\n'
                                    '16/02/2026 Tarifa 2,38\nSaldo final 1.097,52'))
        entries = self.selected(r, 'ledger', 'Lançamento')
        self.assertEqual([entry['amount'] for entry in entries], ['125.32', '-25.32', '-2.38'])
        self.assertEqual(entries[2]['level'], 'review')
        self.assertEqual([x['delta'] for x in self.selected(r, 'check')], ['0.00', '-0.10', '0.00'])

    def test_ambiguous_transaction_does_not_produce_false_total(self):
        r = self.review(self.source('Saldo inicial 450,00\n02/12 Transferência 40,00\nSaldo final 490,00'))
        self.assertTrue(self.selected(r, 'ledger', 'Sentido não identificado'))
        self.assertFalse(self.selected(r, 'check'))

    def test_a_total_is_a_hypothesis_from_adjacent_lines_only(self):
        r = self.review(self.source('Amostra A 0,10\nAmostra B 0,20\nTotal 0,30\n'
                                    'Amostra C 0,50\nOutra seção\nAmostra D 0,20\nTotal 1,30'))
        check, = self.selected(r, 'check', 'Soma das linhas')
        self.assertEqual(check['delta'], '0.00')
        self.assertIn('linhas 1 a 2', check['note'])

    def test_unreadable_coverage_dates_and_personal_data(self):
        r = self.review(self.source('', 'Documento CPF 000.000.000-00 e email@example.invalid\n'
                                        'Fim do prazo em 31/02/2027\nEm 15 dias úteis'))
        self.assertEqual(r['documents'][0]['textPages'], 1)
        miss, = self.selected(r, 'coverage')
        self.assertEqual(miss['source']['page'], 1)
        self.assertIn('CPF', self.selected(r, 'sensitive')[0]['title'])
        self.assertIn('E-mail', self.selected(r, 'sensitive')[0]['title'])
        self.assertTrue(self.selected(r, 'deadline', 'Data inválida'))
        self.assertTrue(self.selected(r, 'deadline', 'Possível prazo'))

    def test_spreadsheet_cell_content_is_literal_no_autolinks_or_formulas(self):
        source = self.source('=SUM(1,2) R$ 20,00\nhttps://example.invalid/\n+HYPERLINK("x") R$ 100,00\n'
                             'R$ 9.999.999.999.999.999,99\n@teste R$ 7,10', name='=2+2.pdf')
        r = self.review(source, query='https://example.invalid/')
        path = self.export([source], r, query=r['query'])
        with ZipFile(path) as zipped:
            self.assertFalse(any('externalLinks/' in name for name in zipped.namelist()))
            for name in zipped.namelist():
                if name.startswith('xl/worksheets/') and name.endswith('.xml'):
                    data = zipped.read(name)
                    self.assertNotIn(b'<f>', data)
                    self.assertNotIn(b'<hyperlink', data)
        book = openpyxl.load_workbook(path)
        self.addCleanup(book.close)
        self.assertEqual(book['Fontes']['B10'].value, '=2+2.pdf')
        self.assertEqual(book['Valores']['D2'].value, 20)
        self.assertEqual(book['Valores']['D4'].value, '9999999999999999.99')
        texts = [cell.value for row in book['Valores'].iter_rows() for cell in row if cell.column == 10]
        self.assertIn('=SUM(1,2) R$ 20,00', texts)
        for tab in book:
            for row in tab.iter_rows():
                for cell in row:
                    self.assertNotEqual(cell.data_type, 'f')
                    self.assertIsNone(cell.hyperlink)

    def test_export_refuses_new_order_stale_input_changed_query_and_missing_review(self):
        a = self.source('Pagamento R$ 100,00')
        b = self.source('Pagamento R$ 110,00')
        r = self.review(a, b, query='Pagamento')
        for sequence, options in [([b, a], dict(receipt=r['receipt'], query='Pagamento')),
                                  ([a, b], dict(receipt=r['receipt'], query='Outro')),
                                  ([a, b], {})]:
            with self.assertRaises(ValueError):
                run('document-analysis', sequence, self.root/'bad.xlsx', dict(options, format='xlsx'))
        a.write_bytes(self.source('Pagamento R$ 100,00', metadata='changed').read_bytes())
        with self.assertRaises(ValueError):
            self.export([a, b], r, query='Pagamento')
        self.assertFalse(any(self.root.glob('*.xlsx')))

    def test_duplicate_alias_symlink_and_forbidden_document_are_refused(self):
        a = self.source('Pagamento')
        copy = self.root/'copy.pdf'
        copy.write_bytes(a.read_bytes())
        symlink = self.root/'symlink.pdf'
        symlink.symlink_to(a)
        protected = self.source('Texto legal', protected=True)
        pending = self.source('Dado a ocultar', redact=True)
        for inputs in [[], [a, copy], [symlink], [protected], [pending], [a]*26]:
            with self.subTest(inputs=inputs):
                with self.assertRaises(ValueError):
                    run('document-analysis', inputs, self.root/'bad.json')
                self.assertFalse((self.root/'bad.json').exists())

    def test_rejects_overwrite_unexpected_options_and_limits(self):
        a = self.source('Muita informação R$ 10,00', 'Texto para busca')
        target = self.root/'keep.json'
        target.write_bytes(b'preservar')
        with self.assertRaises(ValueError):
            run('document-analysis', [a], target)
        self.assertEqual(target.read_bytes(), b'preservar')
        for options in [{'format': 'xls'}, {'query': 1}, {'query': 'é'*161}, {'query': None}, {'execute': True}]:
            with self.assertRaises(ValueError):
                run('document-analysis', [a], self.root/'bad.json', options)
        for constant in ('MAX_ROWS', 'MAX_REPORT', 'MAX_TEXT', 'MAX_LINE', 'MAX_PAGES', 'MAX_TOTAL_LINES'):
            with self.subTest(constant=constant), patch.object(document_analysis, constant, 1):
                with self.assertRaises(ValueError):
                    run('document-analysis', [a], self.root/'bad.json')
                self.assertFalse((self.root/'bad.json').exists())

    def test_cross_page_clause_and_reversal_of_negation(self):
        a = self.source('Cláusula décima primeira - Vigência', 'O fornecedor poderá rescindir em 30 dias.')
        b = self.source('Cláusula décima primeira - Vigência', 'O fornecedor não poderá rescindir em 60 dias.')
        candidate, = self.selected(self.review(a, b), 'comparison')
        self.assertEqual(candidate['title'], 'Cláusula 11')
        self.assertEqual((candidate['source']['page'], candidate['other']['page']), (2, 2))
        self.assertIn('negações', candidate['note'])
        self.assertIn('prazos', candidate['note'])

    def test_distinct_explicit_years_across_income_statements(self):
        a = self.source('DRE 2025\nReceita líquida 1.200,00')
        b = self.source('DRE 2026\nReceita líquida 1.205,15')
        report = self.review(a, b)
        row, = self.selected(report, 'comparison')
        self.assertEqual((row['delta'], row['period']), ('5.15', '2026 × 2025'))
        self.assertEqual(row['source']['document'], 2)
        self.assertEqual(row['other']['document'], 1)
        c = self.source('DRE 2025 2025\nReceita líquida 1.200,00 1.205,15')
        self.assertEqual(self.selected(self.review(c), 'statement')[0]['level'], 'review')

    def test_equations_and_transaction_with_conflicting_sign(self):
        r = self.review(self.source('Custo: 3 x 55,50 = 165,50',
                                    'Saldo anterior 1.000,00\n15/02/2026 PIX recebido 1,00 D\nSaldo final 999,00'))
        self.assertEqual(self.selected(r, 'check', 'Equação impressa')[0]['delta'], '-1.00')
        self.assertTrue(self.selected(r, 'ledger', 'Sinal divergente'))
        self.assertFalse(self.selected(r, 'check', 'Saldo de encerramento'))

    def test_preview_versus_changed_source_does_not_publish_partial_xlsx(self):
        a = self.source('Documento 1\nR$ 1.500,00')
        r = self.review(a)
        with patch('xlsxwriter.worksheet.Worksheet.write_string', return_value=-1):
            with self.assertRaises(ValueError):
                self.export([a], r)
        self.assertFalse((self.root/'conferência.xlsx').exists())
        original = a.read_bytes()
        a.unlink()
        a.symlink_to(self.source('Documento 2'))
        with self.assertRaises(ValueError):
            self.export([a], r)
        a.unlink()
        a.write_bytes(original)
        self.assertTrue(self.export([a], r).is_file())

    def test_actual_multicolumn_pdf_keeps_separate_text_columns(self):
        source = self.root/'DRE.pdf'
        with fitz.open() as doc:
            page = doc.new_page()
            for row, entries in enumerate([('DRE', '2025', '2026'), ('Receita líquida', '500,00', '645,00'),
                                           ('CMV', '(100,00)', '(110,00)'), ('Lucro bruto', '400,00', '535,00')]):
                for x, word in zip([32, 310, 430], entries):
                    page.insert_text((x, 30 + row * 25), word)
            doc.save(source)
        r = self.review(source)
        self.assertEqual([item['delta'] for item in self.selected(r, 'check', 'Lucro bruto')], ['0.00', '0.00'])
        self.assertEqual([item['amount'] for item in self.selected(r, 'statement', 'Receita líquida')], ['500.00', '645.00'])

    def test_cli_report_does_not_put_confidential_values_in_logs(self):
        path = self.source('Obrigação reservada R$ 900,00')
        target = self.root/'checked.json'
        command = [sys.executable, str(Path(__file__).resolve().parents[1]/'engine/pdf_engine.py'),
                   'document-analysis', str(path), '--output', str(target)]
        result = subprocess.run(command, env={**os.environ, 'PDF_OPTIONS_STDIN': '1'},
                                input=b'{"query":"reservada"}', capture_output=True, check=True, timeout=60)
        self.assertNotIn(b'reservada', result.stdout + result.stderr)
        self.assertNotIn(b'900,00', result.stdout + result.stderr)
        self.assertTrue(json.loads(result.stdout)['ok'])
        self.assertEqual(json.loads(target.read_bytes())['query'], 'reservada')


if __name__ == '__main__':
    unittest.main()
