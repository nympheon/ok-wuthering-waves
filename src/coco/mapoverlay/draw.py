"""框里的东西怎么画, 设置页的预览也用这些。

标记在地上的, 圆圈上面有个蓝色向上的三角; 在地下的, 下面有个紫色向下的。
路线只突出下一个要去的(金色大圆、金色粗线、距离), 后面的是白色小序号和细线, 到过的打勾。
"""
import math
from functools import lru_cache

import cv2
import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainterPath, QPen, QPolygonF

from . import ABOVE, ASSETS, BELOW, trails
from .arrow import draw_player
from .world import real

GOLD, INK, WHITE = QColor('#FFD24A'), QColor('#161A20'), QColor('#FFFFFF')
LEVEL_COLORS = {ABOVE: QColor('#63D8FF'), BELOW: QColor('#D59BFF')}
LEVEL_NAMES = {ABOVE: ' · 地上', BELOW: ' · 地下', 0: ''}
LEVEL_ROOM = 16  # 三角占的高度, 那一侧的字要让开这么多
HANDLE = 25  # 拖角的手柄, 圆的半径
MOST_ICONS = 6  # 几条一起走, 最多排几个套装图标
DIM = QColor('#3C4048')  # 放大的图上自动排的
FONT = 'Microsoft YaHei'
_texts = {}


def _faded(color, opacity):
    color = QColor(color)
    color.setAlphaF(opacity)
    return color


def _round_pen(color, width):
    return QPen(color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)


def _angle(start, end):
    return math.degrees(math.atan2(end.y() - start.y(), end.x() - start.x()))


def _length(start, end):
    return math.hypot(end.x() - start.x(), end.y() - start.y())


def _between(start, end, from_start, from_end):
    """两点之间的线, 两头各让出一段; 太近画不下是 None。"""
    length = _length(start, end)
    if length <= from_start + from_end + 4:
        return None
    unit = (end - start) / length
    return start + unit * from_start, end - unit * from_end


def _line(painter, line, width, color, outline):
    for pen_color, pen_width in ((_faded(INK, outline), width + 4), (color, width)):
        pen = QPen(pen_color, pen_width)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.drawLine(*line)


def _text(text, size):
    """字的轮廓, 正中在 (0, 0)。"""
    key = text, int(size)
    if key not in _texts:
        if len(_texts) > 400:
            _texts.clear()
        path = QPainterPath()
        path.addText(0, 0, map_font(key[1], bold=True), text)
        _texts[key] = path.translated(-path.boundingRect().center())
    return _texts[key]


def _disc(painter, center, radius, text, fill, color, ring, ring_width):
    painter.setPen(QPen(_faded(INK, .8), ring_width + 3))
    painter.setBrush(fill)
    painter.drawEllipse(center, radius, radius)
    painter.setPen(QPen(ring, ring_width))
    painter.drawEllipse(center, radius, radius)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    painter.drawPath(_text(text, radius * (1.3 if len(text) < 2 else 1.05)).translated(center))


def level_triangle(center, level, half, tall):
    """center: 三角平的那条边的正中。"""
    return QPolygonF([center + QPointF(-half, 0), center + QPointF(half, 0), center + QPointF(0, -level * tall)])


def _level(painter, center, radius, level, scale):
    """圆圈边上标高低的三角。"""
    if not level:
        return
    shape = level_triangle(center + QPointF(0, -level * (radius + 4 * scale)), level, 11 * scale, 13 * scale)
    painter.setPen(_round_pen(_faded(INK, .95), 5 * scale))
    painter.setBrush(LEVEL_COLORS[level])
    painter.drawPolygon(shape)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawPolygon(shape)


def _label(painter, center, text, size):
    path = _text(text, size).translated(center)
    painter.setPen(_round_pen(_faded(INK, .9), size * .22))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(path)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(WHITE)
    painter.drawPath(path)


def _to_edge(start, end, frame):
    """从 start 往 end 走, 碰到框边的地方。"""
    share = 1.0
    for step, at, low, high in ((end.x() - start.x(), start.x(), frame.left(), frame.right()),
                                (end.y() - start.y(), start.y(), frame.top(), frame.bottom())):
        if step:
            share = min(share, ((high if step > 0 else low) - at) / step)
    return start + (end - start) * max(0, share)


