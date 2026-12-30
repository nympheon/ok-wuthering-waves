"""角色走了多少: 小地图上的地面一直跟着滚, 看它一张比一张挪了多少, 比左下角的坐标(0.1 秒一次、只有整数)细得多。

只有相对的, 时间长了会偏, 准的位置还是水印给的, 合起来见 track。
"""
import cv2
import numpy as np

from .minimap import CENTER_X, CENTER_Y

HALF = 96  # 看圆心周围这么多像素
FAR = 12  # 挪了这么多像素就换一张当底
GOOD, POOR = .7, .45  # 像到这个程度才算看清; 不到 POOR 就是没看清

_left, _top = int(CENTER_X - HALF), int(CENTER_Y - HALF)
_y, _x = np.mgrid[:2 * HALF, :2 * HALF]
_away = np.hypot(_x + _left - CENTER_X, _y + _top - CENTER_Y)
_WEIGHT = (np.clip((HALF - _away) / 14, 0, 1) * np.clip((_away - 26) / 10, 0, 1)).astype(np.float32)  # 中间是角色箭头


def _ground(image):
    """只留地面的纹理, 去掉大片的明暗(镜头扇形)和亮的图标。"""
    gray = cv2.cvtColor(image[_top:_top + 2 * HALF, _left:_left + 2 * HALF], cv2.COLOR_BGR2GRAY).astype(np.float32)
    return np.clip(cv2.GaussianBlur(gray, (0, 0), 1) - cv2.GaussianBlur(gray, (0, 0), 6), -18, 18)


def _shift(before, after, guess):
    """after 里的地面比 before 挪了多少像素, 和有多像; 没有纹理是 (None, 0)。"""
    moved = np.array(guess, float)
    for _ in range(6):
        view = cv2.warpAffine(after, np.float32([[1, 0, moved[0]], [0, 1, moved[1]]]), (2 * HALF, 2 * HALF),
                              flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP)
        across, down = (cv2.Sobel(view, cv2.CV_32F, *way, scale=.125) for way in ((1, 0), (0, 1)))
        off = view - before
        weight = _WEIGHT / (1 + (off / 4) ** 2)
        bend = np.array([[(weight * across * across).sum(), (weight * across * down).sum()],
                         [(weight * across * down).sum(), (weight * down * down).sum()]])
        if np.linalg.det(bend) < 1:
            return None, 0
        step = np.linalg.solve(bend, ((weight * across * off).sum(), (weight * down * off).sum()))
        moved -= step
        if np.hypot(*step) < .01:
            break
    alike = (_WEIGHT * before * view).sum() / np.sqrt(
        (_WEIGHT * before * before).sum() * (_WEIGHT * view * view).sum() + 1e-9)
    return moved, float(alike)


class Roll:
    def __init__(self):
        self.forget()

    def forget(self):
        self._base = self._last = None  # 拿来比的那张, 上一张
        self._moved, self._speed = np.zeros(2), np.zeros(2)  # 比 _base 挪了多少像素, 上一张到这一张挪了多少

    def step(self, image):
        """看一张小地图, 返回比上一张往东、往南走了多少像素; 没看清是 None。"""
        view, last = _ground(image), self._last
        self._last = view
        if last is None:
            self._base = view
            return None
        moved, alike = _shift(self._base, view, self._moved + self._speed)
        if alike < POOR:  # 猜得太偏, 从上一张重新来
            moved, alike = _shift(last, view, (0, 0))
            if alike < POOR:
                self.forget()
                return None
            moved += self._moved
        self._speed, self._moved = moved - self._moved, moved
        if alike < GOOD or np.hypot(*moved) > FAR:
            self._base, self._moved = view, np.zeros(2)
        return -self._speed
