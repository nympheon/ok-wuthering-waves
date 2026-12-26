"""Unified Combat Analysis tab combining Live Dashboard and Combat Replay via a top TabStrip."""

from PySide6.QtWidgets import QStackedWidget, QVBoxLayout, QWidget

from ok.ui.qt.kit.tabs import TabStrip
from ok.ui.qt.widget.CustomTab import CustomTab

from src.coco.gui.DashboardTab import DashboardTab
from src.coco.gui.compact import compact_page

TAB_LIVE = 'live'
TAB_REPLAY = 'replay'


class CombatAnalysisTab(CustomTab):
    icon = 'play'

    @property
    def name(self):
        return 'Combat Analysis'

    def __init__(self):
        self._executor = None
        self.dashboard = None
        self.replay = None
        super().__init__()
        compact_page(self)
        self.sub_tabs = TabStrip('underline')
        self.sub_tabs.add_tab(TAB_LIVE, self.tr('Live Dashboard'))
        self.sub_tabs.add_tab(TAB_REPLAY, self.tr('Combat Replay'))
        self.sub_tabs.set_current(TAB_LIVE)
        self.add_widget(self.sub_tabs)

        self.stack = QStackedWidget(self)
        self.dashboard = DashboardTab()
        compact_page(self.dashboard, nested=True)
        self.dashboard.executor = self._executor
        self._replay_placeholder = QWidget(self.stack)
        self._replay_layout = QVBoxLayout(self._replay_placeholder)
        self._replay_layout.setContentsMargins(0, 0, 0, 0)
        self.stack.addWidget(self.dashboard)
        self.stack.addWidget(self._replay_placeholder)
        self.add_widget(self.stack, stretch=1)

        self.sub_tabs.current_changed.connect(self._on_sub_tab_changed)

    @property
    def executor(self):
        return self._executor

    @executor.setter
    def executor(self, value):
        self._executor = value
        if getattr(self, 'dashboard', None) is not None:
            self.dashboard.executor = value
        if getattr(self, 'replay', None) is not None:
            self.replay.executor = value

    def _ensure_replay(self):
        if self.replay is None:
            from src.coco.recorder.RecorderTab import AxisRecorderTab
            self.replay = AxisRecorderTab()
            compact_page(self.replay, nested=True)
            self.replay.executor = self._executor
            self._replay_layout.addWidget(self.replay)
        return self.replay

    def _on_sub_tab_changed(self, key):
        if key == TAB_REPLAY:
            self._ensure_replay()
            self.stack.setCurrentWidget(self._replay_placeholder)
        else:
            self.stack.setCurrentWidget(self.dashboard)

    def show_dashboard(self):
        if self.sub_tabs.current_key() == TAB_LIVE:
            self.dashboard.refresh()
        else:
            self.sub_tabs.set_current(TAB_LIVE)

    def show_replay(self):
        if self.sub_tabs.current_key() == TAB_REPLAY:
            self._ensure_replay().refresh()
        else:
            self.sub_tabs.set_current(TAB_REPLAY)
