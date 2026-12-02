import json
from pathlib import Path
from unittest import TestCase

from condensateops.schema import WalkInquiry, MeterStop, WalkReview
from condensateops.flow_calibration import service
from condensateops.flow_calibration.contracts import FlowCalibration


DATA = json.loads((Path(__file__).resolve().parents[1] / 'sample_data' / 'condensate_meter_register.json').read_text(encoding='utf-8'))
CLOCK = DATA['demand']['at']
BASE_FACTS = ('planned_liters_h', 'branch_area', 'walk_at', 'priority_tilt')

POLICY = {'ref': 'desk-flow', 'lane': 'desk', 'weight': 0.6, 'starts': 19100,
         'min_branch_samples': 4, 'floor_sigma': 0.5, 'shrinkage_strength': 4.0, 'z_ceiling': 6.0}


def incoming(at=CLOCK, **telemetry_facts):
    request = DATA['demand'] | {'at': at, 'facts': {name: value for name, value in DATA['demand']['facts'].items()
                                                    if name in BASE_FACTS} | telemetry_facts}
    return WalkReview(WalkInquiry.parse(request))


def stop(ref, park, samples, feature=50.0):
    facts = {'location_code': park,
             'feature_view': {'value': feature, 'source': 'native', 'rule': 'desk-policy', 'version': 1}}
    if samples is not None:
        facts['recheck_samples'] = [
            {'major': 2, 'unit': 'liters_h', 'time': item[0], 'value': item[1]} for item in samples]
    return MeterStop(ref, 'candidate-' + ref, park, facts)


def frame_with(*stops, at=CLOCK):
    review = incoming(at=at)
    review.walk_candidates = {entry.ref: entry for entry in stops}
    return review


class TestPatchLifecycle(TestCase):
    def test_reject_duplicate_references(self):
        stored, denied = service.apply_patch([], [POLICY, POLICY], 1)
        self.assertEqual(stored, [])
        self.assertEqual([row['code'] for row in denied], ['duplicate_patch_key'] * 2)

    def test_all_supplied_rows_round_trip(self):
        stored, denied = service.apply_patch([], [POLICY], 1)
        self.assertEqual(denied, [])
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]['min_branch_samples'], 4)

    def test_tombstone_writes_one_record(self):
        stored, _ = service.apply_patch([], [POLICY], 1)
        after, denied = service.apply_patch(stored, [{'ref': POLICY['ref'], 'delete': True}], 2)
        self.assertEqual(denied, [])
        self.assertEqual(after, [])

    def test_overlapping_lane_policy_rejected(self):
        stored, denied = service.apply_patch(
            [], [POLICY, dict(POLICY, ref='desk-flow-2')], 1)
        self.assertEqual([row['ref'] for row in stored], [POLICY['ref']])
        self.assertEqual([row['code'] for row in denied], ['overlapping_policy'])

    def test_optional_fields_have_defaults(self):
        minimal = {key: POLICY[key] for key in ('ref', 'lane', 'weight', 'starts',
                                                'min_branch_samples', 'floor_sigma')}
        parsed = FlowCalibration.parse(minimal)
        self.assertEqual(parsed.values['shrinkage_strength'], 4.0)
        self.assertEqual(parsed.values['z_ceiling'], 6.0)


