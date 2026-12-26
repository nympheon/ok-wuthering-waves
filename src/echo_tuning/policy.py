"""五次普通调谐的确定性停手策略。仅在设置变化时求解，执行时查表。"""
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from math import isclose, isfinite
from typing import NamedTuple


STATS = ('暴击', '暴击伤害', '攻击百分比', '攻击', '共鸣技能伤害加成',
         '生命百分比', '生命', '防御百分比', '防御', '共鸣效率',
         '普攻伤害加成', '重击伤害加成', '共鸣解放伤害加成')
RATE_TIERS = (6.3, 6.9, 7.5, 8.1, 8.7, 9.3, 9.9, 10.5)
DAMAGE_TIERS = (12.6, 13.8, 15.0, 16.2, 17.4, 18.6, 19.8, 21.0)
XP_COST = (4500, 16500, 40000, 79500, 143000)
XP_REFUND = (3000, 12000, 30000, 59500, 106500)
_NET = (0,) + tuple(c - r for c, r in zip(XP_COST, XP_REFUND))
_TIER_P = (7 / 30, 7 / 30, 7 / 30, .08, .08, .08, .03, .03)
_PASS = (0,) + tuple(sum(_TIER_P[i:]) for i in range(8))
_PAIR = 9  # 总计模式，尚未出现任何一项双暴
_TUNER_VALUE = 1200
_MAX_BRANCHES = 128  # 复杂目标达到上限时使用已满足三项约束的最低成本方案


def default_rules():
    return dict(stats=dict(zip(STATS, (2, 2, 1, 1, 1) + (0,) * 8)),
                minimum=4, mode='each', rate=4, damage=4, total=17.4, pause=True)


def validate_rules(rules):
    if not isinstance(rules, dict) or not isinstance(rules.get('stats'), dict):
        raise ValueError('缺少声骸词条设置')
    stats = rules['stats']
    if stats.keys() != set(STATS) or any(type(v) is not int or v not in (0, 1, 2) for v in stats.values()):
        raise ValueError('请为全部 13 种词条选择必需、有效或无效')
    minimum = rules.get('minimum')
    if type(minimum) is not int or not 1 <= minimum <= 5:
        raise ValueError('最低有效条数应为 1 至 5')
    if sum(v == 2 for v in stats.values()) > 5:
        raise ValueError('必需词条不能超过 5 条')
    if sum(v > 0 for v in stats.values()) < minimum:
        raise ValueError('必需和有效词条的种类不足，请调整最低有效条数')
    if rules.get('mode') not in ('each', 'sum'):
        raise ValueError('请选择独立档位或双暴总计')
    if rules['mode'] == 'sum' and any(stats[name] != 2 for name in STATS[:2]):
        raise ValueError('双暴总计要求暴击和暴击伤害均为必需')
    if any(type(rules.get(k)) is not int or not 1 <= rules[k] <= 8 for k in ('rate', 'damage')):
        raise ValueError('暴击和暴击伤害应选择第 1 至 8 档')
    total = rules.get('total')
    if (type(total) not in (float, int) or not 12.6 <= total <= 21
            or not isclose(total * 10, 126 + 6 * round((total * 10 - 126) / 6))):
        raise ValueError('双暴总计应为 12.6 至 21.0，每档相差 0.6')
    if type(rules.get('pause')) is not bool:
        raise ValueError('请设置成品达标后是否暂停')


class Decision(NamedTuple):
    action: str
    reason: str
    valid: int


class _State(NamedTuple):
    # 两个有序元组只保留未开种类的最低档位。普通词条为 1（必过）。
    stage: int
    required: tuple[int, ...]
    optional: tuple[int, ...]
    need: int  # 除必需项之外，还缺多少有效项

    def possible(self):
        return len(self.required) + self.need <= 5 - self.stage and self.need <= len(self.optional)

    def draws(self, pair_sum):
        """13 种等概率不放回。不可达分支的后续价值为零，无需展开。"""
        k, required, optional, need = self
        remaining = 13 - k
        ignored = remaining - len(required) - len(optional)
        if ignored:
            yield ignored / remaining, _State(k + 1, required, optional, need)
        for tier, count in Counter(required).items():
            prob = count / remaining
            rest = list(required)
            rest.remove(tier)
            if tier == _PAIR:
                rest.remove(_PAIR)
                for first, p in enumerate(_TIER_P, 1):
                    other = max(1, pair_sum - first)
                    if other <= 8:
                        yield prob * p, _State(k + 1, tuple(sorted(rest + [other])), optional, need)
            else:
                yield prob * _PASS[tier], _State(k + 1, tuple(rest), optional, need)
        for tier, count in Counter(optional).items():
            prob = count / remaining
            rest = list(optional)
            rest.remove(tier)
            yield prob * _PASS[tier], _State(k + 1, required, tuple(rest) if need > 1 else (), need - 1)
            if tier > 1:  # 可选暴未达档，仍消耗了对应种类和一个位置
                yield prob * (1 - _PASS[tier]), _State(k + 1, required, tuple(rest), need)


