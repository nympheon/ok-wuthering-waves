"""Interaction and progress for four-cost Echo farming."""
import re
from time import monotonic, time

from src.coco.recorder.timing import note_count, note_log_signal, note_log_visual
from src.task.BaseWWTask import f_white_color


_ABSORB = re.compile(r'吸收|吸収|흡수|absorb(?:er)?', re.I)
_RESTART = re.compile(r'重[新啟启]挑[战戰]|再次挑[战戰]|re[ -]?challenge|再挑戦|재도전|volver a desafiar', re.I)
_ENTRANCE = re.compile(r'进[入场]|進[入場]|开[启始]挑[战戰]|開[啟始]挑戰|enter|start challenge', re.I)
_CLAIM = re.compile(r'领取|領取|Claim|受け取|수령|Recoger', re.I)


def prompt(task, icon=None):
    """Classify the selected row only. An absorb row below F needs a scroll first."""
    icon = icon or task.find_f_with_text()
    if not icon:
        return 'absent'
    if task.calculate_color_percentage(f_white_color, icon) < .5:
        return 'unknown'
    area = icon.copy(x_offset=icon.width * 5.2, width_offset=icon.width * 6,
                     height_offset=4.5 * icon.height, y_offset=-.8 * icon.height)
    lines = task.ocr(box=area)
    center = icon.y + icon.height / 2
    options = [(b.y + b.height / 2 - center, b.name.strip()) for b in lines]
    current = [name for dy, name in options if abs(dy) < .8 * icon.height]
    if len(current) > 1:
        return 'unknown'
    if current and _ABSORB.search(current[0]):
        return 'absorb'
    if any(dy >= .8 * icon.height and _ABSORB.search(name) for dy, name in options):
        return 'below'
    if len(current) == 1 and _RESTART.search(current[0]):
        return 'restart'
    if any(dy >= .8 * icon.height and _RESTART.search(name) for dy, name in options):
        return 'restart_below'
    if any(_CLAIM.search(name) for name in current):
        return 'claim'
    if current and _ENTRANCE.search(current[0]):
        return 'entrance'
    return 'other' if current else 'unknown'


class EchoHunt:
    """The movement rules stay independent of the proof that an Echo was picked up."""

    farm_status = None
    _pickup_pending = False
    _pickup_uncertain = False
    _pickup_interrupted = False

    def find_f_with_text(self, target_text=None):
        if target_text is not _ABSORB:
            return super().find_f_with_text(target_text)
        # During movement only locate the row. Scrolling belongs to pick_echo, after stopping.
        icon = super().find_f_with_text()
        if icon and prompt(self, icon) in ('absorb', 'below'):
            return icon

    def _combat_resumed(self):
        # This callback also runs inside CombatCheck. Never re-enter it, retarget or load characters.
        if self._collecting_echo and (getattr(self, '_in_combat', False) or self.check_health_bar()):
            self._pickup_interrupted = True
        return self._pickup_interrupted

    def _farm_phase(self, phase, **updates):
        now = monotonic()
        old = self.farm_status or {}
        times = dict(old.get('times', {}))
        last = old.get('phase')
        if last:
            times[last] = times.get(last, 0) + now - old['since']
        info = getattr(self, 'info', {})
        elapsed = now - old.get('started', now)
        echoes = info.get('Echo Count', 0)
        self.farm_status = dict(old, started=old.get('started', now), phase=phase, since=now,
                                times=times, echoes=echoes, uncertain=info.get('Unconfirmed pickups', 0),
                                per_hour=round(echoes * 3600 / elapsed) if elapsed >= 1 else None, **updates)
        owner = getattr(getattr(self, '_executor', None), 'current_task', None)
        if owner is not None and owner is not self:
            owner.farm_status = self.farm_status

    def _pickup_clear(self):
        # A failed OCR read or a hidden HUD is not evidence of an interaction.
        if self.has_claim() or self.has_claim_stamina():
            return 'dialog'
        if not self.in_team()[0]:
            return None
        if self._combat_resumed():
            return 'combat'
        selected = prompt(self)
        return selected if selected in ('absent', 'claim', 'restart') else None

    def pick_echo(self, *, wait_for_prompt=True):
        selected = prompt(self)
        log_state_fn = getattr(self, 'log_state', None)
        if selected == 'absent' and wait_for_prompt and not self._pickup_pending and log_state_fn is not None:
            # The text can belong to a different interaction row. Only retry the
            # visual classification, never use it to choose a row or send F.
            state = log_state_fn()
            if (state is not None and state.interact_open and _ABSORB.search(state.interact_text)
                    and state.interact_at > getattr(self, '_echo_prompt_checked_at', 0)
                    and state.recent_event('interact', state.interact_at)):
                self._echo_prompt_checked_at = state.interact_at
                self.next_frame()
                selected = prompt(self)
        if not wait_for_prompt and (selected == 'unknown' or
                                    (selected in ('below', 'absorb') and self.check_health_bar())):
            return False
        if selected == 'absent':
            self._pickup_pending = False
            return False
        if self._pickup_pending:
            if selected in ('other', 'claim'):
                self._pickup_pending = False
            return False
        if selected == 'below':
            self.scroll_relative(.5, .5, 1)
        if selected in ('below', 'unknown'):
            selected = self.wait_until(lambda: prompt(self) == 'absorb', time_out=1, settle_time=0)
        elif selected != 'absorb':
            return False
        if not selected or self._combat_resumed():
            return False

        pre_state = log_state_fn() if log_state_fn is not None else None
        before_calabash = pre_state.last_calabash_at if pre_state is not None else None
        press_at = time()
        self.send_key('f')
        self._pickup_pending = True
        previous = None

        def confirmed():
            nonlocal previous
            state = self._pickup_clear()
            if state in ('dialog', 'combat'):
                return state
            if state and previous == state:
                note_log_visual(self, 'echo', press_at)
                return 'clear'
            if state and before_calabash is not None:
                snap = log_state_fn()
                if (snap is not None and snap.last_calabash_at > before_calabash
                        and snap.recent_event('calabash', press_at)):
                    note_log_signal(self, 'echo', snap, snap.last_calabash_at, used=True)
                    note_count(self, 'log_echo_hits')
                    return 'clear'
            previous = state

        result = self.wait_until(confirmed, time_out=1.5, settle_time=0)
        if result == 'dialog':
            self.send_key('esc')
            self._pickup_pending = False
        if result != 'clear':
            self._pickup_uncertain = True
            return False
        self._pickup_pending = False
        return True

    def walk_find_echo(self, backward_time=1, time_out=3):
        # Re-entering combat can also stop walk_until_f. Never send a generic F here.
        if self.walk_until_f(time_out=time_out, backward_time=backward_time, target_text=_ABSORB,
                             raise_if_not_found=False, check_combat=True):
            return not self._combat_resumed() and self.pick_echo()
        return False

    def absorb_echo_text(self, ignore_config=False):
        return _ABSORB
