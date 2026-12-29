"""Time-based drawing state. Never delay, replay or mutate an engine step."""
from dataclasses import dataclass
from math import cos, pi, sin

from .engine import View


SLIDE = .120
FLASH = .145
FILL = .095


def _elapsed(now, start, duration):
    return min(1., max(0., (now - start) / duration))


def _fraction(view):
    return view.progress[0] / view.progress[1] if view.progress else 0.


@dataclass(frozen=True, slots=True)
class MotionFrame:
    breath: float
    slide: float
    pop: float
    entering: float
    previous: str
    exit_alpha: float
    feedback: str
    flash: float
    progress: float
    progress_alpha: float


class GuideMotion:
    """One transition per effect, regardless of how many keys arrived between paints."""

    def __init__(self):
        self._reset(0., 0.)

    def _reset(self, progress, now):
        self._start = now
        self._slide = self._flash = self._fill = -float('inf')
        self._previous = self._feedback = ''
        self._from = self._to = progress
        self._compact = self._finishing = False

    def change(self, old: View | None, new: View, now: float):
        if old is None or not new.active or (old.stopped and not new.stopped):
            self._reset(_fraction(new), now)
            return
        if old.stopped:
            return  # an updated portrait or concerto must not cut off the final flash
        if not old.active:
            # The first attack and the fight notification can share a log batch.
            self._reset(_fraction(old), now)

        delta = new.step_id - old.step_id
        signal = new.feedback_id != old.feedback_id
        if delta or new.stopped:
            # A fast second press supersedes the first transition. Never chase
            # the new position from two or more cells behind the live queue.
            self._compact = delta != 1 or now - self._slide < SLIDE
            self._previous = '' if self._compact or old.current == new.current else old.current
            self._slide = now if delta > 0 and not new.stopped else -float('inf')
            self._flash = -float('inf')
            self._finishing = bool(old.progress and not new.progress and delta == 1
                                   and signal and new.feedback == 'success')
            self._from = self._progress(now) if self._finishing else 0.
            self._to = 1. if self._finishing else _fraction(new)
            self._fill = now if self._to else -float('inf')
        elif new.progress != old.progress:
            self._from = self._progress(now)
            self._to = _fraction(new)
            self._fill = now
        if signal:
            self._feedback = new.feedback
            self._flash = now

    def _progress(self, now):
        t = _elapsed(now, self._fill, FILL)
        return self._to + (self._from - self._to) * (1 - t) ** 3

    def moving(self, now):
        return now < max(self._slide + SLIDE, self._flash + FLASH, self._fill + FILL)

    def frame(self, now: float) -> MotionFrame:
        t = _elapsed(now, self._slide, SLIDE)
        slide = (1 - t) ** 3
        flash = 1 - _elapsed(now, self._flash, FLASH)
        return MotionFrame(
            breath=.5 - .5 * cos((now - self._start) * pi),  # two-second cycle
            slide=slide * (.32 if self._compact else 1),
            pop=sin(t * pi) * (.04 if self._compact else .09) if t < 1 else 0.,
            entering=1 - slide * (.4 if self._compact else .95),
            previous=self._previous,
            exit_alpha=max(0., 1 - t * 1.5),
            feedback=self._feedback,
            flash=flash * (2 - flash),
            progress=self._progress(now),
            progress_alpha=min(1., (1 - t) * 2) if self._finishing else 1.,
        )
