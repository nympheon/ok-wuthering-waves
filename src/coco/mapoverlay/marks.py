"""从大地图截图里认自定义标记。六种图标都是近白色, 在屏幕上大小固定, 不随缩放变。

先在半分辨率上粗找, 再回原图精核。真标记实测都在 0.92 以上; 别的东西最像星形的有 0.73, 其余不到 0.66。
"""
import cv2
import numpy as np

from . import ASSETS

KINDS = {1: '面具', 2: '星形', 3: '镐子', 4: '钻石', 5: '叶子', 6: '问号'}
THRESHOLD = {1: .75, 2: .82, 3: .75, 4: .75, 5: .75, 6: .75}
COARSE = .6
MOST = 100  # 一张图里一种最多认几个; 游戏最多能打这么多
APART = 22  # 挨得比这还近的算同一个


def _half(image):
    height, width = image.shape[0] // 2 * 2, image.shape[1] // 2 * 2
    return cv2.resize(image[:height, :width], None, fx=.5, fy=.5, interpolation=cv2.INTER_AREA)


def _load():
    """每种: (原图大小的模板, 一半大小的, 标记点在模板里的位置)。"""
    templates = {}
    with np.load(ASSETS / 'marks.npz') as data:
        for kind in KINDS:
            full = (75 + 162 * data[f'a{kind}']).astype(np.float32)
            templates[kind] = full, _half(full), tuple(float(value) for value in data[f'o{kind}'])
    return templates


TEMPLATES = _load()


def _whiteness(image):
    return image.min(2).astype(np.float32)


def find(image, tier):
    """[(x, y, 种类, 得分)], x、y 是标记所在的屏幕点; tier 是 0 的地方(游戏按钮)不要。"""
    white, found = _whiteness(image), []
    half = cv2.resize(white, None, fx=.5, fy=.5, interpolation=cv2.INTER_AREA)
    for kind, (full, small, (dx, dy)) in TEMPLATES.items():
        height, width = full.shape
        scores = cv2.matchTemplate(half, small, cv2.TM_CCOEFF_NORMED)
        for _ in range(MOST):
            _, score, _, (x, y) = cv2.minMaxLoc(scores)
            if score < COARSE:
                break
            scores[max(0, y - 8):y + 9, max(0, x - 8):x + 9] = -1
            left, top = max(0, 2 * x - 4), max(0, 2 * y - 4)
            around = white[top:top + height + 8, left:left + width + 8]
            if around.shape[0] < height or around.shape[1] < width:
                continue
            _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(around, full, cv2.TM_CCOEFF_NORMED))
            x, y = left + x + dx, top + y + dy
            if (score >= THRESHOLD[kind] and 0 <= x < image.shape[1] and 0 <= y < image.shape[0]
                    and tier[int(y), int(x)]):
                found.append((x, y, kind, round(float(score), 3)))
    kept = []
    for mark in sorted(found, key=lambda mark: -mark[3]):
        if all(max(abs(mark[0] - other[0]), abs(mark[1] - other[1])) > APART for other in kept):
            kept.append(mark)
    return kept


def score(image, x, y, kind):
    """这一点上还像不像这种标记(只看附近几像素)。"""
    full, _, (dx, dy) = TEMPLATES[kind]
    height, width = full.shape
    left, top = int(round(x - dx)) - 6, int(round(y - dy)) - 6
    around = _whiteness(image[max(0, top):top + height + 12, max(0, left):left + width + 12])
    if around.shape[0] < height or around.shape[1] < width:
        return 1.0
    return float(cv2.matchTemplate(around, full, cv2.TM_CCOEFF_NORMED).max())