def _graph(root, pair_sum):
    """按子节点在前的顺序记录转移，编号 0 表示成功。"""
    index, nodes = {}, []

    def visit(state):
        if state.stage == 5:
            return 0
        if state not in index:
            edges = [(prob, visit(child)) for prob, child in state.draws(pair_sum) if child.possible()]
            k = state.stage
            # 总计模式首项是仍可补足的单暴时，必须继续到 +10。
            must_open = k == 0 or (pair_sum and k == 1 and _PAIR not in state.required)
            nodes.append((edges, _NET[k + 1] - _NET[k], must_open))
            index[state] = len(nodes)
        return index[state]

    visit(root)
    return index, nodes


class _Result(NamedTuple):
    p: float
    tuners: float
    xp: float
    stops: int

    @property
    def cost(self):
        return self.xp + _TUNER_VALUE * self.tuners

    def per_success(self):
        return dict(bases=1 / self.p, tuners=self.tuners / self.p, xp=self.xp / self.p)


def _backward(nodes, reward, keep=0, stop=0):
    """最大化 reward*p - 净成本。reward 为 None 时只排除不可能达标的情况。"""
    # 每步已按回收计算，成品只补一次未回收的部分。
    values = [(1., 15., float(XP_REFUND[-1]))]
    stops = 0
    for i, (edges, delta, must_open) in enumerate(nodes, 1):
        bit = 1 << i
        p, tuners, xp = 0., 7., float(delta)
        for weight, child in edges:
            cp, ct, cx = values[child]
            p += weight * cp
            tuners += weight * ct
            xp += weight * cx
        too_costly = reward is not None and reward * p < xp + _TUNER_VALUE * tuners
        if not (must_open or keep & bit) and (stop & bit or not p or too_costly):
            stops |= bit
            p = tuners = xp = 0.
        values.append((p, tuners, xp))
    return _Result(*values[-1], stops)


@lru_cache(maxsize=128)
def _optimize(root, pair_sum):
    index, nodes = _graph(root, pair_sum)
    base = best = _backward(nodes, None)
    minimum = .8 * base.p
    baseline = base.per_success()
    pending = [(0, 0)]
    lower_bound = 0.

    # 在跨过概率约束的两条直线的交点搜索。相同状态只能有一个决定，
    # 因此交点仅用于给出下界，实际分别固定继续、停止再向下搜索。
    for branch in range(_MAX_BRANCHES):
        if not pending:
            break
        keep, stop = pending.pop()
        high = _backward(nodes, None, keep, stop)
        if high.p < minimum - 1e-14:
            continue
        low = None
        for _ in range(32):
            if low is None:
                reward = high.cost / high.p
            else:
                reward = (high.cost - low.cost) / (high.p - low.p)
            current = _backward(nodes, reward, keep, stop)
            gain = current.p * reward - current.cost
            converged = isclose(gain, high.p * reward - high.cost, abs_tol=1e-8)
            # G(λ) ≥ λp - C，故对 p ≥ minimum 的方案，以下值不超过 C/p。
            bound = reward - max(0., gain) / minimum
            if branch == 0:
                lower_bound = max(lower_bound, bound)
            if current.p >= minimum - 1e-14:
                high = current
            else:
                low = current
            if (high.tuners <= baseline['tuners'] * high.p + 1e-9
                    and high.xp <= baseline['xp'] * high.p + 1e-7
                    and high.cost * best.p < best.cost * high.p):
                best = high
            if converged or bound >= best.cost / best.p - 1e-6:
                break
        if bound < best.cost / best.p - 1e-6:
            diff = high.stops ^ low.stops if low is not None else high.stops
            diff &= ~(keep | stop)
            if diff:
                bit = 1 << (diff.bit_length() - 1)
                pending.extend(((keep | bit, stop), (keep, stop | bit)))

    return best, frozenset(s for s, i in index.items() if best.stops & (1 << i)), lower_bound


