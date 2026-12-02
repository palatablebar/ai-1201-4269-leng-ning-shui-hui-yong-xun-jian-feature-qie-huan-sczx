from statistics import fmean, pstdev

from ..schema import instant
from .contracts import DEFAULTS, applicable


def _clock(frame):
    return min(frame.demand.at,
               instant(frame.demand.telemetry_facts.get('observed_at', frame.demand.at), 'observed_at'))


def eligible_samples(entry, clock):
    """复测样本只取查询时刻及之前的读数；晚于查询时刻的复测一律剔除。"""
    samples = entry.telemetry_facts.get('recheck_samples') or ()
    return tuple(sample for sample in samples if sample['time'] <= clock)


def _park_of(entry):
    return entry.telemetry_facts.get('location_code') or 'unmapped-park'


def _park_baseline(values_by_park, park, floor_sigma):
    pool = values_by_park.get(park, ())
    if len(pool) >= 2:
        return fmean(pool), max(pstdev(pool), floor_sigma)
    flat = [value for values in values_by_park.values() for value in values]
    if len(flat) >= 2:
        return fmean(flat), max(pstdev(flat), floor_sigma)
    anchor = fmean(flat) if flat else 0.0
    return anchor, floor_sigma


def calibrate(frame, policies):
    settings = applicable(frame, policies)
    if not settings:
        return
    sheet = settings[0]
    params = sheet.values
    min_samples = params['min_branch_samples']
    floor_sigma = params['floor_sigma']
    shrinkage_strength = params.get('shrinkage_strength', DEFAULTS['shrinkage_strength'])
    z_ceiling = params.get('z_ceiling', DEFAULTS['z_ceiling'])
    clock = _clock(frame)

    branch_samples = {}
    for ref, entry in frame.walk_candidates.items():
        samples = eligible_samples(entry, clock)
        branch_samples[ref] = samples

    # 园区层只用同一口径（telemetry_codec 归一后的升/小时）的有效复测样本聚合。
    values_by_park = {}
    for ref, entry in frame.walk_candidates.items():
        values_by_park.setdefault(_park_of(entry), []).extend(item['value'] for item in branch_samples[ref])

    for ref, entry in list(frame.walk_candidates.items()):
        samples = branch_samples[ref]
        count = len(samples)
        park = _park_of(entry)
        marker = {
            'recheck_required': False,
            'reason': '',
            'eligible_samples': count,
            'future_samples': len(entry.telemetry_facts.get('recheck_samples') or ()) - count,
            'calibration': 'uncalibrated',
            'park': park,
            'clock': clock,
        }
        values = tuple(item['value'] for item in samples)
        if count == 0:
            # 校准缺失不淘汰候选：保留原特征值，挂复测标记继续参与排序。
            marker['recheck_required'] = True
            marker['reason'] = 'no_eligible_sample'
            frame.walk_candidates[ref] = entry.vote(
                'flow_calibration', 0.0, recheck=marker,
                calibrated_flow=round(entry.telemetry_facts.get('feature_view', {}).get('value', 0.0), 8))
            continue

        park_mean, park_sigma = _park_baseline(values_by_park, park, floor_sigma)
        branch_mean = fmean(values)
        if count < min_samples:
            # 小样本支路：不做支路独立校准，回落到园区基线；异常不被园区口径压平，候选保留并复测。
            baseline, sigma, calibration = park_mean, park_sigma, 'park_baseline'
            marker['recheck_required'] = True
            marker['reason'] = 'insufficient_branch_samples'
        else:
            # 分层经验贝叶斯收缩：支路均值向园区均值按样本量收缩，兼顾支路粒度与跨支路可比性。
            branch_sigma = max(pstdev(values), floor_sigma)
            shrink = shrinkage_strength / (count + shrinkage_strength)
            baseline = branch_mean + shrink * (park_mean - branch_mean)
            sigma = branch_sigma + shrink * (park_sigma - branch_sigma)
            calibration = 'branch_shrunk'
        marker['calibration'] = calibration

        centered = (branch_mean - baseline) / max(sigma, floor_sigma)
        z = max(-z_ceiling, min(z_ceiling, centered))
        frame.walk_candidates[ref] = entry.vote(
            'flow_calibration', sheet.weight * z, recheck=marker,
            calibrated_flow=round(branch_mean, 8),
            flow_baseline={'park_mean': round(park_mean, 8), 'park_sigma': round(park_sigma, 8),
                           'baseline': round(baseline, 8), 'sigma': round(sigma, 8),
                           'z': round(z, 7), 'calibration': calibration,
                           'eligible_samples': count, 'min_branch_samples': min_samples})


def assess(frame, policies):
    calibrate(frame, policies)
