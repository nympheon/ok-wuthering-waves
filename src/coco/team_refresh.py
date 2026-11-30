"""Recheck party portraits during a single Auto Combat run."""

import time

from src.char.CharFactory import _find_registered_char, char_dict, char_names


class TeamChangedException(BaseException):
    """Unwind workshop rotations, including ones that catch Exception."""


class TeamRefresh:
    CHECK_INTERVAL = 1.5
    RETRY_INTERVAL = 0.25
    KEEP_THRESHOLD = 0.72
    NEW_THRESHOLD = 0.80
    SINGLE_THRESHOLD = 0.85

    def __init__(self):
        self.next_check = 0
        self.pending = ()
        self.last_frame_at = None

    def check(self, task):
        now = time.monotonic()
        if not getattr(task, '_in_combat', False) or task.in_liberation or now < self.next_check:
            return
        self.next_check = now + self.CHECK_INTERVAL
        if task.frame is None:
            return
        frame_at = getattr(task.executor, '_last_frame_time', None)
        if frame_at is not None and frame_at == self.last_frame_at:
            self.next_check = now + self.RETRY_INTERVAL
            return
        self.last_frame_at = frame_at
        visible, _, count = task.in_team()
        if not visible:
            self.pending = ()
            self.next_check = now + self.RETRY_INTERVAL
            return

        changed, recovered = [], []
        for index, char in enumerate(task.chars[:count]):
            if char is None:
                continue
            info = char_dict.get(char.char_name)
            box = task.get_box_by_name(f'box_char_{index + 1}')
            if info and _find_registered_char(task, box, info, threshold=self.KEEP_THRESHOLD):
                continue
            match = task.find_best_match_in_box(box, char_names, threshold=self.NEW_THRESHOLD)
            if match is None:
                continue
            name = char_dict[match.name]['canonical_name']
            if name != char.char_name:
                slots = changed if info else recovered
                slots.append((index, char.char_name, name, match.confidence))

        candidates = recovered or changed
        if not candidates:
            self.pending = ()
            return
        strong = any(conf >= self.SINGLE_THRESHOLD for _, _, _, conf in candidates)
        confirmed = strong if recovered else len(changed) >= 2
        signature = tuple((i, old, new) for i, old, new, _ in candidates)
        if not confirmed and (recovered or strong):
            confirmed = signature == self.pending
            self.pending = signature
            self.next_check = now + self.RETRY_INTERVAL
        else:
            self.pending = ()
        if confirmed:
            details = ', '.join(f'{i + 1}: {old} → {new} ({conf:.2f})' for i, old, new, conf in candidates)
            raise TeamChangedException(details)
