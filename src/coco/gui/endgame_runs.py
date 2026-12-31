"""Task controls and settings for Tower, Matrix and Wastes."""
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QLineEdit, QVBoxLayout, QWidget
from ok import Logger, og
from ok.ui.qt.kit.buttons import Button
from ok.ui.qt.kit.feedback import show_toast
from ok.ui.qt.kit.inputs import ComboBox, NumberBox
from ok.ui.qt.kit.labels import Label
from src.coco.gui.compact import FlowLayout
from src.coco.gui.endgame_pickers import CHECK_GAP
from src.coco.endgame.axis_catalog import MODE_MATRIX, MODE_TOWER, MODE_WASTES
from src.coco.endgame.settings import STYLE_AUTO, STYLE_PLAN
from src.coco.endgame.matrix_run import FULL_LEVEL, LOW_CHOICES, LOW_TEMPLATE
from src.coco.endgame.MatrixTask import SUB_CHOICES as MATRIX_SUB_CHOICES, MatrixTask
from src.coco.endgame.TowerTask import TowerTask
from src.coco.endgame.WastesTask import WastesTask

logger = Logger.get_logger(__name__)

RUN_CAPTIONS = {
    MODE_TOWER: {
        STYLE_PLAN: '按上面深塔的配队一层层自动打, 大世界或深塔里都能开始。漂泊者的形态编队时切不了, 先切成轴要的',
        STYLE_AUTO: '先看每层的怪和各人剩的疲劳, 挑主C不逆抗性、命座高的队一层层自动打, 大世界或深塔里都能开始',
    },
    MODE_MATRIX: {
        STYLE_PLAN: '按上面矩阵的配队打分和剩余疲劳一队队挑人打, 打完点下一队伍接着打; 从大世界或下一队的编队页开始',
        STYLE_AUTO: '每队开打前读怪和剩余血量, 用出分模型现挑队、打差了重打或换队; 从大世界或下一队的编队页开始',
    },
    MODE_WASTES: {
        STYLE_PLAN: '按上面海墟的配队一层层编队、换信物、开打, 大世界或冥歌海墟里都能开始。漂泊者的形态编队时切不了, '
                    '先切成轴要的',
        STYLE_AUTO: '队和信物都由程序挑, 一层层编队、开打, 大世界或冥歌海墟里都能开始。漂泊者的形态编队时切不了, '
                    '先切成轴要的',
    },
}


