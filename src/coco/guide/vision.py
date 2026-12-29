"""前台跟轴只读观察。工作线程独占截图、模板缓存和结算标题识别器。"""
import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import cv2

from ok import Box, FeatureSet, find_color_rectangles, og
from ok.device.capture_methods.bitblt_utils import BitBltCtxDummy, capture_desktop_by_bitblt, clean_up_desktop_bitblt
from ok.feature.FeatureSet import adjust_coordinates
from ok.util.window import is_foreground_window
from src.coco.concerto import con_hud_visible, con_colors, measure_con_arc
from src.coco.mapoverlay import grab
from src.coco.thread_priority import pin_background_thread_to_ecores
from .slot_reader import SlotReader

_LOG = logging.getLogger(__name__)
_TEMPLATES = Path(__file__).resolve().parents[3] / 'assets' / 'templates'
_NUMBERS = ['char_1_text', 'char_2_text', 'char_3_text']
_SKILLS = {'E': 'box_resonance', 'Q': 'box_echo', 'R': 'box_liberation'}


@dataclass(frozen=True)
class VisualSample:
    at: float
    slot: int | None = None
    names: dict[int, str] = field(default_factory=dict)
    fighting: bool = False
    settled: bool = False
    cooldowns: frozenset[str] = frozenset()
    concerto: float | None = None
    error: str = ''


class _Templates(FeatureSet):
    def _draw_boxes_enabled(self):
        # 即使任务开了调试框，也不把观察线程的匹配框投到游戏上。
        return False


