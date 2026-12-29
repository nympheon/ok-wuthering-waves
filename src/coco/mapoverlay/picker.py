"""放大的悬浮图左上角那张单子: 「全部标记」和有路线的套装, 点一下就换, 点右边的方框是几条一起走; 「加一套」弹出所有套装挑一个。

坐标都按 1440p 量, 和 editor 一样。点了什么由 target_at 说, 怎么做是 editor 的事。
"""
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPen, QPolygonF

from .draw import GOLD, INK, WHITE, draw_set, map_font
from .trails import ADD, PICK, SETS, USE, listing, name, picked, source
from .world import ALL

NEW, BLANK = 'new', 'blank'  # 加一套 / 单子上的空地方, 点了没用也不能漏到地图上
ROW, PAD, MOST = 76, 10, 11  # 一条多高、四周留多少、最多露几条(再多滚轮翻)
WIDE, TICK = 340, 30  # 单子多宽、右边的方框多大
COLUMNS, CELL, HEAD = 10, 148, 66  # 所有套装: 一排几个、一格多高、上面那行字多高
GREY = QColor('#A9AFB9')
CENTER, MIDDLE = Qt.AlignmentFlag.AlignCenter, Qt.AlignmentFlag.AlignVCenter


class Picker:
    def __init__(self, worker, area):
        """area: 地图那块, 单子放在它的左上角。"""
        self.adding = False  # 在挑加哪一套
        self._worker, self._area = worker, area.adjusted(18, 18, -18, -18)
        self._first = 0  # 露出来的从第几条起

    def _rows(self):
        """[(点了做什么, 哪一套, 哪来的, 几个点, 其中几个在这张地图)]。"""
        atlas = self._worker.atlas
        return [((USE, ALL), ALL, '', len(atlas.own(atlas.marks)), len(atlas.mine))] + [
            ((USE, row['id']), row['set'], source(row), row['count'], dict(row['maps']).get(atlas.map, 0))
            for row in listing(atlas)]

    def reset(self):
        """刚放大: 正在走的那条要露出来。"""
        self.adding = False
        chosen = [row[0][1] for row in self._rows()].index(self._chosen()[0])
        self._first = max(0, chosen - MOST + 1)

    def scroll(self, steps):
        self._first = min(max(0, len(self._rows()) - MOST), max(0, self._first + steps))

    def _chosen(self):
        """选着哪几条的 id, 「全部标记」是 [ALL]。"""
        return picked(self._worker.atlas) or [ALL]

    def state(self):
        atlas = self._worker.atlas
        return self.adding, self._first, atlas.trails, atlas.trail, atlas.mix, atlas.map

    # --- 在哪 -------------------------------------------------------------------------

    def _list(self):
        """(整张单子, [(点了做什么, 位置, 那一条)])。最后是「加一套」。"""
        rows = self._rows()
        self._first = min(self._first, max(0, len(rows) - MOST))
        shown = [(row[0], row) for row in rows[self._first:self._first + MOST]] + [(NEW, None)]
        whole = QRectF(self._area.left(), self._area.top(), WIDE, len(shown) * ROW + 2 * PAD)
        return whole, [(target, QRectF(whole.left() + PAD, whole.top() + PAD + index * ROW, WIDE - 2 * PAD, ROW - 4), row)
                       for index, (target, row) in enumerate(shown)]

    def _ticks(self):
        """有点的套装路线右边的方框: [(点了做什么, 位置)]。"""
        return [((PICK, row[0][1]), QRectF(rect.right() - TICK - 12, rect.center().y() - TICK / 2, TICK, TICK))
                for _, rect, row in self._list()[1] if row and row[0][1] != ALL and row[3]]

    def _wall(self):
        """(整块, [(点了做什么, 位置, 哪一套)])。"""
        left = self._area.left() + WIDE + 12
        lines = -(-len(SETS) // COLUMNS)
        whole = QRectF(left, self._area.top(), self._area.right() - left, HEAD + lines * CELL + 8)
        wide = (whole.width() - 2 * PAD) / COLUMNS
        return whole, [((ADD, set_id), QRectF(whole.left() + PAD + index % COLUMNS * wide + 4,
                                              whole.top() + HEAD + index // COLUMNS * CELL, wide - 8, CELL - 10), set_id)
                       for index, set_id in enumerate(SETS)]

    def target_at(self, at):
        """at 指着什么: (USE, 路线) / (PICK, 路线) / (ADD, 套装) / NEW / BLANK; 不在这上面是 None。"""
        for target, rect in self._ticks():
            if rect.adjusted(-8, -16, 8, 16).contains(at):  # 方框小, 边上也算
                return target
        for whole, places in [self._list()] + [self._wall()] * self.adding:
            if whole.contains(at):
                return next((target for target, rect, _ in places if rect.contains(at)), BLANK)
        return None

    # --- 画 ---------------------------------------------------------------------------

    def paint(self, painter, hot):
        """hot: 鼠标指着的, 见 target_at。"""
        (whole, places), chosen = self._list(), self._chosen()
        self._board(painter, whole)
        for target, rect, row in places:
            mine = row is not None and row[0][1] in chosen
            self._plate(painter, rect, mine or target == NEW and self.adding, target == hot)
            if row is None:
                self._text(painter, rect, '+ 加一套', 25, GOLD, CENTER)
                continue
            _, set_id, origin, count, here = row
            draw_set(painter, set_id, QRectF(rect.left() + 8, rect.center().y() - 25, 50, 50))
            words = rect.adjusted(68, 0, 0, 0)
            self._text(painter, words.adjusted(0, 8, 0, -32), name(set_id), 23, WHITE, MIDDLE, mine)
            self._text(painter, words.adjusted(0, 38, 0, -8), f'{count} 个点' + f', 这里 {here}' * (here != count) + f' · {origin}' * bool(origin),
                       18, GREY, MIDDLE)
        for target, rect in self._ticks():
            self._tick(painter, rect, target[1] in chosen, target == hot)
        total = len(self._rows())
        if total > MOST:  # 还有没露出来的: 右边画一小条
            track = QRectF(whole.right() - 7, whole.top() + PAD, 3, MOST * ROW - 4)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, 120))
            painter.drawRoundedRect(QRectF(track.left(), track.top() + track.height() * self._first / total, 3,
                                           track.height() * MOST / total), 1.5, 1.5)
        if self.adding:
            self._paint_wall(painter, hot)

    def _paint_wall(self, painter, hot):
        whole, places = self._wall()
        mine = {row['set']: row['count'] for row in listing(self._worker.atlas) if not row['imported']}
        self._board(painter, whole)
        self._text(painter, QRectF(whole.left() + 24, whole.top(), 900, HEAD), '选一套, 再按顺序点标记, 或者用全部标记', 25, GREY, MIDDLE)
        for target, rect, set_id in places:
            self._plate(painter, rect, False, target == hot)
            painter.setOpacity(1 if set_id in mine else .55)
            draw_set(painter, set_id, QRectF(rect.center().x() - 34, rect.top() + 10, 68, 68))
            self._text(painter, QRectF(rect.left(), rect.top() + 82, rect.width(), 26), name(set_id), 18, WHITE, CENTER)
            painter.setOpacity(1)
            if mine.get(set_id):
                self._text(painter, QRectF(rect.left(), rect.top() + 108, rect.width(), 24), f'{mine[set_id]} 个点', 17,
                           GOLD, CENTER)

    @staticmethod
    def _board(painter, rect):
        painter.setPen(QPen(QColor(255, 210, 74, 200), 2))
        painter.setBrush(QColor(22, 26, 32, 246))
        painter.drawRoundedRect(rect, 14, 14)

    @staticmethod
    def _plate(painter, rect, chosen, hot):
        """一条、一格的底: 选中的金框, 指着的亮一点。"""
        if chosen or hot:
            painter.setPen(QPen(GOLD, 2.5) if chosen else Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 210, 74, 45) if chosen else QColor(255, 255, 255, 30))
            painter.drawRoundedRect(rect, 9, 9)

    @staticmethod
    def _tick(painter, rect, on, hot):
        """多选的方框, 选了的打勾。"""
        painter.setPen(QPen(GOLD if on or hot else QColor(255, 255, 255, 120), 2.2))
        painter.setBrush(GOLD if on else QColor(255, 255, 255, 40 if hot else 14))
        painter.drawRoundedRect(rect, 6, 6)
        if on:
            painter.setPen(QPen(INK, 3.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPolyline(QPolygonF([rect.center() + QPointF(*at) for at in ((-7, 0), (-2, 6), (8, -6))]))

    @staticmethod
    def _text(painter, rect, text, size, color, align, bold=False):
        painter.setFont(map_font(size, bold))
        painter.setPen(color)
        painter.drawText(rect, align, text)
