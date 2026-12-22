"""两处角色代码的小毛病:
- 洛瑟菈: 大世界关了「Use Liberation」时大招就绪不放, 也别当放了直接切走;
- MacroKit.release_attack: attack_down(True) 走 SendInput 按下的左键要 SendInput 松开(PostMessage 的松开只进游戏窗口,
  系统里的左键一直按着)。

在 coco-ww 根目录跑:  python\\python.exe -X utf8 tests\\test_lucilla_and_release.py
"""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.char.BaseChar import CharType  # noqa: E402
from src.coco.characters.lucilla import Lucilla  # noqa: E402
from src.coco import macrokit as kit_module  # noqa: E402


class LucillaLiberationTest(unittest.TestCase):
    def lucilla(self, use_liberation):
        calls = []
        char = Lucilla(SimpleNamespace(use_liberation=use_liberation), 0, char_type=CharType.SUB_DPS)
        char.liberation_available = lambda *args, **kwargs: True
        char.echo_available = lambda *args, **kwargs: False
        char.perform_liberation = lambda: calls.append('大招') or True
        char.switch_next_char = lambda *args, **kwargs: calls.append('切人')
        return char, calls

    def test_liberation_allowed(self):
        char, calls = self.lucilla(True)
        self.assertTrue(char.try_liberation())
        self.assertEqual(calls, ['大招', '切人'])

    def test_liberation_turned_off(self):
        char, calls = self.lucilla(False)
        self.assertFalse(char.try_liberation())
        self.assertEqual(calls, [])
        self.assertFalse(char.can_liberate())


class Holder(kit_module.MacroKit):
    def __init__(self):
        self.calls = []
        self.task = SimpleNamespace(mouse_down=lambda: self.calls.append('PostMessage 按'),
                                    mouse_up=lambda: self.calls.append('PostMessage 松'))
        self.logger = SimpleNamespace(warning=lambda message: self.calls.append('警告'))
        self.holding_attack = False


class ReleaseAttackTest(unittest.TestCase):
    def setUp(self):
        self.sent = []
        patcher = patch.object(kit_module, 'send_input_left', lambda up: self.sent.append(up) or True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_send_input_hold_released_by_send_input(self):
        holder = Holder()
        with patch.object(holder, "game_foreground", return_value=True):
            self.assertTrue(holder.attack_down(True))
        holder.release_attack()
        self.assertEqual(self.sent, [False, True])
        self.assertEqual(holder.calls, [])
        self.assertFalse(holder.holding_attack)
        self.assertFalse(holder.si_holding)
        holder.release_attack()  # 再松一次什么也不发
        self.assertEqual(self.sent, [False, True])

    def test_post_message_hold_released_by_post_message(self):
        holder = Holder()
        self.assertFalse(holder.attack_down(False))
        holder.release_attack()
        self.assertEqual(holder.calls, ['PostMessage 按', 'PostMessage 松'])
        self.assertEqual(self.sent, [])
        self.assertFalse(holder.holding_attack)


if __name__ == '__main__':
    unittest.main()
