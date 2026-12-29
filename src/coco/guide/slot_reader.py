"""快速确认三人队上场号位，只处理右侧队伍数字所在的窄条。"""
from pathlib import Path

import cv2

from ok import Box, FeatureSet
from ok.feature.FeatureSet import read_feature_crops


_TEMPLATES = Path(__file__).resolve().parents[3] / 'assets' / 'templates'
_NUMBERS = ('char_1_text', 'char_2_text', 'char_3_text')


class SlotReader:
    def __init__(self):
        self._matcher = FeatureSet(False, None, 0, 0)
        self._size = self._region = self._candidate = None
        self._digits = []

    def region(self, width: int, height: int) -> tuple[int, int, int, int] | None:
        """客户区物理像素。用原始客户区尺寸定位数字，再将搜索框平移到小图内。"""
        if self._size == (width, height):
            return self._region
        self._size = width, height
        self._region = self._candidate = None
        if width < 1280 or height < 720:
            return None
        features, *_ = read_feature_crops(str(_TEMPLATES), width, height, target_category_name=_NUMBERS)
        if len(features) != 3:
            return None
        margin = max(2, round(min(width / 1920, height / 1080) * 2))
        left = min(f.x for f in features.values()) - margin
        top = min(f.y for f in features.values()) - margin
        right = max(f.x + f.width for f in features.values()) + margin
        bottom = max(f.y + f.height for f in features.values()) + margin
        self._digits = []
        for name in _NUMBERS:
            f = features[name]
            box = Box(f.x - left - margin, f.y - top - margin, f.width + 2 * margin, f.height + 2 * margin)
            self._digits.append((box, f.mat))
        self._region = left, top, right - left, bottom - top
        return self._region

    def read(self, crop, at: float) -> int | None:
        """从两个未上场角色的白底数字推断号位。缺字、三字同时出现或过渡帧留给完整识别。"""
        previous, self._candidate = self._candidate, None
        if self._region is None or crop is None:
            return None
        _, _, width, height = self._region
        if crop.shape != (height, width, 3):
            return None
        shown = []
        strong = True
        for slot, (box, template) in enumerate(self._digits, 1):
            # 模板已按客户区缩放，直接传入，避免按小图尺寸重新缩放或发出调试框。
            hits = self._matcher.find_one_feature(crop, None, box=box, template=template, threshold=.60, limit=1)
            if not hits:
                continue
            hit = hits[0]
            # 归一化相关度对整体变暗不敏感，淡出的数字不应确认切人。
            mean, std = cv2.meanStdDev(hit.crop_frame(crop))
            if hit.confidence < .69 or mean.min() < 150 or std.min() < 25:
                return None
            shown.append(slot)
            strong = strong and hit.confidence >= .8
        if len(shown) != 2:
            return None
        active = 1 + 2 + 3 - sum(shown)
        self._candidate = active, at
        if strong or (previous and previous[0] == active and 0 < at - previous[1] <= .15):
            return active
        return None
