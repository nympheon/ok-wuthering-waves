"""内置绯雪的原地居合(src/char/Hiyuki.py): 闪避进架势 -> 居合 -> 认到出刀马上跳, 跳后砸回地面
(E 好了接落华; 没好就出刀那下左键按着跳, 空中变下落攻击)。闪避前人在空中(E 图标是落华样式)就等落地, 飘着就砸下来。
归刃(二段大招)的进度跟着预求身走: 枯霜放过就先放归刃, 换人、这波怪打完都不清。

假时钟 + 按时间排好的图标状态, 不开游戏。图标时刻都从这一刀的闪避(或测试开始)算起。
E 图标空中/地面的判读另拿跑轴记录截的图标小图测(tests/images/hiyuki_eair, 720p 原样)。
在 coco-ww 根目录跑:  python\\python.exe -X utf8 -m unittest tests.test_hiyuki_iai
"""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.coco.characters import hiyuki as hiyuki_module  # noqa: E402
from src.coco.characters.hiyuki import Hiyuki  # noqa: E402

FRAME = 1 / 60
EAIR_IMAGES = ROOT / 'tests' / 'images' / 'hiyuki_eair'


class Clock:
    def __init__(self):
        self.t = 1000.0

    def time(self):
        return self.t

    def sleep(self, sec):
        if sec and sec > 0:
            self.t += sec


class FakeTask:
    def __init__(self, clock, cape=lambda t: False, left=lambda t: False, e_ready=lambda t: False,
                 locked=lambda t: True, air=lambda t: None, lit=None):
        self.clock = clock
        self.t0 = clock.t
        self.icons = {'hiyuki_right': cape, 'hiyuki_left': left}
        self.e_ready = e_ready
        self.locked = locked
        self.air = air  # E 图标: 'A' 空中 / 'G' 地面 / None 读不出来
        self.lit = lit or e_ready  # E 图标亮着(还有次数)
        self.events = []
        self.key_config = {'Jump Key': 'space', 'Resonance Key': 'e', 'Liberation Key': 'r', 'Echo Key': 'q'}
        self.skip_combat_check = False
        self.use_liberation = True

    def now(self):
        return self.clock.t - self.t0

    def log(self, what):
        self.events.append((round(self.now(), 3), what))

    def next_frame(self):
        self.clock.t += FRAME

    def find_one(self, name, box=None, threshold=0.6, **kwargs):
        if box == 'target_box_long2':
            return object() if self.locked(self.now()) else None
        fn = self.icons.get(name)
        return object() if fn is not None and fn(self.now()) else None

    def get_target_names(self):
        return 'has_target', 'no_target'

    def mouse_down(self, x=-1, y=-1, name=None, key='left'):
        self.log(f'{key}_down')

    def mouse_up(self, name=None, key='left'):
        self.log(f'{key}_up')

    def send_key(self, key, down_time=0.02, interval=-1, after_sleep=0):
        self.log(f'key_{key}')
        self.clock.t += down_time

    def available(self, name, check_color=True, check_cd=True):
        return name == 'resonance' and self.e_ready(self.now())

    def has_cd(self, name, index=None):
        return False

    def get_resonance_key(self):
        return self.key_config['Resonance Key']

    def time_elapsed_accounting_for_freeze(self, start, intro_motion_freeze=False):
        return self.clock.t - start

    def sleep(self, sec):
        self.clock.t += max(0.0, sec or 0.0)

    def click(self, *args, **kwargs):
        self.log('click')

    def times(self, what):
        return [t for t, w in self.events if w == what]


def assert_taps(case, got, planned):
    """点左键在读屏帧之间发, 比排定时刻最多晚一帧(架势第 30F 之前点的游戏都会缓存)。"""
    case.assertEqual(len(got), len(planned), got)
    for t, plan in zip(got, planned):
        case.assertGreaterEqual(t, plan)
        case.assertLess(t, plan + FRAME + 0.01)


class HiyukiIaiTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        fake_time = SimpleNamespace(time=self.clock.time, sleep=self.clock.sleep)
        patcher = patch.object(hiyuki_module, 'time', fake_time)
        patcher.start()
        self.addCleanup(patcher.stop)

    def hiyuki(self, **kwargs):
        task = FakeTask(self.clock, **kwargs)
        char = Hiyuki(task, 0, char_name='char_hiyuki')
        char.is_current_char = True
        char.iai_e_read = lambda: (task.air(task.now()), bool(task.lit(task.now())))
        return char, task

    # 闪避后 0.04s 进架势(披风灭、左键变居合图标); cast 时刻出刀
    @staticmethod
    def cape_r(cast):
        """出刀后寒意还够: 披风又亮(R)。"""
        return lambda t: t < 0.04 or t >= cast

    @staticmethod
    def left_until(end):
        return lambda t: 0.04 <= t < end

    def assert_left_released(self, task):
        downs, ups = task.times('left_down'), task.times('left_up')
        self.assertEqual(len(downs), len(ups), task.events)
        self.assertTrue(all(u >= d for d, u in zip(downs, ups)), task.events)

    def test_plunge_holds_left_through_jump(self):
        # E 没好(默认): 前两下点按, 第 3 下从 IAI_HOLD_AT 按住, 跳起来之后才松 = 空中长按 = 下落攻击
        char, task = self.hiyuki(cape=self.cape_r(0.55), left=lambda t: t >= 0.04)
        self.assertTrue(char.iai_in_place())
        self.assertEqual(task.times('right_down'), [0.0])
        downs = task.times('left_down')
        # 架势第 30F 才出刀: 点在出刀前, 认到出刀就不再补点
        assert_taps(self, downs, char.IAI_TAPS[:-1] + (char.IAI_HOLD_AT,))
        jumps = task.times('key_space')
        self.assertEqual(len(jumps), 1)
        # 出刀 0.55 读到, 跳不早于闪避 + 0.62(早了会把还没出手的居合顶掉)
        self.assertGreaterEqual(jumps[0], 0.62)
        self.assertLess(jumps[0], 0.64)
        # 地上按住到跳不超过 0.2s(地上按久了是重击, 松手往前突进)
        self.assertLessEqual(jumps[0] - downs[-1], 0.2)
        ups = task.times('left_up')
        self.assertAlmostEqual(ups[-1] - jumps[0], char.IAI_PLUNGE_RELEASE, delta=0.02)
        self.assert_left_released(task)
        self.assertEqual(task.times('key_e'), [])
        self.assertAlmostEqual(char.iai_air_until - task.t0, jumps[0] + char.IAI_PLUNGE_LAND, places=3)
        self.assertEqual(char.iai_count, 1)

    def test_plunge_released_when_cast_not_seen(self):
        # 按住了到 IAI_RETAP_FROM 还没认到出刀: 松开照常补点, 认到出刀只跳, 跳后不再按住
        char, task = self.hiyuki(cape=lambda t: t < 0.04, left=self.left_until(0.80))
        self.assertTrue(char.iai_in_place())
        downs, ups = task.times('left_down'), task.times('left_up')
        self.assertAlmostEqual(downs[2], char.IAI_HOLD_AT, delta=FRAME + 0.01)
        self.assertGreaterEqual(ups[2], char.IAI_RETAP_FROM)
        self.assertLess(ups[2], char.IAI_RETAP_FROM + FRAME + 0.01)
        jumps = task.times('key_space')
        self.assertEqual(len(jumps), 1)
        self.assertTrue(all(t < jumps[0] for t in downs + ups))
        self.assert_left_released(task)
        self.assertAlmostEqual(char.iai_air_until - task.t0, jumps[0] + char.IAI_LAND, places=3)

    def test_plunge_hold_released_on_exception(self):
        # 按着左键的时候任务停了/切人(next_frame 抛异常): 左键要松开
        for stop_at in (0.50, 0.70):  # 跳之前 / 跳之后等松手的时候
            char, task = self.hiyuki(cape=self.cape_r(0.55), left=lambda t: t >= 0.04)

            def next_frame(task=task, stop_at=stop_at):
                if task.now() >= stop_at:
                    raise RuntimeError('stop')
                task.clock.t += FRAME

            task.next_frame = next_frame
            with self.assertRaises(RuntimeError):
                char.iai_in_place()
            self.assertGreaterEqual(task.times('left_down')[-1], char.IAI_HOLD_AT)
            self.assert_left_released(task)

    def test_late_cast_jumps_right_after(self):
        # 最后一刀(寒意用完): 居合图标灭(L), 披风不再亮。E 好着: 三下都是点按
        char, task = self.hiyuki(cape=lambda t: t < 0.04, left=self.left_until(0.80), e_ready=lambda t: True)
        self.assertTrue(char.iai_in_place())
        lefts = task.times('left_down')
        assert_taps(self, lefts[:3], char.IAI_TAPS)
        # 没读到出刀才补点(从 0.62s 起), 出刀之后不再点
        self.assertGreaterEqual(len(lefts), 4)
        self.assertTrue(all(char.IAI_RETAP_FROM <= t < 0.80 for t in lefts[3:]))
        jumps = task.times('key_space')
        self.assertEqual(len(jumps), 1)
        self.assertGreaterEqual(jumps[0], 0.82)
        self.assertLess(jumps[0], 0.86)

    def test_falling_flower_after_jump_when_e_ready(self):
        char, task = self.hiyuki(cape=self.cape_r(0.55), left=lambda t: t >= 0.04, e_ready=lambda t: True)
        self.assertTrue(char.iai_in_place())
        jump = task.times('key_space')[0]
        e_times = task.times('key_e')
        self.assertEqual(len(e_times), 1)
        self.assertAlmostEqual(e_times[0] - jump, char.IAI_E_AFTER_JUMP, delta=0.02)
        # 落华砸下来比自己落地快
        self.assertLess(char.iai_air_until - task.t0, jump + char.IAI_LAND)
        self.assertGreater(char.iai_air_until - task.t0, e_times[0])

    def test_launched_by_ground_e_no_jump(self):
        char, task = self.hiyuki(cape=self.cape_r(0.55), left=lambda t: t >= 0.04, e_ready=lambda t: True)
        char.iai_launched_at = self.clock.t - 0.5  # 0.5s 前地面 E(白玉切)把人挑上了天
        self.assertTrue(char.iai_in_place())
        self.assertEqual(task.times('key_space'), [])  # 空中再跳是二段跳
        e_times = task.times('key_e')
        self.assertEqual(len(e_times), 1)  # 落华砸下来
        self.assertGreaterEqual(e_times[0], 0.62)
        self.assertFalse(char.iai_launched())
        self.assertTrue(char.iai_airborne())

    def test_launched_without_e_presses_nothing(self):
        char, task = self.hiyuki(cape=self.cape_r(0.55), left=lambda t: t >= 0.04)
        char.iai_launched_at = self.clock.t - 0.5
        self.assertTrue(char.iai_in_place())
        self.assertEqual(task.times('key_space'), [])
        self.assertEqual(task.times('key_e'), [])

    def test_no_lock_no_dodge(self):
        char, task = self.hiyuki(cape=lambda t: True, locked=lambda t: False)
        self.assertFalse(char.iai_in_place())
        self.assertEqual(task.events, [])

    def test_no_stance_no_jump(self):
        # 闪避被吞: 披风一直亮、左键一直不是居合图标
        char, task = self.hiyuki(cape=lambda t: True, left=lambda t: False)
        self.assertFalse(char.iai_in_place())
        self.assertEqual(task.times('key_space'), [])
        # 没进架势就不按住(按住在 IAI_HOLD_AT, 比没进架势的判定晚)
        self.assertTrue(all(t < 0.40 for t in task.times('left_down')))
        self.assert_left_released(task)
        self.assertFalse(char.iai_can_start())  # 刚失手, 一会儿之内不再试
        self.clock.t += char.IAI_SKIP_AFTER_MISS
        self.assertTrue(char.iai_can_start())

    def test_waits_landing_before_dodge(self):
        char, task = self.hiyuki(cape=lambda t: t < 0.54, left=lambda t: t >= 0.54)
        char.iai_air_until = self.clock.t + 0.5
        self.assertFalse(char.iai_can_start())
        char.iai_in_place()
        self.assertGreaterEqual(task.times('right_down')[0], 0.5)

    def test_waits_ground_before_dodge(self):
        # 落华第 16F 就给寒意, 披风亮了人还在往下砸: E 图标是落华样式就等, 读到一帧地面马上闪, 出刀后照常跳
        char, task = self.hiyuki(cape=lambda t: t < 0.34 or t >= 0.85, left=lambda t: t >= 0.34,
                                 air=lambda t: 'A' if t < 0.30 else 'G')
        self.assertTrue(char.iai_in_place())
        dodge = task.times('right_down')[0]
        self.assertGreaterEqual(dodge, 0.30)
        self.assertLess(dodge, 0.30 + FRAME + 0.01)
        self.assertAlmostEqual(char.iai_ground_waited, dodge, places=3)
        jumps = task.times('key_space')
        self.assertEqual(len(jumps), 1)
        self.assertGreaterEqual(jumps[0], dodge + char.IAI_JUMP_MIN)
        # 下一刀在地上: 不等, 等了多久清零
        self.assertFalse(char.iai_ground_gate())
        self.assertEqual(char.iai_ground_waited, 0.0)

    def test_ground_gate_drops_when_floating(self):
        # 等了 IAI_GROUND_WAIT 还在空中 = 在飘着: 按住左键砸下来, 落地那一下打出来了再闪, 出刀后照常跳
        land = Hiyuki.IAI_GROUND_WAIT + 0.50
        char, task = self.hiyuki(cape=lambda t: t < land + 0.20 or t >= land + 0.75, left=lambda t: t >= land + 0.20,
                                 air=lambda t: 'A' if t < land else 'G')
        self.assertTrue(char.iai_in_place())
        dodge = task.times('right_down')[0]
        self.assertGreaterEqual(dodge, land + char.IAI_DROP_SETTLE)
        self.assertLess(dodge, land + char.IAI_DROP_SETTLE + 2 * FRAME + 0.01)
        hold, release = task.times('left_down')[0], task.times('left_up')[0]
        self.assertGreaterEqual(hold, char.IAI_GROUND_WAIT)
        self.assertLess(hold, char.IAI_GROUND_WAIT + 2 * FRAME)
        self.assertAlmostEqual(release, land, delta=FRAME + 0.01)  # 一直按到读出落地
        self.assertEqual(len(task.times('key_space')), 1)

    def test_still_in_air_after_drop(self):
        # 砸了还没落地(站在怪身上/读错了): 照闪, 出刀后当在空中 —— 不跳(二段跳), 有 E 按落华
        char, task = self.hiyuki(left=lambda t: False, e_ready=lambda t: t < Hiyuki.IAI_GROUND_WAIT + 0.05,
                                 air=lambda t: 'A')
        char.iai_ground_gate()
        waited = char.IAI_GROUND_WAIT + char.IAI_DROP_CAP
        self.assertAlmostEqual(task.now(), waited, delta=0.1)
        self.assertEqual(len(task.times('key_e')), 1)  # 砸的时候 E 好着: 落华, 按出来了(图标暗了)就不再按
        self.assertEqual(task.times('left_down'), [])
        # 失手过一次: IAI_GROUND_SKIP 之内不再等也不再砸, 过了再来
        self.assertFalse(char.iai_floating())
        before = task.now()
        char.iai_ground_gate()
        self.assertEqual(task.now(), before)
        self.clock.t += char.IAI_GROUND_SKIP
        self.assertTrue(char.iai_floating())

        char, task = self.hiyuki(cape=self.cape_r(0.55), left=lambda t: t >= 0.04, e_ready=lambda t: True,
                                 air=lambda t: 'A')
        char.iai_ground_skip_until = self.clock.t + 1
        self.assertTrue(char.iai_in_place())
        self.assertEqual(task.times('key_space'), [])
        self.assertEqual(len(task.times('key_e')), 1)

    def test_still_in_air_without_e_presses_nothing(self):
        # 砸了还没落地、E 没好: 出刀后不跳也不按住左键, 这一刀不打断
        char, task = self.hiyuki(cape=self.cape_r(0.55), left=lambda t: t >= 0.04, air=lambda t: 'A')
        char.iai_ground_skip_until = self.clock.t + 1
        self.assertTrue(char.iai_in_place())
        self.assertEqual(task.times('key_space'), [])
        self.assertEqual(task.times('key_e'), [])
        downs, ups = task.times('left_down'), task.times('left_up')
        self.assertEqual(len(downs), len(ups))
        self.assertTrue(all(u - d < 0.1 for d, u in zip(downs, ups)), task.events)

    def test_launched_long_ago_but_on_ground_jumps(self):
        # 按时间估还在空中, 但 E 图标已经是地面样式: 照图标算, 出刀后跳
        char, task = self.hiyuki(cape=self.cape_r(0.55), left=lambda t: t >= 0.04, air=lambda t: 'G')
        char.iai_launched_at = self.clock.t - 1.5
        self.assertTrue(char.iai_in_place())
        self.assertEqual(len(task.times('key_space')), 1)

    def test_drop_after_lone_ground_e(self):
        # 单独一发白玉切(E 没次数了): 离地前就按住左键, 能接招时已经是长按, 直接出下落攻击; 按到读出落地。
        # 离地前的地面样式不算落地
        char, task = self.hiyuki(air=lambda t: 'G' if t < 0.44 or t >= 1.20 else 'A')
        char.iai_launched_at = self.clock.t
        self.assertTrue(char.iai_drop())
        hold, release = task.times('left_down')[0], task.times('left_up')[0]
        self.assertAlmostEqual(hold, char.IAI_DROP_PRESS, delta=FRAME + 0.01)
        self.assertLess(hold + 0.30, 0.65)  # 按下 0.3s 才算长按, 0.65s 就能接招了
        self.assertAlmostEqual(release, 1.20, delta=FRAME + 0.01)
        self.assertEqual(len(task.times('left_down')), 1)
        self.assertEqual(task.times('key_e'), [])
        self.assertAlmostEqual(char.iai_air_until, self.clock.t + char.IAI_DROP_SETTLE, places=3)
        self.assertFalse(char.iai_launched())
        self.assertEqual(task.times('key_space'), [])

    def test_drop_uses_second_e(self):
        # 开完一段大招 E 有两次: 白玉切之后图标还亮着(冷却数字也在走, 看冷却是没好), 接落华, 不按左键
        char, task = self.hiyuki(air=lambda t: 'G' if t < 0.44 or t >= 1.25 else 'A',
                                 lit=lambda t: t < 0.66)
        char.iai_launched_at = self.clock.t
        self.clock.t += 0.40  # click_resonance 按到 0.4s 才停
        self.assertFalse(char.resonance_available())
        self.assertTrue(char.iai_drop())
        presses = task.times('key_e')
        self.assertAlmostEqual(presses[0], char.IAI_DROP_E, delta=FRAME + 0.01)
        self.assertGreaterEqual(len(presses), 2)
        self.assertTrue(all(t < 0.70 for t in presses), presses)  # 图标暗了 = 放出来了, 不再按
        self.assertEqual(task.times('left_down'), [])
        self.assertAlmostEqual(task.now(), 1.25, delta=FRAME + 0.01)

    def test_drop_icon_dims_a_moment_after_cast(self):
        # 只有一次 E: 刚放出来那一两帧图标还亮着, 不能当成还有第二次, 照样按住左键
        char, task = self.hiyuki(air=lambda t: 'G' if t < 0.44 or t >= 1.20 else 'A', lit=lambda t: t < 0.08)
        char.iai_launched_at = self.clock.t
        self.assertTrue(char.iai_drop())
        self.assertEqual(task.times('key_e'), [])
        self.assertAlmostEqual(task.times('left_down')[0], char.IAI_DROP_PRESS, delta=FRAME + 0.01)

    def test_drop_survives_flash_frames(self):
        # 白闪那几帧读不出图标: 亮没亮按上一次读到的算, 也不当成落地
        def air(t):
            if 0.45 <= t < 0.60:
                return None
            return 'G' if t < 0.44 or t >= 1.25 else 'A'

        char, task = self.hiyuki(air=air, lit=lambda t: t < 0.45 or 0.60 <= t < 0.70)
        char.iai_launched_at = self.clock.t
        self.assertTrue(char.iai_drop())
        self.assertEqual(task.times('left_down'), [])
        self.assertAlmostEqual(task.times('key_e')[0], char.IAI_DROP_E, delta=FRAME + 0.01)
        self.assertAlmostEqual(task.now(), 1.25, delta=FRAME + 0.01)

    def test_drop_releases_on_landing(self):
        # 按着的时候就落地了: 马上松, 地上按久了是重击
        char, task = self.hiyuki(air=lambda t: 'A' if t < 0.20 else 'G')
        self.assertTrue(char.iai_drop())
        self.assertLess(task.times('left_up')[0], 0.20 + FRAME + 0.01)

    def test_drop_ground_e_that_never_lifted(self):
        # 白玉切被打断没离地: 一直是地面样式, 到 IAI_DROP_LIFT 就当落地, 不空等
        char, task = self.hiyuki(air=lambda t: 'G')
        char.iai_launched_at = self.clock.t
        self.assertTrue(char.iai_drop())
        self.assertLess(task.now(), char.IAI_DROP_LIFT + 0.05)
        # 地上按着不到 24F(0.4s) 的长按: 还没到拔刀往前冲那一步
        self.assertLess(task.times('left_up')[0] - task.times('left_down')[0] - 0.27, 0.4)

    def test_drop_icon_unreadable(self):
        # 图标一直读不出来(HUD 位置不一样): 按估的落地时间松手, 再等一小会儿落地
        char, task = self.hiyuki()
        char.iai_launched_at = self.clock.t
        self.assertFalse(char.iai_drop())
        hold, release = task.times('left_down')[0], task.times('left_up')[0]
        self.assertAlmostEqual(release - hold, char.IAI_DROP_BLIND, delta=FRAME + 0.01)
        self.assertTrue(char.iai_airborne())

    def test_drop_does_not_attack_in_air_stance(self):
        # 空中架势/连续居合: 这时按左键又是一刀空中居合, 只等落地
        char, task = self.hiyuki(left=lambda t: True, air=lambda t: 'A' if t < 0.5 else 'G')
        self.assertTrue(char.iai_drop())
        self.assertEqual(task.events, [])

    def test_drop_released_on_exception(self):
        char, task = self.hiyuki(air=lambda t: 'A')

        def next_frame():
            if task.now() >= 0.2:
                raise RuntimeError('stop')
            task.clock.t += FRAME

        task.next_frame = next_frame
        with self.assertRaises(RuntimeError):
            char.iai_drop()
        self.assert_left_released(task)

    def test_follow_up_in_air_no_jump(self):
        # 架势里补的那一刀人在空中: 不跳(二段跳), 有 E 按落华
        char, task = self.hiyuki(cape=lambda t: False, left=lambda t: t < 0.06, e_ready=lambda t: True,
                                 air=lambda t: 'A')
        self.assertTrue(char.iai_follow_up())
        self.assertEqual(task.times('key_space'), [])
        self.assertEqual(len(task.times('key_e')), 1)

    def test_follow_up_in_stance(self):
        # 架势里(居合图标亮、披风没亮): 点一下, 居合图标灭了 = 出刀, 马上跳
        char, task = self.hiyuki(cape=lambda t: False, left=lambda t: t < 0.06)
        self.assertTrue(char.iai_follow_up())
        self.assertEqual(task.times('right_down'), [])
        self.assertEqual(len(task.times('left_down')), 1)
        jumps = task.times('key_space')
        self.assertEqual(len(jumps), 1)
        self.assertLess(jumps[0], 0.12)

    def test_follow_up_skips_when_cape_lit(self):
        char, task = self.hiyuki(cape=lambda t: True, left=lambda t: True)
        self.assertFalse(char.iai_follow_up())
        self.assertEqual(task.events, [])

    def test_follow_up_no_signal_no_jump(self):
        char, task = self.hiyuki(cape=lambda t: False, left=lambda t: True)
        self.assertFalse(char.iai_follow_up())
        self.assertEqual(len(task.times('left_down')), 1)
        self.assertEqual(task.times('key_space'), [])

    def test_note_resonance_cast(self):
        char, task = self.hiyuki(air=lambda t: 'G')
        char.note_resonance_cast(0.05)  # 地面只按出一下: 白玉切
        self.assertTrue(char.iai_launched())
        self.assertFalse(char.iai_airborne())
        char.note_resonance_cast(0.05)  # 挑在空中又按出一下: 落华
        self.assertFalse(char.iai_launched())
        self.assertTrue(char.iai_airborne())

        char, task = self.hiyuki(air=lambda t: 'A')
        char.note_resonance_cast(0.65)  # 连按出两下: 白玉切 + 落华
        self.assertFalse(char.iai_launched())
        self.assertTrue(char.iai_airborne())

        char, task = self.hiyuki()
        char.iai_air_until = self.clock.t + 0.3  # 跳起来了, 这时的 E 是落华
        char.note_resonance_cast(0.05)
        self.assertFalse(char.iai_launched())
        self.assertAlmostEqual(char.iai_air_until, self.clock.t + char.IAI_E_LAND, places=3)

        char, task = self.hiyuki(air=lambda t: 'A')
        char.note_resonance_cast(0.05, in_air=True)  # 飘着的时候 E 好了: 落华
        self.assertFalse(char.iai_launched())
        self.assertTrue(char.iai_airborne())

    def test_note_resonance_cast_second_e_left(self):
        # 连按了好久才停, 但图标还亮着: 第二次还没放出来, 人刚被挑上天
        char, task = self.hiyuki(air=lambda t: 'A', lit=lambda t: True)
        char.note_resonance_cast(0.55)
        self.assertAlmostEqual(char.iai_launched_at, self.clock.t - 0.55, places=3)
        # 前面按的那些没收、刚刚才放出来(图标还是地面样式): 从刚才算起
        char, task = self.hiyuki(air=lambda t: 'G')
        char.note_resonance_cast(0.55)
        self.assertAlmostEqual(char.iai_launched_at, self.clock.t - char.IAI_E_SEEN, places=3)

    def test_switch_out_resets(self):
        char, task = self.hiyuki()
        char.iai_air_until = self.clock.t + 1
        char.iai_launched_at = self.clock.t
        char.iai_skip_until = self.clock.t + 1
        char.iai_ground_skip_until = self.clock.t + 1
        char.iai_count = 3
        char.switch_out()
        self.assertFalse(char.iai_airborne())
        self.assertFalse(char.iai_launched())
        self.assertEqual(char.iai_skip_until, 0.0)
        self.assertEqual(char.iai_ground_skip_until, 0.0)
        self.assertEqual(char.iai_count, 0)

    def test_lib2_progress_survives_switch_out(self):
        # 换人、这波怪打完, 预求身和攒的层数都还在: 枯霜放过就记着, 下次上场先放归刃
        char, task = self.hiyuki()
        self.assertFalse(char.lib2_due())
        task.icons['hiyuki_lib_forte'] = lambda t: True
        self.assertFalse(char.lib2_due())  # 枯霜还亮着: 先放枯霜
        task.icons['hiyuki_lib_forte'] = lambda t: False
        self.assertFalse(char.lib2_due())  # 刚灭一帧, 可能是特效挡的
        self.clock.t += char.LIB2_HEAVY_GONE
        self.assertTrue(char.lib2_due())
        char.lib2_count = 2
        char.switch_out()
        char.reset_state()
        self.assertEqual(char.lib2_count, 2)
        self.assertTrue(char.lib2_due())
        char.reset_lib2()
        self.assertFalse(char.lib2_due())

    def test_lib2_due_after_enough_iai(self):
        # 没看到枯霜图标(被特效挡了): 居合够 LIB2_KENDO_COUNT 刀也放
        char, task = self.hiyuki(cape=self.cape_r(0.55), left=lambda t: t >= 0.04)
        self.assertTrue(char.iai_in_place())
        self.assertEqual(char.lib2_count, 1)
        self.assertFalse(char.lib2_due())
        char.lib2_count = char.LIB2_KENDO_COUNT
        self.assertTrue(char.lib2_due())

    def test_heavy_icon_seen_while_plunging(self):
        # 第 3 刀跳起来按着的左键直接成了枯霜, 图标只亮一小会儿, 那波怪一死主循环就看不到了: 等松手时顺便看着
        char, task = self.hiyuki(cape=self.cape_r(0.55), left=lambda t: t >= 0.04)
        task.icons['hiyuki_lib_forte'] = lambda t: 0.80 <= t < 0.95
        self.assertTrue(char.iai_in_place())
        self.assertGreater(task.now(), 0.95)
        self.clock.t += 1
        self.assertTrue(char.lib2_due())


