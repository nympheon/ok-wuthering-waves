"""悬浮按键框的样子: 斜切的头像 + 一排圆钮。没在按的一样大, 正在按的放大、外面亮一圈角色的属性色; 换到下一个键是滑过去的。
每个键的底是一条进度: 点一下的一下填满, 长按的按着的时候从左往右慢慢填; 按过的一直是满的。

头像和每种键只画一次, 存成小图, 动的时候只贴图: 界面线程和跑轴的线程抢同一把锁, 一帧画久了轴会跟着慢。
尺寸按 2K(高 1440)算, 别的分辨率等比缩放。
"""
import functools
import math
import os

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QPolygonF,
                           QRadialGradient, QTransform)

from .flow import ATTACK, HOLD_PREFIX

# 框高 90, 头像往上探出去 ABOVE, 底下留一点给发光
WIDTH, ABOVE, BAR = 1160, 36, 90
HEIGHT = ABOVE + BAR + 18
MIDDLE = ABOVE + BAR / 2
# 头像占的宽, 键从 KEYS_LEFT 开始
HEAD_WIDTH, KEYS_LEFT = 152, 172
KEYS_WIDTH = WIDTH - KEYS_LEFT - 18
KEY, HOLD_WIDTH = 58, 104
# 连着的几下普攻挨近一点; 正在按的那个大 GROW, 两边各让开 ROOM
GAP, ATTACK_GAP, GROW, ROOM = 13, 6, 8, 6
# 字母多高(汉字看着要一样大得再高一点)
TEXT, HAN = 21, 1.14

# 每 EASE 秒走完剩下的六成; 换人时整排从右边 ENTER 远滑进来; 刚按下那一下闪多久
EASE, ENTER, FRESH_SECONDS, HIT_SECONDS = 0.05, 46, 0.26, 0.28
# 不知道要按多久的长按: 越填越慢, 每 GUESS 秒走完剩下的六成, 松开才满
GUESS = 0.8

# 属性色, 比界面上用的亮一档, 花的战斗画面上才看得清。漂泊者换属性, 用默认的
ACCENTS = {'ICE': '#5CC8FF', 'FIRE': '#FF9155', 'ELECTRIC': '#B794FF', 'WIND': '#56E8B4', 'SPECTRO': '#FFD968',
           'HAVOC': '#FF7DBE'}
DEFAULT_ACCENT = '#FFD968'
CHAR_HEADS = os.path.join('assets', 'char_heads')
WHITE, BLACK, NIGHT = QColor('#FFFFFF'), QColor('#000000'), QColor('#161A20')
MARGIN = 32  # 小图四周留给发光的


@functools.lru_cache(maxsize=None)
def accent(cls):
    from src.coco.endgame.characters import ROVER, char_info
    info = None if cls == ROVER else char_info(cls)
    return QColor(ACCENTS.get(info.element.name, DEFAULT_ACCENT) if info and info.element is not None else DEFAULT_ACCENT)


def key_width(label):
    return HOLD_WIDTH if label.startswith(HOLD_PREFIX) else KEY


def layout(labels, now):
    """[(左边, 宽)], 0 是键能画的最左边。一行放不下就往左卷, 正在按的前面留两个。"""
    spots, x = [], 0
    for i, label in enumerate(labels):
        if i:
            x += (ATTACK_GAP if label == labels[i - 1] == ATTACK else GAP) + ROOM * (now in (i - 1, i))
        width = key_width(label) + GROW * (i == now)
        spots.append((x, width))
        x += width
    if x > KEYS_WIDTH:
        shift = min(x - KEYS_WIDTH, spots[max(0, now - 2)][0])
        spots = [(left - shift, width) for left, width in spots]
    return spots


def row_width(labels):
    """头像加这些键一共多宽。哪个亮着都算一样宽, 免得每按一下整排都在动。"""
    spots = layout(labels, -1)
    keys = spots[-1][0] + spots[-1][1] + GROW + 2 * ROOM if spots else 0
    return min(WIDTH, KEYS_LEFT + keys + 18) if keys else HEAD_WIDTH


