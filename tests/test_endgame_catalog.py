"""自动打本的轴目录: 从工坊说明里读类别/号位/命座、校正表、本地和工坊同一份代码并成一条。

在 coco-ww 根目录跑:  python\\python.exe -X utf8 -m unittest tests.test_endgame_catalog
"""
import os
import sys
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.char.BaseChar import Elements  # noqa: E402
from src.char.CustomCharLoader import get_english_char_name  # noqa: E402
from src.coco.endgame import axis_catalog as catalog  # noqa: E402
from src.coco.endgame.axis_catalog import (  # noqa: E402
    KIND_ADVANCED, KIND_FARM, KIND_NORMAL, KIND_WHEELCHAIR, MODE_MATRIX, MODE_TOWER, SOURCE_LOCAL, SOURCE_WORKSHOP,
    AxisEntry, merge_local_into_workshop, parse_chain_requirements, parse_kind, parse_modes, parse_opener,
    parse_char_modes, parse_positions, parse_rover_form, workshop_entries,
)
from src.coco.endgame.characters import class_from_display, match_member  # noqa: E402


def code(members, name='Pack', author='楽山', version='1.0.0', description='某某轮椅轴\n样本：61心', filename=None,
         timestamp=1):
    return {
        'members': [get_english_char_name(member) for member in members],
        'name': name, 'author': author, 'version': version, 'description': description,
        'filename': filename or f'{name}_{author}_{version}.zip', 'timestamp': timestamp,
    }


class CharacterNamesTest(unittest.TestCase):
    def test_display_names_map_back_to_classes(self):
        for class_name in ('Linnai', 'Douling', 'YangYangSp', 'ShoreKeeper', 'Hsin'):
            with self.subTest(class_name=class_name):
                self.assertEqual(class_from_display(get_english_char_name(class_name)), class_name)
        self.assertIsNone(class_from_display('NotACharacter'))

    def test_match_member_prefers_longest_alias_then_short_name(self):
        members = ('Chisa', 'Suisui', 'YangYangSp')
        self.assertEqual(match_member('秧秧·玄翎开局', members), 'YangYangSp')
        self.assertEqual(match_member('千', members), 'Chisa')
        self.assertEqual(match_member('锁瞑', ('Hsin', 'ShoreKeeper', 'Suoming')), 'Suoming')
        # 两个人都能叫「露」: 只在队里只有一个时认
        self.assertEqual(match_member('露', ('Lucy', 'Rebecca', 'ShoreKeeper')), 'Lucy')
        self.assertIsNone(match_member('没这个人', members))


class TitleTest(unittest.TestCase):
    def test_header_line_is_not_a_title(self):
        def entry(description, name='Pack'):
            return AxisEntry(members=('Hsin', 'Lily', 'Suoming'), source=SOURCE_WORKSHOP, kind=KIND_WHEELCHAIR,
                             name=name, description=description)

        self.assertEqual(entry('心锁莉轮椅轴\n样本：61心').title, '心锁莉轮椅轴')
        self.assertEqual(entry('【使用说明】\n心锁莉日常轴\n1. 样本').title, '心锁莉日常轴')
        listed = '【使用说明】\n1. 角色共鸣链最低适配：赞01菲00即可'
        self.assertEqual(entry(listed, 'Phoebe_Rover_Zani - 4终夜3终夜循环').title, '4终夜3终夜循环')
        self.assertEqual(entry(listed, 'Buling_Hsin_Rover').title, '(说明没写标题)')
        self.assertEqual(entry('', 'Buling_Hsin_Rover').title, 'Buling_Hsin_Rover')
        # 一行里有好几个【】的不是抬头
        self.assertEqual(entry('【中容错战斗】【矩阵】坎特蕾拉一号位开').title, '【中容错战斗】【矩阵】坎特蕾拉一号位开')