class TestBusinessRules(TestCase):
    def test_future_recheck_never_enters_calibration_sample(self):
        # 晚于查询时刻的复测必须被剔除，不进入校准样本。
        branch = stop('b1', 'focus-a', [(CLOCK - 4, 50.0), (CLOCK - 3, 52.0),
                                        (CLOCK - 2, 48.0), (CLOCK - 1, 50.0), (CLOCK + 5, 200.0)])
        review = frame_with(branch)
        service.evaluate(review, [POLICY])
        marker = review.walk_candidates['b1'].telemetry_facts['recheck']
        self.assertEqual(marker['eligible_samples'], 4)
        self.assertEqual(marker['future_samples'], 1)
        baseline = review.walk_candidates['b1'].telemetry_facts['flow_baseline']
        self.assertEqual(baseline['eligible_samples'], 4)

    def test_insufficient_branch_keeps_candidate_with_recheck_flag(self):
        # 样本不足的支路不得退出候选，使用园区基线并带复测标记。
        small = stop('small', 'focus-a', [(CLOCK - 2, 50.0), (CLOCK - 1, 52.0)])
        review = frame_with(small)
        service.evaluate(review, [POLICY])
        self.assertIn('small', review.walk_candidates)
        marker = review.walk_candidates['small'].telemetry_facts['recheck']
        self.assertTrue(marker['recheck_required'])
        self.assertEqual(marker['reason'], 'insufficient_branch_samples')
        self.assertEqual(review.walk_candidates['small'].telemetry_facts['flow_baseline']['calibration'],
                         'park_baseline')
        self.assertEqual(review.reading_exceptions, {})

    def test_no_sample_branch_keeps_candidate_with_recheck_flag(self):
        empty = stop('empty', 'focus-a', [])
        review = frame_with(empty)
        service.evaluate(review, [POLICY])
        self.assertIn('empty', review.walk_candidates)
        marker = review.walk_candidates['empty'].telemetry_facts['recheck']
        self.assertTrue(marker['recheck_required'])
        self.assertEqual(marker['reason'], 'no_eligible_sample')
        # 无样本支路不产生校准投票，避免凭空加分，但原特征值原样保留。
        signals = dict(review.walk_candidates['empty'].votes)
        self.assertEqual(signals.get('flow_calibration', 0.0), 0.0)
        self.assertEqual(review.walk_candidates['empty'].telemetry_facts['calibrated_flow'], 50.0)

    def test_park_pooling_does_not_flatten_small_sample_anomaly(self):
        # 园区大样本口径若直接压支路，会把小样本支路的异常压平；这里小样本支路走园区基线，
        # 其异常均值仍以园区尺度显形，并保留复测标记。
        calm = [stop(f'calm-{n}', 'focus-a',
                     [(CLOCK - 4, 50.0), (CLOCK - 3, 50.0), (CLOCK - 2, 50.0), (CLOCK - 1, 50.0)])
                for n in range(4)]
        anomalous = stop('anomaly', 'focus-a', [(CLOCK - 1, 95.0), (CLOCK, 97.0)])
        review = frame_with(*calm, anomalous)
        service.evaluate(review, [POLICY])
        entry = review.walk_candidates['anomaly']
        self.assertTrue(entry.telemetry_facts['recheck']['recheck_required'])
        z = entry.telemetry_facts['flow_baseline']['z']
        self.assertGreater(z, 1.0)

    def test_shrunk_branch_and_park_baseline_share_one_ranking_scale(self):
        # 充足样本支路（收缩校准）与小样本支路（园区基线）的 z 必须在同一可比尺度上排序。
        rich = stop('rich', 'focus-a', [(CLOCK - k, 50.0 + (k % 2)) for k in range(5, 0, -1)])
        small = stop('small', 'focus-a', [(CLOCK - 1, 90.0), (CLOCK, 92.0)])
        review = frame_with(rich, small)
        service.evaluate(review, [POLICY])
        rich_z = review.walk_candidates['rich'].telemetry_facts['flow_baseline']['z']
        small_z = review.walk_candidates['small'].telemetry_facts['flow_baseline']['z']
        self.assertEqual(review.walk_candidates['rich'].telemetry_facts['flow_baseline']['calibration'],
                         'branch_shrunk')
        # 同一园区、同一 sigma 口径，90+ 的小样本支路应排在 50 附近的平稳支路之前。
        self.assertGreater(small_z, rich_z)
        self.assertGreater(dict(review.walk_candidates['small'].votes)['flow_calibration'],
                           dict(review.walk_candidates['rich'].votes)['flow_calibration'])

    def test_calibration_keeps_single_feature_caliber_across_switch(self):
        # 换版前后同一支路特征口径一致：校准始终基于 telemetry_codec 归一后的升/小时值，
        # 复测样本与主读数同形，零方差受 floor_sigma 保护，不产生除零或口径漂移。
        steady = stop('steady', 'focus-a', [(CLOCK - k, 50.0) for k in range(4, 0, -1)])
        review = frame_with(steady)
        service.evaluate(review, [POLICY])
        baseline = review.walk_candidates['steady'].telemetry_facts['flow_baseline']
        self.assertGreaterEqual(baseline['sigma'], POLICY['floor_sigma'])
        self.assertEqual(baseline['z'], 0.0)
        self.assertEqual(review.walk_candidates['steady'].telemetry_facts['calibrated_flow'], 50.0)
        # 复测标记与基线口径必须一致，不得停留在未校准状态。
        self.assertEqual(review.walk_candidates['steady'].telemetry_facts['recheck']['calibration'],
                         'branch_shrunk')
        small = stop('small', 'focus-a', [(CLOCK - 1, 50.0), (CLOCK, 52.0)])
        review_small = frame_with(small)
        service.evaluate(review_small, [POLICY])
        self.assertEqual(review_small.walk_candidates['small'].telemetry_facts['recheck']['calibration'],
                         'park_baseline')

    def test_z_ceiling_bounds_extreme_outlier(self):
        extreme = stop('extreme', 'focus-a', [(CLOCK - k, 50.0) for k in range(4, 0, -1)])
        calm = [stop(f'calm-{n}', 'focus-a',
                     [(CLOCK - k, 50.0) for k in range(4, 0, -1)]) for n in range(3)]
        spike = stop('spike', 'focus-a', [(CLOCK - k, 5000.0) for k in range(4, 0, -1)])
        review = frame_with(extreme, *calm, spike)
        service.evaluate(review, [POLICY])
        z = review.walk_candidates['spike'].telemetry_facts['flow_baseline']['z']
        self.assertLessEqual(abs(z), POLICY['z_ceiling'] + 1e-9)

    def test_no_policy_leaves_candidates_intact(self):
        branch = stop('b1', 'focus-a', [(CLOCK - 1, 50.0)])
        review = frame_with(branch)
        service.evaluate(review, [])
        self.assertIn('b1', review.walk_candidates)
        self.assertNotIn('recheck', review.walk_candidates['b1'].telemetry_facts)

    def test_missing_series_field_is_tolerated(self):
        branch = MeterStop('b1', 'candidate', 'focus-a',
                           {'feature_view': {'value': 50.0, 'source': 'native'}})
        review = frame_with(branch)
        service.evaluate(review, [POLICY])
        self.assertTrue(review.walk_candidates['b1'].telemetry_facts['recheck']['recheck_required'])
