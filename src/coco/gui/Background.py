"""要等的活(联网、画大图)放后台线程, 界面不卡。"""
import threading

from PySide6.QtCore import QObject, Signal


class Background(QObject):
    """run(work, done): work() 在后台线程里跑, 完了 done(结果, 异常) 回到界面线程。parent 没了, done 就不跑了。"""

    _finished = Signal(object, object, object)

    def __init__(self, parent):
        super().__init__(parent)
        self._finished.connect(self._deliver)

    def run(self, work, done):
        def runner():
            try:
                result, error = work(), None
            except Exception as problem:
                result, error = None, problem
            try:
                self._finished.emit(done, result, error)
            except RuntimeError:  # 等的时候窗口关了
                pass

        threading.Thread(target=runner, name='gui_background', daemon=True).start()

    def _deliver(self, done, result, error):
        done(result, error)