class ParseKindTest(unittest.TestCase):
    def test_wheelchair_and_advanced_from_title(self):
        self.assertEqual(parse_kind('Hsin_Lily_Suoming', '心锁莉轮椅轴\n样本：61心'), KIND_WHEELCHAIR)
        self.assertEqual(parse_kind('x', '爱琳莫5R2椰果轴 （0链爱适用）'), KIND_ADVANCED)
        # 标题两样都有: 作者叫它「进阶轮椅轴」, 还是轮椅
        self.assertEqual(parse_kind('x', '爱琳莫进阶轮椅轴优化版'), KIND_WHEELCHAIR)

    def test_title_beats_later_mentions_in_first_line(self):
        self.assertEqual(parse_kind('x', '心锁莉（心/锁暝/莉莉）同奏 5R 进阶轴，持宏：心。可换回 1.0.3 轮椅版'),
                         KIND_ADVANCED)

    def test_not_coconut_is_not_advanced(self):
        self.assertEqual(parse_kind('x', '非椰果只打4R保下限脚本（基于楽山原版爱达千17s启动微调）'), KIND_NORMAL)

    def test_farm_axes(self):
        self.assertEqual(parse_kind('x', '【满链4C速刷】【副本一炮穿怪】高链爱弥斯队。'), KIND_FARM)
        self.assertEqual(parse_kind('x', '绯雪单人刷声骸（参考视频：绯雪6居合单人轮椅轴速通）'), KIND_FARM)
        # 写了深塔/矩阵的不算刷图
        self.assertNotEqual(parse_kind('x', '速刷4C，也能打深塔'), KIND_FARM)

    def test_wheelchair_on_second_line_counts_update_notes_do_not(self):
        self.assertEqual(parse_kind('x', '心锁守轴\n高容错, 适合矩阵'), KIND_WHEELCHAIR)
        description = '心锁守轴\n样本：61心\n共效：心125\n位置：一号位守岸人\n轮椅版见 2.0.0'
        self.assertEqual(parse_kind('x', description), KIND_NORMAL)

    def test_modes(self):
        self.assertEqual(parse_modes('场景：【矩阵/深塔】'), frozenset({MODE_TOWER, MODE_MATRIX}))
        self.assertEqual(parse_modes('日常刷图'), frozenset())


class ParsePositionsTest(unittest.TestCase):
    def test_full_positions(self):
        members = ('Hsin', 'ShoreKeeper', 'Suoming')
        self.assertEqual(parse_positions('位置：一号位守岸人 二号位锁瞑 三号位心', members),
                         ('ShoreKeeper', 'Suoming', 'Hsin'))
        self.assertEqual(parse_positions('1. 一号位：心，最低适配 0 链', members), ('Hsin',))

    def test_name_before_slot_short_names_and_alternatives(self):
        self.assertEqual(parse_positions('坎特蕾拉一号位开，开局放E', ('Cantarella', 'Galbrena', 'Phrolova')),
                         ('Cantarella',))
        self.assertEqual(parse_positions('一号位千 二号位达', ('Aemeath', 'Chisa', 'Denia')), ('Chisa', 'Denia'))
        self.assertEqual(parse_positions('一号位 守岸人/心', ('Hsin', 'ShoreKeeper', 'Suoming')), ('ShoreKeeper',))

    def test_opener_phrases(self):
        self.assertEqual(parse_opener('3. 一号位 / 首发角色：\n   菲比。', ('Phoebe', 'Rover', 'Zani')), 'Phoebe')
        self.assertEqual(parse_opener('编队位置随意；从奥古斯塔开打（启动轴第一下是日的 R）',
                                      ('Augusta', 'Iuno', 'ShoreKeeper')), 'Augusta')
        self.assertEqual(parse_opener('绯洛维25s4居合标准轴，开局需要切到维里奈', ('Hiyuki', 'Lucilla', 'Verina')),
                         'Verina')
        self.assertEqual(parse_opener('3、最好秧秧开局，莫特斐和穗穗开局都会先切回秧秧再开跑',
                                      ('Mortefi', 'Suisui', 'YangYangSp')), 'YangYangSp')
        self.assertEqual(parse_opener('启动轴：弗洛洛 → 卜灵 → 坎特蕾拉', ('Cantarella', 'Douling', 'Phrolova')),
                         'Phrolova')

    def test_loop_start_is_not_opener(self):
        self.assertIsNone(parse_opener('循环轴每圈从守岸人变奏入场开始', ('Lucy', 'Rebecca', 'ShoreKeeper')))


