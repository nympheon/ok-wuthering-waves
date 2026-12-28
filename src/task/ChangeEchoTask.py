# ChangeEchoTask.py
import re
import time
import os


from ok import FindFeature, Logger
from src.echo_tuning.recognition import read_level
from src.task.resource_review import ResourceStep
from src.task.BaseWWTask import BaseWWTask
from src.task.task_icons import task_icon

logger = Logger.get_logger(__name__)

number_pattern = re.compile(r"^[\d.%]+$")


class ChangeEchoTask(BaseWWTask, FindFeature):

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "🎛️ 批量修改声骸主属性(仅支持简中游戏语言)"
        self.icon = task_icon('echo-tuning')
        self.group_name = 'Echo Management'
        self.group_icon = task_icon('category-echo')
        self.description = "点击B进入背包, 在过滤器中选择需要修改主属性的声骸, 并按照等级从0排序后开始."
        self.supported_languages = ["zh_CN"]
        self.fail_reason = ""
        self.add_text_fix(
            {'凝夜自霜': '凝夜白霜', '主属性灭伤害加成': '主属性湮灭伤害加成', "灭伤害加成": "主属性湮灭伤害加成",
             '主属性行射伤害加成': '主属性衍射伤害加成'})
        self.default_config.update({
            '目标属性': '攻击',
        })
        self.config_type["目标属性"] = {'type': "drop_down",
                                        'options': ['攻击', '暴击伤害', '暴击', '生命', '防御',
                                                    '共鸣效率', "冷凝伤害加成",
                                                    "热熔伤害加成",
                                                    "导电伤害加成",
                                                    "气动伤害加成", "衍射伤害加成", "湮灭伤害加成", ]}

    def find_echo_enhance(self):
        return self.ocr(0.82, 0.86, 0.97, 0.96, match='培养')

    def is_0_level(self):
        level = read_level(self, bag=True)
        return level == 0 if level is not None else None

    def run(self):
        self.info_set('成功声骸数量', 0)
        target_main = self.config.get('目标属性')
        while True:
            step = ResourceStep(self, '主属性重构', target_main, region=(.63, .17, .99, .95))

            def selected():
                enhance = self.find_echo_enhance()
                if enhance and (zero := self.is_0_level()) is not None:
                    return zero, enhance

            zero, enhance = step.wait(selected, '无法确认背包中的声骸等级')
            if not zero:
                total = self.info_get('成功声骸数量')
                step.confirm(f'本批已重构 {total} 件，没有更多 +0 声骸')
                if self.debug:
                    self.screenshot('无可强化声骸')
                self.log_info(self.tr('No more Echoes to modify. Finished! Enhanced: {total}, matching: {matching}').format(total=total, matching=self.info_get('成功声骸数量')),
                              notify=True)
                if self.info_get('成功声骸数量') >= 1:
                    try:
                        os.startfile(os.path.abspath("screenshots"))
                    except Exception as e:
                        self.log_error(self.tr('Cannot open screenshot folder: {e}').format(e=e))
                return
            self.click(enhance, after_sleep=.5)
            step.wait(lambda: read_level(self) == 0 and self.ocr(match='声骸强化'),
                      '请确认已进入 +0 声骸强化页')
            current = step.wait(self._current_stat, '无法确认当前声骸主属性', settle=.3)
            if current == target_main:
                raise RuntimeError(self.tr('The target stat matches the current stat. Change the Echo filter!'))
            # Keep the original name strip for a possible interruption. No
            # additional capture or OCR on the ordinary selection path.
            name_strip = self.box_of_screen(.086, .095, .37, .166).crop_frame(self.frame).copy()
            self.click(0.04, 0.41)
            step.wait(lambda: self.ocr(match='主音属性'), '请回到声骸主音属性页')
            self.sleep(0.8)
            self.click(0.52, 0.71)
            self._reconstruct(target_main, step, original=(name_strip, current))
            self.esc()
            self.info_incr('成功声骸数量')

    def _current_stat(self):
        boxes = self.ocr(0.09, 0.20, 0.21, 0.26)
        names = [box.name.strip().removeprefix('主属性') for box in boxes or []
                 if not number_pattern.fullmatch(box.name.strip())]
        options = self.config_type['目标属性']['options']
        if len(names) == 1 and names[0] in [*options, '治疗效果加成']:
            return names[0]

    def _unique_label(self, label, *region):
        matches = [box for box in self.ocr(*region) if box.name.strip() == label]
        return matches[0] if len(matches) == 1 else None

    def _stat_choice(self, target, selected=False):
        # The three columns each have a radio button on the right. The current
        # stat is greyed out. Only an empty white radio can start a selection.
        choice = self._unique_label(target, 0.11, 0.245, 0.87, 0.77)
        if not choice:
            return None
        _, y = choice.center()
        # Match the label's left edge, independent of the length of its text.
        left = choice.x / self.width
        column = next((x for x in (0.341, 0.588, 0.835) if 0.15 < x - left < 0.22), None)
        if column is None:
            return None
        row = y / self.height
        radio = self.box_of_screen(column - 0.004, row - 0.007, column + 0.004, row + 0.007)
        pixels = radio.crop_frame(self.frame)[:, :, :3]
        color = pixels.mean(axis=(0, 1))
        if not selected:
            return choice if color.min() > 243 else None
        # A dark or colored mark, never a blank or disabled grey circle.
        # The mark is a white tick on a dark disc, so its average brightness is
        # close to mid-grey. Measure how much of it is dark instead.
        dark_ratio = (pixels.max(axis=2) < 120).mean()
        if dark_ratio > 0.4 or color.max() - color.min() > 35:
            return self._active_button('确认', 0.69, 0.78, 0.91, 0.89, dark=True)
        return None

    def _active_button(self, label, *region, dark=False):
        button = self._unique_label(label, *region)
        if not button:
            return None
        # Sample the button fill to the left of its text. Disabled buttons
        # remain readable by OCR but have a mid-grey fill.
        x, y = button.center()
        x, y = x / self.width, y / self.height
        fill = self.box_of_screen(x - 0.057, y - 0.008, x - 0.042, y + 0.008)
        brightness = fill.crop_frame(self.frame).mean()
        enabled = brightness < 120 if dark else brightness > 210
        return button if enabled else None

    def _reconstruction_button(self):
        if self.ocr(0.69, 0.78, 0.91, 0.89, match='确认'):
            return None
        return self._active_button('数据重构', 0.37, 0.82, 0.64, 0.99)

    def _same_reconstruction(self, original, target):
        if original is None:
            return False
        name_strip, stat = original
        names = [b.name.strip() for b in self.ocr(frame=name_strip, threshold=.9)]
        if len(names) != 1 or not names[0] or not self._unique_label(names[0], .086, .095, .37, .166):
            return False
        return (read_level(self) == 0 and self._current_stat() == stat and
                self._unique_label(target, .35, .38, .84, .82))

    def _reconstruct(self, target, step=None, *, original=None):
        step = step or ResourceStep(self, '主属性重构', target)
        # Poll only observations. Never repeat a click while waiting for a
        # delayed transition or for the result of a material-consuming action.
        for condition, message in ((lambda: self._stat_choice(target), '未找到唯一可选的目标属性'),
                                   (lambda: self._stat_choice(target, selected=True), '未确认目标属性已选中')):
            button = step.wait(condition, message, settle=.3)
            self.click(button, after_sleep=0.5)
        def ready():
            button = self._reconstruction_button()
            if button and (not step.reviewed or self._same_reconstruction(original, target)):
                return button

        button = step.wait(ready, '请核对原 +0 声骸、目标属性与数据重构按钮，无法还原时请停止', settle=.3)
        step.sent(f'目标主属性 {target}')
        self.click(button, after_sleep=.5)
        step.wait(lambda: self.ocr(match='获得声骸'), '未确认获得声骸，禁止重复重构', timeout=10)
        self.send_key('esc', after_sleep=.5)
        step.wait(lambda: read_level(self) == 0 and self._current_stat() == target,
                  f'请查看刚获得的 +0 声骸，核对主属性是否为{target}', settle=.3)
        step.confirm(f'已确认主属性为{target}')

    def esc(self):
        start = time.time()
        while not self.find_echo_enhance() and time.time() - start < 5:
            self.send_key('esc', after_sleep=1)
        self.sleep(0.1)
