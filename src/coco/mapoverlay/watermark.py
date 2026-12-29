"""读游戏左下角水印里的坐标: "X,Y,Z   年-月-日 时:分:秒+9", 单位是米。

字是约 21% 不透明的近白色, 字体和字宽固定, 所以不用通用 OCR: 先去掉背景, 再逐个字格和固定字模比,
一个字格的得分 = 比「这里没字」多解释掉多少。日期时间就是电脑现在的时间, 用来确认水印在不在、坐标到哪结束;
坐标也不会离上一次太远。
"""
import itertools
import time
from functools import lru_cache

import cv2
import numpy as np

from . import ASSETS, maps

BOX = (40, 1396, 700, 44)  # 1440p 画面里截的那一条
# 下面都是这一条里的位置和宽度
TEXT_X, TEXT_TOP, TEXT_BOTTOM = 14, 8, 40
DATE_GAP = 21  # 坐标和日期之间空的
DATE_ROOM = 330  # 日期时间至少要占的宽度
ADVANCE = {**{digit: 17 for digit in '0123456789'}, '-': 11, ',': 9, ':': 9, ' ': 6, '+': 17}
GLYPH_NAMES = {'comma': ',', 'colon': ':', 'dash': '-', 'plus': '+'}

INK, ALPHA = 241.0, 0.215  # 字的灰度和不透明度
CLIP, OUTLIER, NOISE_SIGMA = 0.07, 0.09, 9  # 超出一点就限幅, 超出很多的不可能是字; 估噪声的窗
PRIOR = 45.0  # 每偏离预计位置 1 米扣多少分
MARGIN, FIT_COLD, FIT_NEAR = 8, 0.6, 0.33  # 比第二名至少多几分; 从头读 / 在附近找时至少多吻合
LEADING = 25  # 从头读时 x、y 至少要比第二像的多几分: 背景又亮又花时每个数字都差不多像, 总分高全靠日期时间
TOO_FAR, MOST_GUESSES = 200, 4000  # 没读清时, 比最像的差这么多分以上的读法不看; 最多给几个
HUNDREDS = 300  # x、y 最远几百米, 照 LONGEST 和 LEAD
MIXED_UP = 200  # 换一个数字少不到这么多分的, 背景乱时会看混
LONGEST, LEAD = (5, 5, 4), (3, 3, 5)  # x、y、z 最多几位; 位数满了的首位要比这小: 世界没这么大(见过最远 1.2 万米)
IMPOSSIBLE = -1e9


def lift_text(image):
    """去背景: 每个像素「像字的程度」, 满了等于不透明度。"""
    image = image.astype(np.float32)
    background = cv2.GaussianBlur(cv2.medianBlur(image.astype(np.uint8), 21).astype(np.float32), (0, 0), 6)
    toward_ink = INK - background
    return ((image - background) * toward_ink).sum(2) / ((toward_ink * toward_ink).sum(2) + 300)


def load_glyphs(name='glyphs.npz'):
    with np.load(ASSETS / name) as data:
        return {GLYPH_NAMES.get(name, name): data[name] for name in data.files
                if len(name) == 1 or name in GLYPH_NAMES}


@lru_cache(maxsize=None)
def _somewhere():
    """哪些格子(见 Reader.guesses)在某张地图上有。"""
    middles = range(-HUNDREDS * 100 + 50, HUNDREDS * 100, 100)
    return np.array([[bool(maps.possible(x, y)) for x in middles] for y in middles])


def text_width(text):
    return sum(ADVANCE[char] for char in text)


def _apart(a, b):
    return max(abs(i - j) for i, j in zip(a, b))


