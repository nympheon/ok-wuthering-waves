"""Read one Echo screen without advancing the frame or sending input."""

import re
import unicodedata

import cv2
import numpy as np
from ok.feature.Box import Box

from src.echo_tuning.policy import DAMAGE_TIERS, RATE_TIERS, STATS


# The same three labels are used for flat and percentage rolls in-game.
_FLAT = {'攻击', '生命', '防御'}
_COMMON_PERCENT = (6.4, 7.1, 7.9, 8.6, 9.4, 10.1, 10.9, 11.6)
_TIERS = {
    '暴击': RATE_TIERS,
    '暴击伤害': DAMAGE_TIERS,
    '共鸣效率': (6.8, 7.6, 8.4, 9.2, 10.0, 10.8, 11.6, 12.4),
    '防御百分比': (8.1, 9.0, 10.0, 10.9, 11.8, 12.8, 13.8, 14.7),
    '生命': (320, 360, 390, 430, 470, 510, 540, 580),
    '攻击': (30, 40, 50, 60),
    '防御': (40, 50, 60, 70),
}
_SIMPLIFY = str.maketrans('擊傷鳴禦強輔諧調', '击伤鸣御强辅谐调')
_ALIASES = {'暴击率': '暴击', '攻击力': '攻击', '生命值': '生命', '防御力': '防御'}
_LEVEL = r'\+(0|[1-9]|1[0-9]|2[0-5])'


def _clean(text):
    return ''.join(unicodedata.normalize('NFKC', text).translate(_SIMPLIFY).split())


def shackle_closed(frame, lock_box):
    """Read the bridge on the existing 23×26 lock template, after matching its body."""
    icon = cv2.cvtColor(lock_box.crop_frame(frame), cv2.COLOR_BGR2GRAY)
    right = cv2.resize(icon, (23, 26))[4:10, 13:19]
    darkest_row = right.max(axis=1).min()
    if darkest_row >= 180:
        return True
    if darkest_row <= 90:
        return False
    return None


def _level_text(task, bag):
    # In the bag read the selected item's detail panel, never a nearby grid card.
    frame = task.frame
    if frame is None:
        return ''
    h, w = frame.shape[:2]
    area = (.884, .220, .965, .272) if bag else (.086, .145, .205, .22)
    boxes = task.ocr(*area, frame=frame)
    if not bag:
        # Leave the detector some padding above the digits, then exclude the name.
        boxes = [b for b in boxes if .165 * h < b.y + b.height / 2 < .21 * h]
        if boxes and min(b.x for b in boxes) > .118 * w:
            return ''  # Only the right half of a preview was detected.
    if not boxes or any(b.confidence < .85 for b in boxes):
        return ''
    return ''.join(_clean(b.name) for b in sorted(boxes, key=lambda b: b.x))


def read_level(task, bag=False) -> int | None:
    """Only accept a single displayed level. An upgrade preview is not a result."""
    text = _level_text(task, bag)
    if text == '+25MAX':
        return 25
    match = re.fullmatch(_LEVEL, text)
    return int(match[1]) if match else None


def read_preview(task, current: int | None = None) -> int | None:
    """Read the target in the explicit current → target preview after adding EXP."""
    match = re.fullmatch(_LEVEL + r'[>》»→⇒]{1,2}' + _LEVEL + r'(MAX)?', _level_text(task, False))
    if not match:
        return None
    source, target = int(match[1]), int(match[2])
    if current is not None and source != current:
        return None
    if source < target and (not match[3] or target == 25):
        return target
    return None


def _stat(label, value):
    name = _clean(label).strip('·•★✦*')
    name = _ALIASES.get(name, name)
    number = _clean(value)
    if not re.fullmatch(r'\+?[1-9][0-9]{0,2}(?:\.[0-9])?%?', number):
        return None
    if name in _FLAT:
        if number.endswith('%'):
            name += '百分比'
        elif '.' in number:
            return None
    elif not number.endswith('%') or name.endswith('百分比'):
        return None
    amount = float(number.removesuffix('%'))
    if name in STATS and amount in _TIERS.get(name, _COMMON_PERCENT):
        return name, amount
    return None


