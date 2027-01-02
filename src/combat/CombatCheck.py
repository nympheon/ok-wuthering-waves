import re
import time

import cv2
import numpy as np

from ok import find_boxes_by_name, Logger, calculate_color_percentage, TaskDisabledException
from ok import find_color_rectangles, get_mask_in_color_range, is_pure_black
from src import text_white_color
from src.Labels import Labels
from src.coco.recorder.timing import note_count, note_log_signal, note_log_visual, timed_task_method
from src.combat.frame_vote import confirm_state, target_and_health
from src.combat.health_bar import local_health_bars
from src.task.BaseWWTask import BaseWWTask

logger = Logger.get_logger(__name__)
# 云游戏血条消失后仍视为战斗中的秒数, 之后才检查结束条件(声骸识别)
CLOUD_HEALTH_LOST_GRACE = 3
# 云游戏锁定图标: 锁定时骷髅外圈为金色, 未锁定为灰色。视频压缩后 has/no_target_cloud 模板分数只差约 0.01,
# 只用模板定位图标(位置随角色技能栏布局变化), 再看图标内金色像素占比判断是否锁定。
CLOUD_LOCK_SEARCH_BOX = (0.62, 0.85, 0.84, 0.95)
CLOUD_LOCK_GOLD_RATIO = 0.02
# 云游戏画面有串流延迟, 中键锁定后要等更久才能看到金圈, 点得太快会把刚锁定的目标又切掉
CLOUD_RETARGET_INTERVAL = 0.8
CLOUD_RETARGET_SETTLE = 0.4
# PC 重锁: 中键是锁定/解锁切换键。点完如果立刻用点击前的旧帧判定, 就会以为还没锁上
# 而再点一次, 而锁定状态下再按中键会解除锁定, 于是形成"锁上-解除"的高频振荡
# (日志里每 0.6s 一条 target lost)。所以点完先等锁定生效、刷新帧, 再判定。
RETARGET_SETTLE = 0.2
RETARGET_CLICK_INTERVAL = 0.45
# 串流血条的渐变/压缩会让同一条血条仅约 60% 像素落在颜色范围内。
CLOUD_HEALTH_BAR_FILL = 0.6