class EAirReadTest(unittest.TestCase):
    """E 图标空中/地面判读: 跑轴记录(720p)截的图标小图贴回整帧, 原样和放大到 1080p/1440p 各读一遍。
    亮(还有一次 E)/暗(次数用完, 中间是冷却数字)两种都要认得出。"""

    CASES = {'air_bright': ('A', True), 'air_dim': ('A', False),
             'ground_bright': ('G', True), 'ground_dim': ('G', False)}

    def read(self, frame):
        task = FakeTask(Clock())
        task.frame = frame
        return Hiyuki(task, 0, char_name='char_hiyuki').iai_e_read()

    def frame_with(self, crop, height):
        width = height * 16 // 9
        frame = np.zeros((height, width, 3), np.uint8)
        s = height / 2160.0
        (cx, cy), half = Hiyuki.IAI_AIR_CENTER, Hiyuki.IAI_AIR_HALF
        x1, x2 = int(width / 2 + (cx - half - 1920) * s), int(width / 2 + (cx + half - 1920) * s)
        y1, y2 = int((cy - half) * s), int((cy + half) * s)
        frame[y1:y2, x1:x2] = cv2.resize(crop, (x2 - x1, y2 - y1), interpolation=cv2.INTER_LINEAR)
        return frame

    def test_recorded_icons(self):
        for name, want in self.CASES.items():
            crop = cv2.imread(str(EAIR_IMAGES / f'{name}_720p.png'))
            self.assertIsNotNone(crop, name)
            for height in (720, 1080, 1440):
                with self.subTest(name=name, height=height):
                    self.assertEqual(self.read(self.frame_with(crop, height)), want)

    def test_unreadable(self):
        self.assertEqual(self.read(None), (None, False))
        self.assertEqual(self.read(np.zeros((1440, 2560, 3), np.uint8)), (None, False))


