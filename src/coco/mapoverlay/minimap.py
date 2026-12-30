"""左上角小地图: 1440p 下也是 1.5 像素/米(拉海洛只有一半, 见 maps)、正北朝上, 能直接在底图上比对。用来兜底(水印看不清时)和取角色朝向、镜头朝向。"""
import cv2
import numpy as np

from . import ASSETS, maps
from .world import SCALE

BOX = (36, 26, 276, 274)
SIZE, HALF_SIZE = (276, 274), (138, 137)
CENTER_X, CENTER_Y = 137.05, 136.1  # 圆心在 BOX 里的位置

_y, _x = np.mgrid[:SIZE[1], :SIZE[0]]
_radius = np.hypot(_x - CENTER_X, _y - CENTER_Y)
RING = ((_radius < 106) & (_radius > 36)).astype(np.uint8) * 255  # 中间是箭头, 外圈是边框
HALF_RING = cv2.resize(RING, HALF_SIZE, interpolation=cv2.INTER_NEAREST)
SMALL_SIZE = 69, 68
SMALL_RING = cv2.resize(RING, SMALL_SIZE, interpolation=cv2.INTER_NEAREST)


def _relief(image, shrunk=1):
    """只留明暗起伏, 去掉整体亮度和颜色的差别。shrunk: 图缩小了几倍。"""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype(np.float32)
    gray -= cv2.GaussianBlur(gray, (0, 0), 6 / shrunk)
    spread = np.sqrt(cv2.GaussianBlur(gray * gray, (0, 0), 12 / shrunk)) + 2
    return np.clip(gray / spread, -2.5, 2.5)


def locate(image, world, position, radius):
    """在底图上 position 周围 radius 米内找。返回 (x, y, 得分, 次高得分), 那一带没有底图是 None。"""
    scale = maps.minimap(world.map)
    shrink = round(SCALE / scale)  # 小地图上 1 个像素是底图上几个
    reach = int(radius * scale) + 2
    left, top = int(position[0] * scale - CENTER_X) - reach, int(position[1] * scale - CENTER_Y) - reach
    around, tier = world.read(left * shrink, top * shrink, (SIZE[0] + 2 * reach) * shrink, (SIZE[1] + 2 * reach) * shrink)
    if (tier > 0).mean() < .7:
        return None
    if shrink > 1:
        around = cv2.resize(around, None, fx=1 / shrink, fy=1 / shrink, interpolation=cv2.INTER_AREA)
    around, target, ring, factor = _relief(around), _relief(image), RING, 1
    if radius > 30:  # 找的范围大: 缩一半省时间
        around = cv2.resize(around, None, fx=.5, fy=.5, interpolation=cv2.INTER_AREA)
        target, ring, factor = cv2.resize(target, HALF_SIZE, interpolation=cv2.INTER_AREA), HALF_RING, .5
    scores = cv2.matchTemplate(around, target, cv2.TM_CCORR_NORMED, mask=ring)
    scores[~np.isfinite(scores) | (scores > 1.01)] = 0
    _, best, _, at = cv2.minMaxLoc(scores)
    cv2.circle(scores, at, int(10 * factor) + 2, 0, -1)
    return ((at[0] / factor + left + CENTER_X) / scale, (at[1] / factor + top + CENTER_Y) / scale,
            float(best), float(scores.max()))


def skim(image, world, position, radius):
    """缩到四分之一粗看一遍, 比 locate 快好几倍, 误差十米以内。返回 (x, y, 得分), 那一带没有底图是 None。"""
    scale = maps.minimap(world.map)
    shrink, reach = 4 * round(SCALE / scale), int(radius * scale / 4) + 1
    wide, high = SMALL_SIZE[0] + 2 * reach, SMALL_SIZE[1] + 2 * reach
    left = round((position[0] * scale - CENTER_X) / 4) - reach
    top = round((position[1] * scale - CENTER_Y) / 4) - reach
    box = left * shrink, top * shrink, wide * shrink, high * shrink
    if not world.touches(*box):
        return None
    around, tier = world.read(*box)
    if cv2.countNonZero(tier) < .1 * tier.size:
        return None
    around = _relief(cv2.resize(around, (wide, high), interpolation=cv2.INTER_AREA), 4)
    target = _relief(cv2.resize(image, SMALL_SIZE, interpolation=cv2.INTER_AREA), 4)
    scores = cv2.matchTemplate(around, target, cv2.TM_CCORR_NORMED, mask=SMALL_RING)
    scores[~np.isfinite(scores) | (scores > 1.01)] = 0
    _, best, _, at = cv2.minMaxLoc(scores)
    return ((at[0] + left) * 4 + CENTER_X) / scale, ((at[1] + top) * 4 + CENTER_Y) / scale, float(best)