class ParseChainTest(unittest.TestCase):
    def test_hard_requirements(self):
        self.assertEqual(parse_chain_requirements('绯洛穗4R22居（需2链绯雪）', ('Hiyuki', 'Lucilla', 'Suisui'))[0],
                         {'Hiyuki': 2})
        self.assertEqual(parse_chain_requirements('爱琳莫5R2（1链及以上爱弥斯限定）', ('Aemeath', 'Linnai', 'Mornye'))[0],
                         {'Aemeath': 1})
        self.assertEqual(parse_chain_requirements('卡夏5R10下轴（2链卡限定）', ('Cartethyia', 'Ciaccona', 'Youhu'))[0],
                         {'Cartethyia': 2})
        self.assertEqual(parse_chain_requirements('尤诺必须6链', ('Iuno', 'Linnai', 'Verina'))[0], {'Iuno': 6})
        self.assertEqual(parse_chain_requirements('1.刚需2弗2维5奇幻', ('Baizhi', 'Phrolova', 'Verina'))[0],
                         {'Phrolova': 2, 'Verina': 2})

    def test_minimum_line_is_hard_and_zero_chains_drop(self):
        hard, _soft = parse_chain_requirements('最低共鸣链适配：01心、21雷主、60卜灵', ('Douling', 'Hsin', 'Rover'))
        self.assertEqual(hard, {'Rover': 2, 'Douling': 6})

    def test_samples_are_soft_and_big_numbers_are_not_chains(self):
        _hard, soft = parse_chain_requirements('心锁莉轮椅轴\n样本：61心 01锁 00莉', ('Hsin', 'Lily', 'Suoming'))
        self.assertEqual(soft, {'Hsin': 6})
        _hard, soft = parse_chain_requirements('4R首4居循环3居合稳定轮椅轴，2链绯雪130，3链穗穗260，2链洛',
                                               ('Hiyuki', 'Lucilla', 'Suisui'))
        self.assertEqual(soft, {'Hiyuki': 2, 'Suisui': 3, 'Lucilla': 2})
        self.assertEqual(parse_chain_requirements('样本：71心', ('Hsin', 'Lily', 'Suoming')), ({}, {}))


class WorkshopEntriesTest(unittest.TestCase):
    def test_entry_from_index(self):
        description = ('心锁莉轮椅轴\n样本：61心 01锁 00莉\n共效：心125 锁130 莉莉260\n'
                       '位置：一号位莉莉 二号位锁瞑 三号位心\n场景：【矩阵/深塔】')
        [entry] = workshop_entries([code(('Hsin', 'Lily', 'Suoming'), name='Hsin_Lily_Suoming', version='1.0.3',
                                         description=description)], overrides={})
        self.assertEqual(entry.members, ('Hsin', 'Lily', 'Suoming'))
        self.assertEqual(entry.source, SOURCE_WORKSHOP)
        self.assertEqual(entry.kind, KIND_WHEELCHAIR)
        self.assertEqual(entry.positions, ('Lily', 'Suoming', 'Hsin'))
        self.assertEqual(entry.modes, frozenset({MODE_TOWER, MODE_MATRIX}))
        self.assertEqual(entry.chain_samples, {'Hsin': 6})
        self.assertEqual(entry.chain_reqs, {})

    def test_unknown_members_are_skipped(self):
        bad = code(('Hsin', 'Lily', 'Suoming'))
        bad['members'] = ['Hsin', 'Lily', 'Nobody']
        self.assertEqual(workshop_entries([bad, 'not a dict'], overrides={}), [])

    def test_overrides_by_filename(self):
        raw = code(('Hsin', 'Lily', 'Suoming'), description='心锁莉轴', filename='x.zip')
        overrides = {'x.zip': {'kind': 'wheelchair', 'positions': ['Suoming', 'Nobody'], 'chain_reqs': {'Hsin': 2},
                               'modes': ['tower'], 'note': '备注'}}
        [entry] = workshop_entries([raw], overrides=overrides)
        self.assertEqual(entry.kind, KIND_WHEELCHAIR)
        self.assertEqual(entry.positions, ('Suoming',))
        self.assertEqual(entry.chain_reqs, {'Hsin': 2})
        self.assertEqual(entry.modes, frozenset({MODE_TOWER}))
        self.assertEqual(entry.note, '备注')
        [skipped] = workshop_entries([raw], overrides={'x.zip': {'skip': True}})
        self.assertEqual(skipped.kind, KIND_FARM)

    def test_shipped_overrides_parse(self):
        overrides = catalog.load_overrides()
        self.assertIn('Aemeath_Lynae_Mornye_楽山_3.1.0.zip', overrides)
        for filename, override in overrides.items():
            with self.subTest(filename=filename):
                self.assertTrue(filename.endswith('.zip'))
                self.assertIsInstance(override, dict)


