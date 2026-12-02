import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from condensateops.desk import CondensateDesk


DATA = json.loads((Path(__file__).resolve().parents[1] / 'sample_data' / 'condensate_meter_register.json').read_text(encoding='utf-8'))


class TestFlowFeatureSwitch(TestCase):
    def setUp(self):
        self.dir = TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.desk = CondensateDesk(Path(self.dir.name) / 'flow.sqlite')
        self.desk.publish(DATA['seed'])

    def test_ranking_sheet_carries_recheck_markers(self):
        result = self.desk.lookup(DATA['demand'])
        self.assertIn('flow_calibration', result['profiles'])
        for row in result['result']:
            # 每条交付记录都带复测标记块和现场动作。
            self.assertIn('recheck', row)
            self.assertIn('walk_instructions', row)
            self.assertIn('recheck_meter', row['walk_instructions'])

    def test_future_recheck_is_excluded_but_branch_stays_eligible(self):
        # replacement-a 在查询时刻 20000 有一条 20010 的未来复测。
        row = next(item for item in self.desk.lookup(DATA['demand'])['result']
                   if item['ref'] == 'replacement-a')
        self.assertEqual(row['recheck']['future_samples'], 1)
        self.assertEqual(row['recheck']['eligible_samples'], 4)
        # 时钟越过复测时刻后，该样本才进入校准集。
        later = self.desk.lookup(dict(DATA['demand'], at=20012))
        moved = next(item for item in later['result'] if item['ref'] == 'replacement-a')
        self.assertEqual(moved['recheck']['eligible_samples'], 5)
        self.assertEqual(moved['recheck']['future_samples'], 0)

    def test_insufficient_sample_branch_never_drops_from_candidates(self):
        # 放宽下游门槛，让小样本支路 replacement-c 进入交付，确认它带复测标记而非被校准缺失淘汰。
        widened = json.loads(json.dumps(DATA['seed']))
        for edition in widened['operations']['walksheet_export']:
            edition['group_cap'] = 20
        self.desk.publish(dict(widened, command='widen-cap', expected=1))
        bare_facts = {'query': '回水 漏点 复测 巡检点', 'at': 20000, 'actor': 'operator',
                      'scope': 'desk', 'limit': 20, 'facts': {}}
        result = self.desk.lookup(bare_facts)
        small = next(item for item in result['result'] if item['ref'] == 'replacement-c')
        self.assertTrue(small['recheck']['recheck_required'])
        self.assertEqual(small['recheck']['reason'], 'insufficient_branch_samples')
        self.assertEqual(small['flow_baseline']['calibration'], 'park_baseline')

    def test_caliber_stays_consistent_across_restore_switch(self):
        before = self.desk.lookup(DATA['demand'])
        self.desk.publish(DATA['change'])
        degraded = self.desk.lookup(DATA['degraded'])
        self.desk.publish(DATA['restore'])
        after = self.desk.lookup(DATA['recheck'])
        # 回滚后同一支路的校准口径必须与切换前一致（同 profile、同校准结果）。
        self.assertEqual(before['profiles']['flow_calibration'], after['profiles']['flow_calibration'])
        for ref in ('replacement-a', 'replacement-b'):
            first = next(item for item in before['result'] if item['ref'] == ref)
            again = next(item for item in after['result'] if item['ref'] == ref)
            self.assertEqual(first['flow_baseline'], again['flow_baseline'])
            self.assertEqual(first['calibrated_flow'], again['calibrated_flow'])
        # 变更版本中 flow_calibration 未被改动，摘要保持稳定（口径不随其他模块换版漂移）。
        self.assertEqual(degraded['profiles']['flow_calibration']['version'],
                         before['profiles']['flow_calibration']['version'])