class EndgameRuns:
    # ---------------- 自动深塔 ----------------

    def _build_tower_run_card(self):
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        self.tower_caption = Label(RUN_CAPTIONS[MODE_TOWER][STYLE_PLAN], role='caption', word_wrap=True)
        layout.addWidget(self.tower_caption)
        row = FlowLayout(spacing=CHECK_GAP)
        row.addWidget(QLabel('输了重打'))
        self.tower_retry_box = NumberBox(1, 0, 5)
        self.tower_retry_box.setToolTip('一层打输了再打几次, 用完跳过这层')
        self.tower_retry_box.valueChanged.connect(
            lambda value: self._set_tower_option(TowerTask.CONFIG_RETRY, int(value)))
        row.addWidget(self.tower_retry_box)
        row.addWidget(QLabel('次'))
        self.tower_rehearsal_check = QCheckBox('只编队不开打')
        self.tower_rehearsal_check.setToolTip('只进塔、把每层的队编好就退回, 不点开启挑战, 不花疲劳')
        self.tower_rehearsal_check.toggled.connect(
            lambda value: self._set_tower_option(TowerTask.CONFIG_REHEARSAL, bool(value)))
        row.addWidget(self.tower_rehearsal_check)
        self.tower_full_check = QCheckBox('满印记的层也打')
        self.tower_full_check.setToolTip('三个印记都拿了的层(和 12/12 的塔)默认跳过; 勾上照样重打')
        self.tower_full_check.toggled.connect(lambda value: self._set_tower_option(TowerTask.CONFIG_FULL, bool(value)))
        row.addWidget(self.tower_full_check)
        self.tower_shots_check = QCheckBox('存过程截图')
        self.tower_shots_check.setToolTip('每层的编队、结算画面存到 screenshots/tower(认不出的画面总是存)')
        self.tower_shots_check.toggled.connect(
            lambda value: self._set_tower_option(TowerTask.CONFIG_SHOTS, bool(value)))
        row.addWidget(self.tower_shots_check)
        self.tower_button = Button('开始自动深塔', icon='play', variant='primary')
        self.tower_button.clicked.connect(self._toggle_tower)
        layout.addLayout(row)
        only_row = QHBoxLayout()
        only_row.addWidget(QLabel('只打这些层'))
        self.tower_only_edit = QLineEdit()
        self.tower_only_edit.setPlaceholderText('空 = 配队里的层都打; 例: 深境3, 残响4')
        self.tower_only_edit.editingFinished.connect(
            lambda: self._set_tower_option(TowerTask.CONFIG_ONLY, self.tower_only_edit.text().strip()))
        only_row.addWidget(self.tower_only_edit, 1)
        layout.addLayout(only_row)
        self.tower_status = Label('', role='caption', word_wrap=True)
        layout.addWidget(self.tower_status)
        return box

    def _tower_task(self):
        return self._task_of(TowerTask)

    def _task_of(self, cls):
        executor = self.executor or getattr(og, 'executor', None)
        if executor is None:
            return None
        try:
            return executor.get_task_by_class(cls)
        except Exception:  # noqa: BLE001 没注册/还没建好
            return None

    def _tower_widgets(self):
        return (self.tower_retry_box, self.tower_rehearsal_check, self.tower_full_check, self.tower_shots_check,
                self.tower_only_edit, self.tower_button)

    def _sync_tower_options(self):
        """选项框照任务存的值(configs/TowerTask.json)摆好。"""
        task = self._tower_task()
        ready = task is not None and task.config is not None
        for widget in self._tower_widgets():
            widget.setEnabled(ready)
        if not ready:
            self.tower_status.setText('自动深塔还没准备好, 重启程序再试')
            return
        config = task.config
        widgets = self._tower_widgets()[:-1]
        for widget in widgets:
            widget.blockSignals(True)
        try:
            self.tower_retry_box.setValue(int(config.get(TowerTask.CONFIG_RETRY, 1) or 0))
            self.tower_rehearsal_check.setChecked(bool(config.get(TowerTask.CONFIG_REHEARSAL, False)))
            self.tower_full_check.setChecked(bool(config.get(TowerTask.CONFIG_FULL, False)))
            self.tower_shots_check.setChecked(bool(config.get(TowerTask.CONFIG_SHOTS, False)))
            self.tower_only_edit.setText(str(config.get(TowerTask.CONFIG_ONLY, '') or ''))
        finally:
            for widget in widgets:
                widget.blockSignals(False)

    def _set_tower_option(self, key, value):
        task = self._tower_task()
        if task is not None and task.config is not None and task.config.get(key) != value:
            task.config[key] = value

    def _toggle_tower(self):
        task = self._tower_task()
        if task is None:
            show_toast(self.window(), '自动深塔还没准备好, 重启程序再试', title='开不了', tone='danger')
            return
        from ok.ui.qt.tasks.tasks_page import start_task, stop_task, task_active
        try:
            if task_active(task):
                stop_task(task)
            else:
                self._flush_roster_save()
                self._set_tower_option(TowerTask.CONFIG_ONLY, self.tower_only_edit.text().strip())
                start_task(task, self)
        except Exception as e:  # noqa: BLE001 显示给用户
            logger.error(f'自动打本: 自动深塔按钮出错 {e}')
            show_toast(self.window(), str(e), title='出错了', tone='danger')
        QTimer.singleShot(200, self._refresh_visible_mode_state)

    def _refresh_tower_state(self):
        task = self._tower_task()
        if task is None:
            return
        from ok.ui.qt.tasks.tasks_page import task_active
        active = task_active(task)
        if self._tower_active and not active:  # 刚打完: 开打前读到的怪和干扰重读, 配队跟着重排
            self.tower_cache = None
            if self._current_mode() == MODE_TOWER:
                self._replan()
        self._tower_active = active
        info = dict(getattr(task, 'info', None) or {})
        lines = [f'{key}: {value}' for key, value in info.items() if value not in (None, '')]
        self.tower_status.setText('\n'.join(lines))

    # ---------------- 自动矩阵 ----------------

    def _build_matrix_run_card(self):
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        self.matrix_caption = Label(RUN_CAPTIONS[MODE_MATRIX][STYLE_PLAN], role='caption', word_wrap=True)
        layout.addWidget(self.matrix_caption)
        row = QHBoxLayout()
        self.matrix_sub_combo = ComboBox(list(MATRIX_SUB_CHOICES))
        self.matrix_sub_combo.currentTextChanged.connect(
            lambda value: self._set_matrix_option(MatrixTask.CONFIG_SUB, value))
        row.addWidget(self.matrix_sub_combo)
        row.addWidget(QLabel('增幅默认选第'))
        self.matrix_buff_box = NumberBox(1, 1, 4)
        self.matrix_buff_box.setToolTip('配队表「增幅」那格没单独选的队用这个: 按从左到右的位置; 点不上就往后顺延')
        self.matrix_buff_box.valueChanged.connect(
            lambda value: self._set_matrix_option(MatrixTask.CONFIG_BUFF, int(value)))
        row.addWidget(self.matrix_buff_box)
        row.addWidget(QLabel('个'))
        self.matrix_button = Button('开始自动矩阵', icon='play', variant='primary')
        self.matrix_button.clicked.connect(self._toggle_matrix)
        layout.addLayout(row)

        limit_row = QHBoxLayout()
        limit_row.addWidget(QLabel('最多打'))
        self.matrix_max_box = NumberBox(0, 0, 99)
        self.matrix_max_box.setToolTip('0 = 打到疲劳用完')
        self.matrix_max_box.valueChanged.connect(
            lambda value: self._set_matrix_option(MatrixTask.CONFIG_MAX, int(value)))
        limit_row.addWidget(self.matrix_max_box)
        limit_row.addWidget(QLabel('队'))
        limit_row.addSpacing(12)
        limit_row.addWidget(QLabel('总分到'))
        self.matrix_target_box = NumberBox(0, 0, 999000, step=1000)
        self.matrix_target_box.setToolTip('奇点扩张总积分到这个数就停(拿满档位就够时用): 强的队先上, 不重打。0 = 不停')
        self.matrix_target_box.valueChanged.connect(
            lambda value: self._set_matrix_option(MatrixTask.CONFIG_TARGET, int(value)))
        limit_row.addWidget(self.matrix_target_box)
        limit_row.addWidget(QLabel('停'))
        limit_row.addStretch(1)
        layout.addLayout(limit_row)
        checks = FlowLayout(spacing=CHECK_GAP)
        self.matrix_resist_check = QCheckBox('避开怪抗的属性')
        self.matrix_resist_check.setToolTip('怪抗某个属性时, 先上主C不是这个属性的队。按配队表打奇点扩张时只影响临时补选的队伍')
        self.matrix_resist_check.toggled.connect(
            lambda value: self._set_matrix_option(MatrixTask.CONFIG_RESIST, bool(value)))
        checks.addWidget(self.matrix_resist_check)
        self.matrix_rehearsal_check = QCheckBox('只编队不开打')
        self.matrix_rehearsal_check.setToolTip('只给下一队编好队、选好增幅, 不点前往, 不花疲劳')
        self.matrix_rehearsal_check.toggled.connect(
            lambda value: self._set_matrix_option(MatrixTask.CONFIG_REHEARSAL, bool(value)))
        checks.addWidget(self.matrix_rehearsal_check)
        self.matrix_shots_check = QCheckBox('存过程截图')
        self.matrix_shots_check.setToolTip('每队的编队、结算画面存到 screenshots/matrix(认不出的画面总是存)')
        self.matrix_shots_check.toggled.connect(
            lambda value: self._set_matrix_option(MatrixTask.CONFIG_SHOTS, bool(value)))
        checks.addWidget(self.matrix_shots_check)
        layout.addLayout(checks)
        # 重打那几样只有全自动分析才有: 单独一行, 按配队表时整行藏起来
        retry_row = QWidget()
        retry = FlowLayout(retry_row)
        retry.addWidget(QLabel('每队最多重打'))
        self.matrix_retry_box = NumberBox(4, 0, 9)
        self.matrix_retry_box.setToolTip('奇点扩张一队打得比估的少很多(或有人倒了)就在这个位置再打: 同一队两次还不行换一队; '
                                         '打得不差的按右边的分数再打。留分最高的那次, 重打不多扣疲劳。0 = 不重打')
        self.matrix_retry_box.valueChanged.connect(
            lambda value: self._set_matrix_option(MatrixTask.CONFIG_RETRY, int(value)))
        retry.addWidget(self.matrix_retry_box)
        retry.addWidget(QLabel('次'))
        retry.addWidget(QLabel('估计多拿'))
        self.matrix_luck_box = NumberBox(1000, 0, 20000, step=500)
        self.matrix_luck_box.setToolTip('打得不差的队: 按它一局的分上下浮动多少, 估同一队再打一局比现在的记录多拿多少分, '
                                        '够这个数就再打(一局三四分钟)。0 = 打得不差就不再打')
        self.matrix_luck_box.valueChanged.connect(
            lambda value: self._set_matrix_option(MatrixTask.CONFIG_LUCK, int(value)))
        retry.addWidget(self.matrix_luck_box)
        retry.addWidget(QLabel('分也重打'))
        retry.addWidget(QLabel('椰果轴凹'))
        self.matrix_coco_box = NumberBox(2, 0, 9)
        self.matrix_coco_box.setToolTip('有椰果(进阶)轴的队先用它打, 没到轮椅轴的估分就再凹, 凹满这么多次还不行用轮椅轴打一次保底; '
                                        '要勾「允许进阶/椰果轴」。0 = 不凹')
        self.matrix_coco_box.valueChanged.connect(
            lambda value: self._set_matrix_option(MatrixTask.CONFIG_COCO, int(value)))
        retry.addWidget(self.matrix_coco_box)
        retry.addWidget(QLabel('次'))
        layout.addWidget(retry_row)
        self.matrix_retry_widgets = (retry_row,)
        template_row = FlowLayout()
        template_row.addWidget(QLabel('低于'))
        self.matrix_level_box = NumberBox(FULL_LEVEL, 1, 120)
        self.matrix_level_box.setToolTip('编队时读卡上自己练到几级, 低于这个算没练')
        self.matrix_level_box.valueChanged.connect(
            lambda value: self._set_matrix_option(MatrixTask.CONFIG_LEVEL, int(value)))
        template_row.addWidget(self.matrix_level_box)
        template_row.addWidget(QLabel('级的角色'))
        self.matrix_low_combo = ComboBox(list(LOW_CHOICES))
        self.matrix_low_combo.setToolTip('模板角色: 编队页「模板角色」里的 90 级模板版, 继承原角色的共鸣链, 疲劳和原角色共用')
        self.matrix_low_combo.currentTextChanged.connect(
            lambda value: self._set_matrix_option(MatrixTask.CONFIG_LOW, value))
        template_row.addWidget(self.matrix_low_combo)
        template_row.addWidget(QLabel('这些也用模板'))
        self.matrix_template_edit = QLineEdit()
        self.matrix_template_edit.setPlaceholderText('例: 秧秧, 桃祈')
        self.matrix_template_edit.setToolTip('四星、不常用的, 满级也从模板角色里选; 漂泊者不换')
        self.matrix_template_edit.editingFinished.connect(self._save_matrix_templates)
        template_row.addWidget(self.matrix_template_edit)
        layout.addLayout(template_row)
        self.matrix_status = Label('', role='caption', word_wrap=True)
        layout.addWidget(self.matrix_status)
        return box

    def _matrix_task(self):
        return self._task_of(MatrixTask)

    def _matrix_widgets(self):
        """最后一个是开始按钮(摆选项时不挡它的信号)。"""
        return (self.matrix_sub_combo, self.matrix_buff_box, self.matrix_max_box, self.matrix_target_box,
                self.matrix_resist_check,
                self.matrix_rehearsal_check, self.matrix_shots_check, self.matrix_retry_box, self.matrix_luck_box,
                self.matrix_coco_box, self.matrix_level_box, self.matrix_low_combo, self.matrix_template_edit,
                self.matrix_button)

    def _sync_matrix_options(self):
        """选项框照任务存的值(configs/MatrixTask.json)摆好。"""
        task = self._matrix_task()
        ready = task is not None and task.config is not None
        for widget in self._matrix_widgets():
            widget.setEnabled(ready)
        if not ready:
            self.matrix_status.setText('自动矩阵还没准备好, 重启程序再试')
            return
        config = task.config
        widgets = self._matrix_widgets()[:-1]
        for widget in widgets:
            widget.blockSignals(True)
        try:
            sub = str(config.get(MatrixTask.CONFIG_SUB) or '')
            self.matrix_sub_combo.setCurrentText(sub if sub in MATRIX_SUB_CHOICES else next(iter(MATRIX_SUB_CHOICES)))
            self.matrix_buff_box.setValue(int(config.get(MatrixTask.CONFIG_BUFF, 1) or 1))
            self.matrix_max_box.setValue(int(config.get(MatrixTask.CONFIG_MAX, 0) or 0))
            try:
                target = int(config.get(MatrixTask.CONFIG_TARGET, 0) or 0)
            except (TypeError, ValueError):
                target = 0
            self.matrix_target_box.setValue(target)
            self.matrix_resist_check.setChecked(bool(config.get(MatrixTask.CONFIG_RESIST, True)))
            self.matrix_rehearsal_check.setChecked(bool(config.get(MatrixTask.CONFIG_REHEARSAL, False)))
            self.matrix_shots_check.setChecked(bool(config.get(MatrixTask.CONFIG_SHOTS, False)))
            try:
                retry = int(config.get(MatrixTask.CONFIG_RETRY, 4))
            except (TypeError, ValueError):
                retry = 4
            self.matrix_retry_box.setValue(retry)
            try:
                luck = int(config.get(MatrixTask.CONFIG_LUCK, 1000))
            except (TypeError, ValueError):
                luck = 1000
            self.matrix_luck_box.setValue(luck)
            try:
                coco = int(config.get(MatrixTask.CONFIG_COCO, 2))
            except (TypeError, ValueError):
                coco = 2
            self.matrix_coco_box.setValue(coco)
            try:
                level = int(config.get(MatrixTask.CONFIG_LEVEL, FULL_LEVEL) or FULL_LEVEL)
            except (TypeError, ValueError):
                level = FULL_LEVEL
            self.matrix_level_box.setValue(level)
            low = str(config.get(MatrixTask.CONFIG_LOW) or '')
            self.matrix_low_combo.setCurrentText(low if low in LOW_CHOICES else LOW_TEMPLATE)
            self.matrix_template_edit.setText(str(config.get(MatrixTask.CONFIG_TEMPLATES, '') or ''))
        finally:
            for widget in widgets:
                widget.blockSignals(False)

    def _set_matrix_option(self, key, value):
        task = self._matrix_task()
        if task is not None and task.config is not None and task.config.get(key) != value:
            task.config[key] = value

    def _save_matrix_templates(self):
        self._set_matrix_option(MatrixTask.CONFIG_TEMPLATES, self.matrix_template_edit.text().strip())

    def _toggle_matrix(self):
        task = self._matrix_task()
        if task is None:
            show_toast(self.window(), '自动矩阵还没准备好, 重启程序再试', title='开不了', tone='danger')
            return
        from ok.ui.qt.tasks.tasks_page import start_task, stop_task, task_active
        try:
            if task_active(task):
                stop_task(task)
            else:
                self._flush_roster_save()
                self._save_matrix_templates()  # 打了字没按回车也算
                from src.coco.gui.MatrixAidDialog import ask_matrix_aid
                if ask_matrix_aid(task, self):
                    start_task(task, self)
        except Exception as e:  # noqa: BLE001 显示给用户
            logger.error(f'自动打本: 自动矩阵按钮出错 {e}')
            show_toast(self.window(), str(e), title='出错了', tone='danger')
        QTimer.singleShot(200, self._refresh_visible_mode_state)

    def _refresh_matrix_state(self):
        task = self._matrix_task()
        if task is None:
            return
        info = dict(getattr(task, 'info', None) or {})
        lines = [f'{key}: {value}' for key, value in info.items() if value not in (None, '')]
        self.matrix_status.setText('\n'.join(lines))

    # ---------------- 自动海墟 ----------------

    def _build_wastes_run_card(self):
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        self.wastes_caption = Label(RUN_CAPTIONS[MODE_WASTES][STYLE_PLAN], role='caption', word_wrap=True)
        layout.addWidget(self.wastes_caption)
        row = FlowLayout(spacing=CHECK_GAP)
        self.wastes_rehearsal_check = QCheckBox('只编队不开打')
        self.wastes_rehearsal_check.setToolTip('只给每层编好两队、换好信物就退回地图, 不点开始挑战')
        self.wastes_rehearsal_check.toggled.connect(
            lambda value: self._set_wastes_option(WastesTask.CONFIG_REHEARSAL, bool(value)))
        row.addWidget(self.wastes_rehearsal_check)
        self.wastes_skip_check = QCheckBox('满分的层跳过')
        self.wastes_skip_check.setToolTip('总分到了最高那档的层不打')
        self.wastes_skip_check.toggled.connect(
            lambda value: self._set_wastes_option(WastesTask.CONFIG_SKIP_MAXED, bool(value)))
        row.addWidget(self.wastes_skip_check)
        self.wastes_tokens_check = QCheckBox('自动换信物')
        self.wastes_tokens_check.setToolTip('按配队表给每队换信物(次数用完了换下一个); 关掉就用游戏里现在带的')
        self.wastes_tokens_check.toggled.connect(
            lambda value: self._set_wastes_option(WastesTask.CONFIG_TOKENS, bool(value)))
        row.addWidget(self.wastes_tokens_check)
        self.wastes_shots_check = QCheckBox('存过程截图')
        self.wastes_shots_check.setToolTip('每层的编队、结算画面存到 screenshots/wastes(认不出的画面总是存)')
        self.wastes_shots_check.toggled.connect(
            lambda value: self._set_wastes_option(WastesTask.CONFIG_SHOTS, bool(value)))
        row.addWidget(self.wastes_shots_check)
        self.wastes_button = Button('开始自动海墟', icon='play', variant='primary')
        self.wastes_button.clicked.connect(self._toggle_wastes)
        layout.addLayout(row)
        self.wastes_status = Label('', role='caption', word_wrap=True)
        layout.addWidget(self.wastes_status)
        return box

    def _wastes_task(self):
        return self._task_of(WastesTask)

    def _wastes_widgets(self):
        """最后一个是开始按钮(摆选项时不挡它的信号)。"""
        return (self.wastes_rehearsal_check, self.wastes_skip_check, self.wastes_tokens_check, self.wastes_shots_check,
                self.wastes_button)

    def _sync_wastes_options(self):
        """选项框照任务存的值(configs/WastesTask.json)摆好。"""
        task = self._wastes_task()
        ready = task is not None and task.config is not None
        for widget in self._wastes_widgets():
            widget.setEnabled(ready)
        if not ready:
            self.wastes_status.setText('自动海墟还没准备好, 重启程序再试')
            return
        config = task.config
        widgets = self._wastes_widgets()[:-1]
        for widget in widgets:
            widget.blockSignals(True)
        try:
            self.wastes_rehearsal_check.setChecked(bool(config.get(WastesTask.CONFIG_REHEARSAL, False)))
            self.wastes_skip_check.setChecked(bool(config.get(WastesTask.CONFIG_SKIP_MAXED, True)))
            self.wastes_tokens_check.setChecked(bool(config.get(WastesTask.CONFIG_TOKENS, True)))
            self.wastes_shots_check.setChecked(bool(config.get(WastesTask.CONFIG_SHOTS, False)))
        finally:
            for widget in widgets:
                widget.blockSignals(False)

    def _set_wastes_option(self, key, value):
        task = self._wastes_task()
        if task is not None and task.config is not None and task.config.get(key) != value:
            task.config[key] = value

    def _toggle_wastes(self):
        task = self._wastes_task()
        if task is None:
            show_toast(self.window(), '自动海墟还没准备好, 重启程序再试', title='开不了', tone='danger')
            return
        from ok.ui.qt.tasks.tasks_page import start_task, stop_task, task_active
        try:
            if task_active(task):
                stop_task(task)
            else:
                self._flush_roster_save()
                start_task(task, self)
        except Exception as e:  # noqa: BLE001 显示给用户
            logger.error(f'自动打本: 自动海墟按钮出错 {e}')
            show_toast(self.window(), str(e), title='出错了', tone='danger')
        QTimer.singleShot(200, self._refresh_visible_mode_state)

    def _refresh_wastes_state(self):
        task = self._wastes_task()
        if task is None:
            return
        from ok.ui.qt.tasks.tasks_page import task_active
        active = task_active(task)
        if self._wastes_active and not active:  # 刚打完: 读到的金色信物、怪的抗性重读, 配队跟着重排
            self.wastes_cache = None
            if self._current_mode() == MODE_WASTES:
                self._replan()
        self._wastes_active = active
        info = dict(getattr(task, 'info', None) or {})
        lines = [f'{key}: {value}' for key, value in info.items() if value not in (None, '')]
        self.wastes_status.setText('\n'.join(lines))