class Cell:
    """一个键现在画成什么样, want 是该变成什么样: [左边, 宽, 亮到几成, 填到几成]"""
    __slots__ = ('label', 'at', 'want')

    def __init__(self, label, at, want):
        self.label, self.at, self.want = label, at, want


class KeyRow:
    def __init__(self):
        self.cells = []
        self.turn = self.cls = None
        self.now = -1
        self.width = self.want_width = HEAD_WIDTH
        self.fresh = 1.0  # 换人以后 0 → 1
        self.hit = 0.0    # 刚按下 1 → 0
        self.held = None
        self._scale = None
        self._images = {}
        _word(ATTACK)  # 字体头一次用要加载十几毫秒, 别等到开打

    def show(self, turn, cls, pressed, coming, held=None):
        """换成显示这些。turn 变了就是换了一段。held: 最后按的是长按时, (已经按了几秒, 一共按几秒); 不知道一共几秒是 0。"""
        labels, now = [*pressed, *coming], len(pressed) - 1
        slide = 0
        if turn != self.turn or cls != self.cls:
            if self.turn is None:
                self.width = row_width(labels)
            self.turn, self.cls, self.now, self.cells, self.fresh, slide = turn, cls, -1, [], 0.0, ENTER
        if now > self.now:
            self.hit = 1.0
        # 还是刚才那个长按: 改了主意也只往前填
        filled = self.cells[now].want[3] if held and now == self.now and self.cells[now].label == labels[now] else 0.0
        self.now, self.held, self.want_width = now, held, row_width(labels)
        del self.cells[len(labels):]
        for i, (left, width) in enumerate(layout(labels, now)):
            want = [left, width, float(i == now), filled if held and i == now else float(i <= now)]
            if i < len(self.cells):
                self.cells[i].label, self.cells[i].want = labels[i], want
            else:
                self.cells.append(Cell(labels[i], [left + slide, key_width(labels[i]), 0.0, 0.0], want))

    def step(self, seconds):
        """往该在的地方挪一截; 还没到就返回真。"""
        k = 1 - math.exp(-seconds / EASE)
        self.fresh = min(1.0, self.fresh + seconds / FRESH_SECONDS)
        self.hit = max(0.0, self.hit - seconds / HIT_SECONDS)
        moving = self.fresh < 1 or self.hit > 0
        if self.held and self.cells[self.now].want[3] < 1:
            passed, whole = self.held
            self.held = passed, whole = passed + seconds, whole
            fill = min(1.0, passed / whole) if whole else 1 - math.exp(-passed / GUESS)
            self.cells[self.now].want[3] = max(self.cells[self.now].want[3], fill)
            moving = True
        for cell in self.cells:
            gap = max(abs(cell.want[0] - cell.at[0]), abs(cell.want[1] - cell.at[1]), 40 * abs(cell.want[2] - cell.at[2]),
                      cell.want[1] * abs(cell.want[3] - cell.at[3]))
            if gap < 0.4:
                cell.at = list(cell.want)
            else:
                cell.at = [a + (b - a) * k for a, b in zip(cell.at, cell.want)]
                moving = True
        if abs(self.want_width - self.width) < 0.4:
            self.width = self.want_width
        else:
            self.width += (self.want_width - self.width) * k
            moving = True
        return moving

    # --- 画 -------------------------------------------------------------------------

    def paint(self, painter, scale, ratio):
        """scale: 2K 的一个像素在窗口里多大; ratio: 屏幕缩放。"""
        if self._scale != (scale, ratio):
            self._scale = (scale, ratio)
            self._images.clear()
        color = accent(self.cls)
        opacity = 0.35 + 0.65 * (1 - (1 - self.fresh) ** 3)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.translate((WIDTH - self.width) / 2 * scale, 0)
        self._stick(painter, self._head(self.cls, color), HEAD_WIDTH / 2, MIDDLE, opacity)
        shown = []
        for cell in self.cells:
            left, width = cell.at[:2]
            over = max(-left, left + width - KEYS_WIDTH)
            # 两头放不下的整个淡掉, 不切一半
            fade = opacity * max(0.0, min(1.0, 1 - over / (width / 2 + 8) * 1.8))
            shown.append((cell, KEYS_LEFT + left, width, fade))
        self._lines(painter, shown, color)
        for i, (cell, left, width, fade) in sorted(enumerate(shown), key=lambda item: item[1][0].at[2]):
            if not fade:
                continue
            lit, fill = cell.at[2:]
            hold = width - key_width(cell.label)
            size = 1 + (hold + (4.8 * math.sin(math.pi * self.hit) if i == self.now else 0)) / KEY
            x = left + width / 2
            for now, part in ((False, 1 - lit), (True, lit)):
                if part > 0.01:
                    self._bar(painter, cell.label, now, color, x, fill, fade * part, size / (1 + GROW / KEY) if now else size)
            if i == self.now and self.hit > 0.01:
                self._stick(painter, self._flash(key_width(cell.label), color), x, MIDDLE, fade * self.hit * lit, size)

    def _lines(self, painter, shown, color):
        """头像和键、键和键之间的细线, 走过的是属性色。"""
        scale, end = self._scale[0], HEAD_WIDTH - 8
        painter.setOpacity(1)
        for i, (cell, left, width, fade) in enumerate(shown):
            ring = 8 * cell.at[2]
            start, stop = end + 1, left - ring - 1
            if stop - start > 1 and (i or left >= KEYS_LEFT - 1):
                done = max(cell.at[2:])
                for tint, thick, part in ((WHITE, 2, 0.55 * (1 - done)), (color, 3, 0.8 * done)):
                    painter.fillRect(QRectF(start * scale, (MIDDLE - thick / 2) * scale, (stop - start) * scale, thick * scale),
                                     _alpha(tint, part * fade))
            end = left + width + ring

    def _bar(self, painter, label, now, color, x, fill, opacity, size):
        """中心在 x 的一个键: 左边 fill 这么多是填满的样子, 右边是还没填的。"""
        if fill <= 0 or fill >= 1:
            self._stick(painter, self._key(label, now, fill > 0, color), x, MIDDLE, opacity, size)
            return
        scale, width, half = self._scale[0], (key_width(label) + GROW * now) * size, (KEY + GROW * now) * size / 2
        edge = x + (fill - 0.5) * width
        for full, left, right in ((True, 0, edge), (False, edge, WIDTH)):
            painter.setClipRect(QRectF(left * scale, 0, (right - left) * scale, HEIGHT * scale))
            self._stick(painter, self._key(label, now, full, color), x, MIDDLE, opacity, size)
        painter.setClipping(False)
        if now and self.held:
            # 填到哪儿了的一条亮线, 两头是圆的那段要短一点
            half = math.sqrt(max(0.0, half ** 2 - max(0.0, half - width * min(fill, 1 - fill)) ** 2)) - 2
            if half > 0:
                painter.fillRect(QRectF((edge - 1.2) * scale, (MIDDLE - half) * scale, 2.4 * scale, 2 * half * scale),
                                 _mix(color, WHITE, 0.6))

    def _stick(self, painter, image, x, y, opacity, size=1.0):
        """把小图的中心贴在 (x, y)。"""
        painter.setOpacity(opacity)
        scale = self._scale[0]
        width, height = image.deviceIndependentSize().toTuple()
        if abs(size - 1) < 0.004:
            painter.drawPixmap(QPointF(round(x * scale - width / 2), round(y * scale - height / 2)), image)
        else:
            width, height = width * size, height * size
            painter.drawPixmap(QRectF(x * scale - width / 2, y * scale - height / 2, width, height), image,
                               QRectF(image.rect()))

    # --- 小图 -----------------------------------------------------------------------

    def _image(self, name, width, height, draw):
        if name not in self._images:
            scale, ratio = self._scale
            # 单双数跟着整数走, 居中贴上去才不会差半个像素
            image = QPixmap(*(2 * math.ceil(side * scale * ratio / 2) for side in (width, height)))
            image.setDevicePixelRatio(ratio)
            image.fill(Qt.GlobalColor.transparent)
            painter = QPainter(image)
            painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
            painter.translate(image.width() / ratio / 2, image.height() / ratio / 2)
            painter.scale(scale, scale)
            draw(painter)
            painter.end()
            self._images[name] = image
        return self._images[name]

    def _key(self, label, now, full, color):
        """now: 正在按的, 大一圈、外面亮着; full: 填满的样子。"""
        width, height = key_width(label) + GROW * now, KEY + GROW * now

        def draw(p):
            box = QRectF(-width / 2, -height / 2, width, height)
            pill = _pill(box)
            back = QLinearGradient(0, box.top(), 0, box.bottom())
            if now:
                _glow(p, box, color, 21, 1.55)
                shades = (_mix(color, WHITE, 0.25), color) if full else (_alpha(NIGHT, 0.82),) * 2
            else:
                _glow(p, box, BLACK, 9, 0.26)  # 亮的画面上也分得开
                shades = [_alpha(_mix(color, NIGHT, k), 0.88) for k in (0.42, 0.6)] if full else (_alpha(NIGHT, 0.66),) * 2
            for at, shade in enumerate(shades):
                back.setColorAt(at, shade)
            p.fillPath(pill, back)
            p.strokePath(pill, QPen(_mix(color, WHITE, 0.3), 3.8) if now else
                         QPen(_alpha(color, 0.55) if full else _alpha(WHITE, 0.5), 1.5))
            if now:
                p.strokePath(_pill(box.adjusted(-6.5, -6.5, 6.5, 6.5)), QPen(_alpha(color, 0.85), 1.8))
            word = _word(label)
            if now:
                word = QTransform.fromScale(1.2, 1.2).map(word)
            if now and full:
                p.fillPath(word, NIGHT)
                return
            text = 0.78 if full else 1.0
            for thick, dark in ((5, 0.21), (2.8, 0.3)):
                p.strokePath(word, QPen(_alpha(BLACK, dark * text), thick, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                                        Qt.PenJoinStyle.RoundJoin))
            p.fillPath(word, _alpha(WHITE, text))
        # 还没按的不分谁, 几个人共用
        return self._image((label, now, full, color.rgb() if now or full else None), width + 2 * MARGIN,
                           height + 2 * MARGIN, draw)

    def _flash(self, width, color):
        box = QRectF(-(width + GROW) / 2, -(KEY + GROW) / 2, width + GROW, KEY + GROW)
        return self._image(('flash', width, color.rgb()), box.width() + 2 * MARGIN, box.height() + 2 * MARGIN,
                           lambda p: _glow(p, box, color, 24, 1.4))

    def _head(self, cls, color):
        """斜切的属性色块, 头像下面齐着块底, 上面探出去。"""
        def draw(p):
            p.translate(-HEAD_WIDTH / 2, -BAR / 2)
            block = QPainterPath()
            block.addPolygon(QPolygonF([QPointF(24, 0), QPointF(HEAD_WIDTH, 0), QPointF(HEAD_WIDTH - 24, BAR), QPointF(0, BAR)]))
            block.closeSubpath()
            for i in range(5):
                p.strokePath(block, QPen(_alpha(BLACK, 0.07), 2 + 3 * i, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                                         Qt.PenJoinStyle.RoundJoin))
            back = QLinearGradient(0, 0, 60, BAR)
            back.setColorAt(0, _mix(color, WHITE, 0.22))
            back.setColorAt(1, _mix(color, NIGHT, 0.5))
            p.fillPath(block, back)
            p.save()
            p.setClipPath(block)
            p.setPen(QPen(_alpha(WHITE, 0.1), 5))
            for x in range(6, 170, 18):
                p.drawLine(QPointF(x + 40, -4), QPointF(x, BAR + 4))
            above = QPainterPath()
            above.addRect(QRectF(0, -ABOVE - 10, HEAD_WIDTH, ABOVE + 11))
            p.setClipPath(above.united(block))
            head = QImage(os.path.join(CHAR_HEADS, f'{cls}.png'))
            if head.isNull():
                name = QTransform.fromTranslate(HEAD_WIDTH / 2, BAR / 2).scale(2, 2).map(_word((cls or '?')[:1]))
                p.fillPath(name, WHITE)
            else:
                side = 124
                p.drawImage(QRectF(HEAD_WIDTH / 2 + 2 - side / 2, BAR - side, side, side), _soften(head))
            p.restore()
            p.setPen(QPen(_alpha(WHITE, 0.95), 2.6))
            p.drawLine(QPointF(HEAD_WIDTH, 0), QPointF(HEAD_WIDTH - 24, BAR))
        return self._image(('head', cls), HEAD_WIDTH + 24, BAR + 2 * (ABOVE + 8), draw)


