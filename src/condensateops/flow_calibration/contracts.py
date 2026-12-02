from dataclasses import dataclass

from ..schema import ContractError, active, instant, integer, key, number, temporal


@dataclass(frozen=True, slots=True)
class FlowCalibration:
    ref: str
    lane: str
    weight: float
    starts: int
    ends: int | None
    values: dict

    @classmethod
    def parse(cls, row):
        unknown = row.keys() - {'ref', 'lane', 'weight', 'starts', 'ends'} - FIELDS.keys()
        if unknown:
            raise ContractError('unknown_policy_field', min(unknown))
        values = {field: check(row[field], field) for field, check in FIELDS.items() if field in row}
        for missing in sorted(REQUIRED - values.keys()):
            raise ContractError('missing_policy_field', missing)
        for optional, fallback in DEFAULTS.items():
            values.setdefault(optional, fallback)
        begin, end = temporal(row)
        return cls(key(row.get('ref'), 'ref'), key(row.get('lane', 'global'), 'lane'),
                   number(row.get('weight', 1), 'weight', -10, 10), begin, end, values)

    def dump(self):
        return dict(ref=self.ref, lane=self.lane, weight=self.weight, starts=self.starts, ends=self.ends, **self.values)


def applicable(frame, rows):
    lanes = {'global', frame.demand.scope}
    scheduled_walks = [row for row in rows if active(row, frame.demand.at) and row.lane in lanes]
    return sorted(scheduled_walks, key=lambda row: (row.lane != frame.demand.scope, -row.starts, row.ref))


FIELDS = {
    # 支路内有效样本达到该数量才允许独立（收缩）校准；否则保持候选并带复测标记。
    'min_branch_samples': lambda value, name: integer(value, name, 1, 100000),
    # 零方差时的口径保护（升/小时），保证跨支路排位分母恒为正。
    'floor_sigma': lambda value, name: number(value, name, 1e-9, 1_000_000),
    # 分层校准强度：支路先验向园区均值收缩的基准强度（样本数单位）。
    'shrinkage_strength': lambda value, name: number(value, name, 0, 1_000_000),
    # 标准化偏离量封顶，避免单个极端样本支配跨支路排位。
    'z_ceiling': lambda value, name: number(value, name, 0, 1000),
}

REQUIRED = frozenset(('min_branch_samples', 'floor_sigma'))

DEFAULTS = {'shrinkage_strength': 4.0, 'z_ceiling': 6.0}


def verify(row, existing):
    values = row.values
    for ref, previous_round in existing.items():
        if ref == row.ref or previous_round['lane'] != row.lane:
            continue
        past_end = previous_round.get('ends')
        if (past_end is None or row.starts < past_end) and (row.ends is None or previous_round['starts'] < row.ends):
            raise ContractError('overlapping_policy', ref)
