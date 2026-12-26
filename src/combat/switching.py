"""Switch priorities are independent of key dispatch and character handoff."""
import logging

from ok import Logger
from src.char.BaseChar import SwitchPriority
from src.coco.characters.base import switch_priority as coco_switch_priority

logger = Logger.get_logger('src.task.BaseCombatTask')
MAX_SUPPORT_CHAIN_WITHOUT_INTRO = 1  # support-to-support switches without intro before returning to main DPS


def hud_complete(task, count):
    """The party HUD infers a slot from the first missing number."""
    roster = getattr(task, 'chars', ())
    return count >= sum(char is not None for char in roster)


class SwitchEvidence:
    """Count only independent target observations while the HUD is obscured."""

    def __init__(self):
        self.candidate = None

    def confirmed(self, task, team, target):
        visible, index, count = team
        if not visible or index != target:
            self.candidate = None
            return False
        if hud_complete(task, count):
            self.candidate = None
            return True
        executor = getattr(task, 'executor', None)
        observed = getattr(executor, '_last_frame_time', None)
        if not observed:
            return False
        previous = self.candidate
        self.candidate = (target, observed)
        return previous is not None and previous[0] == target and previous[1] != observed


class SwitchSelection:
    def _oldest_switch_target(self, chars):
        chars = [char for char in chars if char is not None]
        if not chars:
            return None
        return min(chars, key=lambda char: (char.last_switch_in_time, char.index))

    def _unbuffed_support_target(self, candidates, allow_healer=True):
        role_order = ('is_healer', 'is_sub_dps') if allow_healer else ('is_sub_dps',)
        for role in role_order:
            target = self._oldest_switch_target([
                char for char in candidates
                if getattr(char, role) and char.buff_time > 0 and not char.has_buff()
            ])
            if target:
                return target
        return None

    def _switch_rule_3_target(self, candidates, allow_healer=True):
        unbuffed_support = self._unbuffed_support_target(candidates, allow_healer)
        if unbuffed_support:
            return unbuffed_support

        main_dps = [char for char in candidates if char.is_main_dps]
        if main_dps:
            return self._oldest_switch_target(main_dps)

        return self._oldest_switch_target(candidates)

    def _target_has_switch_cd(self, char):
        return char.time_elapsed_accounting_for_freeze(char.last_switch_time) <= 1

    def _log_switch_candidate(self, char, priority):
        # Team code can override these reads. Only the formatting is optional.
        buff_active = char.has_buff()
        buff_remaining = self._buff_remaining(char) if buff_active else 0
        switch_cd = char.last_switch_time >= 0 and self._target_has_switch_cd(char)
        char_type = char.char_type
        buff_time = char.buff_time
        if not logger.logger.isEnabledFor(logging.DEBUG):
            return
        logger.debug(
            f'切换候选角色 {char}，槽位 {char.index}，定位 {char_type}，'
            f'优先级 {priority}，增益生效 {buff_active}，剩余 {buff_remaining:.2f} 秒，'
            f'增益时长 {buff_time} 秒，上次获得增益的时间 {char.last_buff_time:.3f}，'
            f'处于切换冷却 {switch_cd}，上次切换时间 {char.last_switch_time:.3f}')

    def _log_switch_choice(self, current_char, target, has_intro, reason):
        logger.info(
            f'切换选择结果，当前角色 {current_char}（{current_char.char_type}），'
            f'目标角色 {target}（{target.char_type}），触发变奏技能 {has_intro}，原因 {reason}')
        return target

    def _buff_remaining(self, char):
        if char.buff_time <= 0 or not char.has_buff():
            return 0
        return max(0, char.buff_time - char.time_elapsed_accounting_for_freeze(char.last_buff_time))

    def _lowest_buff_remaining_target(self, candidates):
        buffers = [char for char in candidates if not char.is_main_dps and char.buff_time > 0]
        if not buffers:
            return None
        return min(buffers, key=lambda char: (self._buff_remaining(char), char.last_switch_in_time, char.index))

    def _unbuffed_non_main_target(self, current_char, candidates):
        if current_char.is_main_dps or current_char.buff_time <= 0:
            return None
        unbuffed_non_main = [
            char for char in candidates
            if not char.is_main_dps and char.buff_time > 0
               and not char.has_buff()
        ]
        return self._oldest_switch_target(unbuffed_non_main)

    def _choose_intro_switch_target(self, candidates):
        unbuffed_support = self._unbuffed_support_target(candidates)
        if unbuffed_support:
            return unbuffed_support

        role_order = ('is_main_dps', 'is_sub_dps', 'is_healer')
        for char_type in role_order:
            target = self._oldest_switch_target([char for char in candidates if getattr(char, char_type)])
            if target:
                return target
        return None

    def _choose_switch_target_by_buff_time(self, current_char, candidates):
        if not candidates:
            return current_char

        if current_char.is_main_dps:
            lowest_buff_remaining = self._lowest_buff_remaining_target(candidates)
            if lowest_buff_remaining:
                return lowest_buff_remaining

        if self._support_chain_limit_reached(current_char):
            main_dps = [char for char in candidates if char.is_main_dps]
            if main_dps:
                return self._oldest_switch_target(main_dps)

        unbuffed_non_main = self._unbuffed_non_main_target(current_char, candidates)
        if unbuffed_non_main:
            return unbuffed_non_main

        if current_char.is_sub_dps or current_char.is_healer:
            main_dps = [char for char in candidates if char.is_main_dps]
            if main_dps:
                return self._oldest_switch_target(main_dps)

        return self._switch_rule_3_target(candidates)

    def _support_chain_limit_reached(self, current_char):
        """True when a support was itself reached by a support-to-support switch without intro.

        Supports only count as buffed after leaving with full concerto. When they keep
        leaving early, unbuffed supports would hand the field to each other and the
        main DPS never gets a turn, so allow one such hand-off and then return.
        """
        return (not current_char.is_main_dps
                and getattr(self, 'support_chain_without_intro', 0) >= MAX_SUPPORT_CHAIN_WITHOUT_INTRO)

    def _record_switch_chain(self, current_char, switch_to, has_intro):
        if has_intro or current_char.is_main_dps or switch_to.is_main_dps:
            self.support_chain_without_intro = 0
        else:
            self.support_chain_without_intro = getattr(self, 'support_chain_without_intro', 0) + 1

    def switchable(self, char):
        return True

    def _choose_switch_target(self, current_char, has_intro, target_low_con=False):
        candidates = [
            char for char in self.chars
            if char is not None and char != current_char and self.switchable(char)
        ]
        if not candidates:
            return current_char

        prioritized_candidates = []
        locked_healers = []
        for char in candidates:
            switch_priority = char.get_switch_priority(current_char=current_char, has_intro=has_intro,
                                                       target_low_con=target_low_con)
            switch_priority = coco_switch_priority(char, switch_priority, current_char)
            if char.healer_full_con_switch_locked():
                if switch_priority > SwitchPriority.NO:
                    locked_healers.append(char)
                switch_priority = SwitchPriority.NO
            self._log_switch_candidate(char, switch_priority)
            if switch_priority > SwitchPriority.NO:
                prioritized_candidates.append((switch_priority, char))

        if not prioritized_candidates:
            if locked_healers and (not current_char.is_healer or has_intro):
                target = min(locked_healers, key=lambda char: (
                    char.HEALER_FULL_CON_SWITCH_LOCKOUT
                    - char.time_elapsed_accounting_for_freeze(char.last_full_con_switch_time),
                    char.last_switch_in_time, char.index))
                return self._log_switch_choice(current_char, target, has_intro, '优先选择即将解除切换锁定的治疗角色')
            return self._log_switch_choice(
                current_char, current_char, has_intro, '没有可切换的队友')

        highest_priority = max(priority for priority, _ in prioritized_candidates)
        candidates = [char for priority, char in prioritized_candidates if priority == highest_priority]

        if has_intro:
            if highest_priority >= SwitchPriority.MUST:
                target = self._oldest_switch_target(candidates) or current_char
                return self._log_switch_choice(
                    current_char, target, has_intro, f'候选角色的最高优先级为 {highest_priority}')
            target = self._choose_intro_switch_target(candidates) or current_char
            if target != current_char and not target.is_main_dps and not target.has_buff():
                reason = '优先让增益已失效的辅助角色触发变奏技能'
            else:
                reason = '变奏技能就绪，按主输出、副输出、治疗角色的顺序选择'
            return self._log_switch_choice(current_char, target, has_intro, reason)

        candidates_without_switch_cd = [char for char in candidates if not self._target_has_switch_cd(char)]
        if candidates_without_switch_cd:
            candidates = candidates_without_switch_cd

        chain_limited = self._support_chain_limit_reached(current_char)
        target = self._choose_switch_target_by_buff_time(current_char, candidates)
        if chain_limited and target.is_main_dps:
            reason = '无变奏辅助交接已达上限，切回主输出角色'
        elif target != current_char and not target.is_main_dps and not target.has_buff():
            reason = '优先选择增益已失效的辅助角色'
        elif current_char.is_main_dps and not target.is_main_dps:
            reason = '选择增益剩余时间最短的辅助角色'
        elif not current_char.is_main_dps and target.is_main_dps:
            reason = '辅助增益仍在生效，切回主输出角色'
        else:
            reason = '按默认角色顺序选择'
        return self._log_switch_choice(current_char, target, has_intro, reason)
