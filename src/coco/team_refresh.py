"""Recheck party portraits during a single Auto Combat run."""

import time

from src.char.CharFactory import _find_registered_char, char_dict, find_best_portrait, has_team_snapshots


class TeamChangedException(BaseException):
    """Unwind workshop rotations, including ones that catch Exception."""


def _third_portrait(task):
    box = task.get_box_by_name('box_char_3')
    if len(task.chars) == 3 and task.chars[2] is not None:
        previous = char_dict.get(task.chars[2].char_name)
        if previous and _find_registered_char(task, box, previous, threshold=TeamRefresh.KEEP_THRESHOLD):
            return previous['canonical_name']
    match = find_best_portrait(task, box, threshold=TeamRefresh.NEW_THRESHOLD)
    return char_dict[match.name]['canonical_name'] if match is not None else None


def _obscured_party_slot(task):
    """Only after a third portrait contradicts the HUD, recheck glyphs without their border."""
    frame = task.executor.nullable_frame()
    if frame is None:
        return None
    shown = []
    for name in ('char_1_text', 'char_2_text', 'char_3_text'):
        # A darkened border can obscure a digit while the glyph itself is unambiguous.
        # Keep the 0.8 threshold and restrict the search to the digit's original position.
        glyph = task.get_feature_by_name(name).mat
        border = max(1, min(glyph.shape[:2]) // 14)
        inner = glyph[border:-border, border:-border]
        shown.append(task.find_one(name, box=task.get_box_by_name(name), template=inner,
                                   frame=frame, threshold=0.8) is not None)
    return shown.index(False) if sum(shown) == 2 else None


def resolve_roster(task, team):
    """Keep stable parties immediate. Require extra evidence only for a short HUD."""
    visible, index, count = team
    previous = getattr(task, '_short_party_at', None)
    task._short_party_at = None
    # Frozen endgame teams already reject partial loads and retry on a fresh frame.
    if not visible or count != 2 or len(task.chars) != 3 or has_team_snapshots(task):
        return team
    if _third_portrait(task):
        current = _obscured_party_slot(task)
        if current is None:
            return False, -1, count
        return True, current, 3
    if task.chars[2] is None:
        return team
    frame_at = getattr(task.executor, '_last_frame_time', None)
    task._short_party_at = frame_at
    confirmed = previous is not None and frame_at is not None and frame_at != previous
    return confirmed, index, count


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
        self._party_refresh_seq = None

    def check(self, task):
        now = time.monotonic()
        if not getattr(task, '_in_combat', False) or task.in_liberation:
            return
        log_state_fn = getattr(task, 'log_state', None)
        log_state = log_state_fn() if log_state_fn is not None else None
        if log_state is not None:
            if self._party_refresh_seq is None:
                self._party_refresh_seq = log_state.party_refresh_seq
            elif log_state.party_refresh_seq != self._party_refresh_seq:
                self._party_refresh_seq = log_state.party_refresh_seq
                event = log_state.recent_event('team_refresh', getattr(task, 'combat_start', 0))
                if event and event.get('phase') == 'end':
                    self.next_check = 0
        if now < self.next_check:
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

        # A changed party size can leave the first two portraits untouched.
        had_third = len(task.chars) == 3 and task.chars[2] is not None
        if (count == 3) != had_third:
            portrait = _third_portrait(task)
            signature = (count, portrait)
            if (count == 3) == bool(portrait):
                if signature == self.pending and frame_at is not None:
                    raise TeamChangedException(f'队伍人数已变为 {count}')
                self.pending = signature
            else:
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
            match = find_best_portrait(task, box, threshold=self.NEW_THRESHOLD)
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
