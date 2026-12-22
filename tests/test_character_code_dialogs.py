"""角色代码页的弹窗: 关了就销毁(kit 的 Dialog 关掉只是藏起来, 一直挂在主窗口上, 每开一次多留一整套控件);
切走页面不再弹「放弃修改」框(点哪个都一样、下次还弹、最小化也弹, 编辑器里改的本来就还在)。

在 coco-ww 根目录跑:  python\\python.exe -X utf8 -m unittest tests.test_character_code_dialogs
"""
import os
import sys
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class RunDialogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication, QWidget
        from ok.ui.qt.kit.theme import theme
        cls.app = QApplication.instance() or QApplication([])
        cls.window = QWidget()
        cls.window.resize(800, 600)
        theme.install(cls.window)

    def answer(self, ok):
        """开一个确认框, 点确定(ok)或取消; 返回 (run_dialog 的结果, 回到事件循环以后弹窗还在不在)。"""
        from PySide6.QtCore import QCoreApplication, QEvent, QTimer
        from shiboken6 import isValid
        from src.gui.CharacterCodeTab import confirmation_dialog, run_dialog
        box = confirmation_dialog('标题', '内容', self.window)
        QTimer.singleShot(0, box.accept if ok else box.reject)
        result = run_dialog(box)
        self.assertTrue(isValid(box))  # 刚关、还没回事件循环: 里面填的还读得到
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        return result, isValid(box)

    def test_closed_dialog_is_destroyed(self):
        before = len(self.window.children())
        self.assertEqual(self.answer(True), (True, False))
        self.assertEqual(self.answer(False), (False, False))
        self.assertEqual(len(self.window.children()), before)  # 主窗口上没多挂东西

    def test_leaving_the_page_does_not_ask(self):
        from src.gui.CharacterCodeTab import CharacterCodeTab
        self.assertNotIn('hideEvent', CharacterCodeTab.__dict__)


if __name__ == '__main__':
    unittest.main()
