"""悬浮大地图那个进程的入口: python -m src.coco.mapoverlay.app <设置 JSON> <底图目录>。

和主程序用标准输入输出说话, 一行一条 JSON:
- 收: {"set": {设置}} / {"do": "clear" | "replan" | "quit"} / {"trail": 见 trails.CHANGES, "target": ...};
  输入断了(主程序没了)就退出
- 发: {"settings": {...}} 热键改了设置、挪了位置 / {"status": {...}} 状态有变化 / {"off": true} 按了 Ctrl+Alt+Q
  / {"done": "clear" | "replan", "result": ...} 做完了
"""
import json
import os
import sys
import threading
from pathlib import Path

import cv2
from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication

from . import CLEAR, KEEP, REPLAN, clean_settings, trails
from .beacon import Beacon
from .editor import Editor
from .window import Hotkeys, MapWindow
from .worker import Worker

STATUS_MS = 200


class Link(QObject):
    """和主程序说话。"""

    heard = Signal(dict)
    lost = Signal()

    def __init__(self):
        super().__init__()
        self._sending = threading.Lock()  # 后台线程也会发

    def listen(self):
        threading.Thread(target=self._read, name='map-overlay-link', daemon=True).start()

    def _read(self):
        try:
            for line in sys.stdin:
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if isinstance(message, dict):
                    self.heard.emit(message)
        except (OSError, ValueError):
            pass
        self.lost.emit()

    def send(self, **message):
        try:
            with self._sending:
                sys.stdout.write(json.dumps(message) + '\n')
                sys.stdout.flush()
        except (OSError, ValueError):  # 主程序没了
            pass


class Overlay(QObject):
    """把窗口、热键、后台线程和主程序连起来。"""

    def __init__(self, settings, folder, link):
        super().__init__()
        self.settings, self.link = clean_settings(settings), link
        self.worker = Worker(folder)
        self.worker.keep = self.settings[KEEP]
        self.worker.on_done = lambda what, result: link.send(done=what, result=result)
        self.window = MapWindow(self.worker, self.settings)
        self.beacon = Beacon(self.worker, self.settings)
        self.editor = Editor(self.worker, self.settings)
        self.editor.moved.connect(lambda: link.send(settings=self.settings))
        self.hotkeys = Hotkeys(self.window, self.worker, self.editor)
        self.hotkeys.changed.connect(lambda: link.send(settings=self.settings))
        self.hotkeys.quit_asked.connect(self._turned_off)
        link.heard.connect(self._hear)
        link.lost.connect(QApplication.quit)
        self._reported = None
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._report)
        self._timer.start(STATUS_MS)
        self.worker.start()

    def _turned_off(self):
        self.link.send(off=True)
        QApplication.quit()

    def _hear(self, message):
        if 'location' in message:
            self.worker.location_hint(message['location'], message['expires'])
        if isinstance(message.get('set'), dict):
            self.settings.update(clean_settings({**self.settings, **message['set']}))
            self.worker.keep = self.settings[KEEP]
        if message.get('trail') in trails.CHANGES:
            self.worker.edit(message['trail'], message['target'])
        if message.get('do') == CLEAR:
            self.worker.clear()
        elif message.get('do') == REPLAN:
            self.worker.replan()
        elif message.get('do') == 'quit':
            QApplication.quit()

    def _report(self):
        worker, atlas = self.worker, self.worker.atlas
        marks = atlas.own(atlas.marks)
        status = {'state': worker.state, 'found': worker.position is not None, 'sure': worker.sure,
                  'tiles': atlas.tiles, 'marks': len(marks), 'kept': sum(mark['kept'] for mark in marks),
                  'map': atlas.map, 'maps': trails.spread(marks), 'trails': trails.listing(atlas), 'trail': atlas.trail, 'mix': trails.mixed(atlas),
                  'lost': trails.lost(atlas), 'busy_keys': self.window.busy_keys, 'edit_key': self.hotkeys.edit_key, 'error': worker.error}
        if status != self._reported:
            self._reported = status
            self.link.send(status=status)

    def close(self):
        self._timer.stop()
        self.hotkeys.release()
        self.editor.finish()
        self.beacon.close()
        self.window.close()
        self.worker.stop()


def main(arguments):
    os.environ['QT_ENABLE_HIGHDPI_SCALING'] = '0'
    cv2.setNumThreads(3)
    sys.setswitchinterval(.001)  # 看画面的线程忙着的时候, 光标也要按时挪
    settings, folder = json.loads(arguments[0]), Path(arguments[1])
    app = QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(False)
    link = Link()
    overlay = Overlay(settings, folder, link)
    link.listen()
    code = app.exec()
    overlay.close()
    return code


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