class CombatCheck(BaseWWTask):

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._in_combat = False
        self.skip_combat_check = False
        self.boss_lv_template = None
        self.boss_lv_mask = None
        self._in_liberation = False  # return True
        self.has_count_down = False
        self.sleep_check_interval = 0.4
        self.last_out_of_combat_time = 0
        self.boss_lv_box = None
        self.boss_health_box = None
        self.boss_health = None
        self.last_break_check_time = 0
        self.out_of_combat_reason = ""
        self.last_in_realm_not_combat = 0
        self._last_liberation = 0
        self.target_enemy_time_out = 3
        self.switch_char_time_out = 5
        self.combat_end_condition = None
        self.has_lavitator = False
        self.target_enemy_error_notified = False
        self._cloud_health_lost_at = 0
        self.cds = {
        }
        self.esc_count = 0
        self.can_break = False
        self._last_f_break_done_at = 0.0

    @property
    def in_liberation(self):
        return self._in_liberation

    @in_liberation.setter
    def in_liberation(self, value):
        self._in_liberation = value
        if value:
            self._last_liberation = time.time()

    def on_combat_check(self):
        return True

    def reset_to_false(self, reason=""):
        self.out_of_combat_reason = reason
        self.do_reset_to_false()
        return False

    def do_reset_to_false(self):
        self.cds = {}
        self._in_combat = False
        self.skip_combat_check = False
        self.boss_lv_mask = None
        self.esc_count = 0
        self.boss_lv_template = None
        self.in_liberation = False  # return True
        self.has_count_down = False
        self.last_out_of_combat_time = 0
        self.boss_lv_box = None
        self.boss_health = None
        self.boss_health_box = None
        self._cloud_health_lost_at = 0
        self.last_in_realm_not_combat = 0
        self.has_lavitator = False
        self.can_break = False
        self._last_f_break_done_at = 0.0
        self._break_from_log = False
        self.scene.set_not_in_combat()
        return False

    def _has_f_break_prompt(self):
        return bool(
            self.find_one('f_break', box=self.box_of_screen(0.2, 0.2, 0.75,
                                                            0.8, hcenter=True, vcenter=True), target_height=720)
            and not self.is_pick_f()
        )

    def check_f_break(self):
        if self.can_break:
            return True
        if self.find_one(Labels.f_break_full, threshold=0.92):
            self.logger.debug('检测到完整的 F 键破韧提示（f_break_full）')
            self.can_break = True
            return True
        log_brk = getattr(self, 'log_break_active', None)
        if (not self._in_liberation and log_brk is not None
                and log_brk(since=getattr(self, '_last_f_break_done_at', 0.0)) is True
                and self._has_f_break_prompt()):
            note_count(self, 'log_break_hits')
            self.can_break = True
            self._break_from_log = True
            return True
        if not self.can_break and not self._in_liberation and time.time() - self.last_break_check_time > 1:
            self.last_break_check_time = time.time()
            if confirm_state(self, self._has_f_break_prompt, target=True, frames=2):
                self.can_break = True
                return True

    def f_break(self):
        if self.can_break and getattr(self, '_break_from_log', False):
            # A switch may have delayed the actual F press until the prompt changed.
            self.can_break = self._has_f_break_prompt()
            self._break_from_log = False
        if self.can_break or self.check_f_break():
            start = time.time()
            while time.time() - start < 0.5 or (time.time() - start < 5 and (self.can_break or self.check_f_break())):
                self.send_key('f', after_sleep=0.1)
                self.click(after_sleep=0.1)
                self.can_break = False
                self._break_from_log = False
            self._last_f_break_done_at = time.time()
            return True

    def check_count_down(self):
        count_down_area = self.box_of_screen_scaled(3840, 2160, 1820, 266, 2100,
                                                    340, name="check_count_down", hcenter=True)
        count_down = self.calculate_color_percentage(text_white_color,
                                                     count_down_area)

        if self.has_count_down:
            if count_down < 0.03:
                numbers = self.ocr(box=count_down_area, match=count_down_re)
                if self.debug:
                    self.screenshot(f'count_down disappeared {count_down:.2f}%')
                logger.info(f'倒计时已消失，识别数字 {numbers}，颜色占比 {count_down:.2f}%')
                if not numbers:
                    self.has_count_down = False
                    return False
                else:
                    return True
            else:
                return True
        else:
            if count_down > 0.03:
                numbers = self.ocr(box=count_down_area, match=count_down_re)
                if numbers:
                    self.has_count_down = True
                logger.info(f'设置倒计时状态为 {self.has_count_down}，识别数字 {numbers}，颜色占比 {count_down:.2f}%')
            return self.has_count_down

    @property
    def target_area_box(self):
        return self.box_of_screen(0.1, 0.10, 0.9, 0.9, hcenter=True, name="target_area_box")

    def is_boss(self):
        return self.find_one('boss_break_shield') or self.find_one('boss_break_lock')

    def check_combat_end(self, has_health):
        if self.combat_end_condition is not None and self.combat_end_condition():
            return self.reset_to_false(reason='end condition reached')
        return None

    def do_check_in_combat(self, target):
        if self.in_liberation:
            return True
        if self._in_combat:
            if self.scene.in_combat() is not None:
                return self.scene.in_combat()
            self.check_f_break()
            if current_char := self.get_current_char():
                if current_char.skip_combat_check():
                    return self.scene.set_in_combat()
            if not self.on_combat_check():
                self.log_info(self.tr('on_combat_check failed'))
                return self.reset_to_false(reason='on_combat_check failed')
            check_started = time.monotonic()
            locked, has_health = target_and_health(self)
            if locked:
                self.last_in_realm_not_combat = 0
                return self.scene.set_in_combat()
            if self.is_browser() and self.cloud_health_bar_grace(has_health):
                # 云游戏: 未锁定但敌人血条仍在(或刚消失不久)即视为战斗中,
                # 且要先于结束条件判断, 避免技能特效/血条闪烁让声骸识别误判战斗结束
                self.last_in_realm_not_combat = 0
                return self.scene.set_in_combat()
            end_status = self.check_combat_end(has_health)
            if end_status is not None:
                return end_status
            since = getattr(self, 'combat_start', 0)
            if not has_health and since:
                state = self.log_state()
                if state is not None:
                    if self._revive_hint_confirmed(state, since):
                        return self.reset_to_false(reason='revive popup')
                    if (state.in_fight is False and state.in_fight_at >= since + 0.5
                            and not getattr(self, '_abyss_combat_active', False)
                            and state.recent_event('infight', state.in_fight_at)):
                        note_log_signal(self, 'fight_end', state, state.in_fight_at, used=True)
                        return self.reset_to_false(reason='log NotifyInFight false')
            budget = 30 if has_health else self.target_enemy_time_out
            retarget_timeout = max(0, budget - (time.monotonic() - check_started))
            note_count(self, 'relock_attempts')
            if self.target_enemy(wait=True, time_out=retarget_timeout, check_health=has_health):
                note_count(self, 'relock_recovered')
                logger.debug('重新锁定敌人成功')
                return self.scene.set_in_combat()
            if self.should_check_monthly_card() and self.handle_monthly_card():
                return self.scene.set_in_combat()
            logger.info('锁定敌人失败，重新检查战斗是否结束')
            return self.reset_to_false(reason='target enemy failed')
        else:
            from src.task.AutoCombatTask import AutoCombatTask
            chars_loaded = self.load_chars()
            has_target = self.has_target()
            if not has_target and target:
                self.log_debug('尝试锁定敌人')
                self.middle_click(after_sleep=0.1)
            in_combat = has_target or ((self.config.get('Auto Target') or not isinstance(self,
                                                                                         AutoCombatTask)) and self.check_health_bar())
            if in_combat:
                if not has_target and not self.target_enemy(wait=True):
                    if not self.target_enemy_error_notified:
                        self.target_enemy_error_notified = True
                        self.log_error(self.tr('Target enemy failed, please disable Nvidia/AMD Filter or Sharpening!'),
                                       notify=True)
                    return False
                self.has_lavitator = self.find_one('edge_levitator', threshold=0.65)
                self.log_info(self.tr('enter combat {has_lavitator}').format(has_lavitator=self.has_lavitator))
                self._in_combat = chars_loaded or self.load_chars()
                return self._in_combat

    def _revive_hint_confirmed(self, state, since):
        stamp = state.revive_popup_at if state.revive_popup_open else 0
        if not stamp:
            # HpIsZero has no actor identity. A hidden party HUD justifies a
            # template recheck, never assuming the player or a boss died.
            hp_zero = state.recent_event('hp_zero', since)
            if not hp_zero or self.in_team()[0]:
                return False
            stamp = hp_zero['t']
        if stamp < since or stamp <= getattr(self, '_revive_checked_at', 0):
            return False
        self._revive_checked_at = stamp
        note_log_signal(self, 'revive', state, stamp, used=True)
        self.next_frame()
        if not self.in_team()[0] and self.find_one('revive_confirm_hcenter_vcenter', threshold=0.8):
            note_log_visual(self, 'revive', since)
            return True
        return False

    def in_combat(self, target=False):
        self.in_sleep_check = True
        try:
            return self.do_check_in_combat(target)
        except TaskDisabledException:
            raise
        except Exception as e:
            logger.error('检查战斗状态时出错', e)
        finally:
            self.in_sleep_check = False

    def log_time(self, start, name):
        logger.debug(f'检测项目 {name}，耗时 {time.time() - start} 秒')
        return True

    def ocr_lv_text(self):
        lvs = self.ocr(box=self.target_area_box,
                       match=re.compile(r'lv\.\d{1,3}', re.IGNORECASE),
                       target_height=540, name='lv_text')
        return lvs

    def get_target_names(self):
        has_name = 'has_target'
        no_name = 'no_target'
        if self.is_browser():
            has_name += '_cloud'
            no_name += '_cloud'
        elif self.width == 1600:
            has_name += '_169'
            no_name += '_169'
        return has_name, no_name

    def allow_target_box_short_combat_check(self):
        if hasattr(self, 'get_current_char') and (current_char := self.get_current_char(raise_exception=False)):
            return getattr(current_char, 'target_box_short_combat_check', False)
        return False

    def has_target(self, double_check=False):
        if self.is_browser():
            return self.cloud_has_target()
        threshold = 0.6
        has_name, no_name = self.get_target_names()
        best = self.find_best_match_in_box(self.get_box_by_name(has_name).scale(1.1), [has_name, no_name],
                                           threshold=threshold)
        if not best:
            best = self.find_best_match_in_box(self.get_box_by_name('box_target_enemy_long'),
                                               [has_name, no_name],
                                               threshold=threshold)
        if not best:
            best = self.find_best_match_in_box(self.get_box_by_name('target_box_long2'), [has_name, no_name],
                                               threshold=threshold)
        if not best and self.allow_target_box_short_combat_check() and self.find_best_match_in_box(
                self.get_box_by_name('target_box_short'), [has_name, no_name], threshold=threshold):
            return True

        if not best:
            best = self.find_best_match_in_box(self.get_box_by_name(has_name).scale(1.1, 2.0),
                                               [has_name, no_name],
                                               threshold=threshold)
            # 深塔、矩阵、海墟里 esc 是暂停菜单、会把结算页按掉, 不这样修
            if best and self.esc_count == 0 and not getattr(self, '_abyss_combat_active', False):
                if double_check:
                    logger.error('尝试处理熊形声骸技能导致的异常')
                    self.send_key('esc', after_sleep=2)
                    self.send_key('esc', after_sleep=1.5)
                    self.esc_count = 1
                    return False
                else:
                    self.sleep(1)
                    return self.has_target(double_check=True)
        return best and best.name == has_name

    def cloud_health_bar_grace(self, has_health, grace=CLOUD_HEALTH_LOST_GRACE):
        """云游戏: 血条可见, 或消失未超过 grace 秒(低血量/特效/压缩导致的闪烁), 返回 True。"""
        now = time.time()
        if has_health:
            self._cloud_health_lost_at = 0
            return True
        if not self._cloud_health_lost_at:
            self._cloud_health_lost_at = now
        return now - self._cloud_health_lost_at < grace

    def cloud_lock_icon_gold_ratio(self):
        """云游戏: 定位锁定图标, 返回其中金色像素占比; 找不到图标返回 None。"""
        icon = self.find_best_match_in_box(self.box_of_screen(*CLOUD_LOCK_SEARCH_BOX), list(self.get_target_names()),
                                           threshold=0.6)
        if not icon or self.frame is None:
            return None
        crop = self.frame[icon.y:icon.y + icon.height, icon.x:icon.x + icon.width]
        if crop.size == 0:
            return None
        gold = cv2.inRange(cv2.cvtColor(crop, cv2.COLOR_BGR2HSV), (15, 90, 150), (35, 255, 255))
        return np.count_nonzero(gold) / gold.size

    def cloud_has_target(self):
        """云游戏: 锁定图标外圈为金色即已锁定。"""
        ratio = self.cloud_lock_icon_gold_ratio()
        return ratio is not None and ratio >= CLOUD_LOCK_GOLD_RATIO

    def target_visible(self):
        """PC 看锁定图标; 云游戏锁定图标或敌人血条(如 boss 入场后出现)任一可见即可。"""
        if self.is_browser():
            return self.has_target() or self.check_health_bar()
        return self.has_target()

    def target_enemy(self, wait=True, time_out=None, check_health=False):
        if not wait:
            self.middle_click()
            return
        start = time.monotonic()
        if self.target_visible():
            return True
        timeout = self.target_enemy_time_out if time_out is None else time_out
        return self._retry_target(start, timeout, check_health)

    def _log_lock_hint(self, clicked_at):
        if not clicked_at:
            return False
        state = self.log_state()
        if (state is None or state.camera_mode != 'LockOn' or state.camera_mode_at < clicked_at
                or state.camera_mode_at <= getattr(self, '_lock_checked_at', 0)
                or not state.recent_event('cam', state.camera_mode_at)):
            return False
        self._lock_checked_at = state.camera_mode_at
        note_log_signal(self, 'relock', state, state.camera_mode_at, used=True)
        return True

    @timed_task_method('relock')
    def _retry_target(self, start, timeout, check_health):
        logger.info(f'丢失目标，尝试重新锁定，超时设为 {timeout} 秒')
        health_lost_start = None
        is_browser = self.is_browser()
        if is_browser:
            interval, settle = CLOUD_RETARGET_INTERVAL, CLOUD_RETARGET_SETTLE
        else:
            interval, settle = RETARGET_CLICK_INTERVAL, RETARGET_SETTLE
        clicked_at = 0.0
        while time.monotonic() - start < timeout:
            # 点锁定键 -> 等游戏应用锁定 -> 刷新帧 -> 再判定。
            # 不能用点击前的旧帧判定后马上补点: 已锁定时再按中键会解除锁定。
            # 使用 BaseTask.sleep 避免经由 BaseWWTask.sleep -> check_for_monthly_card 重入 in_combat。
            if not is_browser and self._log_lock_hint(clicked_at):
                self.next_frame()
                if self.target_visible():
                    note_log_visual(self, 'relock', clicked_at)
                    return True
            attempted_at = time.time()
            if self.middle_click(interval=interval):
                clicked_at = attempted_at
                remaining = timeout - (time.monotonic() - start)
                if remaining > 0:
                    super(BaseWWTask, self).sleep(min(settle, remaining))
            self.next_frame()
            if self.target_visible():
                if clicked_at:
                    note_log_visual(self, 'relock', clicked_at)
                return True
            if check_health:
                # 云游戏分支的 target_visible() 已在当前帧检查过 check_health_bar()，避免重复识图
                if is_browser or not self.check_health_bar():
                    if health_lost_start is None:
                        health_lost_start = time.monotonic()
                    elif time.monotonic() - health_lost_start > 1.2:
                        logger.info('重新锁定目标时血条消失')
                        return False
                else:
                    health_lost_start = None
        return False

    def has_health_bar(self):
        if self._in_combat:
            min_height = self.height_of_screen(9 / 2160)
            max_height = min_height * 3
            min_width = self.width_of_screen(12 / 3840)
        else:
            min_height = self.height_of_screen(9 / 2160)
            max_height = min_height * 3
            min_width = self.width_of_screen(100 / 3840)

        browser = self.is_browser()
        frame = self.frame
        boxes = local_health_bars(getattr(self, 'executor', None), frame, enemy_health_color_red, min_width, min_height,
                                  max_height, browser)
        if boxes is None:
            boxes = find_color_rectangles(frame, enemy_health_color_red, min_width, min_height,
                                          max_height=max_height, threshold=CLOUD_HEALTH_BAR_FILL if browser else 0.95)
        if browser:
            # 放宽颜色填充后仍要求横向条形, 排除伤害数字和零散红色特效。
            boxes = [box for box in boxes if box.width >= box.height * 3]

        if len(boxes) > 0:
            self.draw_boxes('enemy_health_bar_red', boxes, color='blue')
            return True
        else:
            # PC 窄于 16:9 时，Boss 血条仍贴近顶边，垂直居中会把搜索框移到血条下方。
            center_y = browser or self.width * 9 >= self.height * 16
            boxes = find_color_rectangles(frame, boss_health_color, min_width, min_height * 1.3,
                                          box=self.box_of_screen(1269 / 3840, 58 / 2160, 2533 / 3840, 200 / 2160,
                                                                 hcenter=True, vcenter=center_y),
                                          threshold=0.85 if browser else 0.95)
            if len(boxes) == 1:
                self.boss_health_box = boxes[0]
                self.boss_health_box.width = 10
                self.boss_health_box.x += 6
                self.boss_health = self.boss_health_box.crop_frame(frame)
                self.draw_boxes('boss_health', boxes, color='blue')
                return True
        return False

    def check_health_bar(self):
        return self.has_health_bar() or self.is_boss()

    def keep_boss_text_white(self):
        cropped = self.boss_lv_box.crop_frame(self.frame)
        mask, area = get_mask_in_color_range(cropped, boss_white_text_color)
        if area / mask.shape[0] * mask.shape[1] < 0.05:
            mask, area = get_mask_in_color_range(cropped, boss_orange_text_color)
            if area / mask.shape[0] * mask.shape[1] < 0.05:
                mask, area = get_mask_in_color_range(cropped,
                                                     boss_red_text_color)
                if area / mask.shape[0] * mask.shape[1] < 0.05:
                    logger.error('未找到颜色匹配的首领名称')
                    return None, 0
        return cropped, mask