def _yellow(image):
    return (cv2.inRange(cv2.cvtColor(image, cv2.COLOR_BGR2HSV), (20, 110, 170), (34, 255, 255)) > 0).astype(np.float32)


def _arrows():
    """箭头转到每个角度的样子, STEP 度一个。arrow.png: 一百多张转正了叠起来的, 中轴正好朝右, 转动的中心是 PIVOT。"""
    shape, turned = _yellow(cv2.imdecode(np.fromfile(ASSETS / 'arrow.png', np.uint8), cv2.IMREAD_COLOR)), []
    for angle in range(0, 360, STEP):
        mask = cv2.warpAffine(shape, cv2.getRotationMatrix2D(PIVOT, -angle, 1), (75, 75))
        mask = mask - mask.mean()
        turned.append((mask / np.linalg.norm(mask)).ravel())
    return np.array(turned)


ARROW_X, ARROW_Y, STEP = round(CENTER_X) - 37, round(CENTER_Y) - 37, 4  # 箭头那 75 x 75 的左上角; 几度试一个
PIVOT = CENTER_X - ARROW_X, CENTER_Y - ARROW_Y
ARROWS = _arrows()


def heading(image):
    """角色朝向: 0 = 东(右), 顺时针为正, 度; 看不清是 None。"""
    mask = _yellow(image[ARROW_Y:ARROW_Y + 75, ARROW_X:ARROW_X + 75])
    if mask.sum() < 150:
        return None
    mask -= mask.mean()
    scores = ARROWS @ (mask.ravel() / np.linalg.norm(mask))
    best = int(scores.argmax())
    if scores[best] <= .55:
        return None
    before, top, after = scores[best - 1], scores[best], scores[(best + 1) % len(scores)]
    between = (before - after) / (2 * (before - 2 * top + after))  # 三个点连成抛物线, 顶在哪
    return float((best + between) * STEP % 360)


SPOKES, NEAR, FAR = 720, 44, 104  # 半度一格; 扇形看圆心外这么多像素
CONE = 64  # 扇形的一半是多少格
CLOSE, ALIKE = 16, .58  # 大概的方向左右这么多格里, 有最像的几成像就算
_turns = np.arange(SPOKES) * 2 * np.pi / SPOKES
_reach = np.arange(NEAR, FAR, 2)
_spoke_x = (CENTER_X + np.outer(_reach, np.cos(_turns))).astype(np.float32)
_spoke_y = (CENTER_Y + np.outer(_reach, np.sin(_turns))).astype(np.float32)


def camera(image, about=None):
    """镜头朝向, 就是那个浅色扇形的正中: 0 = 东(右), 顺时针为正, 度, 半度一格; 没有扇形是 None。

    扇形是盖上去的一层半透明的白, 两条边正好隔 64 度: 找隔这么远、一边变亮一边变暗的。
    about: 大概朝哪, 知道的话先看那附近: 任务图标一圈圈往外扩的白光偶尔比扇形的边还像(2026-12-29 实机)。
    """
    ring = cv2.remap(image, _spoke_x, _spoke_y, cv2.INTER_LINEAR).astype(np.float32).mean(2)
    wrapped = np.concatenate([ring[:, -5:], ring, ring[:, :5]], 1)
    sums = np.cumsum(np.pad(wrapped, ((0, 0), (1, 0))), 1)
    before, after = (sums[:, 5:5 + SPOKES] - sums[:, :SPOKES]) / 5, (sums[:, 10:10 + SPOKES] - sums[:, 5:5 + SPOKES]) / 5
    step = np.clip(after - before, -30, 30) / (256 - np.minimum(before, after)) * 200
    edge = np.median(step, 0) * .6 + np.clip(step, -12, 12).mean(0) * .4
    score = np.minimum(np.roll(edge, CONE), 18) - np.maximum(np.roll(edge, -CONE), -18)
    best, sure = int(score.argmax()), False
    if about is not None:
        around = (round(about / 360 * SPOKES) + np.arange(-CLOSE, CLOSE + 1)) % SPOKES
        close = int(around[score[around].argmax()])
        if score[close] > score[best] * ALIKE:
            best, sure = close, True
    top = score[best]
    around = np.arange(best - 30, best + 31) % SPOKES
    rest = score.copy()
    rest[around] = -99
    if top < 9 or not sure and top - rest.max() < 4:
        return None
    same = [turn for turn in range(-8, 9) if score[(best + turn) % SPOKES] > top - .5]  # 顶是平的就取中间
    return float((best + sum(same) / len(same)) * 360 / SPOKES % 360)
