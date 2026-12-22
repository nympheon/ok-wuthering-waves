"""深塔、矩阵、海墟自动打的时候锁怪(不起游戏、不起界面): 开打前先锁、打的时候丢了就补、不按 esc。

在 coco-ww 根目录跑:  python\\python.exe -X utf8 -m unittest tests.test_abyss_lock
"""
import os
import sys
import time
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.coco.team_refresh import TeamChangedException
from src.combat.CombatCheck import CombatCheck  # noqa: E402
from src.task import BaseCombatTask as module  # noqa: E402
from src.task.BaseCombatTask import BaseCombatTask  # noqa: E402
from src.task.BaseWWTask import BaseWWTask  # noqa: E402
from src.coco.endgame.TowerTask import TowerTask  # noqa: E402
from src.coco.endgame.WastesTask import WastesTask  # noqa: E402


class FakeTask(BaseCombatTask):
    """不走 __init__(那要执行器和截图)。locked_after: 点第几下中键以后才锁得上(None = 一直锁不上)。"""

    def __init__(self, clock, locked=False, locked_after=1, hud=True, timer=100.0, skip=False, **config):
        self.__dict__.update(
            clock=clock, locked=locked, locked_after=locked_after, hud=hud, timer=timer, clicks=[], frames=0, logs=[],
            config=config, _relock_at=0.0, _in_liberation=False, _abyss_combat_active=True,
            _abyss_force_combat_until=0.0, scene=SimpleNamespace(set_in_combat=lambda: True),
            char=SimpleNamespace(skip_combat_check=lambda: skip))

    def has_target(self, double_check=False):
        return self.locked

    def in_team(self):
        return self.hud, 0, 3

    def get_current_char(self, raise_exception=False):
        return self.char

    def get_abyss_remaining_time(self, force=False):
        return self.timer

    def middle_click(self, *_args, **_kwargs):
        self.clicks.append(round(self.clock.now, 2))
        if self.locked_after is not None and len(self.clicks) >= self.locked_after:
            self.locked = True

    def log_info(self, message, notify=False):
        self.logs.append(message)


