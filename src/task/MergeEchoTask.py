import re

from src.Labels import Labels
from src.task.BaseWWTask import BaseWWTask
from src.task.resource_review import ResourceStep
from src.task.standard_fusion import StandardFusion
from src.task.task_icons import task_icon

MANUAL_STANDARD_FUSION = "Manual standard fusion (Simplified Chinese, all Echoes to keep are locked)"

COUNT = re.compile(r'(?<![\d/])([0-9]{1,3})\s*/\s*100(?![\d/])')
FULL_BATCH_PATTERN = re.compile(r'(?<![\d/])100\s*/\s*100(?![\d/])')
DISCARDED = re.compile(r'(?:(?:仅|僅)(?:显示|顯示)?)?(?:已)?(?:弃置|棄置|丢弃|丟棄)(?:声骸|聲骸)?|Discarded(?:Echoes)?(?:Only)?', re.I)
RESULT = re.compile(r'^(?:获得声骸|獲得聲骸|融合成功|Echoes? Obtained|Merge Successful)$', re.I)


class MergeEchoTask(BaseWWTask):

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "♻️ Merge Discarded Echoes"
        self.icon = task_icon('synthesis')
        self.group_name = 'Echo Management'
        self.group_icon = task_icon('category-echo')
        self.description = (
            "Must have 1000 discarded Echo to Run, "
            "Merge discarded Echoes in full batches of 100."
        )
        self.notify_if_not_enough = True
        self.default_config[MANUAL_STANDARD_FUSION] = False
        self.config_description[MANUAL_STANDARD_FUSION] = (
            "Manual runs only. Fuse in the Data Bank until fewer than 5 materials remain. "
            "Only known quality and rarity warnings are confirmed automatically. "
            "Discarded first changes the sort order only. Lock all Echoes to keep, "
            "as unlocked Echoes may be consumed even if not discarded."
        )

    def run(self):
        # DailyTask suppresses this notification and keeps its existing bag threshold.
        if self.notify_if_not_enough and self.config.get(MANUAL_STANDARD_FUSION, False):
            if self.game_lang != 'zh_CN':
                raise RuntimeError('Standard fusion requires a Simplified Chinese game client')
            return StandardFusion.run(self)
        self.ensure_main()
        hotkey = self.key_config.get("Bag Key", "b")
        self.send_key(hotkey)
        if not self.wait_until(
                lambda: not self.in_team_and_world(),
                time_out=5,
                raise_if_not_found=False,
        ):
            self.log_error(
                self.tr('can not open bag with hotkey {hotkey}').format(hotkey=hotkey),
                notify=True,
            )
            return
        self.sleep(3)

        if self.has_discard_merge_dialog():
            self.click_dialog_left_button()
            self.sleep(2)
            self.click_relative(0.034, 0.293, after_sleep=1)
            self.click_relative(0.580, 0.911, after_sleep=4)
        else:
            if self.notify_if_not_enough:
                self.log_error(
                    self.tr('Must have 1000 discarded Echo to Run'),
                    notify=True,
                )
            self.ensure_main()
            return

        self.merge_echoes()

    def has_discard_merge_dialog(self):
        if not self.find_one([
            Labels.cancel_button_hcenter_vcenter,
            Labels.cancel_button_highlight_hcenter_vcenter,
        ]):
            return False

        def warning():
            text = ''.join(b.name for b in self.ocr(.17, .2, .83, .59, threshold=.8))
            return (re.search(r'弃置|棄置|丢弃|丟棄|discard', text, re.I)
                    and re.search(r'声骸|聲骸|Echo', text, re.I))
        return bool(ResourceStep(self, '合成提示').wait(warning, '无法确认是弃置声骸提示'))

    def merge_echoes(self):
        self.open_merge_page()
        self.info_set('已合成批次', 0)
        while self.merge_full_batch():
            self.info_incr('已合成批次')

        self.ensure_main()

    def open_merge_page(self):
        self.click_relative(0.602, 0.124, after_sleep=0.5, hcenter=True)
        self.click_relative(0.520, 0.904, after_sleep=2, hcenter=True)
        self.click_relative(0.041, 0.918, after_sleep=1)
        self.click_relative(0.826, 0.840, after_sleep=0.5)
        self.click_relative(0.717, 0.204, after_sleep=0.5)
        self.click_relative(0.041, 0.918, after_sleep=0.5)

    def _selected_count(self):
        matches = [m for box in self.ocr(.670, .660, .895, .958, threshold=.8)
                   for m in COUNT.finditer(box.name)]
        if len(matches) == 1 and int(matches[0][1]) <= 100:
            return int(matches[0][1])

    def _discard_filter(self):
        # “已弃置优先” is a sort order, not the discard-only filter. Read the
        # active filter chip above the sorting row, never the unselected menu.
        tags = self.ocr(.02, .785, .46, .886, threshold=.8)
        return any(DISCARDED.fullmatch(''.join(box.name.split())) for box in tags)

    def _selection(self):
        count = self._selected_count()
        if count is not None and self._discard_filter():
            return (count,)

    def _merge_result(self):
        titles = self.ocr(.24, .03, .76, .35, match=RESULT, threshold=.8)
        return len(titles) == 1

    def _merge_response(self):
        if self._merge_result():
            return 'result'
        words = ''.join(b.name for b in self.ocr(.19, .24, .81, .57, threshold=.8))
        if re.search(r'融合|合成|[Mm]erge|[Ff]usion', words):
            buttons = self.ocr(.51, .53, .84, .82, match=re.compile(r'^(确认|確認|Confirm)$'), threshold=.8)
            if len(buttons) == 1:
                return buttons[0]

    def merge_full_batch(self):
        step = ResourceStep(self, '合成弃置声骸', '仅弃置 · 100 件', region=(.02, .65, .94, .96))
        if self._selected_count() != 0:
            step.wait(lambda: self._selected_count() == 0, '请确认已回到融合页且没有残留选择')
        self.click_relative(.310, .915, after_sleep=.5)
        select = step.wait(lambda: self.find_one(Labels.echo_select_all, horizontal_variance=.3),
                           '未确认全选按钮')
        self.click(select, after_sleep=1)
        count, = step.wait(self._selection, '请核对已弃置筛选和已选数量，弃置优先不代表只选弃置')
        if count < 100:
            step.confirm(f'剩余 {count} 件，不足一批')
            self.log_info(self.tr('All full batches of discarded Echoes have been merged.'))
            return False

        step.sent('已弃置筛选，已选 100/100')
        self.click_relative(.782, .910)

        # After a timeout the user may already have dealt with the confirmation.
        # On resume accept only the receipt, never a second confirmation.
        def observe():
            if step.reviewed:
                return 'result' if self._merge_result() else None
            return self._merge_response()

        response = step.wait(observe, '未确认合成结果，请查看获得声骸页面', timeout=10)
        if response != 'result':
            self.click(response)
            step.wait(self._merge_result, '尚未确认获得声骸，禁止重复合成', timeout=10)
        self.click_relative(0.496, 0.972, after_sleep=1, hcenter=True)
        step.wait(lambda: self._selected_count() == 0, '已获得声骸，等待融合页清空所选数量')
        step.confirm('已合成 100 件')
        return True