def _line_boxes(frame, expected):
    """Locate bright digits in the value column before using recognition-only OCR."""
    h, w = frame.shape[:2]
    top = round(.29 * h)
    ink = cv2.cvtColor(frame[top:round(.53 * h), :round(.36 * w)], cv2.COLOR_BGR2GRAY) >= 160
    # Ignore the tail of the second main stat, just above the first substat.
    start = round(.304 * h) - top
    digits = ink[start:, round(.295 * w):round(.356 * w)]
    rows = np.flatnonzero(digits.sum(axis=1) >= .003 * w)
    bands = np.split(rows, np.flatnonzero(np.diff(rows) > 2) + 1)
    centers = [start + (int(b[0]) + int(b[-1]) + 1) // 2
               for b in bands if .008 * h <= len(b) < .027 * h]
    if len(centers) != expected:
        return None
    # Two observed layouts differ by nearly half a row. Never infer one from resolution.
    first = (top + centers[0]) / h
    if abs(first - .333) < .005:
        columns = ((.127, .246), (.291, .350))
    elif abs(first - .314) < .005:
        columns = ((.113, .237), (.307, .358))
    else:
        return None
    if any(not .034 * h < gap < .045 * h for gap in np.diff(centers)):
        return None
    boxes = []
    half, pad = round(.015 * h), round(.004 * w)
    for center in centers:
        for x1, x2 in columns:
            left = round(x1 * w)
            line = ink[center - half:center + half, left:round(x2 * w)]
            xs = np.flatnonzero(line.sum(axis=0) >= .002 * h)
            if not len(xs):
                return None
            x = left + int(xs[0]) - pad
            boxes.append(Box(x, top + center - half, int(xs[-1] - xs[0]) + 1 + 2 * pad, 2 * half))
    return boxes


def _parse_pairs(names, values, expected, height, threshold):
    if len(names) != expected or len(values) != expected:
        return None
    pairs = []
    seen = set()
    previous_y = None
    for label, value in zip(names, values):
        if label is None or value is None or min(label.confidence, value.confidence) < threshold:
            return None
        y = (label.y + label.height / 2) / height
        if abs(y - (value.y + value.height / 2) / height) > .011:
            return None
        if previous_y is None and not .303 <= y <= .35:
            return None
        if previous_y is not None and not .026 <= y - previous_y <= .052:
            return None
        previous_y = y
        pair = _stat(label.name, value.name)
        if pair is None or pair[0] in seen:
            return None
        seen.add(pair[0])
        pairs.append(pair)
    return tuple(pairs)


def read_stats(task, expected: int, *, verify=False) -> tuple[tuple[str, float], ...] | None:
    """Read all unlocked rows in order. A missing or ambiguous cell invalidates the frame."""
    if not 1 <= expected <= 5:
        return None
    frame = task.frame
    if frame is None:
        return None
    h, w = frame.shape[:2]
    if not verify and (boxes := _line_boxes(frame, expected)):
        try:
            lines = task.ocr_batch(boxes, frame=frame)
        except (ValueError, RuntimeError):  # Unsupported backend or inconsistent number of lines.
            lines = []
        result = _parse_pairs(lines[::2], lines[1::2], expected, h, .93)
        if result:
            return result

    # Use the same capture. Independent nearest-neighbor pairing can steal the
    # following row's number when one of the values is unreadable.
    names, values = [], []
    for box in task.ocr(.09, .30, .40, .53, frame=frame):
        text = _clean(box.name)
        if '辅音' in text or '调谐' in text or text.startswith('强化至') or text in ('+', '·', '•', '✦'):
            continue
        (names if box.x < .26 * w else values).append(box)
    names.sort(key=lambda b: b.y)
    values.sort(key=lambda b: b.y)
    return _parse_pairs(names, values, expected, h, .85)
