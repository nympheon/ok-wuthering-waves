"""表格一行画成一张能拎起来的卡片, 按住整行任何地方都能拖到别的位置(「自动打本」矩阵配队表换队伍顺序, 用户 12-31 要的:
整条行都能拖, 而且要看得出能拖)。

- 样子: 每行一张圆角卡片, 左边六个点的把手; 鼠标移上去整张亮起来, 空的地方是张开的手。画卡片在 paint_card, 表格的 delegate 调。
- 拖: 按住 HOLD_MS 或者按着挪开就拎起来, 整张跟着鼠标, 别的卡片滑开让位、第几队跟着变(松开就是这个样子);
  靠近页面上下边自动滚, Esc 不挪了。
- 表里的格子多半是下拉, 按下就会弹开, 所以每个格子也要 watch: 按下先不给它, 没挪就松开再弹开(和平时一样)。
这里只管样子和手势: 哪几行能拖由 rows_for 说了算, 松开后发 moved(原来第几行, 挪到第几行), 换数据是页面的事。
"""
from PySide6.QtCore import QElapsedTimer, QEvent, QObject, QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QApplication, QComboBox, QScrollArea, QWidget
from shiboken6 import isValid

from ok.ui.qt.kit.theme import theme

HOLD_MS = 200  # 按住这么久就拎起来
CLICK_MS = 600  # 拎起来了但没挪、这么快就松开的还算点了一下
SCROLL_EDGE = 56  # 鼠标离页面上下边这么近就滚
SCROLL_STEP = 14  # 每次最多滚这么多
TICK_MS = 16
SLIDE = 0.32  # 卡片每一下滑过剩下路程的几成
HOVER_KINDS = (QEvent.Type.MouseMove, QEvent.Type.Enter, QEvent.Type.Leave)
CARD_GAP = 6  # 两张卡片隔多远
CARD_RADIUS = 9
GRIP_WIDTH = 20  # 把手占的宽度: 第一格的字往右让这么多


def _tint(name, alpha):
    color = QColor(theme.color(name))
    color.setAlphaF(alpha)
    return color


def paint_card(painter, table, row, clip, hot=False, grip=False):
    """第 row 行的卡片落在 clip(一格的范围)里的那一块。hot: 鼠标在这行上; grip: 画把手(能拖)。"""
    left, width = table.columnViewportPosition(0), table.horizontalHeader().length()
    card = QRectF(left, table.rowViewportPosition(row), width, table.rowHeight(row))
    card.adjust(1.5, CARD_GAP / 2 + 0.5, -1.5, -CARD_GAP / 2 - 0.5)
    painter.save()
    painter.setClipRect(clip)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(_tint('accent', 0.7) if hot else theme.color('border_strong'), 1))
    painter.setBrush(theme.color('control_hover' if hot else 'control'))
    painter.drawRoundedRect(card, CARD_RADIUS, CARD_RADIUS)
    if grip:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.color('accent' if hot else 'text_tertiary'))
        for column in range(2):
            for line in range(3):
                dot = QPointF(card.left() + 12 + column * 6, card.center().y() + (line - 1) * 6)
                painter.drawEllipse(dot, 1.6, 1.6)
    painter.restore()


class _DragView(QWidget):
    """盖在表格上画挪完的样子: 拎起来的卡片跟着鼠标, 别的滑到自己的新位置, 第几队(第一格)按新位置写。不接鼠标。"""

    def __init__(self, table, rows, source):
        viewport = table.viewport()
        super().__init__(viewport)
        self.rows = list(range(rows[0], rows[1] + 1))
        self.places = {row: QRect(0, table.rowViewportPosition(row), viewport.width(), table.rowHeight(row))
                       for row in self.rows}
        self.shots = {row: viewport.grab(place) for row, place in self.places.items()}
        self.label = QRect(table.columnViewportPosition(0) + GRIP_WIDTH, 0, table.columnWidth(0) - GRIP_WIDTH, 0)
        self.source, self.target = source, source
        self.at = {row: float(place.top()) for row, place in self.places.items()}  # 各行的卡片现在画在哪
        self.settling = False  # 松开了: 拎着的也滑回自己的位置
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setGeometry(viewport.rect())
        self.show()
        self.raise_()

    def order(self):
        """挪完以后 [(位置那一行, 放的是原来哪一行)]。"""
        shown = [row for row in self.rows if row != self.source]
        shown.insert(self.target - self.rows[0], self.source)
        return list(zip(self.rows, shown))

    def lift(self, top, target):
        self.at[self.source], self.target = float(top), target
        self.update()

    def step(self):
        """各张卡片往自己的位置滑一下; 还有没到的返回 True。"""
        moving = False
        for place, row in self.order():
            if row == self.source and not self.settling:
                continue
            left = self.places[place].top() - self.at[row]
            if left:
                moving = True
                self.at[row] += left if abs(left) < 1 else left * SLIDE
        if moving:
            self.update()
        return moving

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        area = self.places[self.rows[0]].united(self.places[self.rows[-1]])
        painter.fillRect(area, theme.color('surface'))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(_tint('accent', 0.08))  # 空出来的位置
        painter.drawRoundedRect(self._card(self.places[self.target].top()), CARD_RADIUS, CARD_RADIUS)
        order = sorted(self.order(), key=lambda pair: pair[1] == self.source)  # 拎着的最后画
        for place, row in order:
            card = self._card(self.at[row])
            if row == self.source:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(0, 0, 0, 26))
                for spread in range(1, 6):
                    painter.drawRoundedRect(card.adjusted(-spread, 2 - spread, spread, 3 + spread),
                                            CARD_RADIUS + spread, CARD_RADIUS + spread)
            path = QPainterPath()
            path.addRoundedRect(card, CARD_RADIUS, CARD_RADIUS)
            painter.setClipPath(path)
            painter.drawPixmap(QPointF(0, self.at[row]), self.shots[row])
            if place != row:  # 第几队按新位置写
                label = QRectF(self.label.left(), card.top() + 1, self.label.width(), card.height() - 2)
                painter.setClipRect(label)
                painter.fillRect(label, theme.color('control'))
                painter.drawPixmap(QPointF(0, self.at[row]), self.shots[place])
            painter.setClipping(False)
            if row == self.source:
                painter.setPen(QPen(theme.color('accent'), 2))
                painter.setBrush(_tint('accent', 0.07))
                painter.drawRoundedRect(card, CARD_RADIUS, CARD_RADIUS)

    def _card(self, top):
        return QRectF(1, top + CARD_GAP / 2, self.width() - 2, self.places[self.source].height() - CARD_GAP)


