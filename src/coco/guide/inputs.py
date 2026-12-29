"""Observe only the game's configured physical controls, never suppress or inject input."""
import time

import win32api
from ok.device.interaction_methods.keys import vk_key_dict
from ok.util.window import is_foreground_window


def _vk(key):
    key = str(key).strip().upper()
    side = {'MOUSE4': 5, 'MOUSE5': 6, 'XBUTTON1': 5, 'XBUTTON2': 6}
    if key in side:
        return side[key]
    if len(key) == 1 and key.isascii() and key.isalnum():
        return ord(key)
    return vk_key_dict.get(key)


def bindings(config, reset):
    keys = {1: 'A', 2: '闪', ord('F'): 'F', **{ord(k): k for k in '123'}}
    for name, default, label in (('Resonance', 'e', 'E'), ('Echo', 'q', 'Q'),
                                 ('Liberation', 'r', 'R'), ('Dodge', 'lshift', '闪'),
                                 ('Jump', 'space', '跳')):
        key = config.get(name + ' Key', default)
        vk = _vk(key)
        if not vk:
            raise ValueError(f'无法识别游戏按键「{key}」，请检查游戏热键设置')
        if vk in keys and keys[vk] != label:
            raise ValueError(f'游戏按键「{key}」重复，请检查游戏热键设置')
        if vk == 0x10:
            keys[0xA0] = keys[0xA1] = label
        else:
            keys[vk] = label
    vk = _vk(reset)
    if vk not in range(0x70, 0x78):
        raise ValueError('重置键请选择 F1 到 F8')
    if vk in keys or any(_vk(config.get(k, default)) == vk for k, default in
                         (('Guidebook Key', 'f2'), ('Tool Key', 't'), ('Bag Key', 'b'))):
        raise ValueError(f'{reset} 已绑定游戏功能，请更换重置键')
    keys[vk] = 'reset'
    return keys


def dragging_enabled():
    return bool(win32api.GetAsyncKeyState(0x11) & win32api.GetAsyncKeyState(0x12) & 0x8000)


class PhysicalControls:
    def __init__(self, keys, emit):
        self.keys = keys
        self._emit = emit
        self._held = set()
        self._listeners = []
        self.hwnd = 0

    def focus(self, hwnd):
        if hwnd != self.hwnd:
            self.hwnd = hwnd
            self._held.clear()

    def _observe(self, vk, down):
        key = self.keys.get(vk)
        if not key or not self.hwnd or not is_foreground_window(self.hwnd):
            return
        if down == (vk in self._held):
            return
        if down and dragging_enabled():
            return
        if down:
            self._held.add(vk)
        else:
            self._held.discard(vk)
        self._emit(key, time.time(), down)

    def _keyboard(self, msg, data):
        if msg in (0x100, 0x101, 0x105) and not data.flags & 0x12:
            self._observe(data.vkCode, msg in (0x100, 0x104))
        return False  # skip pynput's own translation, never suppress the physical event

    def _mouse(self, msg, data):
        if not data.flags & 0x03:
            if msg in (0x201, 0x202, 0x204, 0x205):
                self._observe(1 if msg < 0x204 else 2, msg in (0x201, 0x204))
            elif msg in (0x20b, 0x20c):
                self._observe(4 + (data.mouseData >> 16), msg == 0x20b)
        return False

    def start(self):
        from pynput import keyboard, mouse

        for module, handler in ((keyboard, self._keyboard), (mouse, self._mouse)):
            listener = module.Listener(win32_event_filter=handler)
            listener.start()
            self._listeners.append(listener)

    def alive(self):
        return all(listener.is_alive() for listener in self._listeners)

    def stop(self):
        self.focus(0)
        for listener in self._listeners:
            listener.stop()
        self._listeners.clear()
