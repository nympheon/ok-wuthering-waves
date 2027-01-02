"""Local, human-editable .axis files; never import them as team code."""
import json
import os
from dataclasses import asdict
from pathlib import Path

from ok import Config

from .model import parse


def _write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(content, encoding='utf-8')
    os.replace(tmp, path)


class GuideStore:
    def __init__(self, root=None):
        self.root = Path(root) if root is not None else Path(Config.config_folder) / 'manual_guide'
        self._settings = self.root / 'settings.json'
        try:
            settings = json.loads(self._settings.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            settings = {}
        self._settings_data = settings if isinstance(settings, dict) else {}

    def _path(self, name):
        if (not name or len(name) > 96 or name != name.strip() or name.endswith('.')
                or any(c in '<>:"/\\|?*' or ord(c) < 32 for c in name)
                or os.path.isreserved(name + '.axis')):
            raise ValueError('轴名称不是有效的 Windows 文件名，请换一个名称')
        return self.root / (name + '.axis')

    def names(self):
        return sorted((f.stem for f in self.root.glob('*.axis') if f.is_file()), key=str.casefold)

    def load(self, name):
        return self._path(name).read_text(encoding='utf-8-sig')

    def save(self, name, text):
        parse(text)
        _write(self._path(name), text)

    def delete(self, name):
        self._path(name).unlink()
        if self.selected == name:
            self.selected = ''

    def _set(self, key, value):
        if self._settings_data.get(key) != value:
            updated = {**self._settings_data, key: value}
            _write(self._settings, json.dumps(updated, ensure_ascii=False, indent=2))
            self._settings_data = updated

    @property
    def selected(self):
        return self._settings_data.get('selected', '')

    @selected.setter
    def selected(self, value):
        self._set('selected', value)

    @property
    def hotkey(self):
        return self._settings_data.get('hotkey', 'F8')

    @hotkey.setter
    def hotkey(self, value):
        self._set('hotkey', value)

    @property
    def layout(self):
        from .overlay import GuideLayout
        try:
            value = self._settings_data.get('layout', {})
            return GuideLayout(
                x=min(1., max(0., float(value.get('x', .5)))),
                y=min(1., max(0., float(value.get('y', .12)))),
                scale=min(140, max(75, int(value.get('scale', 100)))),
                opacity=min(100, max(45, int(value.get('opacity', 90)))),
                count=min(4, max(1, int(value.get('count', 3)))),
            )
        except (AttributeError, TypeError, ValueError):
            return GuideLayout()

    @layout.setter
    def layout(self, value):
        self._set('layout', asdict(value))
