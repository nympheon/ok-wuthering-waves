"""自动深塔编队页的识别(src/endgame/formation.py): 只用合成的画面测, 不要游戏截图。

卡片/预览用 assets/char_heads 的头像贴到深色底上(和游戏里同一张图); 元素图标、金框、模态面板的底色按实机量的颜色画。
在 coco-ww 根目录跑:  python\\python.exe -X utf8 -m unittest tests.test_endgame_formation
"""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from src.char.BaseChar import Elements  # noqa: E402
from src.coco.endgame.formation import (  # noqa: E402
    BOOST_ARROW_BOX, BOOST_ARROW_SHAPE, BUFF_TAB_NORMAL, BUFF_TAB_SPECIAL, BUFF_TAB_SPOTS, TEAM_CIRCLE_BACK, buff_tab,
    card_boosted,
    BUFF_CARD_LEFTS, BUFF_CARD_WIDTH, BUFF_CONFIRM_REF, BUFF_SLOT_BOX, CARD_COLUMNS, ELEMENT_HUES, HEAD_FOLDER, MATRIX_FATIGUE_BOX, MODE_CARD_LEFTS, MODE_SIDE_XS,
    AID_CIRCLES, AID_CONFIRM_REF, AID_LIST, AID_SCROLLBAR_SPAN, aid_in_slot, MODE_SIDE_Y, PREVIEW_CENTERS, RECORD_XS, RECORD_YS, TEAM_CIRCLES, UNKNOWN_MEMBER, VARIANT_FOLDER, HeadLibrary,
    Recognized, badge_box,
    buff_confirm_enabled, buff_pending, buff_slot_filled, card_at, card_click_point, card_crop, card_element, card_exhausted, circle_filled,
    fatigue_box, fatigue_mask_image, fatigue_ocr_image, fatigue_readers, find_card, identify_card_at, list_cards, list_scrollbar, list_signature,
    mode_icon_point, mode_label_box, mode_selected_side, parse_fatigue, parse_mode_label, plan_team_changes,
    preview_names, read_preview, read_record_team, read_team_circles, same_list, scan_cards, scrollbar_page_down,
    selected_cards,
    unknown_cards,
)
from src.coco.endgame.formation import (  # noqa: E402
    LIST_TAB_CENTERS, MATRIX_LEVEL_BOX, TAB_OWN, TAB_PRESET, TAB_TEMPLATE, level_box, list_tab, parse_level,
)
from src.coco.endgame.formation import MATRIX_MODE_BUTTON, matrix_mode_button_shown  # noqa: E402
from src.coco.endgame.formation import (  # noqa: E402
    TOWER_ARROW_BOX, TOWER_FATIGUE_BOXES, parse_tower_fatigue, tower_fatigue_arrow, tower_fatigue_boxes,
)
from src.coco.endgame.formation import CARD_FOLDER, CARD_MIN_MARGIN, FACE_MIN_SCORE, _rank, _Template, match_scale  # noqa: E402

GOLD_BGR =tuple(int(value) for value in cv2.cvtColor(np.uint8([[[25, 110, 240]]]), cv2.COLOR_HSV2BGR)[0, 0])


