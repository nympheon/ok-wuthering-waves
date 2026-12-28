"""抽卡预期: 要几个限定角色、几把限定武器, 按已垫抽数精确算概率和期望, 不用模拟。

规则(唤取详情页写着的): 五星基础 0.8%, 80 抽必出; 角色活动一半是限定, 歪了下一个必为限定; 武器活动必为限定。
软保底官方没公布, SOFT_PITY 是玩家统计出来的(bilibili cv34870533, wuwatracker 也接近):
单个五星平均 54.1 抽, 综合 1.848%(公示 1.8%)。
"""
import math
from dataclasses import dataclass
from functools import lru_cache

import numpy as np

PITY = 80
PULL_COST = 160  # 一抽多少星声; 月相 1:1 换星声
BASE_RATE = 0.008
# (从第几抽之后开始, 每抽加多少)
SOFT_PITY = ((65, 0.04), (70, 0.08), (75, 0.10))


def five_star_rate(pull):
    """上一个五星之后的第 pull 抽出五星的概率。"""
    if pull >= PITY:
        return 1.0
    rate = BASE_RATE
    ends = [start for start, _step in SOFT_PITY[1:]] + [PITY]
    for (start, step), end in zip(SOFT_PITY, ends):
        rate += step * max(0, min(pull, end) - start)
    return min(1.0, rate)


@lru_cache(maxsize=PITY)
def five_star_odds(pity):
    """已经垫了 pity 抽: 第 k 项是正好再抽 k 抽出五星的概率。"""
    odds, left = [0.0], 1.0
    for pull in range(pity + 1, PITY + 1):
        rate = five_star_rate(pull)
        odds.append(left * rate)
        left *= 1 - rate
    return tuple(odds)


@lru_cache(maxsize=PITY * 2)
def limited_odds(pity, sure):
    """同上, 出限定的概率。sure: 下一个五星必为限定(大保底、武器活动)。"""
    first = np.array(five_star_odds(pity))
    if sure:
        return first
    odds = 0.5 * np.convolve(first, five_star_odds(0))
    odds[:len(first)] += 0.5 * first
    return odds


@dataclass(frozen=True)
class Wish:
    """一个池里想要的。已垫、大保底只管第一个: 出了限定就从 0 重新垫。"""
    count: int
    tides: int = 0
    pity: int = 0
    sure: bool = False
    always: bool = False  # 每个五星都是限定(武器活动)

    @property
    def odds(self):
        """第 j 项是出齐 j 个: 正好花 k 抽的概率。"""
        return _hauls(self.count, self.pity, self.sure or self.always, self.always)


@lru_cache(maxsize=32)
def _hauls(count, pity, sure, always):
    hauls = [np.ones(1)]
    for index in range(count):
        hauls.append(np.convolve(hauls[-1], limited_odds(0, always) if index else limited_odds(pity, sure)))
    return tuple(hauls)


def expected(odds):
    return float(np.dot(np.arange(len(odds)), odds))


def _beyond_tides(odds, tides):
    """波纹用掉之后, 还要用星声抽几抽。"""
    if tides >= len(odds) - 1:
        return np.ones(1)
    rest = odds[tides:].copy()
    rest[0] = odds[:tides + 1].sum()
    return rest


def _within(odds, pulls):
    """pulls 抽以内的概率。软保底是估的, 没到官方说的必出就不写 100%。"""
    return 1.0 if pulls >= len(odds) - 1 else min(0.999, float(odds[:pulls + 1].sum()))


def _steps(wish, pulls, ahead):
    """出到第 1、2、…个的概率: 手上星声够 pulls 抽, 前面那个池先用掉 ahead(分布)。"""
    left = wish.tides + np.maximum(0, pulls - np.arange(len(ahead)))
    steps = []
    for odds in wish.odds[1:]:
        if left[-1] >= len(odds) - 1:
            steps.append(1.0)
        else:
            reached = np.cumsum(odds)[np.minimum(left, len(odds) - 1)]
            steps.append(min(0.999, float(np.dot(ahead, reached))))
    return tuple(steps)


@dataclass(frozen=True)
class Forecast:
    pulls: int            # 手上的能抽多少(波纹只算想要的池)
    chance: float         # 全部出齐的概率, 和先抽哪个无关
    expected: float       # 全部出齐平均要几抽
    expected_astrite: int  # 其中波纹不够、要用星声的
    worst: int            # 最多几抽
    curve: np.ndarray     # 第 k 项: 波纹之外再用星声抽 k 抽, 全部出齐的概率
    to_expected: tuple    # 到平均数还差 (抽, 星声)
    to_certain: tuple     # 到必出还差 (抽, 星声)
    steps: tuple          # 按 wishes 的顺序抽, 每个池出到第 1、2、…个的概率


def forecast(astrite, wishes):
    """astrite: 星声 + 月相, 几个池共用; wishes 的顺序就是抽的顺序: 前一个池出齐了, 剩下的星声才给后一个。"""
    afford = astrite // PULL_COST
    totals = [wish.odds[-1] for wish in wishes]
    needed, steps = np.ones(1), []
    for wish, odds in zip(wishes, totals):
        steps.append(_steps(wish, afford, needed))
        needed = np.convolve(needed, _beyond_tides(odds, wish.tides))

    def short(needs):
        need = sum(max(0, pulls - wish.tides) for pulls, wish in zip(needs, wishes))
        return max(0, need - afford), max(0, need * PULL_COST - astrite)

    averages = [expected(odds) for odds in totals]
    return Forecast(
        pulls=afford + sum(wish.tides for wish in wishes if wish.count),
        chance=_within(needed, afford),
        expected=sum(averages), expected_astrite=round(expected(needed) * PULL_COST),
        worst=sum(len(odds) - 1 for odds in totals), curve=np.minimum(1, np.cumsum(needed)),
        to_expected=short([math.ceil(average - 1e-9) for average in averages]),
        to_certain=short([len(odds) - 1 for odds in totals]), steps=tuple(steps))
