"""把 eyes(画面)、mouse(鼠标)、look(镜头朝向)、worker(角色在哪)凑到一起: 任何时刻, 世界里的一个点在游戏画面的哪里。

只在光标开着、游戏在前台时才开着看画面和听鼠标。
"""
import math
import time

import cv2

from . import HEIGHT, maps, minimap
from .camera import EYE, FOCAL, MIDDLE, locate
from .eyes import Eyes
from .look import Look, shrink
from .mouse import Mouse
from .roll import Roll

RETRY = 2  # 看画面的停了(窗口大小变了、系统不支持), 隔这么多秒再开
BEHIND = .04  # 小地图滚出来的位置比镜头跟着的早这么多秒
AT_LEAST = .3  # 镜头前面至少这么多米才算看得到


class Aim:
    def __init__(self, worker):
        self._worker = worker
        self.mouse, self.look, self._eyes, self._roll = None, None, None, Roll()
        self._game, self._tried_at = None, 0
        self.error = ''

    def run(self, wanted):
        """隔一会儿叫一次: wanted 是现在要不要看。"""
        if not wanted:
            self.stop()
            return
        if self._eyes and self._eyes.is_alive() and self._game == self._worker.game:
            return
        now = time.time()
        if self._eyes and now - self._tried_at < RETRY:
            return
        if self._eyes:
            self.error = self._eyes.error
            self._eyes.stop()
        if self.mouse is None or not self.mouse.is_alive() or self._game != self._worker.game:
            if self.mouse:
                self.mouse.stop()
            self.mouse = Mouse(self._worker.game)
            self.mouse.start()
            self.look = Look(self.mouse)
        self._tried_at, self._game = now, self._worker.game
        self._eyes = Eyes(self._game, self._see)
        self._eyes.start()

    def stop(self):
        for thread in (self._eyes, self.mouse):
            if thread:
                thread.stop()
        self._eyes = self.mouse = self.look = None

    def _see(self, pixels, when):
        look = self.look
        if look is None or self._worker.editing:
            return
        scale = pixels.shape[0] / HEIGHT
        left, top, wide, tall = (round(value * scale) for value in minimap.BOX)
        ring = pixels[top:top + tall, left:left + wide, :3]
        if ring.shape[:2] != minimap.SIZE[::-1]:
            ring = cv2.resize(ring, minimap.SIZE, interpolation=cv2.INTER_AREA if scale > 1 else cv2.INTER_LINEAR)
        about, track = look.about(when), self._worker.track
        cone = minimap.camera(ring, None if about is None else math.degrees(about))
        if cone is not None:  # 图标闪一下会有一两张看不到, 跳过就行; 隔久了 roll 和 track 自己会从头来
            moved = self._roll.step(ring)
            track.roll(when, None if moved is None else moved / maps.minimap(self._worker.atlas.map))
        look.see(None if cone is None else math.radians(cone), lambda: shrink(pixels), when, track.at(when - BEHIND))

    def place(self, target, when, scale):
        """target: (x, y, 高度), 高度不知道是 None。scale: 游戏画面一个像素是 camera 里的几倍。

        返回 (离画面正中往右多少像素, 往下多少像素, 在不在镜头前面, 角色脚下在哪, 高低准不准); 不知道镜头朝哪、角色在哪是 None。
        高低不准的时候只有左右有用。
        """
        look = self.look
        view, feet = look and look.at(when), self._worker.track.at(when - BEHIND)
        if not view or feet is None:
            return None
        yaw, pitch, sure = view
        feet = feet - (0, 0, MIDDLE)
        x, y, z = target
        right, down, front = locate((x, y, feet[2] + EYE if z is None else z), yaw, pitch, feet)
        focal = FOCAL * scale
        return (right * focal / max(front, AT_LEAST), down * focal / max(front, AT_LEAST), front > AT_LEAST, feet,
                sure and z is not None)