def _alpha(color, alpha):
    color = QColor(color)
    color.setAlphaF(alpha)
    return color


def _mix(a, b, k):
    return QColor.fromRgbF(*(x + (y - x) * k for x, y in zip(a.getRgbF(), b.getRgbF())))


def _pill(box):
    path = QPainterPath()
    path.addRoundedRect(box, box.height() / 2, box.height() / 2)
    return path


def _glow(p, box, color, radius, strength):
    """外发光, 从边上往外越来越淡: 两头是圆的渐变, 中间一截是直的。"""
    half = box.height() / 2
    reach, middle = half + radius, box.center().y()
    stops = [((half - 2) / reach, 0.0)]
    stops += [((half + radius * i / 8) / reach, 1 - math.exp(-strength * (1 - i / 8) ** 2.6)) for i in range(9)]
    ends = box.left() + half, box.right() - half
    for center, left in ((ends[0], ends[0] - reach), (ends[1], ends[1])):
        light = QRadialGradient(center, middle, reach)
        for at, alpha in stops:
            light.setColorAt(at, _alpha(color, alpha))
        p.fillRect(QRectF(left, middle - reach, reach, 2 * reach), light)
    if ends[1] > ends[0]:
        for way in (-1, 1):
            light = QLinearGradient(0, middle, 0, middle + way * reach)
            for at, alpha in stops:
                light.setColorAt(at, _alpha(color, alpha))
            p.fillRect(QRectF(ends[0], min(middle, middle + way * reach), ends[1] - ends[0], reach), light)