@dataclass(frozen=True)
class _Target:
    roles: tuple[int, ...]
    thresholds: tuple[int, ...]
    minimum: int
    pair_sum: int

    def read(self, stats):
        if len(stats) > 5:
            raise ValueError('副词条超过 5 条')
        observed = {}
        for name, value in stats:
            if name not in STATS or name in observed:
                raise ValueError('词条名称无法识别或重复')
            if type(value) not in (float, int) or not isfinite(value) or value <= 0:
                raise ValueError(f'{name}数值无法确认')
            i = STATS.index(name)
            if i < 2:
                tiers = (RATE_TIERS, DAMAGE_TIERS)[i]
                if value not in tiers:
                    raise ValueError(f'{name}数值不在已知档位内')
                observed[name] = tiers.index(value) + 1
            else:
                observed[name] = 1

        required, optional = [], []
        valid = 0
        reason = ''
        for name, role, tier in zip(STATS, self.roles, self.thresholds):
            if not role:
                continue
            if name not in observed:
                (required if role == 2 else optional).append(tier)
            elif observed[name] >= tier:
                valid += 1
            elif role == 2:
                reason = f'必需词条{name}未达到第 {tier} 档'

        if self.pair_sum:
            grades = [observed[name] for name in STATS[:2] if name in observed]
            if not grades:
                required = [_PAIR, _PAIR] + required[2:]
            elif len(grades) == 1:
                required[0] = max(1, self.pair_sum - grades[0])
                if required[0] > 8:
                    reason = '另一项即使达到最高档，双暴总计仍不足'
                    valid -= 1
            elif sum(grades) < self.pair_sum:
                reason = '双暴总计未达到要求'
                valid -= 2

        need = max(0, self.minimum - valid - len(required))
        state = _State(len(stats), tuple(sorted(required)), tuple(sorted(optional)) if need else (), need)
        if not reason and not state.possible():
            reason = '剩余位置不足以凑齐必需词条' if len(required) > 5 - len(stats) else '已无法达到最低有效条数'
        return state, valid, reason


@dataclass(frozen=True)
class Policy:
    _target: _Target
    _stops: frozenset[_State]
    estimate: dict[str, float]
    lower_bound: float

    def decide(self, stats):
        state, valid, reason = self._target.read(stats)
        if reason:
            return Decision('discard', reason, valid)
        if state.stage == 5:
            return Decision('lock', '已开满五条，全部成品要求均已满足', valid)
        if state in self._stops:
            return Decision('discard', '仍有达标机会，但继续投入的预计材料消耗过高', valid)
        return Decision('continue', self._progress_reason(state, stats), valid)

    def _progress_reason(self, state, stats):
        observed = dict(stats)
        remaining = 5 - state.stage
        need = len(state.required) + state.need
        if self._target.pair_sum and ('暴击' in observed) != ('暴击伤害' in observed):
            if '暴击' in observed:
                name, tiers = '暴伤', DAMAGE_TIERS
                first = RATE_TIERS.index(observed['暴击']) + 1
            else:
                name, tiers = '暴击', RATE_TIERS
                first = DAMAGE_TIERS.index(observed['暴击伤害']) + 1
            minimum = tiers[max(1, self._target.pair_sum - first) - 1]
            prefix = '首条单暴可补足' if state.stage == 1 else '补足双暴总计'
            return f'{prefix}，还需{name} ≥ {minimum:.1f}%。'
        if remaining == 1:
            for i, tiers in enumerate((RATE_TIERS, DAMAGE_TIERS)):
                if self._target.roles[i] == 2 and STATS[i] not in observed:
                    minimum = tiers[self._target.thresholds[i] - 1]
                    return f'最后一条需要{STATS[i]} ≥ {minimum:.1f}%。'
        if need == remaining:
            return '剩余词条都要有效。'
        return f'还需 {need} 条有效词条。' if need else '条件已满足，继续开满五条。'


def solve(rules):
    validate_rules(rules)
    # 双暴折半后的刻度均为 6.3 + (档位 - 1) × 0.6。用整数档位和避免边界浮点误差。
    pair_sum = round((rules['total'] * 10 - 126) / 6) + 2 if rules['mode'] == 'sum' else 0
    thresholds = (1, 1) if pair_sum else (rules['rate'], rules['damage'])
    target = _Target(tuple(rules['stats'][s] for s in STATS), thresholds + (1,) * 11,
                     rules['minimum'], pair_sum)
    root, _, _ = target.read([])
    best, stops, lower_bound = _optimize(root, pair_sum)
    return Policy(target, stops, best.per_success(), lower_bound)