def _off_frame(painter, start, target, frame, number, scale, distance=None):
    """目标在框外: 框边放一个带箭头的序号。distance 不空 = 它就是下一个要去的, 画大些并标距离。"""
    is_next = distance is not None
    radius, gap = (22 if is_next else 16) * scale, 62 * scale
    at = _to_edge(start, target, frame)
    if not is_next and _length(start, at) < gap:  # 离上一个序号太近: 沿框边往目标那侧错开
        on_side = min(abs(at.x() - frame.left()), abs(at.x() - frame.right())) < 1
        toward = target.y() - start.y() if on_side else target.x() - start.x()
        low, high, here = ((frame.top(), frame.bottom(), at.y()) if on_side
                           else (frame.left(), frame.right(), at.x()))
        shifted = here + math.copysign(gap, toward)
        if not low <= shifted <= high:
            shifted = here - math.copysign(gap, toward)
        at = QPointF(at.x(), shifted) if on_side else QPointF(shifted, at.y())
    painter.save()
    painter.translate(at)
    painter.rotate(_angle(start, target))
    painter.setPen(QPen(_faded(INK, .8), 2))
    painter.setBrush(GOLD)
    painter.drawPolygon(QPolygonF([QPointF(radius + 15 * scale, 0), QPointF(radius + scale, -radius * .68),
                                   QPointF(radius + scale, radius * .68)]))
    painter.restore()
    _disc(painter, at, radius, str(number), GOLD if is_next else INK, INK if is_next else WHITE,
          WHITE if is_next else GOLD, (3 if is_next else 2) * scale)
    if is_next:
        size = 22 * scale
        half = _text(distance, size).boundingRect().width() / 2 + 6 * scale
        y = at.y() + (42 if at.y() < frame.center().y() else -42) * scale
        x = min(max(at.x(), frame.left() - 34 * scale + half), frame.right() + 34 * scale - half)
        _label(painter, QPointF(x, y), distance, size)


def _reached(painter, at, scale):
    painter.setPen(QPen(_faded(WHITE, .55), 1.5 * scale))
    painter.setBrush(_faded(INK, .6))
    painter.drawEllipse(at, 12 * scale, 12 * scale)
    painter.setPen(_round_pen(_faded(WHITE, .8), 2.5 * scale))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPolyline(QPolygonF([at + QPointF(x, y) * scale for x, y in ((-5, 0), (-1.5, 4), (5.5, -4))]))


def _arrows_along(painter, line, scale):
    start, end = line
    length, size, angle = _length(start, end), 9 * scale, _angle(start, end)
    shape = QPolygonF([QPointF(size, 0), QPointF(-size * .8, -size * .85), QPointF(-size * .35, 0),
                       QPointF(-size * .8, size * .85)])
    for step in range(1, min(60, int(length / (60 * scale))) + 1):
        painter.save()
        painter.translate(start + (end - start) * (step * 60 * scale / length))
        painter.rotate(angle)
        painter.setPen(QPen(_faded(INK, .85), 2.5 * scale))
        painter.setBrush(WHITE)
        painter.drawPolygon(shape)
        painter.restore()


def map_font(size, bold=False):
    font = QFont(FONT)
    font.setPixelSize(max(6, int(size)))
    font.setBold(bold)
    return font


@lru_cache(maxsize=None)
def _mark_icon(kind):
    """和游戏里一样的标记图标, 外面加一圈深色: (图, 标记点在图里的位置)。"""
    with np.load(ASSETS / 'marks.npz') as data:
        shape, point = np.pad(data[f'a{kind}'], 4), data[f'o{kind}'] + 4
    edge = cv2.dilate(shape, np.ones((7, 7))) * .7 * (1 - shape)
    ink = np.array([INK.blue(), INK.green(), INK.red()])
    pixels = np.dstack([shape[..., None] * 237 + edge[..., None] * ink, (shape + edge) * 255])
    pixels = np.ascontiguousarray(pixels.clip(0, 255).astype(np.uint8))
    image = QImage(pixels.data, pixels.shape[1], pixels.shape[0], pixels.shape[1] * 4,
                   QImage.Format.Format_ARGB32_Premultiplied).copy()
    return image, QPointF(*map(float, point))


def draw_kept(painter, marks, to_frame, frame, scale):
    """游戏里删了、只有这里留着的, 和换了位置的标记: 底图上那里没有图标, 自己画。"""
    size = .7 * scale
    for mark in marks:
        at = to_frame(*real(mark))
        if (mark['kept'] or 'spot' in mark) and frame.contains(at):
            image, point = _mark_icon(mark['kind'])
            painter.drawImage(QRectF(at - point * size, image.size().toSizeF() * size), image)


def draw_levels(painter, marks, to_frame, frame, scale):
    """不显示路线时, 高低标在图标边上。"""
    for mark in marks:
        at = to_frame(*real(mark))
        if frame.contains(at):
            _level(painter, at, 20 * scale, mark['level'], scale)