def blank(width=2560, value=30):
    return np.full((width * 9 // 16, width, 3), value, np.uint8)


def paste_image(frame, image, left, top, size):
    """把一张 BGRA 头像按 size 见方贴到 (left, top)。"""
    bgr = cv2.resize(image[:, :, :3], (size, size), interpolation=cv2.INTER_AREA).astype(np.float32)
    alpha = cv2.resize(image[:, :, 3], (size, size), interpolation=cv2.INTER_AREA).astype(np.float32)[..., None] / 255
    area = frame[top:top + size, left:left + size].astype(np.float32)
    frame[top:top + size, left:left + size] = (bgr * alpha + area * (1 - alpha)).astype(np.uint8)


def paste_head(frame, library, name, left, top, size):
    """把默认头像(带透明)按 size 见方贴到 (left, top)。"""
    paste_image(frame, library.image(name), left, top, size)


def read_bgra(path):
    return cv2.imdecode(np.fromfile(str(path), np.uint8), cv2.IMREAD_UNCHANGED)


def draw_card_frame(frame, column, top, line_bgr=(60, 205, 250)):
    """画一张卡的「头像底下亮线 + 深灰等级条」(2560 下普通卡位置), list_cards 靠它找行。"""
    cv2.rectangle(frame, (column, top + 180), (column + 180, top + 184), line_bgr, -1)
    cv2.rectangle(frame, (column, top + 185), (column + 180, top + 230), (50, 50, 50), -1)


def hue_bgr(hue, saturation=200, value=220):
    return tuple(int(v) for v in cv2.cvtColor(np.uint8([[[hue, saturation, value]]]), cv2.COLOR_HSV2BGR)[0, 0])


class PlanTeamChangesTest(unittest.TestCase):
    def test_already_right(self):
        self.assertEqual(plan_team_changes(('A', 'B', 'C'), ('A', 'B', 'C')), ([], []))

    def test_wrong_slots_are_taken_out_then_filled_in_order(self):
        self.assertEqual(plan_team_changes(('Lily', 'Suoming', 'Hsin'), ('Hsin', 'Douling', 'Rover')),
                         (['Lily', 'Suoming', 'Hsin'], ['Hsin', 'Douling', 'Rover']))
        self.assertEqual(plan_team_changes(('A', 'B', 'C'), ('A', 'C', 'B')), (['B', 'C'], ['C', 'B']))

    def test_holes_and_short_targets(self):
        self.assertEqual(plan_team_changes(('A', None, 'C'), ('A', 'B', 'C')), ([], ['B']))
        self.assertEqual(plan_team_changes((None, None, None), ('X', 'Y')), ([], ['X', 'Y']))
        self.assertEqual(plan_team_changes(('A', 'B', 'C'), ('A', 'B')), (['C'], []))


class CardTest(unittest.TestCase):
    library = HeadLibrary()

    def setUp(self):
        if not self.library.has('Hsin') or not self.library.has('Lily'):
            self.skipTest('没有 assets/char_heads 头像素材')
        self.names = self.library.all_names()

    def test_find_an_unselected_card(self):
        frame = blank()
        paste_head(frame, self.library, 'Hsin', 566, 522, 180)
        hit = find_card(frame, 'Hsin', self.names, self.library)
        self.assertIsNotNone(hit)
        self.assertEqual((hit.card_left, hit.card_top), (566, 522))
        self.assertFalse(hit.selected)
        self.assertFalse(hit.insufficient)
        self.assertEqual((hit.x, hit.y), card_click_point(frame, 566, 522))
        self.assertIsNone(find_card(frame, 'Lily', self.names, self.library))

    def test_scaled_frame(self):
        frame = blank(1920)
        paste_head(frame, self.library, 'Lily', round(354 * 0.75), round(776 * 0.75), round(180 * 0.75))
        hit = find_card(frame, 'Lily', self.names, self.library)
        self.assertIsNotNone(hit)
        self.assertAlmostEqual(hit.card_left / 0.75, 354, delta=4)
        self.assertAlmostEqual(hit.card_top / 0.75, 776, delta=4)

    def test_off_column_peaks_are_ignored(self):
        frame = blank()
        paste_head(frame, self.library, 'Hsin', 460, 522, 180)  # 落在两列中间: 不是卡的位置
        self.assertIsNone(find_card(frame, 'Hsin', self.names, self.library))

    def test_preview(self):
        frame = blank(value=200)
        for (cx, cy), name in zip(PREVIEW_CENTERS, ('Hsin', 'Lily', None)):
            if name:
                paste_head(frame, self.library, name, cx - 72, cy - 72, 144)
        self.assertEqual(preview_names(read_preview(frame, self.names, self.library)), ('Hsin', 'Lily', None))

    def test_record_team(self):
        """深塔层列表每层的三个小圆头像: 只露出头像中间一块, 大小、偏多少每人不一样。空位不算人。"""
        page = blank(value=90)
        for floor, slot, name, size, shift in ((1, 0, 'Hsin', 124, 3), (1, 2, 'Lily', 134, -10), (3, 1, 'Hsin', 116, 0)):
            cx, cy = RECORD_XS[slot], RECORD_YS[floor]
            plain = page.copy()
            paste_head(page, self.library, name, cx + shift - size // 2, cy - size // 2, size)
            shown = cv2.circle(np.zeros(page.shape[:2], np.uint8), (cx, cy), 46, 255, -1)
            page[shown == 0] = plain[shown == 0]
            cv2.circle(page, (cx, cy), 58, (220, 220, 220), 3)
        for width in (2560, 1920, 1280):
            frame = cv2.resize(page, (width, width * 9 // 16), interpolation=cv2.INTER_AREA)
            for floor, team in {1: ('Hsin', 'Lily'), 2: (), 3: ('Hsin',), 4: ()}.items():
                with self.subTest(width=width, floor=floor):
                    self.assertEqual(read_record_team(frame, floor, self.names, self.library), team)
        self.assertEqual(read_record_team(page, 1, ['Suisui', 'Lily'], self.library), ('Lily',))  # 没给的人不猜


class ElementTest(unittest.TestCase):
    def card(self, frame, hue, saturation=200, left=354, top=522):
        k = frame.shape[1] / 2560
        x1, y1 = round((left + 8) * k), round((top + 8) * k)
        cv2.circle(frame, (x1 + round(18 * k), y1 + round(18 * k)), round(14 * k), hue_bgr(hue, saturation), -1)
        return Recognized('Rover', 0.9, card_left=left * k, card_top=top * k, size=180)

    def test_each_element(self):
        for element, hue in ELEMENT_HUES.items():
            with self.subTest(element=element):
                frame = blank()
                self.assertEqual(card_element(frame, self.card(frame, hue)), element)

    def test_scaled_and_unknown(self):
        frame = blank(1920)
        self.assertEqual(card_element(frame, self.card(frame, ELEMENT_HUES[Elements.WIND])), Elements.WIND)
        frame = blank()
        self.assertIsNone(card_element(frame, self.card(frame, ELEMENT_HUES[Elements.WIND], saturation=40)))  # 没颜色
        frame = blank()
        self.assertIsNone(card_element(frame, self.card(frame, 50)))  # 不像任何元素


class SelectedCardTest(unittest.TestCase):
    def gold_frame(self, frame, column, top):
        cv2.rectangle(frame, (column - 6, top - 9), (column - 4, top + 234), GOLD_BGR, -1)
        cv2.rectangle(frame, (column - 8, top - 9), (column + 188, top - 6), GOLD_BGR, -1)

    def test_selected_cards_and_badges(self):
        frame = blank()
        self.gold_frame(frame, 354, 522)
        self.gold_frame(frame, 778, 776)
        self.assertEqual(selected_cards(frame), [(354, 522), (778, 776)])
        self.assertEqual(badge_box(354, 522), (504, 504, 560, 556))
        self.assertEqual(card_click_point(frame, 354, 522), (444, 632))

    def test_no_gold_no_cards(self):
        self.assertEqual(selected_cards(blank()), [])


class ModePanelTest(unittest.TestCase):
    def test_selected_side(self):
        for side in (0, 1):
            with self.subTest(side=side):
                frame = blank(value=235)
                left = MODE_CARD_LEFTS[2]
                x1, x2 = MODE_SIDE_XS[side]
                cv2.rectangle(frame, (left + x1, MODE_SIDE_Y[0]), (left + x2, MODE_SIDE_Y[1]), GOLD_BGR, -1)
                self.assertEqual(mode_selected_side(frame, 2), side)
                self.assertIsNone(mode_selected_side(frame, 0))  # 「无法切换」的卡没有模态条

    def test_geometry(self):
        self.assertEqual(mode_icon_point(2, 0), (1678, 1092))
        self.assertEqual(mode_icon_point(2, 1), (1915, 1092))
        self.assertEqual(mode_label_box(0), (520, 975, 970, 1045))

    def test_label(self):
        choices = ('同奏', '电磁')
        self.assertEqual(parse_mode_label('共鸣模态·电磁', choices), '电磁')
        self.assertEqual(parse_mode_label('共鸣模态・同奏', choices), '同奏')
        self.assertEqual(parse_mode_label('共鸣模态 电磁', choices), '电磁')
        self.assertIsNone(parse_mode_label('无法切换', choices))
        self.assertIsNone(parse_mode_label('', choices))

    def test_matrix_button(self):
        """矩阵编队页的 ✦ 挨着「前往」: 白圈在才算有, 只有「前往」那条白的不算(1080p 一样)。"""
        for width in (2560, 1920):
            k = width / 2560

            def point(x, y):
                return round(x * k), round(y * k)

            with self.subTest(width=width):
                frame = blank(width)
                cv2.rectangle(frame, point(1846, 1262), point(2430, 1336), (255, 250, 245), -1)  # 「前往」
                self.assertFalse(matrix_mode_button_shown(frame))
                x, y = MATRIX_MODE_BUTTON
                cv2.circle(frame, point(x, y), round(36 * k), (255, 255, 255), -1)
                star = np.array([point(x, y - 26), point(x + 8, y - 8), point(x + 26, y), point(x + 8, y + 8),
                                 point(x, y + 26), point(x - 8, y + 8), point(x - 26, y), point(x - 8, y - 8)])
                cv2.fillPoly(frame, [star], (50, 50, 50))
                self.assertTrue(matrix_mode_button_shown(frame))


class VariantLibraryTest(unittest.TestCase):
    """皮肤头像(assets/char_heads/variants, 随程序发)和学到的卡面: 列表里的卡拿默认 + 皮肤一起比。"""

    def setUp(self):
        if not (HEAD_FOLDER / 'Linnai.png').is_file() or not (VARIANT_FOLDER / 'Linnai__skin1.png').is_file():
            self.skipTest('没有琳奈的头像 / 皮肤素材')
        self.library = HeadLibrary()
        self.names = self.library.all_names()

    def test_variants_belong_to_their_character(self):
        self.assertIn('Linnai', self.names)
        self.assertFalse(any('__' in name for name in self.names))  # 皮肤文件不算新角色
        for name in ('Linnai', 'Hsin', 'Jinhsi'):
            variants, cards = (len([path for path in folder.glob(f'{name}__*.png')
                                    if path.stem.split('__', 1)[0] == name]) for folder in (VARIANT_FOLDER, CARD_FOLDER))
            self.assertEqual(len(self.library.templates(name, 90, 'card')), 1 + variants + cards)
            self.assertEqual(len(self.library.templates(name, 72, 'preview')), 1 + variants)  # 截的卡面不比预览
            floors = [template.floor for template in self.library.templates(name, 90, 'card')]
            self.assertEqual(floors, [-1.0] * (1 + variants) + [FACE_MIN_SCORE] * cards)  # 截的卡面带分数下限

    def test_face_on_a_borderline_card(self):
        # 爱弥斯没换皮肤, 头像素材和列表卡面也只有 0.72 分、比第二像高 0.07(差 0.01 没认出, 12-30 矩阵换成了凑数队)
        path = CARD_FOLDER / 'Aemeath__card.png'
        if not path.is_file():
            self.skipTest('没有爱弥斯的卡面')
        frame = blank()
        frame[522:702, 354:534] = cv2.resize(read_bgra(path)[:, :, :3], (180, 180), interpolation=cv2.INTER_CUBIC)
        for width in (2560, 1920):
            shot = frame if width == 2560 else cv2.resize(frame, (width, width * 9 // 16), interpolation=cv2.INTER_AREA)
            with self.subTest(width=width):
                hit = find_card(shot, 'Aemeath', self.names, self.library)
                self.assertIsNotNone(hit)
                self.assertGreater(hit.score, 0.9)
                self.assertGreater(hit.margin, 0.2)

    def test_shipped_card_faces(self):
        # 今汐皮肤只拿抠出来的头像比只有 0.75 分, 1080p 下和第二像分不开: 有 2K 截的卡面认得;
        # 没截过卡面的(玩家没有的角色、别的皮肤)靠头像贴卡底色, 也要认得
        path = CARD_FOLDER / 'Jinhsi__skin1.png'
        if not path.is_file():
            self.skipTest('没有今汐的卡面')
        frame = blank()
        frame[522:702, 354:534] = cv2.resize(read_bgra(path)[:, :, :3], (180, 180), interpolation=cv2.INTER_CUBIC)
        with tempfile.TemporaryDirectory() as empty:
            plain = HeadLibrary(card_folder=empty)
            for width in (2560, 1920, 1280):
                shot = frame if width == 2560 else cv2.resize(frame, (width, width * 9 // 16),
                                                               interpolation=cv2.INTER_AREA)
                with self.subTest(width=width):
                    hit = find_card(shot, 'Jinhsi', self.names, self.library)
                    self.assertIsNotNone(hit)
                    self.assertGreater(hit.score, 0.9)
                    self.assertAlmostEqual(hit.card_left / (width / 2560), 354, delta=4)
                    bare = find_card(shot, 'Jinhsi', plain.all_names(), plain)
                    self.assertIsNotNone(bare)
                    self.assertGreater(bare.score, 0.85)
                    self.assertGreater(bare.margin, 0.15)

    def test_cards_never_photographed(self):
        # 12-30: 作者没有的角色截不到卡面, 模板角色里的莫宁(默认外观)也没截过: 头像画在卡上(底色和代码里的差一点、
        # 左上元素图标、右下疲劳牌子和金箭头都盖着), 1080p 下每个都得认准
        missing = [name for name in self.names if not list(CARD_FOLDER.glob(f'{name}__card.png'))]
        self.assertIn('Mornye', missing)
        spots = [(x, y) for y in (268, 522, 776) for x in CARD_COLUMNS]
        for start in range(0, len(missing), len(spots)):
            part = missing[start:start + len(spots)]
            frame = blank()
            for name, (x, y) in zip(part, spots):
                head = cv2.resize(read_bgra(HEAD_FOLDER / f'{name}.png'), (180, 180), interpolation=cv2.INTER_CUBIC)
                alpha = head[:, :, 3:].astype(np.float32) / 255
                back = np.linspace(38, 70, 180, dtype=np.float32)[:, None, None]  # 上暗下亮的卡底
                card = (head[:, :, :3] * alpha + back * (1 - alpha)).astype(np.uint8)
                cv2.circle(card, (26, 26), 24, (30, 30, 30), -1)
                card[132:] = card[132:] // 2
                card[90:134, 140:178] = (60, 200, 250)
                frame[y:y + 180, x:x + 180] = card
            shot = cv2.resize(frame, (1920, 1080), interpolation=cv2.INTER_AREA)
            for name, (x, y) in zip(part, spots):
                with self.subTest(name=name):
                    hit = identify_card_at(shot, x, y, self.names, self.library)
                    self.assertEqual(hit.name, name)
                    self.assertGreater(hit.score, 0.85)
                    self.assertGreater(hit.margin, 0.12)

    def test_face_floor(self):
        # 截的卡面连卡底一起截的, 比别人的卡也有 0.7 分: 低于 FACE_MIN_SCORE 当没比, 不顶成第二像、不吃掉差距
        rng = np.random.default_rng(7)
        region = rng.integers(0, 256, (60, 60, 3), dtype=np.uint8)
        crop = region[10:50, 10:50].astype(np.float32)
        mask = np.full((40, 40, 3), 255, np.uint8)

        def noisy(sigma):
            return np.clip(crop + rng.normal(0, sigma, crop.shape), 0, 255).astype(np.uint8)

        own, face = _Template(noisy(20), mask), _Template(noisy(75), mask, FACE_MIN_SCORE)
        for floor, names in ((-1.0, ['A', 'B']), (FACE_MIN_SCORE, ['A'])):
            library = SimpleNamespace(templates=lambda name, _size, _kind, floor=floor: {
                'A': [own], 'B': [face._replace(floor=floor)]}[name])
            ranked = _rank(region, ['A', 'B'], library, [40], 'card', 1.0)
            with self.subTest(floor=floor):
                self.assertEqual([name for _score, name, _size, _at in ranked], names)
                if len(ranked) > 1:
                    self.assertTrue(0.5 < ranked[1][0] < FACE_MIN_SCORE)  # 不设下限时卡面 0.7 上下, 顶成第二像

    def test_match_scale(self):
        # 认头像都缩成 2560 下的一半再比: 1080p 缩到 2/3(以前也缩一半, 头像只剩 67 像素), 1280 宽以下不放大
        self.assertEqual(match_scale(blank()), 0.5)
        self.assertAlmostEqual(match_scale(blank(1920)), 2 / 3)
        self.assertEqual(match_scale(blank(1280)), 1.0)
        self.assertEqual(match_scale(blank(1024)), 1.0)

    def test_skinned_card_needs_the_skin_head(self):
        frame = blank()
        paste_image(frame, read_bgra(VARIANT_FOLDER / 'Linnai__skin1.png'), 566, 522, 180)
        hit = find_card(frame, 'Linnai', self.names, self.library)
        self.assertIsNotNone(hit)
        self.assertEqual((round(hit.card_left), round(hit.card_top)), (566, 522))
        with tempfile.TemporaryDirectory() as empty:
            # 只有默认头像: 差别大的皮肤(今汐)认不出, 也不能认成别人
            plain = HeadLibrary(variant_folder=empty, card_folder=empty)
            frame = blank()
            paste_image(frame, read_bgra(VARIANT_FOLDER / 'Jinhsi__skin1.png'), 566, 522, 180)
            self.assertIsNone(find_card(frame, 'Jinhsi', plain.all_names(), plain))
            found = identify_card_at(frame, 566, 522, plain.all_names(), plain)
            self.assertLess(found.margin, CARD_MIN_MARGIN)

    def test_female_rover_preview(self):
        path = VARIANT_FOLDER / 'Rover__female.png'
        if not path.is_file():
            self.skipTest('没有女漂泊者头像')
        frame = blank(value=200)
        cx, cy = PREVIEW_CENTERS[0]
        paste_image(frame, read_bgra(path), cx - 72, cy - 72, 144)
        self.assertEqual(preview_names(read_preview(frame, self.names, self.library))[0], 'Rover')


class LearnedCardTest(unittest.TestCase):
    """素材里没有的新皮肤: 点卡认出来以后存下卡面, 下次 find_card 直接认; 预览不比学到的卡面。"""

    def setUp(self):
        if not HeadLibrary().has('Hsin'):
            self.skipTest('没有 assets/char_heads 头像素材')

    def new_skin(self, seed):
        noise = np.random.default_rng(seed).integers(0, 255, (180, 180), dtype=np.uint8)
        gray = cv2.GaussianBlur(noise, (0, 0), 4)
        return cv2.merge([gray, cv2.equalizeHist(gray), gray])

    def test_learn_then_find(self):
        skin = self.new_skin(3)
        frame = blank()
        frame[776:956, 354:534] = skin
        crop = card_crop(frame, card_at(frame, 354, 776))
        self.assertEqual(crop.shape, (128, 128, 3))
        with tempfile.TemporaryDirectory() as folder:
            library = HeadLibrary(learned_folder=folder)
            names = library.all_names()
            card_count = len(library.templates('Hsin', 90, 'card'))
            preview_count = len(library.templates('Hsin', 72, 'preview'))
            self.assertIsNone(find_card(frame, 'Hsin', names, library))
            self.assertTrue(library.learn('Hsin', crop))
            self.assertTrue((Path(folder) / 'Hsin__learned.png').is_file())
            self.assertEqual(len(library.templates('Hsin', 90, 'card')), card_count + 1)
            self.assertEqual(len(library.templates('Hsin', 72, 'preview')), preview_count)
            moved = blank()
            moved[522:702, 778:958] = skin  # 换个位置也认得
            hit = find_card(moved, 'Hsin', names, library)
            self.assertIsNotNone(hit)
            self.assertEqual((round(hit.card_left), round(hit.card_top)), (778, 522))
            # 新开一个库(下次启动)也读得到
            self.assertEqual(len(HeadLibrary(learned_folder=folder).templates('Hsin', 90, 'card')), card_count + 1)
            self.assertFalse(library.learn('NoSuchCharacter', crop))
        self.assertFalse(HeadLibrary().learn('Hsin', crop))  # 没给学卡面的文件夹就不存

    def test_crop_outside_frame(self):
        frame = blank()
        self.assertIsNone(card_crop(frame, Recognized('', 0, card_left=-10, card_top=500)))
        self.assertIsNone(card_crop(frame, Recognized('', 0, card_left=2500, card_top=500)))


class FindCardGridTest(unittest.TestCase):
    """峰的位置差 1 像素、只有在卡的准位置(list_cards 的网格)上比分才够的卡(12-09 实机: 穿皮肤的今汐)也认得出。"""

    def find(self, grid):
        def identify(frame, x, y, names, library, **kwargs):
            return Recognized('Jinhsi', 0.75 if y == 533 else 0.69, 'Camellya', 0.6, card_left=x, card_top=y)

        with mock.patch('src.coco.endgame.formation._coarse_peaks', return_value=[(0.7, 142, 532)]),                 mock.patch('src.coco.endgame.formation.list_cards', return_value=grid),                 mock.patch('src.coco.endgame.formation.is_selected_card', return_value=False),                 mock.patch('src.coco.endgame.formation.identify_card_at', side_effect=identify) as identify_mock:
            hit = find_card(blank(), 'Jinhsi', ['Jinhsi'], SimpleNamespace(has=lambda name: True),
                            insufficient=lambda *args: False)
        return hit, [call.args[2] for call in identify_mock.call_args_list]

    def test_grid_top_rescues_a_marginal_card(self):
        hit, tops = self.find([(142, 533), (354, 533), (142, 787)])
        self.assertEqual((hit.name, hit.card_top), ('Jinhsi', 533))
        self.assertEqual(tops, [532, 533])  # 别的列、离得远的行不比

    def test_without_grid_only_the_peak(self):
        hit, tops = self.find([])
        self.assertIsNone(hit)
        self.assertEqual(tops, [532])


class ListCardsTest(unittest.TestCase):
    TOPS = (268, 522, 776, 1030)

    def grid(self, tops=TOPS):
        frame = blank(value=120)  # 中灰: 既不算亮线也不算深灰条
        for top in tops:
            for column in CARD_COLUMNS:
                draw_card_frame(frame, column, top)
        return frame

    def test_rows_on_the_grid(self):
        frame = self.grid()
        # 干扰: 金框下沿那种亮线(下面不是深灰条)、不在行距网格上的一套亮线 + 深灰条
        cv2.rectangle(frame, (142, 522 + 236), (322, 522 + 239), (60, 205, 250), -1)
        draw_card_frame(frame, 354, 522 + 60, line_bgr=(250, 250, 250))
        cards = [(column, round(top)) for column, top in list_cards(frame)]
        self.assertEqual(cards, [(column, top) for top in self.TOPS for column in CARD_COLUMNS])

    def test_cut_off_rows_and_scaled_frame(self):
        frame = self.grid(tops=(230, 484, 738, 992))  # 第一行头像顶被列表边切掉了
        self.assertEqual(sorted({round(top) for _column, top in list_cards(frame)}), [484, 738, 992])
        small = cv2.resize(self.grid(), (1920, 1080), interpolation=cv2.INTER_AREA)
        cards = list_cards(small)
        self.assertEqual(len(cards), 16)
        for (column, top), (want_column, want_top) in zip(cards, [(c, t) for t in self.TOPS for c in CARD_COLUMNS]):
            self.assertEqual(column, want_column)
            self.assertAlmostEqual(top, want_top, delta=2)

    def test_nothing_on_other_pages(self):
        self.assertEqual(list_cards(blank()), [])


class UnknownCardsTest(unittest.TestCase):
    library = HeadLibrary()

    def setUp(self):
        if not self.library.has('Hsin'):
            self.skipTest('没有 assets/char_heads 头像素材')
        self.names = self.library.all_names()

    def noise_card(self, seed):
        noise = np.random.default_rng(seed).integers(0, 255, (180, 180), dtype=np.uint8)
        gray = cv2.GaussianBlur(noise, (0, 0), 4)
        return cv2.merge([gray, gray, gray])  # 不带颜色: 不会被当成疲劳不够的红字

    def test_only_unrecognized_free_cards(self):
        frame = blank(value=120)
        for column in CARD_COLUMNS:
            draw_card_frame(frame, column, 522)
        paste_head(frame, self.library, 'Hsin', 142, 522, 180)  # 认得出
        frame[522:702, 354:534] = self.noise_card(1)  # 认不出, 冷凝
        frame[522:702, 566:746] = self.noise_card(2)  # 认不出, 但在队里(金框)
        frame[522:702, 778:958] = self.noise_card(3)  # 认不出, 热熔
        cv2.circle(frame, (354 + 26, 522 + 26), 14, hue_bgr(ELEMENT_HUES[Elements.ICE]), -1)
        cv2.circle(frame, (778 + 26, 522 + 26), 14, hue_bgr(ELEMENT_HUES[Elements.FIRE]), -1)
        cv2.rectangle(frame, (566 - 6, 522 - 9), (566 - 4, 522 + 234), GOLD_BGR, -1)

        def where(cards):
            return sorted((round(card.card_left), round(card.card_top)) for card in cards)

        self.assertEqual(where(unknown_cards(frame, self.names, self.library)), [(354, 522), (778, 522)])
        ice = unknown_cards(frame, self.names, self.library, element=Elements.ICE)
        self.assertEqual(where(ice), [(354, 522)])
        self.assertEqual((ice[0].x, ice[0].y), card_click_point(frame, 354, 522))
        # 正在找的人: 这会儿分够了也要给出来(找的时候差一点没认出, 回到顶偏几个像素又认得了)
        hsin = unknown_cards(frame, self.names, self.library, target='Hsin')
        self.assertEqual(where(hsin), [(142, 522), (354, 522), (778, 522)])


class ListSignatureTest(unittest.TestCase):
    def test_same_and_moved(self):
        frame = blank()
        cv2.rectangle(frame, (200, 300), (400, 500), (200, 200, 200), -1)
        moved = np.roll(frame, 120, axis=0)
        self.assertTrue(same_list(list_signature(frame), list_signature(frame.copy())))
        self.assertFalse(same_list(list_signature(frame), list_signature(moved)))
        self.assertFalse(same_list(None, list_signature(frame)))


if __name__ == '__main__':
    unittest.main()


class ListScrollbarTest(unittest.TestCase):
    """角色编队页右边的滚动条(12-09 实机量的): 细线 x 996~1000, 滑块 x 995~1003; 点滑块下面往下翻 0.6 个滑块长。"""

    def frame(self, thumb=(450, 749), width=2560):
        frame = blank(value=60)
        cv2.rectangle(frame, (996, 269), (1000, 1196), (215, 215, 215), -1)  # 细线
        if thumb is not None:
            cv2.rectangle(frame, (995, thumb[0]), (1003, thumb[1]), (190, 190, 190), -1)
        if width != 2560:
            frame = cv2.resize(frame, (width, width * 9 // 16), interpolation=cv2.INTER_AREA)
        return frame

    def test_thumb(self):
        self.assertEqual(list_scrollbar(self.frame()), (450, 749))
        self.assertEqual(list_scrollbar(self.frame((269, 568))), (269, 568))
        self.assertIsNone(list_scrollbar(self.frame(None)))  # 只有细线、没有滑块
        self.assertIsNone(list_scrollbar(blank(value=60)))
        top, bottom = list_scrollbar(self.frame(width=1920))
        self.assertAlmostEqual(top, 450, delta=3)
        self.assertAlmostEqual(bottom, 749, delta=3)

    def test_page_down(self):
        self.assertAlmostEqual(scrollbar_page_down((269, 568)), 568 + 299 * 0.6)
        self.assertAlmostEqual(scrollbar_page_down((800, 1100)), 1196)  # 不超过轨道底
        self.assertIsNone(scrollbar_page_down((896, 1195)))  # 到底了
        self.assertIsNone(scrollbar_page_down(None))
        self.assertAlmostEqual(scrollbar_page_down((300, 310)), 330)  # 滑块很短也至少挪 20

    def test_other_position(self):
        # 滚动条在别处(深塔编队页: 细线 x 989~994、y 272~1239, 滑块 x 987~996)就传位置; 不传还是矩阵的
        frame = blank(value=35)
        cv2.rectangle(frame, (989, 272), (994, 1239), (226, 226, 226), -1)
        cv2.rectangle(frame, (987, 927), (996, 1239), (190, 190, 190), -1)
        self.assertEqual(list_scrollbar(frame, (987, 996), (272, 1239), (989, 994)), (927, 1239))
        self.assertEqual(list_scrollbar(frame, thumb_xs=(987, 996), span=(272, 1239), track_xs=(989, 994)),
                         (927, 1239))
        self.assertIsNone(list_scrollbar(frame))
        self.assertIsNone(scrollbar_page_down((927, 1239), (272, 1239)))  # 到底了
        self.assertAlmostEqual(scrollbar_page_down((896, 1195), span=(272, 1239)), 1239)  # 矩阵的轨道到底了, 这条还能翻


class BuffPageTest(unittest.TestCase):
    """增幅回路页(12-09 实机): 点中的卡边框亮白, 别的卡灰边框; 点中以后「确认」变白。"""

    def frame(self, pending=None, confirm_on=False, hover=None, width=2560):
        frame = blank(value=45)
        for index, left in enumerate(BUFF_CARD_LEFTS, start=1):
            right = min(left + BUFF_CARD_WIDTH, 2559)
            gray = 255 if index == pending else (168 if index == hover else 110)
            cv2.rectangle(frame, (left, 250), (right, 1160), (80, 80, 80), -1)
            cv2.rectangle(frame, (left, 250), (right, 1160), (gray, gray, gray), 6)
            cv2.rectangle(frame, (left + 20, 548), (right - 20, 606), (215, 215, 215), -1)  # 卡上的标题条
        x1, y1, x2, y2 = BUFF_CONFIRM_REF
        cv2.rectangle(frame, (x1, y1), (x2, y2), (237, 237, 237) if confirm_on else (43, 43, 43), -1)
        if width != 2560:
            frame = cv2.resize(frame, (width, width * 9 // 16), interpolation=cv2.INTER_AREA)
        return frame

    def test_pending_card(self):
        for index in (1, 2, 3, 4):
            self.assertEqual(buff_pending(self.frame(pending=index)), index)
            self.assertEqual(buff_pending(self.frame(pending=index, width=1920)), index)
        self.assertIsNone(buff_pending(self.frame()))
        self.assertIsNone(buff_pending(self.frame(hover=4)))  # 鼠标停着的那张亮一点, 不算点中
        self.assertIsNone(buff_pending(blank(value=45)))

    def test_tabs(self):
        """12-29(S3)增幅回路页多了「通常回路」「特殊回路」页签: 选着的底色亮; 没有页签的老版式 None。"""
        self.assertIsNone(buff_tab(self.frame()))
        for tab in (BUFF_TAB_NORMAL, BUFF_TAB_SPECIAL):
            frame = self.frame()
            for name, (x1, y1, x2, y2) in BUFF_TAB_SPOTS.items():
                cv2.rectangle(frame, (x1 - 10, y1 - 10), (x2 + 10, y2 + 10), (240,) * 3 if name == tab else (80,) * 3, -1)
            self.assertEqual(buff_tab(frame), tab)

    def test_confirm_button(self):
        self.assertTrue(buff_confirm_enabled(self.frame(pending=2, confirm_on=True)))
        self.assertFalse(buff_confirm_enabled(self.frame()))


class MatrixFormationTest(unittest.TestCase):
    """终焉矩阵: 编队页三个圆圈、增幅回路方块、角色卡上的疲劳牌子(红「⚡0」= 用光)。"""
    library = HeadLibrary()

    def setUp(self):
        if not self.library.has('Hsin') or not self.library.has('Lily'):
            self.skipTest('没有 assets/char_heads 头像素材')
        self.names = self.library.all_names()

    def fatigue_mark(self, frame, column, top, hue):
        """疲劳牌子那块画一截有颜色的字(红 = 用光, 黄 = 闪电)。"""
        x1, y1, _x2, _y2 = MATRIX_FATIGUE_BOX
        cv2.rectangle(frame, (column + x1 + 30, top + y1 + 15), (column + x1 + 52, top + y1 + 40), hue_bgr(hue), -1)

    def test_exhausted_card(self):
        frame = blank(value=120)
        self.assertFalse(card_exhausted(frame, 354, 522))
        self.fatigue_mark(frame, 354, 522, 0)
        self.assertTrue(card_exhausted(frame, 354, 522))
        self.fatigue_mark(frame, 566, 522, 26)  # 黄的: 还有疲劳
        self.assertFalse(card_exhausted(frame, 566, 522))
        self.assertEqual(fatigue_box(354, 522), (354 + 112, 522 + 128, 354 + 186, 522 + 180))

    def test_tower_fatigue(self):
        """深塔卡上「⚡10 ❯ ⚡6」(12-17 实机, 这层扣 4 点): 左右各读两遍的原文。"""
        cases = [
            (['10', '110'], ['16', '16'], 10), (['+10', '10'], ['46', '16'], 10), (['y1ō', '110'], ['46', '16'], 10),
            (['10', ''], ['46', 'F6'], 10), (['', '17'], ['43', '13'], 7), (['7', '47'], ['13', '3'], 7),
            (['4', '24'], ['10', '40'], 4), (['94', '4'], ['40', '10'], 4), (['44', '14'], ['10', '10'], 4),
            (['', ''], ['2', '42'], 2), (['-', ''], ['72', '\\2'], 2),  # 记录里的人只写一个数
            (['', ''], ['', ''], None), ([], [], None),
        ]
        for lefts, rights, left in cases:
            with self.subTest(lefts=lefts, rights=rights):
                self.assertEqual(parse_tower_fatigue(lefts, rights, 4), left)
        self.assertEqual(parse_tower_fatigue(['1'], ['0'], 1), 1)  # 扣 1 点的层
        # 左边没读出来但中间有箭头: 写的是两个数(菲比 1080p 实读), 别当成只剩 5
        self.assertEqual(parse_tower_fatigue(['', ''], ['45', '$F5r'], 5, arrow=True), 10)
        self.assertEqual(parse_tower_fatigue(['', ''], ['45', '$F5r'], 5), 5)
        boxes = tower_fatigue_boxes(354, 522)
        self.assertEqual(boxes[0], tuple(value + (354, 522)[index % 2]
                                         for index, value in enumerate(TOWER_FATIGUE_BOXES[0])))
        self.assertLess(boxes[0][2], boxes[1][0])

    def test_tower_fatigue_arrow(self):
        """两个数中间的白箭头: 三种分辨率都认得; 没箭头、盖着暗带的白头发、黄字都不算。"""
        x1, y1, x2, y2 = TOWER_ARROW_BOX
        for width in (2560, 1920, 1280):
            with self.subTest(width=width):
                k = width / 2560
                frame = blank(width, 60)
                self.assertFalse(tower_fatigue_arrow(frame, 354, 522))
                frame[int((522 + y1) * k):int((522 + y2) * k), int((354 + x1) * k):int((354 + x2) * k)] = (170, 175, 180)
                self.assertFalse(tower_fatigue_arrow(frame, 354, 522))
                points = np.array([(110, 140), (122, 154), (110, 168)], np.float32) + (354, 522)
                cv2.polylines(frame, [np.int32(points * k)], False, (255, 255, 255), max(1, round(5 * k)))
                self.assertTrue(tower_fatigue_arrow(frame, 354, 522))
        self.assertFalse(tower_fatigue_arrow(blank(), 354, 1440))  # 出了画面

    def test_parse_fatigue_and_ocr_image(self):
        self.assertEqual([parse_fatigue(text) for text in ('42', '⚡1', '12', '40', '', None)], [2, 1, 2, 0, None, None])
        image = np.zeros((52, 74, 3), np.uint8)
        self.assertEqual(fatigue_ocr_image(image).shape, (52 * 3 + 60, 74 * 3 + 60, 3))
        # 读不出时的兜底: 只留黄字, 白底黑字
        image[10:40, 40:50] = hue_bgr(26, 200, 240)
        image[2:4, 60:62] = hue_bgr(26, 200, 240)  # 头发沾的一个小黄点: 去掉(留着 OCR 会整块读不出)
        mask = fatigue_mask_image(image)
        self.assertEqual(mask.shape, (52 * 3 + 60, 74 * 3 + 60, 3))
        self.assertEqual(int(mask[30 + 25 * 3, 30 + 45 * 3, 0]), 0)  # 字
        self.assertEqual(int(mask[30 + 3 * 3, 30 + 61 * 3, 0]), 255)  # 黄点去掉了
        self.assertEqual(int(mask[30 + 5 * 3, 30 + 5 * 3, 0]), 255)  # 底
        self.assertEqual(int(mask[5, 5, 0]), 255)  # 补的边

    def test_fatigue_readers(self):
        # 1080p 的疲劳牌子先放到 2560 下的大小再读(直接读 159 张卡漏 4 张); 2560 和 4K 原样
        self.assertEqual(fatigue_readers(1), (fatigue_ocr_image, fatigue_mask_image))
        self.assertEqual(fatigue_readers(1.5), (fatigue_ocr_image, fatigue_mask_image))
        small = np.zeros((39, 56, 3), np.uint8)
        self.assertEqual([reader(small).shape for reader in fatigue_readers(0.75)], [(52 * 3 + 60, 75 * 3 + 60, 3)] * 2)

    def test_level_and_list_tabs(self):
        # 卡底下等级: 放大了读多半是「Lv.90」, 偶尔丢字(12-09 实机 OCR 出来的样子)
        texts = ('Lv.90', 'Lv.90|', '_V.90', 'V40', '90', 'Lv.1', 'LV.60', 'Lv.9O', '', None, 'Lv.', '900', 'abc')
        self.assertEqual([parse_level(text) for text in texts],
                         [90, 90, 90, 40, 90, 1, 60, 90, None, None, None, None, None])
        x1, y1, x2, y2 = MATRIX_LEVEL_BOX
        self.assertEqual(level_box(566, 533), (566 + x1, 533 + y1, 566 + x2, 533 + y2))
        # 页签: 选着的那个底色亮(实测 207), 别的暗(44); 中间的字躲开量。全暗 / 全亮(不在角色编队页)认不出
        for tab in (TAB_OWN, TAB_PRESET, TAB_TEMPLATE):
            frame = blank(value=44)
            cx, cy = LIST_TAB_CENTERS[tab]
            cv2.rectangle(frame, (cx - 130, cy - 26), (cx + 130, cy + 26), (207, 207, 207), -1)
            cv2.putText(frame, 'TAB', (cx - 40, cy + 12), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (60, 60, 60), 3)
            self.assertEqual(list_tab(frame), tab)
            self.assertEqual(list_tab(cv2.resize(frame, (1920, 1080), interpolation=cv2.INTER_AREA)), tab)
        self.assertIsNone(list_tab(blank(value=44)))
        self.assertIsNone(list_tab(blank(value=210)))

    def test_team_circles(self):
        frame = blank(value=210)  # 编队页那一条是浅色底
        (x1, y1), (x2, y2), (x3, y3) = TEAM_CIRCLES
        paste_head(frame, self.library, 'Hsin', x1 - 90, y1 - 90, 180)
        blocks = np.kron(np.random.default_rng(5).integers(0, 255, (18, 18)), np.ones((8, 8))).astype(np.uint8)
        frame[y2 - 72:y2 + 72, x2 - 72:x2 + 72] = cv2.merge([blocks, blocks, blocks])  # 有人, 素材里没有
        cv2.line(frame, (x3 - 20, y3), (x3 + 20, y3), (90, 90, 90), 4)  # 空圆圈中间的「+」
        cv2.line(frame, (x3, y3 - 20), (x3, y3 + 20), (90, 90, 90), 4)
        self.assertEqual([circle_filled(frame, center) for center in TEAM_CIRCLES], [True, True, False])
        self.assertEqual(read_team_circles(frame, self.names, self.library), ('Hsin', UNKNOWN_MEMBER, None))
        small = cv2.resize(frame, (1920, 1080), interpolation=cv2.INTER_AREA)
        self.assertEqual(read_team_circles(small, self.names, self.library), ('Hsin', UNKNOWN_MEMBER, None))

    def test_aid_list_first_row(self):
        """选献祭的列表没有页签, 高出 92: 第一行照编队的范围看不到(12-30 实机漏了洛可可), 照 AID_LIST 认得到。"""
        frame = blank()
        paste_head(frame, self.library, 'Roccia', CARD_COLUMNS[3], 185, 180)
        self.assertIsNone(find_card(frame, 'Roccia', self.names, self.library))
        hit = find_card(frame, 'Roccia', self.names, self.library, layout=AID_LIST)
        self.assertEqual(hit.card_left, CARD_COLUMNS[3])
        self.assertAlmostEqual(hit.card_top, 185, delta=2)
        frame[177:1197, 997:1001] = 226  # 细线
        frame[177:716, 994:1004] = 190  # 滑块在顶上
        self.assertEqual(list_scrollbar(frame, span=AID_SCROLLBAR_SPAN), (177, 715))

    def test_aid_circles(self):
        """特殊回路页: 献祭的三个圆圈照编队页的认法, 选满「确认」才从灰变白。"""
        frame = blank(value=210)
        for (x, y), name in zip(AID_CIRCLES, ('Roccia', 'Xiangliyao', 'Rebecca')):
            cv2.circle(frame, (x, y), 76, TEAM_CIRCLE_BACK, -1)  # 头像透明的地方露出圆圈的深底色
            paste_head(frame, self.library, name, x - 84, y - 84, 168)
        self.assertEqual(read_team_circles(frame, self.names, self.library, AID_CIRCLES),
                         ('Roccia', 'Xiangliyao', 'Rebecca'))
        x1, y1, x2, y2 = AID_CONFIRM_REF
        frame[y1:y2, x1:x2] = 26
        self.assertFalse(buff_confirm_enabled(frame, AID_CONFIRM_REF))
        frame[y1:y2, x1:x2] = 254
        self.assertTrue(buff_confirm_enabled(frame, AID_CONFIRM_REF))
        x1, y1, x2, y2 = BUFF_SLOT_BOX
        for color, aid in (((140, 140, 141), False), ((84, 77, 64), False), ((138, 137, 189), True)):  # 普通 / 空 / 算力支援
            frame[y1:y2, x1:x2] = color
            self.assertEqual(aid_in_slot(frame), aid)

    def test_team_circle_off_centre(self):
        """圆圈里的头像比 12-14 量的大、还会偏(12-29 莉莉偏左 14 像素): 照样认对; 皮肤、补的圆头像(白芷)也认。"""
        frame = blank(value=210)
        (x1, y1), (x2, y2), (x3, y3) = TEAM_CIRCLES
        for center in TEAM_CIRCLES:
            cv2.circle(frame, center, 76, TEAM_CIRCLE_BACK, -1)  # 头像透明的地方露出圆圈的深底色
        paste_head(frame, self.library, 'Lily', x1 - 84 - 14, y1 - 84, 168)
        paste_head(frame, self.library, 'Suoming', x2 - 90 + 8, y2 - 90 + 6, 180)
        circle = read_bgra(HEAD_FOLDER / 'circles' / 'Baizhi.png')
        if circle.shape[2] == 3:
            circle = cv2.cvtColor(circle, cv2.COLOR_BGR2BGRA)
        paste_image(frame, circle, x3 - 80, y3 - 80, 160)
        want = 'Lily', 'Suoming', 'Baizhi'
        self.assertEqual(read_team_circles(frame, self.names, self.library), want)
        small = cv2.resize(frame, (1920, 1080), interpolation=cv2.INTER_AREA)
        self.assertEqual(read_team_circles(small, self.names, self.library), want)

    def test_card_boosted(self):
        """疲劳牌子上面的金箭头 = 这期共鸣者强化有他; 整片金发(12-29 维里奈)不算。"""
        gold = (60, 200, 250)
        frame = blank(value=60)
        x1, y1, x2, y2 = BOOST_ARROW_BOX
        for column, shape in ((142, True), (354, False)):
            if shape:
                points = np.array(BOOST_ARROW_SHAPE, np.int32) + (column + x1, 522 + y1)
                cv2.fillPoly(frame, [points], gold)
            else:
                cv2.rectangle(frame, (column + x1, 522 + y1), (column + x2, 522 + y2), gold, -1)
        small = cv2.resize(frame, (1920, 1080), interpolation=cv2.INTER_AREA)
        for image, k in ((frame, 1), (small, 0.75)):
            self.assertEqual([card_boosted(image, column * k, 522 * k) for column in (142, 354, 566)], [True, False, False])

    def test_buff_slot(self):
        frame = blank()
        x1, y1, x2, y2 = BUFF_SLOT_BOX
        cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
        cv2.line(frame, (cx - 25, cy), (cx + 25, cy), (230, 230, 230), 5)  # 空方块: 只有「+」
        cv2.line(frame, (cx, cy - 25), (cx, cy + 25), (230, 230, 230), 5)
        self.assertFalse(buff_slot_filled(frame))
        cv2.rectangle(frame, (x1 + 10, y1 + 10), (x1 + 35, y1 + 35), (230, 230, 230), -1)  # 选了增幅: 有图标
        self.assertTrue(buff_slot_filled(frame))

    def test_scan_cards(self):
        frame = blank(value=120)
        for column in CARD_COLUMNS[:3]:
            draw_card_frame(frame, column, 522)
        paste_head(frame, self.library, 'Hsin', 142, 522, 180)
        paste_head(frame, self.library, 'Lily', 354, 522, 180)
        self.fatigue_mark(frame, 354, 522, 0)  # 莉莉疲劳用光
        noise = cv2.GaussianBlur(np.random.default_rng(7).integers(0, 255, (180, 180), dtype=np.uint8), (0, 0), 4)
        frame[522:702, 566:746] = cv2.merge([noise, noise, noise])  # 认不出
        cards = scan_cards(frame, self.names, self.library)
        got = [(round(card.card_left), card.name, card.selected, card.insufficient) for card in cards]
        self.assertEqual(got, [(142, 'Hsin', False, False), (354, 'Lily', False, True), (566, '', False, False)])
