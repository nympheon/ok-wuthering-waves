"""独立侧栏页签「抽卡记录」: 封装 GachaPanel 作为 EchoDesk 一级页面。"""
from ok.ui.qt.kit.icons import icon
from ok.ui.qt.widget.CustomTab import CustomTab

from src.coco.gui.GachaPanel import GachaPanel
from src.coco.gui.compact import compact_page


class GachaTab(CustomTab):
    def __init__(self):
        super().__init__()
        compact_page(self)
        self.panel = GachaPanel()
        self.add_widget(self.panel)

    @property
    def name(self):
        return '抽卡记录'

    @property
    def icon(self):
        return icon('history')
