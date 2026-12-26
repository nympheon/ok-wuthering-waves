import logging
import time
import cv2
import numpy as np

from ok import color_range_to_bound
from src.char.BaseChar import BaseChar, SwitchPriority


class Carlotta(BaseChar):
    LIBERATION_STALL_TIMEOUT = 8.0

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.switch_lock = -1
        self.press_w = -1
        self.char_zhezhi = None
        self.forte = 0
        self.continue_liberation = False
        self.liberation_ready = False

    def reset_state(self):
        super().reset_state()
        self.switch_lock = -1
        self.press_w = -1
        self.char_zhezhi = None
        self.forte = 0
        self.continue_liberation = False
        self.liberation_ready = False

    def do_perform(self):
        if self.press_w == -1:
            self.decide_teammate()
        if self.char_zhezhi is not None:
            return self.do_perform_interlock()
        self.bullet = 0
        if self.has_intro:
            self.logger.debug('触发变奏技能，等待 1.3 秒')
            self.bullet = 1
            self.continues_normal_attack(1.3)
        if self.heavy_click_forte(check_fun=self.is_mouse_forte_full):
            return self.switch_next_char()
        if self.liberation_available() and not self.need_fast_perform():
            self._repeat_liberation()
            self.click_echo()
            self.switch_lock = time.time()
            return self.switch_next_char()
        if self.resonance_available():
            if self.bullet == 0:
                self.heavy_attack()
            if self.click_resonance()[0]:
                return self.switch_next_char()
        if self.click_echo():
            return self.switch_next_char()
        self.continues_normal_attack(0.31)
        self.switch_next_char()

    def click_liberation_1(self):
        if self.press_w == 1:
            self.task.send_key_down(key='w')
            try:
                return self.click_liberation()
            finally:
                self.task.send_key_up(key='w')
        return self.click_liberation()

    def _outro_remaining(self):
        return max(0.0, 14 - self.time_elapsed_accounting_for_freeze(self.last_perform))

    def _repeat_liberation(self, *, outro=False):
        # 图标常亮时按连续失败时间退出。确认放出一段后，下一段重新计时。
        cast = False
        progress_at = time.monotonic()
        while self.liberation_available():
            elapsed = time.monotonic() - progress_at
            if elapsed >= self.LIBERATION_STALL_TIMEOUT:
                return cast, True
            if outro and not self._outro_remaining():
                break
            if cast and elapsed > 0.5 and self.flying():
                self.shorekeeper_auto_dodge()
            if outro:
                success = self.click_liberation(outro=True)
            elif self.char_zhezhi is not None:
                success = self.click_liberation()
            else:
                success = self.click_liberation_1()
            if success:
                cast = True
                progress_at = time.monotonic()
                if self.char_zhezhi is not None:
                    self.liberation_ready = False
                    if outro:
                        self.forte = 0
                    else:
                        self.continue_liberation = False
            self.check_combat()
        return cast, False

    def click_liberation(self, con_less_than=-1, send_click=False, wait_if_cd_ready=0.1,
                         animation_min_duration=0, click_f=True, *, outro=False):
        self.logger.debug('开始施放共鸣解放')
        start = time.time()
        last_click = 0
        clicked = False
        while self.liberation_available():  # clicked and still in team wait for animation
            if outro and not self._outro_remaining():
                return False
            self.logger.debug('共鸣解放可用，发送按键')
            now = time.time()
            if now - last_click > 0.1:
                self.send_liberation_key()
                if not clicked:
                    clicked = True
                last_click = now
            if time.time() - start > 0.4:
                return False
            self.task.next_frame()
        if clicked:
            wait = min(0.4, self._outro_remaining()) if outro else 0.4
            if wait:
                animated = self.task.wait_until(
                    lambda: not self.task.in_team()[0], time_out=wait,
                    post_action=lambda: (not outro or self._outro_remaining()) and self.click_with_interval())
            else:
                animated = not self.task.in_team()[0]
            if animated:
                self.task.in_liberation = True
                self.logger.debug('角色界面已隐藏，共鸣解放施放成功')
            else:
                self.task.in_liberation = False
                self.logger.warning('已按共鸣解放键，但未检测到技能响应')
                return False
        else:
            return clicked
        start = time.time()
        last_f_click = 0
        while not self.task.in_team()[0]:
            self.task.in_liberation = True
            if not clicked:
                clicked = True
            now = time.time()
            if (click_f and now - start >= animation_min_duration
                    and now - last_f_click >= 0.1):
                self.task.send_key('f')
                last_f_click = now
            if now - start > 7:
                self.task.in_liberation = False
                self.task.raise_not_in_combat('共鸣解放动画超时，首领可能已被击败')
            self.task.stop_after_fight()  # 自动打本: 大招打死了 Boss, 结算页出来了就不等满 7 秒
            self.task.next_frame()
        duration = time.time() - start
        self.add_freeze_duration(start, duration)
        self.record_liberation_use()
        self.task.in_liberation = False
        self._liberation_available = False
        if clicked:
            self.logger.info(f'共鸣解放操作结束，耗时 {duration} 秒')
        return clicked

    def click_resonance(self, post_sleep=0, has_animation=False, send_click=True, animation_min_duration=0,
                        check_cd=False, time_out=0, *, outro=False):
        clicked = False
        self.logger.debug('开始施放共鸣技能')
        last_click = 0
        last_op = 'click'
        resonance_click_time = 0
        animated = False
        start = time.time()
        while True:
            if outro and not self._outro_remaining():
                break
            if time.time() - start > (time_out or 10):
                self.task.in_liberation = False
                self.alert_skill_failed()
                break
            self.check_combat()
            now = time.time()
            current_resonance = self.current_resonance()
            debug = self.logger.logger.isEnabledFor(logging.DEBUG)
            if debug:
                self.logger.debug(f'停止按共鸣技能键，当前能量 {current_resonance}')
            if self.has_cd('resonance'):
                self.logger.debug('共鸣技能不可用，停止按键')
                break
            if debug:
                self.logger.debug(f'共鸣技能可用，发送按键，当前能量 {current_resonance}')

            if now - last_click > 0.1:
                if outro and not self._outro_remaining():
                    break
                if send_click and (current_resonance == 0 or last_op == 'resonance'):
                    self.task.click()
                    last_op = 'click'
                    continue
                if current_resonance > 0 and self.resonance_available():
                    if resonance_click_time == 0:
                        clicked = True
                        resonance_click_time = now
                        self.record_resonance_use()
                    last_op = 'resonance'
                    self.send_resonance_key()
                    if has_animation:  # sleep if there will be an animation like Jinhsi
                        self.sleep(0.2, check_combat=False)
                last_click = now
            self.task.next_frame()
        self.task.in_liberation = False
        if clicked:
            self.sleep(post_sleep)
        duration = time.time() - resonance_click_time if resonance_click_time != 0 else 0
        self.logger.debug(f'共鸣技能操作结束，已按键 {clicked}，耗时 {duration} 秒，触发动画 {animated}')
        return clicked, duration, animated

    def echo_available(self):
        if self.is_current_char:
            return not self.has_cd('echo')
        else:
            return not self.task.has_cd('echo', self.index)

    def get_switch_priority(self, current_char=None, has_intro=False, target_low_con=False):
        if self.press_w == -1:
            self.decide_teammate()
        if has_intro and current_char and current_char.char_name in {'char_zhezhi'}:
            return SwitchPriority.MUST
        return super().get_switch_priority(current_char, has_intro, target_low_con)

    def decide_teammate(self):
        from src.char.Zhezhi import Zhezhi
        self.press_w = 0
        if self.task.name and self.task.name == "🌀 Farm 4C Echo in Dungeon/World":
            self.press_w = 1
        elif char := self.task.has_char(Zhezhi):
            self.char_zhezhi = char
            self.char_zhezhi.char_carlotta = self

    def get_forte(self):
        if self.is_mouse_forte_full():
            return 4
        box = self.task.box_of_screen_scaled(5120, 2880, 2164, 2670, 2900, 2680, name='carlotta_forte', hcenter=True)
        self.forte = self.calculate_forte_num(carlotta_forte_color, box, 4, 9, 11, 100)
        return self.forte

    def get_ready(self):
        available = self.resonance_available()
        if self.logger.logger.isEnabledFor(logging.DEBUG):
            self.logger.debug(f'珂莱塔当前状态，共鸣回路能量 {self.forte}，共鸣技能可用 {available}')
        return (self.forte > 2) or (self.resonance_available() and self.forte > 0) or self.liberation_ready

    def do_perform_interlock(self):
        self.bullet = 0
        if self.has_intro:
            self.bullet = 1
            self.continues_normal_attack(1.3)
            if self.check_outro() in {'char_zhezhi'}:
                self.do_perform_outro()
                return self.switch_next_char()
        if self.get_forte() < 4 and self.resonance_available() and not self.liberation_ready:
            if self.bullet == 0:
                self.heavy_attack()
            if self.click_resonance()[0]:
                self.forte += 2
                self.switch_lock = time.time()
                return self.switch_next_char()
        if self.get_ready():
            self.continue_liberation = False
        if self.heavy_click_forte(check_fun=self.is_mouse_forte_full):
            self.liberation_ready = True
            return self.switch_next_char()
        if self.liberation_available() and self.continue_liberation:
            self._repeat_liberation()
        if self.echo_available():
            self.click_echo()
        self.continues_normal_attack(0.31)
        self.switch_next_char()

    def do_perform_outro(self):
        self.char_zhezhi.forte = 0
        self.get_forte()
        if not self.liberation_ready:
            while not self.is_mouse_forte_full():
                if self.resonance_available():
                    self.click_resonance()
                else:
                    self.click_with_interval()
                if self.time_elapsed_accounting_for_freeze(self.last_perform) > 6:
                    break
                self.check_combat()
        if self.heavy_click_forte(check_fun=self.is_mouse_forte_full):
            self.liberation_ready = True
            self.forte = 0
        self.check_combat()
        click = False
        liber = False
        stalled = False
        if self.liberation_ready:
            while self._outro_remaining() > 0:
                if self.liberation_available() and not liber and not stalled:
                    liber, stalled = self._repeat_liberation(outro=True)
                    if liber and (remaining := self._outro_remaining()):
                        self.sleep(min(0.2, remaining))
                remaining = self._outro_remaining()
                if not remaining:
                    break
                if self.click_resonance(time_out=min(10, remaining), outro=True)[0]:
                    if remaining := self._outro_remaining():
                        self.continues_normal_attack(min(0.8, remaining))
                    self.forte += 1
                    click = True
                if not self._outro_remaining():
                    break
                self.click_with_interval(0.1)
                if not self.liberation_available() and not self.resonance_available() and click:
                    break
                self.check_combat()
        if self.click_echo(time_out=2):
            self.switch_lock = time.time()
        self.continue_liberation = not liber

    def wait_switch(self):
        if self.has_intro and self.time_elapsed_accounting_for_freeze(self.switch_lock, True) < 2.5:
            return True
        return False

    def judge_frequncy_and_amplitude(self, gray, min_freq, max_freq, min_amp):
        height, width = gray.shape[:]
        if height == 0 or width < 64 or not np.array_equal(np.unique(gray), [0, 255]):
            return 0

        profile = np.sum(gray == 255, axis=0).astype(np.float32)
        profile -= np.mean(profile)
        n = np.abs(np.fft.fft(profile))
        amplitude = 0
        frequncy = 0
        i = 1
        while i < width:
            if n[i] > amplitude:
                amplitude = n[i]
                frequncy = i
            i += 1
        self.logger.info(f'计算共鸣回路能量，频率 {frequncy}，振幅 {amplitude}')
        return (min_freq <= frequncy <= max_freq) or amplitude >= min_amp

    def calculate_forte_num(self, forte_color, box, num=1, min_freq=39, max_freq=41, min_amp=50):
        cropped = box.crop_frame(self.task.frame)
        lower_bound, upper_bound = color_range_to_bound(forte_color)
        image = cv2.inRange(cropped, lower_bound, upper_bound)

        forte = 0
        height, width = image.shape
        step = int(width / num)

        forte = num
        left = step * (forte - 1)
        while forte > 0:
            gray = image[:, left:left + step]
            score = self.judge_frequncy_and_amplitude(gray, min_freq, max_freq, min_amp)
            if score:
                break
            left -= step
            forte -= 1
        self.logger.info(f'根据频率分析得出的共鸣回路能量为 {forte}')
        return forte

    def shorekeeper_auto_dodge(self):
        from src.char.ShoreKeeper import ShoreKeeper
        for i, char in enumerate(self.task.chars):
            if isinstance(char, ShoreKeeper):
                return char.auto_dodge(condition=self.flying)


carlotta_forte_color = {
    'r': (70, 100),  # Red range
    'g': (195, 225),  # Green range
    'b': (235, 255)  # Blue range
}  # 85,209,251