class TableRowDrag(QObject):
    moved = Signal(int, int)  # (原来第几行, 挪到第几行)

    def __init__(self, table, rows_for):
        """rows_for(行) -> 这行能在哪几行里拖 (第一行, 最后一行), None = 这行不能拖(鼠标照旧归格子)。"""
        super().__init__(table)
        self.table, self.rows_for = table, rows_for
        self.cards = False  # 一行画成一张卡片(delegate 看这个)
        self.hover = -1  # 鼠标在哪行上
        self.pressed = None  # 按下的那个控件
        self.start = self.last = QPoint()  # 按下的地方、鼠标现在的地方(屏幕坐标)
        self.grip = 0  # 按下的地方在表格里的高度: 拖的时候页面滚了也对得上
        self.travelled = False  # 按下以后挪开过
        self.since = QElapsedTimer()
        self.row, self.rows, self.target = -1, (0, 0), -1
        self.view = None  # 拖着的时候盖在表格上的 _DragView
        self.grabbed = False
        self.hold = QTimer(self)
        self.hold.setSingleShot(True)
        self.hold.setInterval(HOLD_MS)
        self.hold.timeout.connect(self._begin)
        self.ticker = QTimer(self)
        self.ticker.setInterval(TICK_MS)
        self.ticker.timeout.connect(self._tick)
        table.viewport().installEventFilter(self)
        table.viewport().setMouseTracking(True)
        QApplication.instance().aboutToQuit.connect(self.stop)

    @property
    def dragging(self):
        return self.view is not None

    def set_cards(self, on):
        """要在往表里放格子之前调: 格子的样式跟着变(QTableWidget[cards="true"])。"""
        self.cards = bool(on)
        self.table.setProperty('cards', self.cards)
        self.table.setShowGrid(not self.cards)

    def watch(self, widget):
        """格子里的控件也能按住拖(表格重建换了控件要重新 watch)。"""
        widget.installEventFilter(self)

    def stop(self):
        """关程序: 拆界面之前先不过滤事件了(拆的时候会一层层重进 Python 的过滤器, 和 kit 里那几个一样处理)。"""
        self.cancel()
        for widget in (self.table.viewport(), *self.table.findChildren(QComboBox)):
            widget.removeEventFilter(self)

    def refresh(self):
        """表格重建完: 鼠标停在哪行上重新看一次。"""
        viewport = self.table.viewport()
        self._set_hover(self.table.rowAt(viewport.mapFromGlobal(QCursor.pos()).y()) if viewport.underMouse() else -1)

    def cancel(self):
        """不拖了(表格要重建、按了 Esc)。"""
        self.hold.stop()
        self.ticker.stop()
        self.pressed = None
        self._let_go()
        if self.view is not None:
            self.view.hide()
            self.view.deleteLater()
            self.view = None

    # ---------------- 鼠标 ----------------

    def eventFilter(self, watched, event):
        kind = event.type()
        if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
            return self._on_press(watched, event)
        if self.pressed is None:
            if kind in HOVER_KINDS and isValid(self.table):  # 关程序拆界面时也会来事件, 表格可能已经没了
                self._track_hover(watched, kind, event)
            return False
        if kind == QEvent.Type.MouseMove and watched is self.pressed:
            self.last = event.globalPosition().toPoint()
            if (self.last - self.start).manhattanLength() >= QApplication.startDragDistance():
                self.travelled = True
            if self.dragging:
                self._follow()
            elif self.travelled and event.buttons() & Qt.MouseButton.LeftButton:
                self._begin()
            return True
        if kind == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton \
                and watched is self.pressed:
            self._on_release()
            return True
        if self.dragging:
            if kind == QEvent.Type.KeyPress:
                if event.key() == Qt.Key.Key_Escape:
                    self.cancel()
                return True
            return kind in (QEvent.Type.ToolTip, QEvent.Type.ContextMenu)
        return False

    def _track_hover(self, watched, kind, event):
        viewport = self.table.viewport()
        if watched is viewport:
            if kind == QEvent.Type.MouseMove:
                self._set_hover(self.table.rowAt(event.position().toPoint().y()))
            elif kind == QEvent.Type.Leave:
                self._set_hover(-1)
        elif kind == QEvent.Type.Enter:
            self._set_hover(self.table.rowAt(watched.mapTo(viewport, watched.rect().center()).y()))

    def _set_hover(self, row):
        row = row if row >= 0 and self.rows_for(row) is not None else -1
        if row == self.hover:
            return
        self.hover = row
        viewport = self.table.viewport()
        if row >= 0:
            viewport.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            viewport.unsetCursor()
        viewport.update()

    def _on_press(self, watched, event):
        if self.dragging:
            return True  # 拖着的时候按别的键、刚松开还在归位: 不理
        if event.button() != Qt.MouseButton.LeftButton:
            return False
        self.cancel()
        position = event.globalPosition().toPoint()
        row = self.table.rowAt(self.table.viewport().mapFromGlobal(position).y())
        rows = self.rows_for(row) if row >= 0 and watched.isEnabled() else None
        if rows is None:
            return False
        self.pressed, self.row, self.rows, self.target = watched, row, rows, row
        self.start = self.last = position
        self.grip = self.table.viewport().mapFromGlobal(position).y()
        self.travelled = False
        self.since.start()
        self.hold.start()
        event.accept()
        return True

    def _on_release(self):
        widget = self.pressed
        clicked = not self.travelled and (not self.dragging or self.since.elapsed() < CLICK_MS)
        if self.dragging and not clicked:
            self.pressed = None
            self._let_go()
            self.view.settling = True  # 滑到位再换数据(_tick → _land)
            return
        self.cancel()
        if clicked and isinstance(widget, QComboBox) and widget.rect().contains(widget.mapFromGlobal(self.last)):
            widget.showPopup()  # 只是点了一下

    # ---------------- 拖 ----------------

    def _begin(self):
        self.hold.stop()
        if self.pressed is None or self.dragging:
            return
        self._set_hover(-1)  # 照着没亮起来的样子拍
        self.view = _DragView(self.table, self.rows, self.row)
        QApplication.setOverrideCursor(Qt.CursorShape.ClosedHandCursor)
        self.table.viewport().grabKeyboard()  # Esc
        self.grabbed = True
        self.ticker.start()
        self._follow()

    def _let_go(self):
        if self.grabbed:
            self.grabbed = False
            self.table.viewport().releaseKeyboard()
            QApplication.restoreOverrideCursor()

    def _tick(self):
        if self.view is None:
            return
        moving = self.view.step()
        if not self.view.settling:
            self._scroll()
        elif not moving:
            self._land()

    def _land(self):
        """卡片都到位了: 换数据。换好、表格重建之前先留着现在的样子, 免得闪回原来的顺序。"""
        self.ticker.stop()
        if self.target == self.row:
            self.cancel()
            return
        self.view.repaint()
        self.moved.emit(self.row, self.target)
        QTimer.singleShot(0, self.cancel)

    def _follow(self):
        """拎着的卡片跟到鼠标那儿, 算出松开的话挪到第几行。"""
        (first, last), places = self.rows, self.view.places
        top = places[self.row].top() + self.table.viewport().mapFromGlobal(self.last).y() - self.grip
        top = max(places[first].top(), min(top, places[last].bottom() + 1 - places[self.row].height()))
        middle = top + places[self.row].height() / 2
        self.target = next((row for row in range(first, last) if middle <= places[row].bottom()), last)
        self.view.lift(top, self.target)

    def _page(self):
        """表格所在的、自己会上下滚的页面; 没有就是 None。"""
        widget = self.table.parentWidget()
        while widget is not None and not isinstance(widget, QScrollArea):
            widget = widget.parentWidget()
        return widget

    def _scroll(self):
        """鼠标停在页面上下边时接着滚。"""
        page = self._page()
        if page is None or not self.dragging:
            return
        area, bar = page.viewport(), page.verticalScrollBar()
        y = area.mapFromGlobal(self.last).y()
        up, down = SCROLL_EDGE - y, y - (area.height() - SCROLL_EDGE)  # 进了上边、下边多深
        if max(up, down) > 0:
            step = max(1, min(SCROLL_STEP, max(up, down) * SCROLL_STEP // SCROLL_EDGE))
            bar.setValue(bar.value() + (step if down > up else -step))
        self._follow()
