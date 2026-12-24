"""绯洛穗三个人的大招时机:
- 洛瑟菈(src/char/Lucilla.py): 大招图标真亮着才按 R(特效飘过图标的几个白点不算), 没放出来不当放了;
- 穗穗(src/char/Suisui.py): 普攻把三段回路打满了才放大招(放完人在天上, 没满的话还得落地补普攻);
- 绯雪(src/char/Hiyuki.py): 按住 R 放归刃时怪死了抛脱战, R 要松开; 没放出来的话进度留着;
  蓄力和 6 秒收刀演出期间不判脱战, 等 HUD 回来才算放完。

在 coco-ww 根目录跑:  python\\python.exe -X utf8 tests\\test_support_liberation.py
"""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.coco.characters import hiyuki as hiyuki_module  # noqa: E402
from src.coco.characters import lucilla as lucilla_module  # noqa: E402
from src.coco.characters import suisui as suisui_module  # noqa: E402
from src.char.BaseChar import CharType  # noqa: E402
from src.coco.characters.hiyuki import Hiyuki  # noqa: E402
from src.coco.characters.lucilla import Lucilla  # noqa: E402
from src.coco.characters.suisui import Suisui  # noqa: E402

FRAME = 1 / 60
LIT = 0.17  # 大招图标亮着的白色占比(2K)
LIT_1080 = 0.13
DIGITS = 0.045  # 冷却数字
NOISE = 0.004  # 特效飘过


