"""The Qt event loop owns the guide state. No combat task is started here."""
import time

from PySide6.QtCore import QObject, QTimer, Qt, Signal

from ok import og
from src.coco.endgame.characters import all_characters, zh_name
from src.coco.gamelog_hub import get_gamelog_hub, is_live_fusion_enabled, local_log_allowed

from .inputs import PhysicalControls, bindings, dragging_enabled
from .overlay import GuideLayout, GuideOverlay
from .session import GuideSession
from .vision import Vision, _foreground


def _member_names(plan):
    # A pasted guide can use Chinese display names or EchoDesk class names.
    names = {}
    for char in all_characters().values():
        for name in (char.class_name, char.zh_name, char.display_name, *char.aliases):
            if name:
                names[name.casefold()] = char.class_name
    return {slot: names.get(label.casefold(), label) for slot, label in plan.members.items()}


def _automation():
    executor = getattr(og, 'executor', None)
    if not executor:
        raise ValueError('请等待 EchoDesk 初始化完成')
    auto = executor.get_task_by_class_name('AutoCombatTask')
    if auto is None:
        raise ValueError('请等待战斗任务加载完成')
    if auto.enabled or executor.current_task is auto:
        raise ValueError('请先在首页关闭自动战斗，再开启手动跟轴')
    if executor.current_task is not None and executor.current_task in executor.onetime_tasks:
        raise ValueError('请先结束当前的一次性任务')
    return auto


class GuideController(QObject):
    status_changed = Signal(str)
    _pressed = Signal(str, float, bool)
    _observed = Signal(object)
    _slot_seen = Signal(int, float)

    def __init__(self, parent=None, store=None):
        super().__init__(parent)
        self._store = store
        self._layout = store.layout if store is not None else GuideLayout()
        self._editing = False
        self._timer = QTimer(self)
        self._timer.setInterval(25)
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.timeout.connect(self._tick)
        self._pressed.connect(self._on_input, Qt.QueuedConnection)
        self._observed.connect(self._on_visual, Qt.QueuedConnection)
        self._slot_seen.connect(self._on_slot, Qt.QueuedConnection)
        self._controls = self._vision = self._overlay = self._session = None
        self._hub = self._sub = None
        self._hwnd = 0
        self._message = ''

    @property
    def running(self):
        return self._session is not None

    def _status(self, text):
        if text != self._message:
            self._message = text
            self.status_changed.emit(text)

    def set_layout(self, layout):
        self._layout = layout
        if self._overlay is not None:
            self._overlay.set_layout(layout)
            self._next_check = 0

    def _remember(self, layout):
        self.set_layout(layout)
        if self._store is not None:
            try:
                self._store.layout = layout
            except OSError as exc:
                self._status(f'悬浮窗位置未保存 · {exc}')

    def start(self, plan, hotkey='F8'):
        if self.running:
            return
        auto = _automation()
        keys = bindings(auto.key_config, hotkey)
        self._hotkey = hotkey
        self._next_check = 0
        self._vision_error = ''
        self._session = GuideSession(plan, time.time(), _member_names(plan))
        try:
            self._overlay = GuideOverlay()
            self._overlay.set_layout(self._layout)
            self._overlay.moved.connect(self._remember)
            self._controls = PhysicalControls(keys, self._pressed.emit)
            self._vision = Vision(self._observed.emit, self._slot_seen.emit)
            self._controls.start()
            self._vision.start()
            self._timer.start()
            self._status('等待本机游戏窗口切到前台')
        except Exception as exc:
            self.stop()
            raise ValueError(f'手动跟轴启动失败：{exc}') from exc

    def _unsubscribe(self):
        if self._sub is not None:
            self._sub.close()
        self._hub = self._sub = None

    def stop(self):
        self._timer.stop()
        self._session = None
        self._hwnd = 0
        self._editing = False
        if self._controls:
            self._controls.stop()
        if self._vision:
            self._vision.stop()
        self._unsubscribe()
        if self._overlay:
            self._overlay.close()
            self._overlay.deleteLater()
        self._overlay = self._vision = self._controls = None
        self._message = ''

    def reset(self):
        if self.running:
            self._session.input('reset', time.time())
            self._render()

    def _on_input(self, key, at, down):
        if self.running and self._hwnd:
            self._session.input(key, at, down)
            if down and key.isdigit() and self._session.active:
                self._session.engine.prefer_image(at)
                self._vision.watch_switch(self._hwnd)
            self._render()

    def _on_slot(self, slot, at):
        if self.running and self._hwnd and self._session.active and at >= self._session.since:
            self._session.slot_visual(slot, at)
            self._render()

    def _on_visual(self, sample):
        if self.running and self._hwnd and sample.at >= self._session.since:
            self._vision_error = sample.error
            self._session.visual(sample)
            self._render()

    def _source(self, now):
        hwnd = _foreground() or 0
        if hwnd != self._hwnd:
            self._controls.focus(hwnd)
            if self._hwnd:
                self._session.interrupted(now)
                self._unsubscribe()
                self._editing = False
                self._overlay.set_editing(False)
                self._overlay.hide()
            self._hwnd = hwnd
            self._next_check = 0
            if hwnd:
                self._session.since = now
                self._vision_error = ''
        if not hwnd:
            self._status('等待本机游戏窗口切到前台')
            return
        editing = dragging_enabled()
        if editing != self._editing:
            self._editing = editing
            self._overlay.set_editing(editing)
            self._overlay.place(hwnd)
        if now >= self._next_check:
            self._next_check = now + .4
            if not self._controls.alive():
                raise ValueError('键鼠监听已停止，请重新开启跟轴')
            if is_live_fusion_enabled() and local_log_allowed():
                if self._hub is None or not self._hub.running:
                    self._unsubscribe()
                    self._hub = get_gamelog_hub()
                    self._sub = self._hub.subscribe(include_lines=False)
                if self._session.active:
                    self._hub.set_combat_active(True)
            elif self._sub is not None:
                self._unsubscribe()
                self._session.log([], now, gap=True)
            self._overlay.place(hwnd)

    def _tick(self):
        try:
            _automation()
            now = time.time()
            self._source(now)
            if self._hwnd and self._sub is not None:
                events, _, gap = self._sub.drain(with_gap=True)
                if events or gap:
                    self._session.log(events, now, self._hub.snapshot(), gap=gap)
            self._session.engine.flush_switches(now)
            self._render()
        except Exception as exc:
            self.stop()
            self._status(f'跟轴已停止 · {exc}')

    def _render(self):
        if not self._hwnd:
            return
        session = self._session
        v = session.view()
        names = {slot: zh_name(name) for slot, name in (session.members | session.names).items()}
        role = names.get(v.slot) or f'{v.slot} 号位'
        self._overlay.display(v, role, self._hotkey, session.concerto if session.slot == v.slot else None, names)
        if v.stopped:
            state = f'跟轴中止 · 按 {self._hotkey} 重置'
        elif session.active:
            state = f'{v.section} · {role} · {v.current}'
        else:
            state = '待命 · 等待开战'
        if self._vision_error:
            state += ' · ' + self._vision_error
        if not self._hub or not self._hub.snapshot().is_fresh():
            state += ' · 暂无实时日志'
        self._status(state)
