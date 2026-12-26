"""Interpret a cooldown row without advancing the combat frame."""
import re

import cv2
import numpy as np

from src.task.BaseWWTask import isolate_dim_text_to_black, isolate_white_text_to_black


cd_regex = re.compile(r'\d{1,2}\.\d')
SKILLS = ('resonance', 'echo', 'liberation')


def convert_cd(text):
    """Keep the legacy one-second fallback for a malformed match."""
    try:
        return float(text.name)
    except ValueError:
        match = re.search(cd_regex, text.name)
        if match:
            return float(match.group(0))
        else:
            return 1


def looks_like_alternate_digits(frame, box, dim):
    """Two digit strokes and a decimal point on the CD baseline, not an empty icon."""
    if not isinstance(frame, np.ndarray):
        return False
    image = box.crop_frame(frame)
    if not image.size:
        return False
    h = image.shape[0]
    # Look for greyed-out digits if the row used near-white, and vice versa.
    low, high = (241, 255) if dim else (121, 240)
    mask = cv2.inRange(image[:, :, :3], (low,) * 3, (high,) * 3)
    if not cv2.countNonZero(mask):
        return False
    components = cv2.connectedComponentsWithStats(mask)[2][1:]
    digits, dots = [], []
    for x, y, w, height, area in components:
        if not .52 * h <= y + height <= .74 * h:
            continue
        if .18 * h <= height <= .37 * h and .035 * h <= w <= .30 * h:
            digits.append(x + w / 2)
        elif .02 * h <= height <= .11 * h and .02 * h <= w <= .11 * h:
            dots.append(x + w / 2)
    return len(digits) >= 2 and any(min(digits) < dot < max(digits) for dot in dots)


class CooldownReadings:
    def _slot_cd(self, box, frame, dim):
        processor = isolate_dim_text_to_black if dim else isolate_white_text_to_black
        texts = self.ocr(box=box, frame=frame, frame_processor=processor, match=cd_regex)
        return max((convert_cd(text) for text in texts), default=0.0)

    def read_skill_cd(self, name):
        box = self.get_box_by_name(f'box_{name}')
        frame = self.frame
        dim = getattr(self, '_cd_dim_text', False)
        value = self._slot_cd(box, frame, dim)
        if not value and looks_like_alternate_digits(frame, box, dim):
            return self._slot_cd(box, frame, not dim)
        return value

    def _resolve_cooldowns(self, texts, previous):
        values = dict.fromkeys(SKILLS, 0.)
        if not texts:
            return values
        slots = {name: self.get_box_by_name(f'box_{name}') for name in SKILLS}
        ambiguous = set()
        resolved = set()
        for text in texts:
            overlaps = [name for name, box in slots.items()
                        if text.x < box.x + box.width and text.x + text.width > box.x]
            if len(overlaps) == 1:
                name = overlaps[0]
                values[name] = convert_cd(text)
                resolved.add(name)
            elif len(overlaps) > 1:
                ambiguous.update(overlaps)
        # A row-wide result may omit just one dim slot. Do not change the
        # row's threshold preference or OCR every empty skill icon.
        dim = getattr(self, '_cd_dim_text', False)
        for name, box in slots.items():
            if name in ambiguous and name not in resolved:
                values[name] = self.read_skill_cd(name)
                continue
            dropped = previous.get(name, 0) > self.CD_DROP_CONFIRM_THRESHOLD and values[name] <= .2
            if name not in resolved or dropped:
                frame = self.executor.nullable_frame()
                if isinstance(frame, np.ndarray) and (dropped or looks_like_alternate_digits(frame, box, dim)):
                    alternate = self._slot_cd(box, frame, not dim)
                    if alternate:
                        values[name] = alternate
        return values

    def _cd_ocr_text(self, x1, y1, x2, y2):
        """读取 CD 数字: 先按近白阈值, 一个数字都没有时再按暗态阈值补读。

        技能图标冷却时会被整体压暗, CD 数字从纯白降到约 137 灰度(半透明白);
        近白阈值(240)会把它们和背景一起抹掉, 于是 CD 读成 0、技能被误判为可用
        而空按。命中暗态后记住状态, 稳态下每帧仍然只做一次 OCR。
        """
        dim = getattr(self, '_cd_dim_text', False)
        if dim:
            texts = self.ocr(x1, y1, x2, y2,
                             frame_processor=isolate_dim_text_to_black, match=cd_regex)
            if texts:
                return texts
            self._cd_dim_text = False
            return self.ocr(x1, y1, x2, y2,
                            frame_processor=isolate_white_text_to_black, match=cd_regex)
        texts = self.ocr(x1, y1, x2, y2,
                         frame_processor=isolate_white_text_to_black, match=cd_regex)
        if texts:
            return texts
        dim_texts = self.ocr(x1, y1, x2, y2,
                             frame_processor=isolate_dim_text_to_black, match=cd_regex)
        if dim_texts:
            self._cd_dim_text = True
        return dim_texts

    def _cd_ocr_relative_x(self, x):
        """Translate a 16:9 HUD x-coordinate to the current screen width.

        The skill row keeps its size relative to screen height, so ultrawide
        displays add horizontal space outside the 16:9 HUD layout.
        """
        screen_width = self.width_of_screen(1)
        reference_width = min(screen_width, self.height_of_screen(1) * self.CD_OCR_REFERENCE_ASPECT_RATIO)
        return 1 - (1 - x) * reference_width / screen_width
