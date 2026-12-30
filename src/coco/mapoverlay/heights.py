"""路线上的点有多高: 路线只有平面坐标, 拿离它最近的怪在游戏配置里的位置来用。

heights.npz 是配置表里大世界的怪刷在哪(见 tools/map_heights.py), 单位 0.1 米。路线是人工标的, 和怪差十来米很平常, 所以光标钉的
是离它最近的那群怪的正中, 不是标的那个点。附近没有怪、或者上下几层都有怪分不清是哪层的, 就不知道, 光标只指方向。

NEAR、CROWD 是拿玩家实地记的 161 个点比出来的(12-29, 血棘权欲之路): 标的点离真位置中位 10 米, 往哪边偏没有规律; 离最近那群怪的正中
中位 4 米, 高低九成差 2 米以内。
"""
from functools import lru_cache

import numpy as np

from . import ASSETS

NEAR = 20.0  # 平面上离标的点这么多米以内的怪才算
CROWD = 10.0, 3.0  # 离最近的那只平面上、高低差这么多米以内的, 和它算一群
GROUP, SPREAD = 8.0, 5.0  # 这么近的一群怪, 高低差得比这还多就分不清


@lru_cache(maxsize=1)
def _all():
    with np.load(ASSETS / 'heights.npz') as data:
        return {int(name): data[name] / 10 for name in data.files}


@lru_cache(maxsize=512)
def spot(map_id, x, y):
    """标在 (x, y) 的点, 那群怪在哪 (x, y, 高度); 不知道是 None。"""
    found = _all().get(map_id)
    if found is None:
        return None
    away = np.hypot(found[:, 0] - x, found[:, 1] - y)
    nearest = int(away.argmin())
    if away[nearest] > NEAR or np.ptp(found[away <= max(away[nearest] + 4, GROUP), 2]) > SPREAD:
        return None
    off = np.abs(found - found[nearest])
    return tuple(map(float, found[(np.hypot(off[:, 0], off[:, 1]) <= CROWD[0]) & (off[:, 2] <= CROWD[1])].mean(0)))


def level(map_id, x, y, known=None, moved=0.0):
    """点拖到了 (x, y), 那里多高; 不知道是 None。known: 拖之前的高度, moved: 拖了多少米: 高低最多也就差这么多。"""
    if known is None:
        found = spot(map_id, x, y)
        return found and found[2]
    found = _all().get(map_id, np.empty((0, 3)))
    found = found[np.abs(found[:, 2] - known) <= moved]
    away = np.hypot(found[:, 0] - x, found[:, 1] - y)
    return float(found[away.argmin(), 2]) if len(found) and away.min() <= NEAR else known