class RoverFormTest(unittest.TestCase):
    """漂泊者四种形态: 从名字/说明里读出这条轴用的是哪个形态。"""

    def test_form_words(self):
        cases = [
            ('卡夏风双下落4R2轴', '样本：31卡01夏61风主（血誓盟约）', ('Cartethyia', 'Ciaccona', 'Rover'), Elements.WIND),
            ('Phoebe_Rover_Zani', '菲比一号位开，赞菲光3终夜, 光主最低效率不明', ('Phoebe', 'Rover', 'Zani'),
             Elements.SPECTRO),
            ('Buling_Hsin_Rover', '最低共鸣链适配：01心、21雷主（带千古）', ('Douling', 'Hsin', 'Rover'),
             Elements.ELECTRIC),
            ('暗主速切', '湮灭漂泊者当主C', ('Rover', 'Sanhua', 'Verina'), Elements.HAVOC),
        ]
        for name, description, members, form in cases:
            with self.subTest(name=name):
                self.assertEqual(parse_rover_form(name, description, members), form)

    def test_first_mention_wins_and_teammates_are_the_fallback(self):
        members = ('Hsin', 'Rover', 'Suisui')
        self.assertEqual(parse_rover_form('心雷穗', '雷主带镜影, 也可以换风主试试', members), Elements.ELECTRIC)
        self.assertEqual(parse_rover_form('心雷穗轮椅轴', '样本：61心21雷', members), Elements.ELECTRIC)  # 按心猜
        self.assertIsNone(parse_rover_form('随便', '没写', ('Rover', 'Sanhua', 'Verina')))
        self.assertIsNone(parse_rover_form('风主', '风主', ('Hsin', 'Lily', 'Suoming')))  # 队里没漂泊者

    def test_entries_carry_the_form(self):
        [entry] = workshop_entries([code(('Cartethyia', 'Ciaccona', 'Rover'), name='卡夏风',
                                         description='卡夏风轮椅轴\n样本：61风主')], overrides={})
        self.assertEqual(entry.rover_form, Elements.WIND)
        native = {item.team_key: item for item in catalog.native_entries()}
        self.assertEqual(native['Hsin__Rover__Suisui'].rover_form, Elements.ELECTRIC)
        self.assertEqual(native['Cartethyia__Ciaccona__Rover'].rover_form, Elements.WIND)

    def test_override_sets_the_form(self):
        raw = code(('Rover', 'Sanhua', 'Verina'), description='漂泊者队', filename='r.zip')
        [entry] = workshop_entries([raw], overrides={'r.zip': {'rover_form': '暗主'}})
        self.assertEqual(entry.rover_form, Elements.HAVOC)
        [entry] = workshop_entries([raw], overrides={'r.zip': {'rover_form': 'ELECTRIC'}})
        self.assertEqual(entry.rover_form, Elements.ELECTRIC)

    def test_short_names_for_each_form(self):
        members = ('Cartethyia', 'Ciaccona', 'Rover')
        self.assertEqual(parse_positions('一号位卡 二号位夏 三号位风', members), ('Cartethyia', 'Ciaccona', 'Rover'))
        self.assertEqual(parse_opener('最好光主开局', ('Phoebe', 'Rover', 'Zani')), 'Rover')


class CharModesTest(unittest.TestCase):
    """双模态角色(心: 同奏/电磁, 爱弥斯: 聚爆/震谐): 从名字/说明里读出这条轴要哪个模态, 没写的不切。"""

    def test_first_mode_word_wins(self):
        self.assertEqual(parse_char_modes('心卜穗轮椅轴', '电磁心一号位, 不要用同奏', ('Douling', 'Hsin', 'Suisui')),
                         {'Hsin': '电磁'})
        self.assertEqual(parse_char_modes('心锁莉', '同奏 5R 进阶轴', ('Hsin', 'Lily', 'Suoming')), {'Hsin': '同奏'})
        self.assertEqual(parse_char_modes('爱琳莫', '震谐爱弥斯', ('Aemeath', 'Linnai', 'Mornye')), {'Aemeath': '震谐'})

    def test_unwritten_or_single_mode_members_are_left_out(self):
        self.assertEqual(parse_char_modes('心锁守轮椅轴', '样本：61心', ('Hsin', 'ShoreKeeper', 'Suoming')), {})
        self.assertEqual(parse_char_modes('散华队', '电磁 同奏 都写了也没双模态的人', ('Sanhua', 'Suoming', 'Verina')), {})

    def test_entries_and_overrides(self):
        raw = code(('Douling', 'Hsin', 'Suisui'), name='心卜穗', description='心卜穗轮椅轴\n电磁心', filename='m.zip')
        [entry] = workshop_entries([raw], overrides={})
        self.assertEqual(entry.char_modes, {'Hsin': '电磁'})
        [entry] = workshop_entries([raw], overrides={'m.zip': {'char_modes': {'Hsin': '同奏', 'Suisui': '电磁'}}})
        self.assertEqual(entry.char_modes, {'Hsin': '同奏'})  # 穗穗没有两种模态, 写了也不认
        [entry] = workshop_entries([raw], overrides={'m.zip': {'char_modes': {'Hsin': '乱写'}}})
        self.assertEqual(entry.char_modes, {})