class Reader:
    """read() 返回 (x, y, z) 或 None。

    last 是上次读到的; unclear 是这次从头读、数字却看不清时最像的那个, 不能当真; info 里 mode='near' 表示这次在上次附近找的, fit 是吻合度(读对约 1, 瞎猜约 0),
    agree 表示这次从头重读也是同一个结果; 从头读到的没有 mode。
    """

    def __init__(self):
        self._sets = load_glyphs(), load_glyphs('glyphs_thin.npz')  # 笔画有粗有细: 看分辨率和画质, 每次从头读时挑像的
        self.glyphs = self._sets[0]
        self.last, self.last_at = None, 0
        self.speed = (0.0, 0.0, 0.0)
        self.info = {}
        self.unclear = None
        self._candidate = None  # 从头读到的, 等下一次再确认
        self._suspect = None  # 突然跳开的, 等下一次再确认
        self._checked_at = 0  # 上次从头复核的时刻
        self._wrong, self._other = 0, None  # 复核连着几次说读错了, 它说是哪

    # --- 打分 -------------------------------------------------------------------------

    def _prepare(self, image):
        ink = lift_text(image)[TEXT_TOP:TEXT_BOTTOM]
        impossible = ((ink > ALPHA + OUTLIER) | (ink < -OUTLIER)).astype(np.uint8)
        impossible = cv2.dilate(impossible, np.ones((3, 3), np.uint8)) > 0
        ink = np.clip(ink, -CLIP, ALPHA + CLIP)
        noise = np.sqrt(cv2.GaussianBlur(np.minimum(ink * ink, .09), (0, 0), NOISE_SIGMA)) + .012
        weight = 1 / (noise * noise)
        weight[impossible] *= .03
        self._gains, self._norms = {}, {}
        for char, glyph in self.glyphs.items():
            match = cv2.filter2D(ink * weight, -1, glyph, anchor=(0, 0), borderType=cv2.BORDER_CONSTANT)[0]
            norm = cv2.filter2D(weight, -1, glyph * glyph, anchor=(0, 0), borderType=cv2.BORDER_CONSTANT)[0]
            self._gains[char], self._norms[char] = 2 * match - norm, norm
        self._width = ink.shape[1]

    def _gain(self, text, x):
        total = 0.0
        for char in text:
            if char != ' ':
                if x + ADVANCE[char] > self._width:
                    return IMPOSSIBLE
                total += self._gains[char][x]
            x += ADVANCE[char]
        return total

    def _fit(self, text, x):
        gain = norm = 0.0
        for char in text:
            if char != ' ':
                gain += self._gains[char][x]
                norm += self._norms[char][x]
            x += ADVANCE[char]
        return gain / max(norm, 1.0)

    @staticmethod
    def _clocks(now):
        """现在的日期时间, 允许差 1 秒。"""
        return [time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now + shift)) for shift in (0, -1, 1)]

    def _clock(self, x, now):
        """日期时间从 x 开始: (得分, 是哪一秒)。"""
        return max([(IMPOSSIBLE, '')] + [(self._gain(text, x), text) for text in self._clocks(now)])

    def _clock_scores(self, now):
        """日期时间从每个 x 开始的得分, 一次算完。"""
        scores = np.full(self._width, IMPOSSIBLE)
        count = self._width - DATE_ROOM
        for text in self._clocks(now):
            total, x = np.zeros(count, np.float32), 0
            for char in text:
                if char != ' ':
                    total += self._gains[char][x:x + count]
                x += ADVANCE[char]
            scores[:count] = np.maximum(scores[:count], total)
        return scores

    # --- 两种读法 ---------------------------------------------------------------------

    def _read_cold(self, now):
        """不靠上一次, 从头逐字读: [(得分, 'x,y,z')], x 或 y 不一样的里面最好的两个。"""
        clock = self._clock_scores(now)
        # 状态: (画到哪, 第几个数, 这个数几位了, 有没有负号, 能不能写满位数) -> {读到的 x 和 y: (得分, 读到的字)}
        beam, done = {(TEXT_X, 0, 0, 0, False): {'': (0.0, '')}}, {}
        for _ in range(20):
            following = {}
            for (x, field, digits, negative, long), readings in beam.items():
                options = []
                if digits < LONGEST[field] - (not long and digits > 0):
                    options += [(digit, field, digits + 1, negative, long if digits else int(digit) < LEAD[field])
                                for digit in '0123456789']
                if digits == 0 and not negative:
                    options.append(('-', field, 0, 1, False))
                if digits > 0 and field < 2:
                    options.append((',', field + 1, 0, 0, False))
                if digits > 0 and field == 2 and x + DATE_GAP < self._width:
                    for place, (score, text) in readings.items():
                        done[place] = max(done.get(place, (IMPOSSIBLE, '')), (score + clock[x + DATE_GAP], text))
                for char, *state in options:
                    end = x + ADVANCE[char]
                    if end + DATE_GAP >= self._width - DATE_ROOM:
                        continue
                    gain, found = self._gains[char][x], following.setdefault((end, *state), {})
                    for place, (score, text) in readings.items():
                        if digits == 1 and text[-1] == '0' and char.isdigit():
                            continue
                        place, value = place if field == 2 else text + char, (score + gain, text + char)
                        if place not in found or value[0] > found[place][0]:
                            found[place] = value
            beam = {state: dict(sorted(found.items(), key=lambda item: item[1][0], reverse=True)[:2])
                    for state, found in following.items() if found}
            if not beam:
                break
        return sorted(done.values(), reverse=True)[:2]

    def _read_near(self, radius, now, expected, slack):
        """只在上次位置附近找: (总分, x 和 y 比第二名多几分, (x, y, z), 日期时间的得分)。"""

        def options(axis, tail, x):
            by_end = {}
            for value in range(self.last[axis] - radius, self.last[axis] + radius + 1):
                text = str(value) + tail
                # 离预计位置越远越不信, 最多扣 6 米的
                doubt = PRIOR * min(6.0, max(0.0, abs(value - expected[axis]) - slack))
                by_end.setdefault(x + text_width(text), []).append((self._gain(text, x) - doubt, str(value)))
            return {end: sorted(found, reverse=True) for end, found in by_end.items()}

        results = []
        for end_x, xs in options(0, ',', TEXT_X).items():
            for end_y, ys in options(1, ',', end_x).items():
                for end_z, zs in options(2, '', end_y).items():
                    clock = self._clock(end_z + DATE_GAP, now)[0]
                    margin = min(found[0][0] - found[1][0] if len(found) > 1 else 99 for found in (xs, ys))
                    results.append((xs[0][0] + ys[0][0] + zs[0][0] + clock, margin,
                                    (int(xs[0][1]), int(ys[0][1]), int(zs[0][1])), clock))
        return max(results)

    # --- 对外 -------------------------------------------------------------------------

    def move_to(self, x, y, now):
        """小地图确定了位置: 接着从那里找。"""
        self.last, self.last_at, self._candidate = (x, y, (self.unclear or self.last)[2]), now, None

    def forget(self, position):
        """刚从头读到的 position 靠不住: 当没读清, 下次还从头读。"""
        self.last, self.unclear = None, position

    def others(self, position):
        """刚读到的 position 要是看混了一位(比如 3 和 8), 还可能是哪里: [(x, y)], 最像的在前。"""
        text, x, found = '%d,%d,%d' % position, TEXT_X, []
        for place, char in enumerate(text[:text.rindex(',')]):
            if char.isdigit():
                found += [(self._gains[char][x] - self._gains[digit][x], text[:place] + digit + text[place + 1:])
                          for digit in '0123456789' if digit != char]
            x += ADVANCE[char]
        return [tuple(int(value) for value in other.split(',')[:2]) for lost, other in sorted(found) if lost < MIXED_UP][:6]

    def guesses(self, now):
        """没读清的时候角色可能在哪: [(差多少分, (x, y))], 100 米见方一格, 给的是格子中间, 最像的在前。

        日期时间前面有多宽是知道的, 所以先列出数字、负号、逗号能怎么排, 再看每一位像什么。
        """
        clock, digits = self._clock_scores(now), '0123456789'
        end = int(clock.argmax()) - DATE_GAP
        gains = np.array([self._gains[digit] for digit in digits])
        layouts = []
        for x_sign, y_sign, z_sign in itertools.product(('', '-'), repeat=3):
            for x_count, y_count, z_count in itertools.product(*(range(1, most + 1) for most in LONGEST)):
                shape = f'{x_sign}{"0" * x_count},{y_sign}{"0" * y_count},{z_sign}{"0" * z_count}'
                if abs(TEXT_X + text_width(shape) - end) > 1:
                    continue
                x, total, places = TEXT_X, 0.0, []
                for char in shape:
                    if char == '0':
                        places.append(gains[:, x])
                        total += gains[:, x].max()
                    else:
                        total += self._gains[char][x]
                    x += ADVANCE[char]
                layouts.append((total, x_sign, places[:x_count], y_sign, places[x_count:x_count + y_count]))
        lost = np.full((2 * HUNDREDS, 2 * HUNDREDS), np.inf)  # 每一格最少差多少分: 行是 y, 列是 x, 正中间是原点
        best = max([layout[0] for layout in layouts], default=0)
        for total, x_sign, x_places, y_sign, y_places in layouts:
            (columns, by_x), (rows, by_y) = self._hundreds(x_sign, x_places), self._hundreds(y_sign, y_places)
            area = lost[rows, columns]
            np.minimum(area, best - total + by_y[:, None] + by_x, out=area)
        lost[~_somewhere()] = np.inf
        rows, columns = np.nonzero(lost <= lost.min() + TOO_FAR)
        found = lost[rows, columns]
        return [(float(found[at]), (int(columns[at] - HUNDREDS) * 100 + 50, int(rows[at] - HUNDREDS) * 100 + 50))
                for at in found.argsort(kind='stable')[:MOST_GUESSES]]

    @staticmethod
    def _hundreds(sign, places):
        """百位往上是几: (在格子里从哪到哪, 每一格比最像的差多少分)。places: 每一位像 0~9 的得分。"""
        lost = np.zeros(1)
        for scores in places[:-2]:
            lost = np.add.outer(lost, scores.max() - scores).ravel()
        lost = lost[:HUNDREDS]
        if sign:  # 往回数, 数字倒过来放
            return slice(HUNDREDS - len(lost), HUNDREDS), lost[::-1]
        return slice(HUNDREDS, HUNDREDS + len(lost)), lost

    def resume(self, now):
        """大地图刚关上: 开着的时候角色没动, 不算隔了很久。"""
        self.last_at = now

    def read(self, image, now=None, max_speed=60.0):
        """image: 1440p 尺度的 BOX 那一条。"""
        now = now or time.time()
        self._prepare(image)
        self.info, self.unclear = {}, None
        if self.last is not None:
            position, waiting = self._follow(now, max_speed)
            if position is not None or waiting:
                return position
        self._pick_glyphs(image, now)
        return self._start(now, max_speed)

    def _follow(self, now, max_speed):
        """接着上次的位置读: (坐标, 是不是在等下一次确认); 读不准是 (None, False)。"""
        elapsed = max(0, now - self.last_at)
        ahead = min(elapsed, .4)
        expected = [value + speed * ahead for value, speed in zip(self.last, self.speed)]
        total, margin, position, clock = self._read_near(int(min(40, 4 + max_speed * elapsed)), now, expected,
                                                         1.0 + 12 * elapsed)
        text = '%d,%d,%d' % position
        date_x = TEXT_X + text_width(text) + DATE_GAP
        fit, date_fit = self._fit(text, TEXT_X), self._fit(self._clock(date_x, now)[1], date_x)
        self.info = {'mode': 'near', 'fit': fit}
        if fit < FIT_NEAR or date_fit < FIT_NEAR:
            clock = -1
        far = _apart(position, expected) > 2.5 + 15 * elapsed
        if now - self._checked_at > .6 or fit < .7:
            # 定期(或看着不太吻合时)从头复核, 免得认偏了一直偏着
            self._checked_at = now
            corrected, doubted = self._recheck(position, text, date_x, fit, now)
            if corrected:
                return corrected, False
            if doubted:
                clock = -1
        if not (clock > 60 and margin > MARGIN and total - clock > 40):
            return None, False
        if far:
            suspect = self._suspect
            if not (suspect and now - suspect[1] < 1
                    and _apart(position, suspect[0]) <= 2 + max_speed * (now - suspect[1])):
                self._suspect = position, now  # 突然跳开: 插帧重影会这样, 等下一次再确认
                return None, True
        self._suspect = None
        blend = min(1, elapsed / .4)
        self.speed = tuple(max(-45.0, min(45.0, speed * (1 - blend) + blend * (new - old) / max(elapsed, .03)))
                           for speed, new, old in zip(self.speed, position, self.last))
        self.last, self.last_at = position, now
        return position, False

    def _recheck(self, position, text, date_x, fit, now):
        """从头再读一次: (确定读错了就是改正后的坐标, 是不是对不上)。"""
        found = self._read_cold(now)
        if not found:
            return None, False
        score, other_text = found[0]
        other = tuple(int(value) for value in other_text.split(','))
        own = self._gain(text, TEXT_X) + self._clock(date_x, now)[0]
        apart, other_fit = _apart(other, position), self._fit(other_text, TEXT_X)
        jump = _apart(other[:2], position[:2]) > 60
        doubted = (apart > 2 and score - own > (300 if jump else 90)
                   and other_fit > max(.78 if jump else .5, fit + (.12 if jump else 0)))
        if doubted:
            self._wrong = self._wrong + 1 if self._other and _apart(self._other, other) <= 12 else 1
            self._other = other
            if self._wrong >= (3 if jump else 2):
                self.last, self.last_at, self._wrong = other, now, 0
                self.speed, self._suspect = (0.0, 0.0, 0.0), None
                return other, True
        else:
            self._wrong = 0
        self.info['agree'] = apart <= 2 and fit > FIT_COLD
        return None, doubted

    def _pick_glyphs(self, image, now):
        """日期时间是知道的, 哪一套字模和它更像就用哪一套。"""
        found = []
        for glyphs in self._sets:
            self.glyphs = glyphs
            self._prepare(image)
            found.append(self._clock_scores(now).max())  # 比得分: 比吻合度的话细的总占便宜
        if found[0] >= found[1]:
            self.glyphs = self._sets[0]
            self._prepare(image)

    def _start(self, now, max_speed):
        """第一次、传送后: 从头读, 连着两次差不多才信。"""
        found = self._read_cold(now)
        if not found:
            return None
        score, text = found[0]
        margin = score - found[1][0] if len(found) > 1 else 99
        position = tuple(int(value) for value in text.split(','))
        date_x = TEXT_X + text_width(text) + DATE_GAP
        fit, date_fit = self._fit(text, TEXT_X), self._fit(self._clock(date_x, now)[1], date_x)
        if not (score > 200 and date_fit > FIT_COLD - .1):
            return None  # 没有水印
        if not (margin > LEADING and fit > FIT_COLD
                and (self.last is None or fit > .72 or _apart(position, self.last) < 200)):
            self.unclear = position
            return None
        candidate = self._candidate
        if candidate and now - candidate[1] < 3 and _apart(position, candidate[0]) <= 4 + max_speed * (now - candidate[1]):
            self.last, self.last_at, self._candidate, self.speed = position, now, None, (0.0, 0.0, 0.0)
            self.info = {'fit': fit}
            return position
        self._candidate = position, now
        return None