class PerformLibOrderTest(unittest.TestCase):
    """主循环: 披风亮着、人在地上时先出原地居合, E 留到跳起来按; 其他时候 E 照常放。"""

    def setUp(self):
        self.clock = Clock()
        fake_time = SimpleNamespace(time=self.clock.time, sleep=self.clock.sleep)
        patcher = patch.object(hiyuki_module, 'time', fake_time)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_rounds(self, cape=False, launched=False, airborne=False, left=False, air=None, rounds=1, due=False,
                   lib=lambda: False, e=(False, 0, False), locked_after=False):
        task = FakeTask(self.clock, cape=lambda t: cape, left=lambda t: left)
        char = Hiyuki(task, 0, char_name='char_hiyuki')
        char.is_current_char = True
        calls = []
        rounds = iter([True] * rounds + [locked_after])
        char.has_long_action2 = lambda: next(rounds, False)
        char.f_break = lambda *a, **k: None
        char.click_echo = lambda *a, **k: None
        char.lib_heavy_available = lambda: False
        char.lib2_heavy_at = self.clock.t - 1 if due else 0
        char.liberation_available = lib
        char.hold_liberation = lambda: calls.append('R2') or True
        char.iai_e_read = lambda: (air, False)
        char.iai_drop = lambda: calls.append('drop') or True
        char.click_resonance = lambda *a, **k: calls.append('E') or e
        char.iai_in_place = lambda: calls.append('iai') or True
        char.iai_follow_up = lambda: calls.append('follow') or True
        char.wait_iai_landed = lambda: calls.append('land')
        char.click = lambda *a, **k: calls.append('A')
        if launched:
            char.iai_launched_at = self.clock.t - 0.3
        if airborne:
            char.iai_air_until = self.clock.t + 0.5
        self.cast = char.perform_lib()
        return calls

    def test_stance_ready_on_ground_holds_e(self):
        self.assertEqual(self.run_rounds(cape=True), ['iai'])
        self.assertFalse(self.cast)

    def test_no_stance_uses_e(self):
        self.assertEqual(self.run_rounds(cape=False), ['E', 'A'])

    def test_launched_uses_e_first(self):
        # 白玉切挑在空中: 先给 E 机会(落华砸下来)
        self.assertEqual(self.run_rounds(cape=True, launched=True), ['E', 'iai'])

    def test_lone_ground_e_drops_back(self):
        # 只出了一发白玉切: 马上砸回地面, 不点普攻(空中普攻越打越飘)
        self.assertEqual(self.run_rounds(e=(True, 0.05, False)), ['E', 'drop'])
        # 连着出了落华: 本来就在往下砸
        self.assertEqual(self.run_rounds(e=(True, 0.65, False)), ['E'])
        # 人飘着的时候 E 好了、按出来的就是落华: 不再砸
        self.assertEqual(self.run_rounds(e=(True, 0.05, False), air='A'), ['E'])

    def test_floating_drops_instead_of_attacking(self):
        self.assertEqual(self.run_rounds(air='A'), ['E', 'drop'])

    def test_airborne_waits_instead_of_attacking(self):
        self.assertEqual(self.run_rounds(cape=True, airborne=True), ['E', 'land'])

    def test_in_stance_without_cape_does_not_spam_attack(self):
        self.assertEqual(self.run_rounds(cape=False, left=True), ['E', 'follow'])

    def test_lib2_first_once_due(self):
        # 归刃该放了、大招图标亮着: 先放, 不再居合
        self.assertEqual(self.run_rounds(cape=True, due=True, lib=lambda: True), ['R2'])
        self.assertTrue(self.cast)

    def test_lib2_not_due_keeps_iai(self):
        # 站在地上大招图标就亮, 但枯霜还没放: 不能一亮就放
        self.assertEqual(self.run_rounds(cape=True, lib=lambda: True), ['iai'])

    def test_lib2_due_in_air_drops_first(self):
        # 人在空中大招图标是灰的: 先砸回地面, 落地就放
        lit = iter([False, True])
        self.assertEqual(self.run_rounds(cape=True, due=True, air='A', rounds=2, lib=lambda: next(lit)),
                         ['drop', 'R2'])

    def test_fallback_needs_locked_enemy(self):
        # 循环因为没锁着怪退出(怪刚死): 归刃留着, 不对着空地放
        self.assertEqual(self.run_rounds(cape=True, lib=lambda: True, locked_after=False), ['iai'])
        self.assertFalse(self.cast)


if __name__ == '__main__':
    unittest.main()