def draw_status(painter, frame, scale, text):
    """框底下那行字; 框小了一行放不下就往上折行。"""
    rect = QRectF(12, frame.height() - 44 * scale, frame.width() - 24, 34 * scale)
    painter.setFont(map_font(24 * scale))
    align = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
    if painter.fontMetrics().horizontalAdvance(text) > rect.width():
        rect.setTop(0)
        align = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom | Qt.TextFlag.TextWordWrap
    painter.setPen(QColor(0, 0, 0))
    painter.drawText(rect.translated(1.5, 1.5), align, text)
    painter.setPen(WHITE)
    painter.drawText(rect, align, text)


def draw_route(painter, view, player, to_frame, frame, scale, position, goal=None):
    """player: 角色在框里的位置; to_frame(x, y): 世界坐标 -> 框里的位置; scale: 游戏画面高 / 1440; position: 角色坐标;
    goal: 下一个点算距离时用的坐标, 不给就是标的那个点。"""
    waiting, reached = view
    inner = frame.adjusted(42 * scale, 42 * scale, -42 * scale, -80 * scale)  # 底下留给状态文字
    painter.save()
    painter.setClipRect(frame)
    for x, y in reached:
        at = to_frame(x, y)
        if frame.contains(at):
            _reached(painter, at, scale)
    if waiting:
        _waiting(painter, waiting, player, to_frame, frame, inner, scale,
                 f'{math.dist(position, goal or waiting[0][1:3]):.0f}米{LEVEL_NAMES[waiting[0][3]]}')
    painter.restore()


def _waiting(painter, waiting, player, to_frame, frame, inner, scale, distance):
    numbers, levels = [spot[0] for spot in waiting], [spot[3] for spot in waiting]
    points = [to_frame(x, y) for _, x, y, _ in waiting]

    def outside(a, b):
        return (max(a.x(), b.x()) < frame.left() or min(a.x(), b.x()) > frame.right()
                or max(a.y(), b.y()) < frame.top() or min(a.y(), b.y()) > frame.bottom())

    for index in range(len(points) - 1, 0, -1):
        start, end = points[index - 1], points[index]
        line = None if outside(start, end) else _between(start, end, (34 if index == 1 else 17) * scale, 17 * scale)
        if line:
            _line(painter, line, 2.5 * scale, _faded(WHITE, .75), .45)
    line = _between(player, points[0], 30 * scale, 34 * scale)
    if line:
        _line(painter, line, 8 * scale, GOLD, .7)
        _arrows_along(painter, line, scale)
    for index in range(len(points) - 1, 0, -1):
        if frame.contains(points[index]):
            _disc(painter, points[index], 16 * scale, str(numbers[index]), _faded(INK, .9), WHITE, _faded(WHITE, .9),
                  2 * scale)
            _level(painter, points[index], 16 * scale, levels[index], scale)
    first = points[0]
    if not inner.contains(first):
        _off_frame(painter, player, first, inner, numbers[0], scale, distance)
        return
    _disc(painter, first, 28 * scale, str(numbers[0]), GOLD, INK, WHITE, 3.5 * scale)
    _level(painter, first, 28 * scale, levels[0], scale)
    # 角色就在下边: 距离写到上边, 别被箭头压住
    player_below = 0 <= player.y() - first.y() < 110 * scale and abs(player.x() - first.x()) < 75 * scale
    side = ABOVE if player_below else BELOW
    away = (46 if player_below else 48) + (LEVEL_ROOM if levels[0] == side else 0)
    _label(painter, first + QPointF(0, -side * away * scale), distance, 22 * scale)
    if len(points) > 1 and not frame.contains(points[1]):
        _off_frame(painter, first, points[1], inner, numbers[1], scale)


def draw_overlay(painter, marks, view, player, to_frame, frame, scale, position, heading, stale=False, goal=None):
    """悬浮图里底图上面的东西。view: 路线, 不显示是 None; 别的见 draw_route、draw_player。"""
    draw_kept(painter, marks, to_frame, frame, scale)
    if view:
        draw_route(painter, view, player, to_frame, frame, scale, position, goal)
    else:
        draw_levels(painter, marks, to_frame, frame, scale)
    draw_player(painter, player, scale, heading, stale)


def draw_handle(painter, center, falling, hot):
    """框角上的手柄, 按 1440p 画: 圆片上一个斜着的双向箭头。falling: 从左上到右下的; hot: 鼠标指着。"""
    ink = INK if hot else GOLD
    _disc(painter, center, HANDLE, '', GOLD if hot else _faded(INK, .94), ink, GOLD, 3)
    painter.setPen(_round_pen(ink, 3.5))
    side = 1 if falling else -1
    painter.drawLine(center + QPointF(-10 * side, -10), center + QPointF(10 * side, 10))
    for way in (-1, 1):
        tip = center + QPointF(10 * side, 10) * way
        painter.drawPolyline(QPolygonF([tip - QPointF(9 * side * way, 0), tip, tip - QPointF(0, 9 * way)]))


