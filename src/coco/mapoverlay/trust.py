"""刚读到的坐标先不算数: 亮背景下会整串读错, 站着不动时还会一直错得一样。

背景变过几次、每次从头重读都是同一个结果, 才拿来贴底图。
"""
import cv2
import numpy as np

NEEDED = 3
TELEPORT = 'teleport'


class Trust:
    def __init__(self):
        self.position, self.at = None, 0
        self._reset()

    def _reset(self):
        self.sure = False
        self._background, self._times = None, 0

    def feed(self, position, now, image, agreed, map_seen_at=0):
        """agreed: 这次从头重读也是它; map_seen_at: 最近一次看见大地图的时刻。

        读数跳开时返回 (dx, dy)(读错被纠正的量)或 TELEPORT, 没跳是 None。
        """
        jump = None
        if self.position is not None:
            elapsed = now - self.at
            moved = position[0] - self.position[0], position[1] - self.position[1]
            if max(map(abs, moved)) > 15 + 60 * min(elapsed, 2):
                jump = TELEPORT if now - max(self.at, map_seen_at) > 2 else moved
                self._reset()
        self.position, self.at = position, now
        if agreed and not self.sure:
            background = cv2.resize(image, (50, 4), interpolation=cv2.INTER_AREA).astype(np.int16)
            if self._background is None or np.abs(background - self._background).mean() > 8:
                self._background = background
                self._times += 1
                self.sure = self._times >= NEEDED
        return jump
