"""主程序这头: 按开关起停悬浮地图那个进程, 传设置、收状态。界面线程里用。

设置存 configs/MapOverlay.json, 底图、标记和套装路线存 configs/map_overlay/map(都不进版本库)。
没开着的时候换路线、导入导出、清空都是这里直接改存着的文件。
"""
import json
import sys
import time
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, Signal

from ok import Config, Logger
from ok.core.events import communicate

from . import CLEAR, DEFAULTS, DONE, FAILED, FILES_BUSY, LOCAL_ONLY, ON, REPLAN, ROOT, SHOWN, clean_settings, trails
from .world import Atlas, clear_folder

logger = Logger.get_logger(__name__)

CONFIG_NAME = 'MapOverlay'
QUIT_MS = 4000  # 退出前要把底图存完
RETRY_MS, RETRIES, STEADY_SECONDS = 2000, 3, 60  # 自己退了隔多久再起、连着最多几次; 跑稳这么久就重新数


def map_folder():
    return Path(Config.config_folder).resolve() / 'map_overlay' / 'map'


def _python():
    """调试启动用的是 python.exe, 换成不弹黑框的。"""
    windowed = Path(sys.executable).with_name('pythonw.exe')
    return str(windowed if windowed.is_file() else sys.executable)


class MapOverlay(QObject):
    """changed: 开关、设置或状态变了, 界面重新取 settings 和 status 来画。

    status 是那个进程报来的(见 app.Overlay._report); 没在跑是空的, 起不来是 {'state': 'failed'}。
    done: 清空、重新规划做完了 (哪件事, 结果), 见 worker; 按热键清空的也会报。
    """

    changed = Signal()
    done = Signal(str, str)

    def __init__(self, folder=None, device_manager=None):
        super().__init__()
        self._config = Config(CONFIG_NAME, dict(DEFAULTS))
        self._folder = Path(folder or map_folder())
        self._manager = device_manager
        self._disposed = False
        self._process = None
        self._leaving = False  # 叫它退了, 还没退完
        self._waiting = []  # 这时候要换的路线, 退完再改
        self._buffer = b''
        self._fails, self._started_at = 0, 0.0
        self.status = {}
        self._log_timer = QTimer(self)
        self._log_timer.setInterval(200)
        self._log_timer.timeout.connect(self._send_location)
        self._last_location = None
        self._retry = QTimer(self)
        self._retry.setSingleShot(True)
        self._retry.setInterval(RETRY_MS)
        self._retry.timeout.connect(self._start)
        if self._manager is not None:
            communicate.adb_devices.connect(self._sync_device)
            communicate.overlay_source_changed.connect(self._sync_device)
        if self.settings[ON]:
            self._start()

    @property
    def settings(self):
        return clean_settings(self._config)

    @property
    def running(self):
        return self._process is not None

    def _stored(self):
        atlas = Atlas(self._folder, tiles=False)
        if trails.add_builtin(atlas) and not self.running:  # 开着就由那个进程存
            try:
                atlas.save_marks(self._folder)
            except OSError as error:
                logger.error('悬浮大地图预装的路线没存上', error)
        return atlas

    def lost(self):
        """清空会丢掉几个扫不回来的标记。没开着也要答得上: 清空之前要告诉玩家。"""
        return self.status['lost'] if 'lost' in self.status else trails.lost(self._stored())

    def trails(self):
        """(套装路线, 见 trails.listing; 正在走哪条; 「全部标记」在哪几张地图, 见 trails.spread)。"""
        if 'trails' in self.status:
            return self.status['trails'], self.status['trail'], self.status['maps']
        atlas = self._stored()
        return trails.listing(atlas), atlas.trail, trails.spread(atlas.own(atlas.marks))

    def mix(self):
        """几条一起走的那条, 见 trails.mixed; 不是就是 None。"""
        return self.status['mix'] if 'mix' in self.status else trails.mixed(self._stored())

    def change_trail(self, what, target):
        """换、加、删、导入路线这些, 见 trails.change。存不下是 False。"""
        if self.running and not self._leaving:
            self._send(trail=what, target=target)
            return True
        if self.running:
            self._waiting.append((what, target))
            return True
        atlas = self._stored()
        try:
            if trails.change(atlas, what, target):
                atlas.save_marks(self._folder)
        except OSError as error:
            logger.error('悬浮大地图的路线没存上', error)
            return False
        self.changed.emit()
        return True

    def points(self, number):
        """这条路线的点, 见 trails.points。没有抛 ValueError。"""
        return trails.points(self._stored(), number)

    def untouched(self, number):
        """这条是不是和预装的一模一样, 见 trails.untouched。"""
        return trails.untouched(self._stored(), number)

    def export_trail(self, number, path, author=None, version=None):
        """见 trails.write_file。存不下抛 OSError, 这条没了、没有点抛 ValueError。"""
        trails.write_file(self._stored(), number, path, author, version)

    def have(self, data):
        """data 这条路线是不是已经有了, 见 trails.have。"""
        return trails.have(self._stored(), data)

    def set(self, key, value):
        """界面上改开关或设置。"""
        settings = clean_settings({**self._config, key: value})
        if settings[key] == self._config.get(key):
            return
        self._config[key] = settings[key]
        if key == ON:
            self._fails = 0
            if settings[ON]:
                self._start()
            else:
                self._stop()
        else:
            self._send(set={key: settings[key]})
        self.changed.emit()

    def clear(self):
        """清空底图、标记和到过记录, 套装路线和它们用到的标记留着。"""
        if self.running:
            self._send(do=CLEAR)
            return
        try:
            clear_folder(self._folder, self._stored())
        except OSError as error:
            logger.error('悬浮大地图没清空', error)
            self.done.emit(CLEAR, FILES_BUSY)
        else:
            self.done.emit(CLEAR, DONE)
            self.changed.emit()

    def replan(self):
        """路线从头规划, 不动标记和底图。没开着就没有路线, 不用管。"""
        self._send(do=REPLAN)

    def dispose(self):
        """主程序要退了: 等它存完。"""
        self._disposed = True
        if self._manager is not None:
            communicate.adb_devices.disconnect(self._sync_device)
            communicate.overlay_source_changed.disconnect(self._sync_device)
        self._log_timer.stop()
        self._stop(wait=True)

    # --- 那个进程 ---------------------------------------------------------------------

    def _local_client(self):
        if self._manager is None:
            return True
        device = self._manager.get_preferred_device()
        return not self._manager.uses_child_session() and (not device or device.get('device') == 'windows')

    def _sync_device(self, *_):
        """切换到云游戏或子会话时释放宿主机热键，切回本机后恢复。"""
        if self._disposed or not self.settings[ON]:
            return
        blocked = not self._local_client()
        if blocked == (self.status.get('state') == LOCAL_ONLY):
            return
        if blocked:
            self._stop()
            self.status = {'state': LOCAL_ONLY}
        else:
            self._start()
        self.changed.emit()

    def _start(self):
        if self._disposed or self.running or not self.settings[ON]:
            return
        if not self._local_client():
            self.status = {'state': LOCAL_ONLY}
            return
        self._config[SHOWN] = True  # 上次按热键藏起来的, 重新打开就显示
        process = QProcess(self)
        environment = QProcessEnvironment.systemEnvironment()
        environment.insert('PYTHONUTF8', '1')
        process.setProcessEnvironment(environment)
        process.setWorkingDirectory(str(ROOT))
        process.readyReadStandardOutput.connect(lambda: self._read(process))
        process.finished.connect(lambda *_: self._finished(process))
        process.errorOccurred.connect(lambda error: self._finished(process)
                                      if error == QProcess.ProcessError.FailedToStart else None)
        self._process, self._buffer, self._started_at = process, b'', time.monotonic()
        self._leaving, self.status = False, {}
        process.start(_python(), ['-X', 'utf8', '-m', 'src.coco.mapoverlay.app', json.dumps(self.settings),
                                  str(self._folder)])

        if self._manager is not None:
            self._last_location = None
            self._log_timer.start()

    def _send_location(self):
        """The overlay runs in a separate process. Send only short-lived map hints."""
        from src.coco.gamelog_hub import get_gamelog_hub, is_live_fusion_enabled, local_log_allowed
        location = None
        if self.running and not self._leaving and is_live_fusion_enabled() and local_log_allowed():
            hub = get_gamelog_hub()
            state = hub.snapshot().for_control() if hub.running else None
            if state is not None:
                location = (state.instance_id, state.area_id, state.loading)
        if self._last_location != location:
            self._last_location = location
            self._send(location=location, expires=time.monotonic() + 1.0)

    def _stop(self, wait=False):
        self._log_timer.stop()
        self._retry.stop()
        process = self._process
        if process is None:
            self.status = {}
            return
        self._leaving = True
        self._send(do='quit')
        if wait:
            process.closeWriteChannel()
            if not process.waitForFinished(QUIT_MS):
                process.kill()
                process.waitForFinished(1000)
        else:
            QTimer.singleShot(QUIT_MS, lambda: process is self._process and self._leaving and process.kill())

    def _send(self, **message):
        if self._process is not None:
            self._process.write((json.dumps(message) + '\n').encode('ascii'))

    def _read(self, process):
        if process is not self._process:
            return
        *lines, self._buffer = (self._buffer + bytes(process.readAllStandardOutput())).split(b'\n')
        for line in lines:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if 'status' in message:
                self.status = message['status']
                if self.status.get('error'):
                    logger.warning(f"悬浮大地图: {self.status['error']}")
            if 'settings' in message:
                for key, value in clean_settings(message['settings']).items():
                    if key != ON and self._config.get(key) != value:
                        self._config[key] = value
            if message.get('off'):
                self._config[ON] = False
            if 'done' in message:
                self.done.emit(message['done'], message['result'])
            self.changed.emit()

    def _finished(self, process):
        """那个进程没了: 关掉的就算了, 不该退的隔一会儿再起。"""
        process.deleteLater()
        if process is not self._process:
            return
        self._read(process)
        self._log_timer.stop()
        self._process, self.status = None, {}
        waiting, self._waiting = self._waiting, []
        for what, target in waiting:
            self.change_trail(what, target)
        if self._disposed:
            return
        if self.settings[ON] and self._leaving:  # 刚关又开了
            self._start()
        elif self.settings[ON]:
            details = bytes(process.readAllStandardError()).decode('utf-8', 'replace').strip()
            logger.error(f'悬浮大地图自己退了({process.exitCode()}): {details[-2000:] or process.errorString()}')
            self._fails = 1 if time.monotonic() - self._started_at > STEADY_SECONDS else self._fails + 1
            if self._fails <= RETRIES:
                self._retry.start()
            else:
                self.status = {'state': FAILED}
        self.changed.emit()