@functools.lru_cache(maxsize=None)
def _word(label):
    """一个键上的字的轮廓, 中心在 (0, 0)。大小和居中都看墨迹: 字母照 E 算(免得 Q 的尾巴把它顶高), 汉字照「国」。"""
    text = label.removeprefix(HOLD_PREFIX)
    parts = [(HOLD_PREFIX, TEXT * HAN * 0.84)] if text != label else []
    parts.append((text, TEXT if text.isascii() else TEXT * HAN))
    word, x, space = QPainterPath(), 0, TEXT * 0.3
    for part, height in parts:
        font = QFont()
        font.setFamilies((['Candara', 'Segoe UI'] if part.isascii() else []) + ['Microsoft YaHei UI'])
        # 缺的字不去别的字体里找: 第一次找要把全机的字体翻一遍, 小半秒里轴的线程也动不了
        font.setStyleStrategy(QFont.StyleStrategy.NoFontMerging)
        font.setPixelSize(100)
        font.setBold(True)
        path, sample = QPainterPath(), QPainterPath()
        path.addText(0, 0, font, part)
        sample.addText(0, 0, font, 'E' if part.isascii() else '国')
        ink, sample = path.boundingRect(), sample.boundingRect()
        k = height / sample.height()
        word.addPath(QTransform.fromTranslate(x, 0).scale(k, k).translate(-ink.left(), -sample.center().y()).map(path))
        x += ink.width() * k + space
    return word.translated(-(x - space) / 2, 0)


def _soften(head):
    """头发是在图边上切断的, 两边和顶上淡出去。"""
    head = head.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    p = QPainter(head)
    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
    for end, stops in ((QPointF(head.width(), 0), ((0, 0), (0.13, 1), (0.84, 1), (1, 0))),
                       (QPointF(0, head.height()), ((0, 0), (0.08, 1), (1, 1)))):
        fade = QLinearGradient(QPointF(0, 0), end)
        for at, alpha in stops:
            fade.setColorAt(at, _alpha(BLACK, alpha))
        p.fillRect(head.rect(), fade)
    p.end()
    return head