count_down_re = re.compile(r'\d\d')


def keep_only_white(frame):
    frame[frame != 255] = 0
    return frame


target_enemy_color_yellow = {
    'r': (0x84, 0xAD),  # Red range
    'g': (0x84, 0xAF),  # Green range
    'b': (0x20, 0x6F)  # Blue range
}  # 207,75,60

enemy_health_color_red = {
    'r': (174, 225),  # Red range
    'g': (55, 85),  # Green range
    'b': (55, 76)  # Blue range
}  # 207,75,60

enemy_health_color_black = {
    'r': (10, 55),  # Red range
    'g': (28, 50),  # Green range
    'b': (18, 70)  # Blue range
}

boss_white_text_color = {
    'r': (200, 255),  # Red range
    'g': (200, 255),  # Green range
    'b': (200, 255)  # Blue range
}

boss_orange_text_color = {
    'r': (218, 218),  # Red range
    'g': (178, 178),  # Green range
    'b': (68, 68)  # Blue range
}

boss_red_text_color = {
    'r': (200, 230),  # Red range
    'g': (70, 90),  # Green range
    'b': (60, 80)  # Blue range
}

boss_health_color = {
    'r': (245, 255),  # Red range
    'g': (30, 185),  # Green range
    'b': (4, 75)  # Blue range
}

aim_color = {
    'r': (150, 213),  # Red range
    'g': (148, 185),  # Green range
    'b': (22, 62)  # Blue range
}
