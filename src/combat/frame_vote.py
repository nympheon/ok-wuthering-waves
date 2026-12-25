"""Short-interval multi-frame confirmation helpers for transient combat HUD checks."""


def can_sample_next_frame(task) -> bool:
    """Return True when the task can safely advance to a fresh frame."""
    if not callable(getattr(task, 'next_frame', None)):
        return False
    return getattr(task, 'executor', None) is not None or 'next_frame' in getattr(task, '__dict__', {})


def confirm_state(task, probe, *, target=True, frames=2, min_votes=None) -> bool:
    """Confirm a candidate state transition across consecutive frames.

    Only samples extra frames when the initial reading matches ``target``,
    keeping steady-state checks at zero extra cost.
    """
    first = bool(probe())
    if first is not target:
        return first
    if frames <= 1 or not can_sample_next_frame(task):
        return first
    required = frames if min_votes is None else min_votes
    votes = 1
    for remaining in range(frames - 1, 0, -1):
        if votes >= required:
            return target
        if votes + remaining < required:
            return not target
        task.next_frame()
        if bool(probe()) is target:
            votes += 1
    return target if votes >= required else not target
