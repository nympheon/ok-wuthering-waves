"""悬浮大地图与声骸路线管理。"""
from ok.ui.qt.kit.icons import icon
from ok.ui.qt.widget.CustomTab import CustomTab

from src.coco.gui.MapPanel import MapPanel
from src.coco.gui.compact import compact_page


class MapTab(CustomTab):
    def __init__(self):
        super().__init__()
        compact_page(self)
        self.panel = MapPanel()
        self.add_widget(self.panel)

    @property
    def name(self):
        return '悬浮大地图'

    @property
    def icon(self):
        return icon('globe')