@lru_cache(maxsize=400)
def _set_icon(set_id, pixels):
    """缩到要画的大小; 没有图标是空的。"""
    icon = QImage(str(ASSETS / 'sets' / f'{set_id}.png'))
    return icon if icon.isNull() else icon.scaled(pixels, pixels, mode=Qt.TransformationMode.SmoothTransformation)


def draw_set(painter, set_id, rect, ink=WHITE):
    """套装图标;「全部标记」没有图标, 画个圈写上「全」。"""
    icon = _set_icon(set_id, max(1, round(rect.width() * painter.deviceTransform().m11())))
    if not icon.isNull():
        painter.drawImage(rect, icon)
        return
    edge = rect.width() / 24
    painter.setPen(QPen(_faded(ink, .6), edge))
    painter.setBrush(_faded(ink, .1))
    painter.drawEllipse(rect.adjusted(edge, edge, -edge, -edge))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(ink)
    painter.drawPath(_text(trails.name(set_id)[0], rect.width() * .42).translated(rect.center()))


def draw_walking(painter, trail, scale):
    """框左上角: 正在走哪条套装路线, 几条一起走就把图标排开。trail 是 None 就不画。"""
    if trail is None:
        return
    sets = list(dict.fromkeys(trail.get('sets', [trail['set']])))[:MOST_ICONS]
    name = f"{len(trail['of'])} 条一起走" if 'of' in trail else trails.name(trail['set'])
    painter.setFont(map_font(25 * scale, bold=True))
    room = (18 + 46 * len(sets)) * scale  # 图标占的
    rect = QRectF(12 * scale, 12 * scale, painter.fontMetrics().horizontalAdvance(name) + room + 18 * scale, 58 * scale)
    painter.setPen(QPen(_faded(GOLD, .67), 2 * scale))
    painter.setBrush(_faded(INK, .92))
    painter.drawRoundedRect(rect, 12 * scale, 12 * scale)
    painter.setPen(WHITE)
    painter.drawText(rect.adjusted(room, 0, 0, 0), Qt.AlignmentFlag.AlignVCenter, name)
    for index, set_id in enumerate(sets):
        draw_set(painter, set_id, QRectF(rect.left() + (10 + 46 * index) * scale, rect.center().y() - 22 * scale,
                                         44 * scale, 44 * scale))


def draw_editing(painter, chains, player, to_frame, frame, scale, hover):
    """放大的图上的标记。chains: 一片一条, 见 editor.chains; player: 角色 (在框里的位置, 朝向), 不知道是 None; hover: 鼠标指着的 id。

    手动排的是金色圆和金线, 自动接上的是灰色圆和虚线, 没排上的是小圆点。
    """
    painter.save()
    painter.setClipRect(frame)
    for spots, with_player in chains:
        before = player[0] if player and with_player else None
        for spot in spots:
            if spot.number is None or spot.reached:
                continue
            at = to_frame(*real(spot.mark))
            line = before is not None and _between(before, at, 17 * scale, 17 * scale)
            if line and spot.mark['turn']:
                _line(painter, line, 4.5 * scale, GOLD, .7)
            elif line:
                painter.setPen(QPen(_faded(WHITE, .5), 2.2 * scale, Qt.PenStyle.DashLine, Qt.PenCapStyle.RoundCap))
                painter.drawLine(*line)
            before = at
    if player:
        draw_player(painter, player[0], scale, player[1])
    for spots, _ in chains:
        for spot in reversed(spots):
            at = to_frame(*real(spot.mark))
            if frame.adjusted(-40, -40, 40, 40).contains(at):
                _level(painter, at, _editing_spot(painter, spot, at, scale), spot.mark['level'], scale)
                if spot.mark['id'] == hover:
                    painter.setPen(QPen(WHITE, 3 * scale))
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.drawEllipse(at, 27 * scale, 27 * scale)
    painter.restore()


def _editing_spot(painter, spot, at, scale):
    """返回画了多大(半径)。"""
    if spot.reached:
        _reached(painter, at, scale)
        return 12 * scale
    if spot.number is None:
        _disc(painter, at, 9 * scale, '', DIM, WHITE, _faded(WHITE, .85), 2.4 * scale)
        return 9 * scale
    if spot.mark['turn']:
        _disc(painter, at, 19 * scale, str(spot.number), GOLD, INK, WHITE, 2 * scale)
        return 19 * scale
    _disc(painter, at, 15 * scale, str(spot.number), DIM, QColor('#D7DAE0'), _faded(WHITE, .45), 2 * scale)
    return 15 * scale