class StandardLineupTest(unittest.TestCase):
    """标准队(主流阵容)表: 按队伍认, 不分先后; 有漂泊者的看形态(按队友认), 形态没认出时只看人。"""

    def test_table_parses_and_registered(self):
        from src.char.CharFactory import char_dict
        registered = {info['cls'].__name__ for info in char_dict.values()}
        for text in catalog.STANDARD_LINEUPS:
            with self.subTest(team=text):
                members = text.split(',')
                self.assertEqual(len(set(members)), 3)
                self.assertTrue(set(members) <= registered, members)
        teams = [frozenset(text.split(',')) for text in catalog.STANDARD_LINEUPS]
        self.assertEqual(len(teams), len(set(teams)))  # 没有重复的

    def test_lookup(self):
        self.assertTrue(catalog.is_standard_lineup(('Suoming', 'Hsin', 'Lily')))  # 顺序无所谓
        self.assertTrue(catalog.is_standard_lineup(('Hiyuki', 'Lucilla', 'Suisui')))
        self.assertFalse(catalog.is_standard_lineup(('Chixia', 'Hiyuki', 'Youhu')))  # 内置标准队, 但是替代队
        self.assertFalse(catalog.is_standard_lineup(('Hsin', 'Suoming', 'Verina')))
        self.assertTrue(catalog.is_standard_lineup(('Qingxiao', 'Mornye', 'Denia')))  # 3.8 的新主C
        self.assertTrue(catalog.is_standard_lineup(('Changli', 'Jinhsi', 'Verina')))  # 网上 3.8 没列, 用户说算
        self.assertTrue(catalog.is_standard_lineup(('Zani', 'Phoebe', 'Rover'), Elements.SPECTRO))
        kaxia =('Cartethyia', 'Ciaccona', 'Rover')
        self.assertTrue(catalog.is_standard_lineup(kaxia, Elements.WIND))
        self.assertFalse(catalog.is_standard_lineup(kaxia, Elements.SPECTRO))
        self.assertTrue(catalog.is_standard_lineup(kaxia))  # 形态没认出: 只看人


class MergeLocalTest(unittest.TestCase):
    def test_local_package_name_matches_exported_one(self):
        members = ('Douling', 'Hsin', 'Suisui')
        [workshop] = workshop_entries([code(members, name='Buling_Hsin_Suisui', version='1.2.0',
                                            description='心卜穗轮椅轴\n位置：一号位穗穗 二号位卜灵 三号位心')],
                                      overrides={})
        local = AxisEntry(members=members, source=SOURCE_LOCAL, kind=KIND_NORMAL, name='Buling, Hsin, Suisui',
                          author='楽山', version='1.2.0', description='心卜穗（心/卜灵/穗穗）25 秒轮椅轴',
                          local_folder='configs/custom_teams/Douling__Hsin__Suisui', is_live=True)
        other = AxisEntry(members=members, source=SOURCE_LOCAL, kind=KIND_NORMAL, name='Buling, Hsin, Suisui',
                          author='楽山', version='0.9.0', local_folder='somewhere')
        merged = merge_local_into_workshop([workshop], [local, other])
        self.assertEqual(len(merged), 2)
        self.assertEqual(merged[0].source, SOURCE_WORKSHOP)
        self.assertEqual(merged[0].local_folder, local.local_folder)
        self.assertTrue(merged[0].is_live)
        # 工坊说明比本地那份规整, 号位按工坊的
        self.assertEqual(merged[0].positions, ('Suisui', 'Douling', 'Hsin'))
        self.assertIs(merged[1], other)


if __name__ == '__main__':
    unittest.main()
