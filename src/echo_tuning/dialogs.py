"""Recognize only the dialogs expected after Enhance and Tune."""
import re

_TITLE = re.compile(r'^(?:升[级級]|[调調][谐諧])成功$')
_RETURN = re.compile(r'^[点點][击擊]任意(?:位置|空白[处處])返回$')
_NOTICE = re.compile(r'^(?:本次登[录錄入])?不再提示$')
_LINES = ((.455, .244, .544, .301), (.441, .839, .551, .881), (.453, .619, .561, .657))


def _matches(box, pattern):
    return box is not None and bool(pattern.search(''.join(box.name.split())))


def read_dialog(task):
    """Return (dialog kind, button) or None. Never confirm unrelated warnings."""
    lines = [task.box_of_screen(*region, hcenter=True) for region in _LINES]
    try:
        title, back, notice = task.ocr_batch(lines, threshold=.85)
    except (ValueError, RuntimeError):
        title = back = notice = None
    if not (_matches(title, _TITLE) and _matches(back, _RETURN)) and not _matches(notice, _NOTICE):
        boxes = task.ocr(.26, .18, .74, .96, match=[_TITLE, _RETURN, _NOTICE])
        title, back, notice = (next((b for b in boxes if _matches(b, pattern)), None)
                               for pattern in (_TITLE, _RETURN, _NOTICE))
    if _matches(title, _TITLE):
        kind = 'upgrade' if title.name.startswith('升') else 'tune'
        # Some clients show the title before the page accepts a click.
        return (kind, back) if _matches(back, _RETURN) else (kind + '_title', title)
    if _matches(back, _RETURN):
        return 'return', back
    if _matches(notice, _NOTICE) and task.ocr(.22, .245, .78, .42, match=re.compile('材料溢出')):
        if confirm := task.find_confirm():
            return 'overflow', confirm[0]
    return None