class Clock:
    def __init__(self):
        self.t = 1000.0

    def time(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds


class FakeTask:
    """假任务: 图标亮度、HUD 在不在、CD 都是「开局后几秒」的函数, 记下发了什么键。"""

    def __init__(self, clock, lib=lambda t: 0, hud=lambda t: True, cd=lambda t: 0):
        self.clock, self.t0 = clock, clock.t
        self.lib, self.hud, self.cd = lib, hud, cd
        self.use_liberation = True
        self.in_liberation = False
        self.events = []

    def now(self):
        return self.clock.t - self.t0

    def next_frame(self):
        self.clock.t += FRAME

    def in_team(self):
        return self.hud(self.now()), 0, 3

    def get_cd(self, name, index=None):
        return self.cd(self.now()) if name == 'liberation' else 0

    def has_cd(self, name, index=None):
        return self.get_cd(name, index) > 0.2

    def available(self, name, check_color=True, check_cd=True):
        lit = self.lib(self.now()) > 0 if check_color else True
        return lit and not (check_cd and self.has_cd(name))

    def wait_until(self, condition, time_out=0, post_action=None, **kwargs):
        end = self.clock.t + time_out
        while self.clock.t < end:
            if result := condition():
                return result
            if post_action:
                post_action()
            self.next_frame()

    def stop_after_fight(self):
        pass

    def raise_not_in_combat(self, message):
        raise RuntimeError(message)

    def send_key_down(self, key):
        self.events.append((self.now(), 'down'))

    def send_key_up(self, key):
        self.events.append((self.now(), 'up'))


def fake_time(test, module, clock):
    patcher = patch.object(module, 'time', SimpleNamespace(time=clock.time, sleep=clock.sleep))
    patcher.start()
    test.addCleanup(patcher.stop)


class LucillaCastTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        fake_time(self, lucilla_module, self.clock)

    def lucilla(self, **kwargs):
        task = FakeTask(self.clock, **kwargs)
        char = Lucilla(task, 0, char_type=CharType.SUB_DPS)
        char.is_current_char = True
        char.current_liberation = lambda: task.lib(task.now())
        char.presses = []
        char.send_liberation_key = lambda *a, **k: char.presses.append(task.now())
        char.sleep = lambda seconds, *a, **k: self.clock.sleep(seconds)
        char.record_liberation_use = lambda: char.presses.append('放出来了')
        char.add_freeze_duration = lambda *a, **k: None
        char.echo_available = lambda: False
        char.held = []
        char.hold_until_dsl = lambda: char.held.append(task.now())
        char.switch_next_char = lambda *a, **k: char.held.append('切人')
        return char, task

    def test_icon_threshold(self):
        for value, want in ((0, False), (NOISE, False), (LIT, True), (LIT_1080, True)):
            char, task = self.lucilla(lib=lambda t, v=value: v)
            self.assertEqual(bool(char.liberation_available()), want, value)
            self.assertEqual(char.energy_full(), want, value)

    def test_cooldown_digits(self):
        # 转冷却: 放不了, 但相片算满了(短 CD 直接切人, 别空攒)
        char, task = self.lucilla(lib=lambda t: DIGITS, cd=lambda t: 3)
        self.assertFalse(char.liberation_available())
        self.assertTrue(char.energy_full())

    def test_off_field_uses_recorded_cd(self):
        # 不在场时技能栏是别人的, 不看图标
        char, task = self.lucilla(lib=lambda t: 0)
        char.is_current_char = False
        self.assertTrue(char.liberation_available())

    def turned_off(self, lib, resonance):
        """关了放大招, 从上场走到切人, 返回她做了什么。"""
        char, task = self.lucilla(lib=lambda t: lib)
        task.use_liberation = False
        done = []
        char.click_echo = lambda *a, **k: done.append('声骸')
        char.resonance_available = lambda *a, **k: resonance
        char.focus_shot = lambda: done.append('追光')
        char.focus_a3 = lambda: done.append('普攻')
        char.switch_next_char = lambda *a, **k: done.append('切人')
        char.field_time = task.now
        char.do_perform()
        self.assertEqual(char.presses, [])  # 没按过 R
        return done

    def test_liberation_turned_off_still_fights(self):
        # 801698b 只拦住了放大招那一步, 后面「能量满了放不出就切人」又把她送走, 上场 0.9 秒就走
        for lib in (LIT, 0):
            self.assertEqual(self.turned_off(lib, True), ['声骸', '追光', '切人'], lib)
            self.assertEqual(self.turned_off(lib, False), ['声骸', '普攻', '切人'], lib)

    def test_cast(self):
        # 图标亮着按 R, 0.05 秒后 HUD 消失进演出: 记放出、等演出完、按住普攻打追忆、切人
        char, task = self.lucilla(lib=lambda t: LIT if t < 0.05 else 0, hud=lambda t: t < 0.05 or t > 4.5)
        self.assertTrue(char.try_liberation())
        self.assertEqual(char.presses, [0.0, '放出来了'])
        self.assertEqual(char.held[-1], '切人')
        self.assertGreater(char.held[0], 4.5)
        self.assertFalse(task.in_liberation)

    def test_icon_lit_but_not_cast_keeps_charging(self):
        # 图标闪了一下(读数够高), 按了 R 没放出来: 不记放出、不按住普攻、不切人, 0.6 秒左右就回去接着攒
        char, task = self.lucilla(lib=lambda t: LIT if t < 0.05 else 0)
        self.assertFalse(char.try_liberation())
        self.assertEqual(char.presses, [0.0])
        self.assertEqual(char.held, [])
        self.assertLess(task.now(), 0.1 + char.R_CONFIRM + 3 * FRAME)

    def test_hud_flicker_is_not_a_cast(self):
        # HUD 被特效挡了一帧不算放出来
        char, task = self.lucilla(lib=lambda t: LIT if t < 0.05 else 0, hud=lambda t: not 0.1 <= t < 0.1 + FRAME / 2)
        self.assertFalse(char.try_liberation())
        self.assertNotIn('放出来了', char.presses)

    def test_never_cast_does_not_hang(self):
        # 图标一直亮却怎么也放不出来: 按到 R_PRESS_CAP 就算了, 有限时间内返回
        char, task = self.lucilla(lib=lambda t: LIT)
        self.assertFalse(char.try_liberation())
        self.assertLess(task.now(), char.R_PRESS_CAP + char.R_CONFIRM + 0.2)

    def test_waits_for_impression_after_focus_shot(self):
        # 12-22 那局: 追光松手后 0.05 秒图标上飘过一点白(0.004), 0.55 秒才真亮。真亮了才按 R, 马上就按
        lib = lambda t: NOISE if 2.05 <= t < 2.07 else LIT if 2.55 <= t < 2.65 else 0
        char, task = self.lucilla(lib=lib, hud=lambda t: t < 2.62 or t > 7)
        char.field_time = task.now
        char.click_echo = lambda *a, **k: None
        char.resonance_available = lambda: True
        char.hold_key = lambda key, seconds: self.clock.sleep(seconds)
        char.record_resonance_use = lambda: None
        char.get_resonance_key = lambda: 'e'
        char.INTRO_SETTLE = 0.0
        char.has_intro = True
        self.assertTrue(char.perform_combat())
        self.assertGreaterEqual(char.presses[0], 2.55)
        self.assertLess(char.presses[0], 2.55 + 3 * FRAME)
        self.assertIn('放出来了', char.presses)


class SuisuiForteTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        fake_time(self, suisui_module, self.clock)

    def suisui(self, forte2=lambda t: False, forte3=lambda t: False, e1=False, has_intro=False):
        task = SimpleNamespace(next_frame=lambda: self.clock.sleep(FRAME), in_liberation=False)
        char = Suisui(task, 0, char_type=CharType.SUB_DPS)
        t0 = self.clock.t
        now = lambda: self.clock.t - t0
        char.now = now
        char.calls = []
        char.has_intro = has_intro
        char.time_elapsed_accounting_for_freeze = lambda start, *a, **k: self.clock.t - start
        char.cycle_start = lambda: None
        char.cycle_sleep = lambda seconds=0.1: self.clock.sleep(seconds)

        def click(*args, after_sleep=0, **kwargs):
            char.calls.append('A')
            self.clock.sleep(after_sleep)

        def liberation(*args, **kwargs):
            char.calls.append(('R', round(now(), 2)))
            return True

        char.click = click
        char.click_liberation = liberation
        char.heavy_attack = lambda *a, **k: char.calls.append('重击')
        char.click_resonance = lambda *a, **k: char.calls.append('E')
        char.click_echo = lambda *a, **k: char.calls.append('声骸')
        char.try_e = lambda: char.calls.append('E1') or e1
        char.forte2_available = lambda: forte2(now())
        char.forte3_available = lambda: forte3(now())
        char.is_con_full = lambda: True
        return char

    def test_waits_for_third_segment(self):
        # 第二段 1 秒亮、第三段 3 秒才满: 一直 A 到第三段满才放大招, 以前第二段亮后点 7 下就放
        char = self.suisui(forte2=lambda t: t >= 1, forte3=lambda t: t >= 3)
        char.perform_forte3_rotation()
        casts = [c for c in char.calls if isinstance(c, tuple)]
        self.assertEqual(len(casts), 1)
        self.assertGreaterEqual(casts[0][1], 3)
        self.assertLess(casts[0][1], 3.2)
        # 声骸在开大招前放; 放完大招回路还满着、协奏满了: 不用再补普攻
        self.assertEqual(char.calls[-2:], ['声骸', casts[0]])

    def test_no_e_once_second_segment_lit(self):
        # 第二段亮了就不再按 E(按了会直接切人, 白攒), 之前照旧
        char = self.suisui(forte2=lambda t: t >= 0.35, forte3=lambda t: t >= 1)
        char.perform_forte3_rotation()
        self.assertEqual(char.calls.count('E1'), 4)

    def test_e1_switches_right_away(self):
        char = self.suisui(e1=True)
        char.perform_forte3_rotation()
        self.assertEqual(char.calls, ['E1'])

    def test_third_segment_never_fills(self):
        # 一直没满(读不到): 到 FORTE_TIMEOUT 就走, 不放大招
        char = self.suisui(forte2=lambda t: t >= 1)
        char.perform_forte3_rotation()
        self.assertFalse([c for c in char.calls if isinstance(c, tuple)])
        self.assertLess(char.now(), char.FORTE_TIMEOUT + 0.2)


class HiyukiHoldLiberationTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        fake_time(self, hiyuki_module, self.clock)

    def hiyuki(self, **kwargs):
        task = FakeTask(self.clock, **kwargs)
        char = Hiyuki(task, 0, char_name='char_hiyuki')
        char.is_current_char = True
        char.sleep = lambda seconds, *a, **k: self.clock.sleep(seconds)
        char.get_liberation_key = lambda: 'r'
        char.add_freeze_duration = lambda *a, **k: None
        char.lib2_count = 3
        char.lib2_heavy_at = self.clock.t
        return char, task

    def test_cast_clears_progress(self):
        char, task = self.hiyuki(lib=lambda t: 0.26, hud=lambda t: t < 1.0 or t > 2)
        self.assertTrue(char.hold_liberation())
        self.assertEqual((char.lib2_count, char.lib2_heavy_at), (0, 0))
        self.assertEqual(task.events[-1][1], 'up')

    def test_not_cast_keeps_progress(self):
        char, task = self.hiyuki(lib=lambda t: 0.26)
        char.hold_liberation()
        self.assertEqual(char.lib2_count, 3)
        self.assertTrue(char.lib2_heavy_at)

    def test_key_released_when_combat_ends(self):
        char, task = self.hiyuki(lib=lambda t: 0.26)

        def sleep(seconds, *args, **kwargs):
            if task.events:
                raise RuntimeError('not in combat')
            self.clock.sleep(seconds)

        char.sleep = sleep
        with self.assertRaises(RuntimeError):
            char.hold_liberation()
        self.assertEqual([kind for _, kind in task.events], ['down', 'up'])
        self.assertEqual(char.lib2_count, 3)
        self.assertFalse(task.in_liberation)

    def test_no_combat_check_until_animation_ends(self):
        # 实机: 按住 3.8 秒 HUD 灭, 收刀演出 6 秒。HUD 灭的那一刻和整段演出里都不能去找怪, 演完马上交回去
        char, task = self.hiyuki(lib=lambda t: 0.26, hud=lambda t: t < 3.8 or t > 9.8)
        checked = []

        def sleep(seconds, *args, **kwargs):
            self.clock.sleep(seconds)
            if not task.in_liberation:
                checked.append(task.now())

        char.sleep = sleep
        task.next_frame = lambda: sleep(FRAME)
        self.assertTrue(char.hold_liberation())
        self.assertEqual(checked, [])
        self.assertAlmostEqual(task.now(), 9.8, delta=0.1)
        self.assertFalse(task.in_liberation)
        self.assertEqual(char.lib2_count, 0)

    def test_combat_checked_again_when_not_cast(self):
        # 按了 6 秒还没放出来: 照常判脱战, 怪死光了不干按着
        char, task = self.hiyuki(lib=lambda t: 0.26)
        checked = []

        def sleep(seconds, *args, **kwargs):
            self.clock.sleep(seconds)
            if not task.in_liberation:
                checked.append(task.now())

        char.sleep = sleep
        char.hold_liberation()
        self.assertAlmostEqual(checked[0], char.HOLD_LIB_NO_CHECK, delta=0.15)

    def test_result_page_after_kill(self):
        # 怪死完出结算, HUD 不回来: 等过演出就按脱战交回去, 不卡住
        char, task = self.hiyuki(lib=lambda t: 0.26, hud=lambda t: t < 2)
        with self.assertRaises(RuntimeError):
            char.hold_liberation()
        self.assertAlmostEqual(task.now(), 2 + char.LIB2_ANIMATION_CAP, delta=0.2)
        self.assertFalse(task.in_liberation)
        self.assertEqual(char.lib2_count, 0)


if __name__ == '__main__':
    unittest.main()
