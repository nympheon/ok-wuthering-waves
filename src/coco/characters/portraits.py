import re
from functools import cache
from pathlib import Path

from PySide6.QtGui import QPixmap

from src.char.CharFactory import char_dict

_portrait_cache = {}


@cache
def _templates_by_label():
    folder = Path(__file__).resolve().parents[3] / 'assets' / 'templates'
    paths = {}
    for path in sorted(folder.glob('*.png')):
        match = re.match(r'(.+?)_\d+x\d+_', path.stem)
        if match:
            paths.setdefault(match[1], path)
    return paths


@cache
def _class_to_label():
    mapping = {}
    for label, info in char_dict.items():
        cls = info.get('cls')
        if cls is not None:
            mapping.setdefault(cls.__name__, getattr(label, 'value', label))
    return mapping


def character_portrait(class_name: str) -> QPixmap:
    cached = _portrait_cache.get(class_name)
    if cached is not None:
        return cached
    label = _class_to_label().get(class_name)
    path = _templates_by_label().get(label) if label is not None else None
    pixmap = QPixmap(str(path)) if path is not None else QPixmap()
    _portrait_cache[class_name] = pixmap
    return pixmap
