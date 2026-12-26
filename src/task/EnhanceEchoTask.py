import os
import re
from copy import deepcopy
from datetime import datetime
from time import monotonic

from ok import FindFeature, og
from ok.feature.Box import get_bounding_box

from src.echo_tuning import recognition
from src.echo_tuning.dialogs import read_dialog
from src.echo_tuning.policy import XP_COST, XP_REFUND, default_rules, solve, validate_rules
from src.task.BaseWWTask import BaseWWTask
from src.task.resource_review import ResourceStep, active_task
from src.task.task_icons import task_icon


class EnhanceEchoTask(BaseWWTask, FindFeature):
    """A batch uses one frozen target. Only a verified transition authorizes the next action."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "⬆️ 批量强化声骸(游戏与回声语言必须为简体/繁体中文)"
        self.icon = task_icon('echo-upgrade')
        self.group_name = 'Echo Management'
        self.group_icon = task_icon('category-echo')
        self.description = '在背包中筛选声骸，按等级升序排列并排除稀有胚子。已锁定的 +0 声骸也会强化，不达标就标记弃置。'
        self.supported_languages = ['zh_CN']
        # Config verifies keys on load, including after restoring an older backup.
        self.default_config['Echo tuning'] = default_rules()
        self.config_type['Echo tuning'] = {'hidden': True}
        self.config_type['强化目标'] = {'type': 'button', 'text': '成品设置', 'callback': self.configure_tuning}
        self.config_description['强化目标'] = '设置必需词条、双暴要求和最低有效条数，启动任务时生效。'
        self.tuning_status = None

    def configure_tuning(self):
        from src.echo_tuning.ui import open_settings
        open_settings(self)

    def validate_config(self, key, value):
        if key == 'Echo tuning':
            try:
                validate_rules(value)
            except ValueError as error:
                return str(error)
        return super().validate_config(key, value)

    def tuning_rules(self):
        rules = deepcopy(self.config['Echo tuning'])
        validate_rules(rules)
        return rules

    def save_tuning_rules(self, rules):
        validate_rules(rules)
        self.config['Echo tuning'] = deepcopy(rules)

    def _start_batch(self):
        rules = self.tuning_rules()
        self.policy = solve(rules)
        self._folder = datetime.now().strftime('echo/%Y%m%d_%H%M%S_%f')
        self.tuning_status = dict(
            rules=rules, estimate=self.policy.estimate, minimum=rules['minimum'],
            spent_tuners=0, spent_xp=0, refund_tuners=0, refund_xp=0,
            successes=0, failures=0, stage=0, index=1, stats=(), valid=0,
            action='ready', reason='等待背包中的 +0 声骸',
        )
        self.info_set('成功声骸数量', 0)
        self.info_set('失败声骸数量', 0)
        self.log_info(self.description)

    def _publish(self, action, reason, **changes):
        # Replace the snapshot as one unit. The UI never reads a live OCR result.
        self.tuning_status = status = dict(self.tuning_status, action=action, reason=reason, **changes)
        self.info_set('强化进度', f"第 {status['index']} 件 · +{status['stage'] * 5} · "
                              f"有效 {status['valid']}/{status['minimum']}")
        self.info_set('判断', reason)

    def _observe(self, read, message, timeout=5, *, sent=False, on_review=None):
        previous = self.tuning_status
        step = ResourceStep(self, '批量强化声骸', f"第 {previous['index']} 件", sent=sent,
                            last=f"已确认 +{5 * previous['stage']}，有效 {previous['valid']} 条",
                            region=(.07, .08, .96, .93))

        def show_review():
            self._publish('review', message)
            if on_review:
                on_review()

        result = step.wait(read, message, timeout=timeout, on_review=show_review)
        if self.tuning_status['action'] == 'review':
            self._publish(previous['action'], previous['reason'])
        step.confirm('已核对声骸画面')
        return result

    def find_echo_enhance(self):
        return self.ocr(.82, .86, .97, .96, match=re.compile('^(培养|培養)$'))

    def is_0_level(self):
        # Return None for unreadable frames so a missing digit never means zero or end of batch.
        level = recognition.read_level(self, bag=True)
        return None if level is None else level == 0

    def _selected_zero(self):
        last = None

        def stable_level():
            nonlocal last
            zero = self.is_0_level()
            stable = zero is not None and zero == last
            last = zero
            return (zero,) if stable else None

        return self._observe(stable_level, '无法确认背包中选定的声骸等级')[0]

    def select_0_level_echo(self):
        # Returning to the bag can leave the previous item selected and scrolled into view.
        self.click(.13, .21, after_sleep=.25)
        if self._selected_zero():
            return True
        for _ in range(2):
            self.click(.35, .917, after_sleep=.35)
        self.click(.13, .21, after_sleep=.25)
        return self._selected_zero()

    def find_add_mat(self):
        return self.ocr(.09, .56, .38, .86, match=re.compile('^[阶階]段放入$'))

    def find_confirm(self):
        region = self.box_of_screen(.60, .65, .82, .82)
        if confirm := self.find_one('echo_enhance_confirm', box=region, threshold=.7):
            return [confirm]
        return self.ocr(box=region, match=re.compile('^[确確][认認]$'))

    def _advance(self, previous):
        level = len(previous) * 5
        target = level + 5

        def staged_materials():
            if recognition.read_level(self) != level:
                return None
            if previous and recognition.read_stats(self, len(previous)) != previous:
                return None
            return self.find_add_mat()

        add = self._observe(staged_materials, f'请确认当前等级为 +{level}、词条未变化并开启「阶段放入」')
        self.click(add)

        def preview():
            if recognition.read_preview(self, current=level) != target:
                return None
            return self.ocr(.10, .87, .35, .97, match=re.compile('^[强強]化[并並][调調][谐諧]$'))

        enhance = self._observe(preview, f'未确认 +{level} 到 +{target} 的放料预览或同步调谐，请检查材料与设置')
        self.click(enhance)
        return self._result(previous)

    def _result(self, previous):
        expected = len(previous) + 1
        handled = set()
        title_since = {}
        last = None
        reviewing = False

        def after_timeout():
            nonlocal reviewing, last
            reviewing, last = True, None

        def stable_result():
            nonlocal last
            rows = None
            if recognition.read_level(self) == expected * 5:
                rows = recognition.read_stats(self, expected)
            if rows and len(rows) == expected and rows[:-1] == previous:
                if rows == last:
                    return rows
                last = rows
                return None
            last = None
            if reviewing:
                return None
            dialog = read_dialog(self)
            if dialog:
                kind, button = dialog
                if kind.endswith('_title'):
                    kind = kind.removesuffix('_title')
                    now = monotonic()
                    if now - title_since.setdefault(kind, now) < .45:
                        return None
                # An anonymous footer and its title can fade in and out separately.
                if kind == 'return' and handled & {'upgrade', 'tune'}:
                    return None
                if kind not in handled and not (kind != 'overflow' and 'return' in handled):
                    handled.add(kind)
                    self.click(button)
            else:
                title_since.clear()
            return None

        return self._observe(stable_result, f'未确认 +{expected * 5} 的第 {expected} 条词条或前后读数不一致',
                             8, sent=True, on_review=after_timeout)

    def _flag(self, lock):
        names = ('echo_locked', 'echo_not_locked') if lock else ('echo_dropped', 'echo_not_dropped')
        # Sibling templates differ in size. Search the union so either template fits.
        boxes = [self.get_box_by_name(name) for name in names]
        area = get_bounding_box(boxes).scale(1.05)
        yes, no = (self.find_one(name, box=area, threshold=.7) for name in names)
        positive = yes.confidence if yes else 0.
        negative = no.confidence if no else 0.
        if max(positive, negative) < .78:
            return None
        if lock:
            # At 720p a closed padlock can score slightly higher on the open template.
            # Check for a dark gap on the right of the shackle before allowing C.
            if positive >= .85 and positive >= negative - .02 and recognition.shackle_closed(self.frame, boxes[0]):
                return True
            if negative - positive >= .02 and recognition.shackle_closed(self.frame, boxes[0]) is False:
                return False
            return None
        return positive > negative if abs(positive - negative) >= .02 else None

    def _mark(self, lock):
        # Z marks rejected Echoes directly, including automatically locked ones.
        # Only the discard icon matters on this path. Never toggle C to unlock first.
        key, label = ('c', '锁定') if lock else ('z', '弃置')
        rows = self.tuning_status['stats']
        last = None

        def status():
            nonlocal last
            marked = self._flag(lock)
            stable = marked is not None and last == marked
            last = marked
            if not stable or recognition.read_level(self) != len(rows) * 5:
                return None
            # Before toggling a flag, also check the row pairing with full text detection.
            if recognition.read_stats(self, len(rows), verify=True) != rows:
                return None
            return 'marked' if marked else 'unmarked'

        if self._observe(status, f'未确认声骸词条或{label}状态') == 'unmarked':
            self.send_key(key)
            self._observe(lambda: status() == 'marked', f'尚未确认{label}成功', sent=True)

    def _finish_echo(self, decision):
        lock = decision.action == 'lock'
        self._mark(lock)
        state = self.tuning_status
        stage = state['stage']
        if lock:
            updates = dict(successes=state['successes'] + 1)
            self.info_incr('成功声骸数量')
        else:
            updates = dict(failures=state['failures'] + 1,
                           refund_xp=state['refund_xp'] + XP_REFUND[stage - 1],
                           refund_tuners=state['refund_tuners'] + 3 * stage)
            self.info_incr('失败声骸数量')
        self._publish(decision.action, decision.reason, **updates)
        echo = self.box_of_screen(.08, .09, .38, .55).crop_frame(self.frame)
        outcome = 'success' if lock else 'failed'
        self.screenshot(name=f"{self._folder}/{outcome}/{state['index']}_Lv{stage * 5}", frame=echo.copy())
        if lock and state['rules']['pause']:
            self.log_info('已锁定达标声骸，任务暂停', notify=True)
            (active_task(self) or self).pause()
            # The user may already have returned to the bag while inspecting the result.
            self.next_frame()
            if self.find_echo_enhance():
                return
        self.send_key('esc')
        self._observe(self.find_echo_enhance, '未确认已返回声骸背包')

    def _enhance_one(self):
        rows = ()
        for i in range(5):
            rows = self._advance(rows)
            decision = self.policy.decide(rows)
            state = self.tuning_status
            spent = XP_COST[i] - (XP_COST[i - 1] if i else 0)
            self._publish('continue' if decision.action == 'continue' else 'ready',
                          decision.reason, stage=i + 1, stats=rows, valid=decision.valid,
                          spent_xp=state['spent_xp'] + spent, spent_tuners=state['spent_tuners'] + 10)
            if decision.action != 'continue':
                self._finish_echo(decision)
                return

    def run(self):
        self._start_batch()
        self._observe(self.find_echo_enhance, '请在背包中筛选声骸并按等级升序排列')
        while self.select_0_level_echo():
            state = self.tuning_status
            self._publish('ready', '已选中 +0 声骸', stage=0, stats=(), valid=0,
                          index=state['successes'] + state['failures'] + 1)
            button = self._observe(self.find_echo_enhance, '未找到声骸培养按钮')
            self.click(button)
            self._enhance_one()

        state = self.tuning_status
        message = f"未找到更多 +0 声骸。本批锁定 {state['successes']} 件，标记弃置 {state['failures']} 件。"
        self.log_info(message, notify=True)
        if state['successes']:
            folder = os.path.join((og.config or {}).get('screenshots_folder') or 'screenshots', self._folder)
            if os.path.isdir(folder):
                try:
                    os.startfile(os.path.abspath(folder))
                except OSError as error:
                    self.log_warning(f'无法打开本批截图目录 {error}')