def _cooldown(frame, box):
    from src.combat.cooldown import looks_like_alternate_digits

    # 老版布局有一部分数字落在技能框左边。亮起的图标也有近似数字的笔画，
    # 先剔除大面积白色，再按战斗模块的基线查找小数点及两边的数字。
    h = box.height
    area = Box(box.x - h // 3, box.y, box.width + h // 3, h)
    image = area.crop_frame(frame)
    if h < 48:  # 低于 900p 的细笔画与暗底混色，补偿亮度，避免把一个数字拆成几段。
        image = cv2.convertScaleAbs(image, alpha=1.15)
    white = cv2.inRange(image, (241,) * 3, (255,) * 3)
    bounds = Box(0, 0, area.width, h)
    return (cv2.countNonZero(white) < .09 * h * h and
            any(looks_like_alternate_digits(image, bounds, dim) for dim in (True, False)))


def _region(frame, x, y, width, height, *, center=False):
    h, w = frame.shape[:2]
    return Box(*adjust_coordinates(x, y, width, height, w, h, 3840, 2160, hcenter=center)[:4])


def _concerto(frame, ring):
    image = _region(frame, 1431, 1942, 126, 126, center=True).crop_frame(frame)
    if not con_hud_visible(image):
        return None
    if ring is not None:
        return measure_con_arc(image, ring)
    # 漂泊者等属性不固定的角色，直接读环，不创建角色实例。
    return max(measure_con_arc(image, i) for i in range(len(con_colors)))


def _fighting(frame, features):
    from src.combat.CombatCheck import boss_health_color, enemy_health_color_red

    h, w = frame.shape[:2]
    scale = min(h / 2160, w / 3840)
    boss = _region(frame, 1269, 58, 1264, 142, center=True).crop_frame(frame)
    if find_color_rectangles(boss, boss_health_color, 100 * scale, 11 * scale, max_height=28 * scale):
        return True
    # 锁定与未锁定图标只差外圈，必须对比同一帧、同一位置的两个模板。
    targets = ['has_target_169', 'no_target_169'] if h == 900 else ['has_target', 'no_target']
    area = _region(frame, 2419, 1879, 730, 130)
    hits = features.find_feature(frame, targets, box=area, threshold=.65, limit=1)
    scores = {hit.name: hit.confidence for hit in hits}
    if scores.get(targets[0], 0) > max(.72, scores.get(targets[1], 0) + .006):
        return True
    # 手操可能不锁敌。用最近邻保留小怪血条的颜色，限制查找面积。
    small = cv2.resize(frame, None, fx=1 / (3 * scale), fy=1 / (3 * scale), interpolation=cv2.INTER_NEAREST)
    return bool(find_color_rectangles(small[65:-110], enemy_health_color_red, 33, 3, max_height=9))


class _Settlement:
    """仅在 HUD 持续消失后低频辨认结算页，黑屏、技能演出、普通返回按钮都不算。"""

    def __init__(self):
        self.last_hud = None
        self.next_check = 0
        self.recognizer = None

    def check(self, frame, at):
        if (self.last_hud is None or not 1.2 <= at - self.last_hud <= 15
                or at < self.next_check or self.recognizer is False):
            return False
        self.next_check = at + .8
        # 深塔、海墟的居中标题和矩阵右下角的「下一队伍」。
        lines = []
        for box in (_region(frame, 1536, 518, 768, 260, center=True), _region(frame, 2918, 1836, 845, 238)):
            area = box.crop_frame(frame)
            mask = cv2.inRange(area, (85, 145, 185), (255, 255, 255))
            if .008 < cv2.countNonZero(mask) / mask.size < .35:
                lines.append(area)
        if not lines:
            return False
        try:
            if self.recognizer is None:
                from src.ocr import create_line_recognizer
                self.recognizer = create_line_recognizer(_LOG)
            for text, confidence in self.recognizer(lines):
                if confidence >= .85 and text.replace(' ', '') in (
                        '挑战成功', '挑战失败', '挑战结束', '时间耗尽', '下一队伍',
                        '挑戰成功', '挑戰失敗', '挑戰結束', '時間耗盡', '下一隊伍'):
                    self.last_hud = None
                    return True
        except Exception:
            self.recognizer = False
            _LOG.exception('手动跟轴无法识别结算标题，继续观察队伍和技能')
        return False


class FrameReader:
    """只依赖同一张 BGR 图，不经过任务执行器、输入模块或自定义角色加载器。"""

    def __init__(self):
        from src.char.CharFactory import char_dict

        self.catalog = char_dict
        self.features = _Templates(False, None, .002, .002, template_folder=str(_TEMPLATES))
        self.results = _Settlement()
        self._candidate = None
        self._three_until = 0
        self._next_scan = 0
        self._portraits = {}

    def _slot(self, frame, at):
        hits = self.features.find_feature(frame, _NUMBERS, threshold=.69, limit=1)
        previous, self._candidate = self._candidate, None
        if len(hits) not in (1, 2):
            return None
        shown = {hit.name for hit in hits}
        slot = next(i for i, name in enumerate(_NUMBERS, 1) if name not in shown)
        if len(hits) == 1:
            # 三人队切人时可能恰好有一格被挡。只接受前两个号位的清晰数字，
            # 两个已知且不同的角色须在连续帧中一致，第三格也不能有头像或血条。
            if hits[0].confidence < .8 or _NUMBERS[2] in shown or at < self._three_until:
                return None
            self._scan(frame, at)
            if self._portraits.keys() != {1, 2} or at < self._three_until:
                return None
            members = tuple(self.catalog[name]['canonical_name'] for name in self._portraits.values())
            if members[0] == members[1]:
                return None
            third = _region(frame, 3529, 1088, 115, 45).crop_frame(frame)
            bar = cv2.inRange(third, (160,) * 3, (255,) * 3)
            if bar.mean(axis=1).max() > 125 or cv2.meanStdDev(third)[1].max() < 2:
                return None
            signature = slot, members
        else:
            self._three_until = at + 1.5
            self._scan(frame, at)
            if all(hit.confidence >= .8 for hit in hits):
                return slot
            signature = slot, ()
        self._candidate = signature, at
        if previous and previous[0] == signature and 0 < at - previous[1] <= .35:
            return slot
        return None

    def _scan(self, frame, at):
        portraits = {}
        scanned = False
        for slot in (1, 2, 3):
            box = self.features.get_box_by_name(frame, f'box_char_{slot}')
            old = self._portraits.get(slot)
            if old and self.features.find_feature(frame, old, box=box, threshold=.8, limit=1):
                portraits[slot] = old
                continue
            if at < self._next_scan:
                continue
            # 切下场的头像约一秒内有灰色遮罩，低分时空着，不能误认成别的队员。
            hits = self.features.find_feature(frame, list(self.catalog), box=box,
                                              threshold=.72 if slot == 3 else .8, limit=1)
            scanned = True
            if hits:
                if slot == 3:
                    self._three_until = at + 1.5
                best = max(hits, key=lambda hit: hit.confidence)
                if best.confidence >= .8:
                    portraits[slot] = best.name
        self._portraits = portraits
        if scanned:
            self._next_scan = at + .5

    def read(self, frame, at):
        slot = self._slot(frame, at)
        if slot is None:
            return VisualSample(at, settled=self.results.check(frame, at))
        self.results.last_hud = at
        names = {i: self.catalog[name]['cls'].__name__ for i, name in self._portraits.items()}
        ring = self.catalog.get(self._portraits.get(slot), {}).get('ring_index')
        cds = frozenset(key for key, name in _SKILLS.items()
                        if _cooldown(frame, self.features.get_box_by_name(frame, name)))
        return VisualSample(at, slot, names, fighting=_fighting(frame, self.features),
                            cooldowns=cds, concerto=_concerto(frame, ring))


def _foreground():
    manager = og.device_manager
    if grab.OFFSCREEN or not manager or manager.uses_child_session():
        return None
    device = manager.get_preferred_device()
    if not device or device.get('device') != 'windows':
        return None
    window = manager.hwnd_window
    if not window or getattr(window, 'is_child_session', False):
        return None
    hwnd = window.hwnd
    if (hwnd and is_foreground_window(hwnd) and not grab.user32.IsIconic(hwnd)
            and Path(window.exe_full_path or '').name.lower() == grab.GAME_EXE):
        return hwnd
    return None


class Vision:
    """整帧每秒最多十次。切人时独立观察队伍栏，不让小图等整帧、头像或 OCR。"""

    def __init__(self, callback, slot_callback=None):
        self.callback = callback
        self.slot_callback = slot_callback
        self._stop = None
        self._wake = threading.Event()
        self._watch = None

    def start(self):
        if self._stop is None:
            self._stop = threading.Event()
            threading.Thread(target=self._run, args=(self._stop,), name='guide-vision', daemon=True).start()
            if self.slot_callback:
                threading.Thread(target=self._slots, args=(self._stop,), name='guide-slots', daemon=True).start()

    def stop(self):
        if self._stop is not None:
            self._stop.set()
            self._watch = None
            self._wake.set()
            self._stop = None

    def watch_switch(self, hwnd):
        # Repeat presses extend this short burst, never queue more workers.
        self._watch = hwnd, time.monotonic() + .22
        self._wake.set()

    def _slots(self, stop):
        pin_background_thread_to_ecores()
        screen = BitBltCtxDummy()
        reader = None
        try:
            while not stop.is_set():
                self._wake.wait()
                self._wake.clear()
                while not stop.is_set():
                    watch = self._watch
                    if not watch:
                        break
                    hwnd, until = watch
                    started = time.monotonic()
                    if started >= until:
                        break
                    try:
                        if _foreground() != hwnd:
                            break
                        x, y, width, height = grab.client_rect(hwnd)
                        if reader is None:
                            reader = SlotReader()
                        region = reader.region(width, height)
                        if not region:
                            break
                        left, top, w, h = region
                        if stop.is_set() or _foreground() != hwnd:
                            break
                        at = time.time()
                        frame = capture_desktop_by_bitblt(screen, w, h, x + left, y + top)
                        if frame is None or stop.is_set() or _foreground() != hwnd:
                            break
                        slot = reader.read(cv2.cvtColor(frame, cv2.COLOR_BGRA2BGR), at)
                        if slot and not stop.is_set():
                            self.slot_callback(slot, at)
                    except Exception:
                        _LOG.exception('队伍栏快速识别失败，本次切人继续使用整帧与日志')
                        reader = None
                        break
                    stop.wait(max(0, .016 - (time.monotonic() - started)))
        finally:
            clean_up_desktop_bitblt(screen)

    def _run(self, stop):
        pin_background_thread_to_ecores()
        # 只借用设备管理器绑定的句柄。私有 BitBlt 上下文不抢任务帧，也不触发
        # BaseWindowsCaptureMethod.get_frame 的尺寸上报和自动调整窗口。
        screen = BitBltCtxDummy()
        reader = None
        active_window = None
        last_error = ''
        try:
            while not stop.is_set():
                started = time.monotonic()
                try:
                    hwnd = _foreground()
                    if not hwnd:
                        stop.wait(.2)
                        continue
                    x, y, width, height = grab.client_rect(hwnd)
                    if width < 1280 or height < 720:
                        raise ValueError('手动跟轴画面识别需要至少 1280×720 的本机游戏窗口')
                    if active_window != hwnd:
                        reader = FrameReader()
                        active_window = hwnd
                    if stop.is_set() or _foreground() != hwnd:
                        continue
                    at = time.time()
                    frame = capture_desktop_by_bitblt(screen, width, height, x, y)
                    if _foreground() != hwnd:
                        continue
                    if frame is None:
                        raise OSError('截不到前台游戏画面')
                    sample = reader.read(cv2.cvtColor(frame, cv2.COLOR_BGRA2BGR), at)
                    last_error = ''
                    if stop.is_set() or _foreground() != hwnd:
                        continue
                except Exception as exc:
                    error = str(exc) or type(exc).__name__
                    if error != last_error:
                        last_error = error
                        _LOG.warning('手动跟轴画面识别暂停：%s', error)
                        if not stop.is_set():
                            self.callback(VisualSample(time.time(), error=error))
                    stop.wait(1)
                    continue
                self.callback(sample)
                stop.wait(max(0, .1 - (time.monotonic() - started)))
        finally:
            clean_up_desktop_bitblt(screen)