class AbyssLockTest(unittest.TestCase):
    def setUp(self):
        self.clock = SimpleNamespace(now=100.0)
        patches = [mock.patch.object(module.time, 'monotonic', lambda: self.clock.now),
                   mock.patch.object(CombatCheck, 'next_frame', self.tick, create=True)]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def tick(self, *_args):
        self.clock.now += 0.05

    def task(self, **kwargs):
        return FakeTask(self.clock, **kwargs)

    def test_relocks_while_the_timer_runs(self):
        """计时在走: 没锁到怪点一下中键接着打(隔 RELOCK_INTERVAL 再点), 锁着就不点(再点会取消锁定)。"""
        for force in (False, True):  # 刚开打那 5 秒不看计时, 也要补
            with self.subTest(force=force):
                task = self.task(locked_after=None)
                if force:
                    task._abyss_force_combat_until = self.clock.now + 5
                start = self.clock.now
                for _ in range(20):
                    self.assertTrue(task.do_check_in_combat(False))
                    self.clock.now += 0.1
                self.assertEqual(len(task.clicks), 4, task.clicks)  # 2 秒里 4 下
                self.assertEqual(task.clicks[0], round(start, 2))
                task.locked = True
                self.clock.now += 5
                self.assertTrue(task.do_check_in_combat(False))
                self.assertEqual(len(task.clicks), 4)

    def test_no_click_when_it_cannot_lock(self):
        """放大招、队伍 HUD 不在、角色这会儿锁不了怪、用户关了自动锁定: 不点。"""
        cases = [dict(skip=True), {'Auto Target': False}]
        for kwargs in cases:
            with self.subTest(kwargs=kwargs):
                task = self.task(**kwargs)
                self.assertTrue(task.do_check_in_combat(False))
                self.assertEqual(task.clicks, [])
        task = self.task()
        task._in_liberation = True
        task.keep_target_locked()
        self.assertEqual(task.clicks, [])
        task = self.task(hud=False)
        task.keep_target_locked()
        self.assertEqual(task.clicks, [])

    def test_first_lock(self):
        """开打前先锁怪: 锁上马上返回; 怪刚刷出来锁不上就隔 FIRST_LOCK_INTERVAL 再点; 一直锁不上等 1 秒照样开打。"""
        task = self.task()
        start = self.clock.now
        self.assertTrue(task.lock_first_target())
        self.assertEqual(len(task.clicks), 1)
        self.assertLess(self.clock.now - start, 0.2)
        task = self.task(locked_after=3)
        start = self.clock.now
        self.assertTrue(task.lock_first_target())
        self.assertEqual(len(task.clicks), 3)
        self.assertLess(self.clock.now - start, 2 * module.FIRST_LOCK_INTERVAL + 0.2)
        task = self.task(locked_after=None)
        start = self.clock.now
        self.assertFalse(task.lock_first_target())
        self.assertAlmostEqual(self.clock.now - start, module.FIRST_LOCK_TIME_OUT, delta=0.1)
        self.assertIn('没锁上', task.logs[-1])
        task = self.task(locked=True)  # 本来就锁着: 不点(再点会取消锁定)
        self.assertTrue(task.lock_first_target())
        self.assertEqual(task.clicks, [])

    def test_never_presses_esc_in_the_abyss(self):
        """放大的框里才认到锁定图标时, 平时会按两下 esc 去修; 深塔里 esc 是暂停菜单, 不按。"""
        for abyss in (False, True):
            with self.subTest(abyss=abyss):
                keys, looked = [], []

                def match(*_args, **_kwargs):  # 前三个平时的框都没有, 第四个(放大的)才有
                    looked.append(1)
                    return SimpleNamespace(name='has_target') if len(looked) % 4 == 0 else None

                box = SimpleNamespace(scale=lambda *args: None)
                task = SimpleNamespace(
                    get_target_names=lambda: ('has_target', 'no_target'), is_browser=lambda: False,
                    get_box_by_name=lambda name: box, find_best_match_in_box=match, esc_count=0,
                    allow_target_box_short_combat_check=lambda: False, _abyss_combat_active=abyss,
                    send_key=lambda key, after_sleep=0: keys.append(key), sleep=lambda seconds: None)
                task.has_target = lambda double_check=False: CombatCheck.has_target(task, double_check)
                self.assertEqual(bool(CombatCheck.has_target(task)), abyss)
                self.assertEqual(keys, [] if abyss else ['esc', 'esc'])

    def macro_task(self, cls=TowerTask, hud_seen=5.0, hud=False, over=True, skip=True, active=True, lib=False):
        """宏正在按键的任务; hud_seen: 几秒前见过队伍 HUD; lib: 在等大招演完。看一次结算页记一个 '看', 按一下记键名,
        等一下记 '等'。task.hud 改了就是队伍 HUD 换了样子。"""
        task = object.__new__(cls)
        task.__dict__.update(
            calls=[], hud=hud, skip_combat_check=skip, _abyss_combat_active=active, _over_looked=0.0, _in_liberation=lib,
            team_hud=(time.time() - hud_seen, 0.0, 0.0), in_team=lambda: (task.hud, 0, 3),
            _executor=SimpleNamespace(next_frame=lambda: task.calls.append('截图')))
        if cls is TowerTask:
            task.fight_over = lambda: task.calls.append('看') or over
        task.raise_not_in_combat = mock.Mock(side_effect=AssertionError('结算页上不等复活框'))

        def reset_to_false(reason=''):  # 跟真的一样: 宏和深境的标记都清掉
            task.calls.append('脱战')
            task.__dict__.update(skip_combat_check=False, _abyss_combat_active=False, _in_liberation=False)
            return False

        task.reset_to_false = reset_to_false
        patches = [mock.patch.object(BaseWWTask, name, lambda task, key='左键', **_kwargs: task.calls.append(key),
                                     create=True) for name in ('click', 'send_key')]
        patches.append(mock.patch.object(BaseWWTask, 'sleep', lambda task, timeout: task.calls.append('等')))
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        return task

    def test_macro_stops_on_the_result_page(self):
        """宏在结算页上再按一下就停: 换一张新图, 队伍 HUD 不在、结算页出来了, 按脱战抛出去, 这一下不发。
        不走 raise_not_in_combat(那里先等 2 秒复活框), 记下这一局见过结算页。"""
        for press in (lambda task: task.click(), lambda task: task.send_key('e')):
            task = self.macro_task()
            with self.assertRaises(module.NotInCombatException):
                press(task)
            self.assertEqual(task.calls, ['截图', '看', '脱战'])
            self.assertTrue(task._result_seen)

    def test_stops_at_once_after_the_result_page(self):
        """12-17 绯洛穗: 绯雪的离场接住了脱战, 转去按数字键直接切人, 在结算页上又耗了 8 秒(先干等 4 秒大招演完, 再按 3.5 秒)。
        见过结算页以后, 不管宏和深境的标记还在不在, 再按键、再等都直接停, 也不用再截图看一遍; 队伍 HUD 又出来了(刚才看错)就照常。"""
        task = self.macro_task()
        with self.assertRaises(module.NotInCombatException):
            task.send_key('e')
        task.calls.clear()
        for act in (lambda: task.sleep(0.1), lambda: task.send_key('1'), lambda: task.click()):
            with self.assertRaises(module.NotInCombatException):
                act()
        self.assertEqual(task.calls, [])
        task.hud = True
        task.sleep(0.1)
        task.send_key('1')
        self.assertEqual(task.calls, ['等', '1'])
        self.assertFalse(task._result_seen)

    def test_new_fight_forgets_the_result_page(self):
        task = self.macro_task(hud_seen=0.5)
        task.scene = SimpleNamespace(set_in_combat=lambda: True)
        task._result_seen = True
        task.force_abyss_combat()
        task.send_key('e')
        self.assertEqual(task.calls, ['e'])

    def test_liberation_wait_looks_for_the_result_page(self):
        """12-17 爱琳莫: 大招打死了 Boss, 框架等大招演完要等满 7 秒(BaseChar.click_liberation), 结算页早就出来了。
        等大招的时候(没在跑宏)也看结算页, 规矩跟宏一样: HUD 不在 2 秒以上, 一秒最多看一次。"""
        task = self.macro_task(skip=False, lib=True)
        with self.assertRaises(module.NotInCombatException):
            task.stop_after_fight()
        self.assertEqual(task.calls, ['截图', '看', '脱战'])
        task = self.macro_task(skip=False, lib=True, hud_seen=1.0)
        task.stop_after_fight()
        self.assertEqual(task.calls, [])

    def test_liberation_loops_ask_on_every_frame(self):
        """等大招演完的三个循环(BaseChar、珂莱塔、长离)每一帧都问一次 stop_after_fight, 抛出来就不再等。"""
        import inspect
        from src.char.BaseChar import BaseChar
        from src.char.Carlotta import Carlotta
        from src.char.Changli import Changli
        for method in (BaseChar.click_liberation, Carlotta.click_liberation, Changli.liberation_and_heavy):
            with self.subTest(method=method.__qualname__):
                source = inspect.getsource(method)
                loop = source[source.index('while not self.task.in_team()[0]:'):source.index('duration = time.time() - start')]
                self.assertLess(loop.index('self.task.stop_after_fight()'), loop.index('self.task.next_frame()'))

    def ending_task(self, cls=TowerTask, hud=False, seen=False):
        """打完收尾(combat_end)的任务: 场上角色收尾记 '收尾', 每个角色清状态记 '清'。"""
        task = object.__new__(cls)
        calls = []
        char = SimpleNamespace(on_combat_end=lambda chars: calls.append('收尾'), reset_state=lambda: calls.append('清'))
        task.__dict__.update(chars=[char, char, None], in_team=lambda: (hud, 0, 3),
                             get_current_char=lambda raise_exception=False: char)
        if seen:
            task._result_seen = True
        if cls is TowerTask:
            task.fight_over = lambda: True
        return task, calls

    def test_no_switching_on_the_result_page(self):
        """12-17 爱琳莫: 打完以后爱弥斯收尾要切人, 在结算页上切不了, 干等 6 秒才读结算。自动打本已经在结算页上
        (见过结算页, 或者队伍 HUD 不在了)就不切, 角色状态照样清; 别的任务、HUD 还在的照旧切。"""
        for kwargs, expected in ((dict(hud=False), ['清', '清']), (dict(hud=True, seen=True), ['清', '清']),
                                 (dict(hud=True), ['收尾', '清', '清']),
                                 (dict(cls=BaseCombatTask, hud=False), ['收尾', '清', '清'])):
            with self.subTest(kwargs=kwargs):
                task, calls = self.ending_task(**kwargs)
                task.combat_end()
                self.assertEqual(calls, expected)
                self.assertFalse(task._result_seen)

    def test_macro_goes_on_while_fighting(self):
        task = self.macro_task(over=False)  # 大招演出: HUD 不在, 也没有结算页; 一秒最多看一次
        for _ in range(3):
            task.send_key('e')
        self.assertEqual(task.calls, ['截图', '看', 'e', 'e', 'e'])
        for kwargs in (dict(hud_seen=0.5), dict(hud=True), dict(skip=False), dict(active=False), dict(cls=BaseCombatTask)):
            with self.subTest(kwargs=kwargs):  # 刚见过 HUD、HUD 在、没跑宏、没在深境打、不是自动打本: 不看结算页
                task = self.macro_task(**kwargs)
                task.send_key('e')
                task.click()
                self.assertEqual([call for call in task.calls if call != '截图'], ['e', '左键'])

    def test_tower_locks_before_fighting(self):
        """深塔开打的顺序: 按 F(看开起来了)、等够「F 之后等待」(从开起来的那一下 F 算)、锁怪、出招。"""
        calls = []
        task = SimpleNamespace(
            reset_combat_state=lambda reason: None, wait_until=lambda *args, **kwargs: True, find_start_marker=None,
            walk_to_box=lambda *args, **kwargs: True, find_f_with_text=None, load_chars=lambda: True, chars=[],
            log_info=lambda message: None, send_key=calls.append, force_abyss_combat=lambda: calls.append('开战'),
            lock_first_target=lambda: calls.append('锁怪'), combat_loop=lambda: calls.append('打'),
            wait_result=lambda: '成功', in_team=lambda: (True, 0, 3), reset_fallen=lambda: None,
            press_start=lambda: calls.append('f') or 100.0)
        with mock.patch('src.coco.endgame.TowerTask.note_program_f_press',
                        side_effect=lambda task, now=None: calls.append('等怪' if now == 100.0 else now)):
            self.assertEqual(TowerTask.fight_once(task, SimpleNamespace(label='深境之塔 1 层')), '成功')
        self.assertEqual(calls, ['f', '等怪', '开战', '锁怪', '打'])

    def test_tower_puts_the_opener_on_field(self):
        """再次挑战以后站场的是上一把最后在场的人(用户 12-20 说的): 按 F 以前先按「1」切回 1 号位(轴的起手)。"""
        calls, field = [], [2]

        def send_key(key):
            calls.append(key)
            if key == '1':
                field[0] = 0

        task = SimpleNamespace(
            reset_combat_state=lambda reason: None, wait_until=lambda *args, **kwargs: True, find_start_marker=None,
            walk_to_box=lambda *args, **kwargs: True, find_f_with_text=None, load_chars=lambda: True, chars=[],
            log_info=lambda message: None, send_key=send_key, force_abyss_combat=lambda: calls.append('开战'),
            lock_first_target=lambda: calls.append('锁怪'), combat_loop=lambda: calls.append('打'),
            wait_result=lambda: '成功', in_team=lambda: (True, field[0], 3), sleep=lambda seconds: None,
            reset_fallen=lambda: None, press_start=lambda: send_key('f') or 100.0)
        with mock.patch('src.coco.endgame.TowerTask.note_program_f_press', side_effect=lambda task, now=None: calls.append('等怪')):
            self.assertEqual(TowerTask.fight_once(task, SimpleNamespace(label='深境之塔 1 层')), '成功')
        self.assertEqual(calls, ['1', 'f', '等怪', '开战', '锁怪', '打'])

    def test_wastes_locks_again_for_the_second_half(self):
        """海墟过图换下半的队: 记成重新开打, 先锁怪再出招。"""
        calls = []
        fights = iter([TeamChangedException('换队'), None])

        def perform():
            calls.append('打')
            error = next(fights)
            if error is not None:
                raise error

        checks = iter([True, True, False])
        task = SimpleNamespace(
            in_combat=lambda: next(checks, False), get_current_char=lambda: SimpleNamespace(perform=perform),
            log_info=lambda message: None, lock_first_target=lambda: calls.append('锁怪'), in_team=lambda: (False, 0, 3),
            reset_combat_state=lambda reason: None, load_chars=lambda: True, force_abyss_combat=lambda: None,
            combat_end=lambda: calls.append('完'), reset_fallen=lambda: calls.append('重置倒地'))
        with mock.patch('src.coco.endgame.WastesTask.note_program_f_press',
                        side_effect=lambda task, pressed: calls.append('等怪' if pressed else '记成开打')):
            WastesTask.combat_loop(task)
        self.assertEqual(calls, ['打', '重置倒地', '记成开打', '锁怪', '打', '完'])


if __name__ == '__main__':
    unittest.main()
