"""All additional reports must belong to the reviewed application and its exact attempt."""
import unittest
from pathlib import Path
from test_deliver_binary import MemoryGitHub
import deliver_binary as gate


class ManagerEvidence(unittest.TestCase):
    def setUp(self):
        self.api = MemoryGitHub()
        self.origin = gate.collect_origins(self.api, '123', self.api.commit, self.api.sha, '456', self.api.control)
        self.extra = []
        for job, runner in zip(gate.SOURCE_JOBS, gate.evidence.RUNNERS):
            self.origin['sourceJobs'][job]['steps'].extend(
                dict(name=name,status='completed',conclusion='success') for name in gate.MANAGER_STEPS)
            for prefix in gate.MANAGER_REPORTS:
                self.extra.append(self.api.add_artifact(123, prefix+runner,b'paired original'))

    def test_complete_both_platforms_and_exact_workflow_labels(self):
        self.assertEqual(gate.graphical_evidence(self.api,self.origin),self.extra)
        current=(Path(__file__).resolve().parents[1]/gate.SOURCE_WORKFLOW).read_text()
        for name in gate.MANAGER_STEPS:
            self.assertEqual(current.count('- name: ' + name + '\n'),1)
        for prefix in gate.MANAGER_REPORTS:
            self.assertIn('name: ' + prefix + '$' + '{{ matrix.runner }}',current)

    def test_rejects_mismatched_missing_repeated_expired_and_reused_artifacts(self):
        for item in self.extra:
            for field, value in [('id',self.origin['binary']['id']),('expired',True),('digest',''),
                                 ('name','different'),('created_at','2026-10-24T09:30:00Z'),
                                 ('workflow_run',dict(item['workflow_run'],head_sha='c'*40))]:
                original = item[field]
                item[field] = value
                with self.subTest(name=item['name'], field=field),self.assertRaises(ValueError):
                    gate.graphical_evidence(self.api,self.origin)
                item[field] = original

    def test_no_skipped_or_failed_step_can_approve_either_platform(self):
        for job in self.origin['sourceJobs'].values():
            for step in job['steps']:
                if step['name'] not in gate.MANAGER_STEPS: continue
                for failure in ('skipped','failure','cancelled'):
                    step['conclusion']=failure
                    with self.subTest(step=step['name'],failure=failure),self.assertRaises(ValueError):
                        gate.graphical_evidence(self.api,self.origin)
                step['conclusion']='success'
