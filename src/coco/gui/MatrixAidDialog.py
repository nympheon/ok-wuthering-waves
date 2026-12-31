"""自动矩阵(奇点扩张、全自动分析)开打前问用不用「特殊回路 · 算力支援」: 用几次、献祭谁(用户 12-30 定的, 由玩家决定)。

按配队表打的不弹这个: 哪队用在配队表「增幅」那格选, 选了弹 AidPickDialog 挑献祭谁(用户 12-31 要的)。
自动打本页和首页的「开始」都走 ask_matrix_aid。建议的人和估分在后台线程算(endgame/matrix_aid.AidAdvisor, 几秒),
估着划算就先勾上建议的三个人, 不划算停在「不用」。定下来的名单放进 MatrixTask.aid_plan, 任务开始时拿走。
"""
import queue
import threading

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QCheckBox, QToolButton, QWidget

from ok import Logger
from ok.ui.qt.kit.dialogs import Dialog
from ok.ui.qt.kit.labels import Label
from ok.ui.qt.kit.tabs import TabStrip
from ok.ui.qt.kit.theme import theme
from src.coco.endgame.axis_catalog import MODE_MATRIX
from src.coco.endgame.characters import all_characters, member_zh
from src.coco.endgame.matrix_aid import AID_MEMBERS, AID_USES, can_offer, load_advisor, reluctance
from src.coco.endgame.matrix_cards import AID_GAIN
from src.coco.endgame.planner import MATRIX_SINGULARITY
from src.coco.endgame.settings import is_auto, load_settings, matrix_stable
from src.coco.gui.compact import FlowLayout
from src.coco.gui.portraits import dimmed, head_pixmap, screen_ratio
from src.coco.endgame.MatrixTask import SUB_CHOICES, MatrixTask

logger = Logger.get_logger(__name__)

WIDTH = 640
HEAD = 48
TILE = 66
LOAD, SUGGEST, ESTIMATE = 'load', 'suggest', 'estimate'
SPENT_TIP = '上次读到疲劳不满, 献祭不了\n(游戏里重置过矩阵的话, 重开 EchoDesk 再选)'  # 疲劳必须满的才能献祭
# 头像格子: 选中的是主题色的淡底描边(和选人面板一样, 不用系统的蓝底)
TILE_QSS = '''
QToolButton {{ background: transparent; border: 1px solid transparent; border-radius: 8px; padding: 1px; }}
QToolButton:hover {{ background: rgba(128, 128, 128, 0.18); }}
QToolButton:checked {{ background: {soft}; border-color: {accent}; }}
'''


def needs_asking(task):
    """这次开始要不要问: 全自动分析真打奇点扩张才用得上; 暂停着的是接着跑, 不问。"""
    if task.enabled and task.paused:
        return False
    settings, config = load_settings(), task.config
    if not is_auto(settings, MODE_MATRIX) or config.get(MatrixTask.CONFIG_REHEARSAL):
        return False
    sub = SUB_CHOICES.get(str(config.get(MatrixTask.CONFIG_SUB) or ''), MATRIX_SINGULARITY)
    return sub == MATRIX_SINGULARITY or not matrix_stable(settings)


def ask_matrix_aid(task, parent):
    """点了开始自动矩阵: 该问就弹窗, 把献祭名单放进 task.aid_plan。返回接不接着开始(点了取消是 False)。"""
    if not needs_asking(task):
        if not (task.enabled and task.paused):
            task.aid_plan = ()
        return True
    dialog = MatrixAidDialog(parent, task)
    try:
        if not dialog.exec():
            return False
        task.aid_plan = task.aid_last = tuple(dialog.members)
        return True
    finally:
        dialog.stop()
        dialog.deleteLater()


class AidTile(QToolButton):
    """一个能献祭的人: 头像 + 名字(有命座的写几链), 点一下选上 / 拿掉。blocked: 为什么点不了; note: 悬停多写一句。"""

    def __init__(self, name, chain, blocked='', parent=None, note=''):
        super().__init__(parent)
        self.name = name
        pixmap = head_pixmap(name, HEAD, screen_ratio(self))
        head = QIcon()
        head.addPixmap(pixmap, QIcon.Mode.Normal, QIcon.State.On)
        head.addPixmap(dimmed(pixmap, 0.4), QIcon.Mode.Normal, QIcon.State.Off)
        self.setIcon(head)
        self.setIconSize(QSize(HEAD, HEAD))
        self.setCheckable(True)
        self.setAutoRaise(True)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        self.setText(member_zh(name))
        self.setFixedWidth(TILE)
        accent = theme.color('accent')
        self.setStyleSheet(TILE_QSS.format(
            accent=accent.name(), soft=f'rgba({accent.red()}, {accent.green()}, {accent.blue()}, 0.22)'))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        tips = [member_zh(name) + (f' · {chain} 链' if chain is not None else '')]
        if blocked:
            self.setEnabled(False)
        self.setToolTip('\n'.join(tips + [text for text in (blocked, note) if text]))


class AidPickDialog(Dialog):
    """配队表一队用算力支援: 挑献祭哪三个人(按配队表打的), 选满才能确定。"""

    def __init__(self, parent, label, book, owned, picked=(), blocked=None, used=None):
        """label: 哪一队; book: 问命座(chain); owned: 用人里勾了的; picked: 已经选的(没有就先勾上最不亏的三个);
        blocked: {类名: 为什么不能献祭}; used: {类名: 现在排在哪队}(献祭了那队会重排)。"""
        super().__init__(parent, f'{label}献祭谁',
                         f'献祭 {AID_MEMBERS} 个没上过场的限定五星, 这队伤害提升 {round((AID_GAIN - 1) * 100)}%',
                         ok_text='确定', cancel_text='取消', width=WIDTH)
        blocked, used = dict(blocked or {}), dict(used or {})
        order = sorted((name for name in all_characters() if can_offer(name)),
                       key=lambda name: (name not in owned, reluctance(name, book), name))
        self.picked = [name for name in picked if name in order and name not in blocked]
        if not picked:  # 先勾上: 没排上队的先, 再是最不亏的
            free = sorted((name for name in order if name in owned and name not in blocked),
                          key=lambda name: name in used)
            self.picked = free[:AID_MEMBERS]
        self.status = Label('', role='secondary')
        self.body.addWidget(self.status)
        grid = QWidget()
        layout = FlowLayout(grid, spacing=2)
        self.tiles = {}
        for name in order:
            note = f'现在排在{used[name]}, 献祭了那队会重排' if name in used and name not in blocked else ''
            tile = AidTile(name, book.chain(name), blocked.get(name, ''), grid, note)
            tile.rest = name not in owned
            tile.clicked.connect(lambda _=False, who=name: self._on_tile(who))
            self.tiles[name] = tile
            layout.addWidget(tile)
        self.body.addWidget(grid)
        self.all_check = QCheckBox('没勾进用人的也列出来')
        self.all_check.setChecked(any(self.tiles[name].rest for name in self.picked))
        self.all_check.toggled.connect(self._sync)
        self.body.addWidget(self.all_check)
        self._sync()

    @property
    def members(self):
        return tuple(self.picked)

    def _on_tile(self, name):
        if name in self.picked:
            self.picked.remove(name)
        elif len(self.picked) < AID_MEMBERS:
            self.picked.append(name)
        self._sync()

    def _sync(self, *_args):
        for name, tile in self.tiles.items():
            tile.setChecked(name in self.picked)
            tile.setVisible(not tile.rest or self.all_check.isChecked() or name in self.picked)
        self.status.setText(f'已选 {len(self.picked)}/{AID_MEMBERS}')
        self.ok_button.setEnabled(self.validate())

    def validate(self):
        return len(self.picked) == AID_MEMBERS


class MatrixAidDialog(Dialog):
    # 后台线程算完一件: (哪种, 第几次问的 / 用几次, 结果, 异常)
    computed = Signal(object, object, object, object)

    def __init__(self, parent, task):
        super().__init__(parent, '这次用算力支援吗?',
                         f'献祭 {AID_MEMBERS} 个没上过场的限定五星, 让一队伤害提升 {round((AID_GAIN - 1) * 100)}%',
                         ok_text='开始自动矩阵', cancel_text='取消', width=WIDTH)
        self.task = task
        self.advisor = None
        self.picked = []  # 选上的人, 按选的先后
        self.touched = False  # 用户自己动过(选几次、点人): 算完建议不再替他改
        self.suggestions = {}  # 用几次 -> AidEstimate(None = 凑不出人)
        self.wanted = 0  # 最后一次要估的编号: 旧的结果回来不看
        self.estimated = None  # 现在选的这几个人的估分
        self.tiles = {}
        self.uses_tabs = TabStrip('pill')
        for uses in range(AID_USES + 1):
            self.uses_tabs.add_tab(str(uses), f'用 {uses} 次' if uses else '不用')
        self.uses_tabs.current_changed.connect(self._on_uses)
        self.body.addWidget(self.uses_tabs)
        self.status = Label('', role='secondary', word_wrap=True)
        self.body.addWidget(self.status)
        self.grid = QWidget()
        self.grid_layout = FlowLayout(self.grid, spacing=2)
        self.body.addWidget(self.grid)
        self.all_check = QCheckBox('没勾进用人的也列出来')
        self.all_check.toggled.connect(self._sync)
        self.body.addWidget(self.all_check)
        self.computed.connect(self._on_computed)
        self.jobs = queue.SimpleQueue()
        self.busy = True
        threading.Thread(target=self._work, name='matrix_aid', daemon=True).start()
        self.jobs.put((LOAD, 0, self._load))
        self._sync()

    # ---------------- 后台 ----------------

    def _work(self):
        while True:
            job = self.jobs.get()
            if job is None:
                return
            kind, key, call = job
            try:
                result, error = call(), None
            except Exception as e:  # noqa: BLE001 交回界面线程
                result, error = None, e
            try:
                self.computed.emit(kind, key, result, error)
            except RuntimeError:  # 弹窗已经关掉、销毁了
                return

    def stop(self):
        self.jobs.put(None)

    def _load(self):
        """上一回打本读到的疲劳、进度、列表(程序没重开过才有)也拿来用。"""
        task = self.task
        seen = task.scanned
        try:
            most = int(task.config.get(MatrixTask.CONFIG_MAX) or 0)
        except (TypeError, ValueError):
            most = 0
        return load_advisor(most, dict(task.fatigue) if seen else None, task.start_progress if seen else None,
                            set(task.listed), dict(task.levels))

    def _on_computed(self, kind, key, result, error):
        if error is not None:
            logger.warning(f'matrix aid: {kind} failed: {error}')
        if kind == LOAD:
            self._on_loaded(result)
        elif kind == SUGGEST:
            self._on_suggested(key, result)
        elif key == self.wanted:
            self.busy = False
            self.estimated = result
        self._sync()

    def _on_loaded(self, advisor):
        self.advisor = advisor
        if advisor is None:
            self.busy = False
            return
        listed = advisor.candidates
        rest = sorted((name for name in all_characters() if can_offer(name) and name not in listed),
                      key=lambda name: (reluctance(name, advisor.roster), name))
        spent = advisor.spent
        for name in (*listed, *rest):
            tile = AidTile(name, advisor.roster.chain(name), SPENT_TIP if name in spent else '', self.grid)
            tile.rest = name in rest
            tile.clicked.connect(lambda _=False, who=name: self._on_tile(who))
            self.tiles[name] = tile
            self.grid_layout.addWidget(tile)
        last = getattr(self.task, 'aid_last', None)  # 这次开着程序时上一回定的; 里面有人献祭过了就重新建议
        if last is not None and not set(last) & spent and not self.touched:
            self.touched = True
            self.picked = list(last)
            self._set_uses(len(last) // AID_MEMBERS)
            self.all_check.setChecked(any(self.tiles[name].rest for name in last if name in self.tiles))
            self._ask_estimate()
        self._ask_suggestion(max(1, self.uses))

    def _ask_suggestion(self, uses):
        if self.advisor is not None and uses not in self.suggestions:
            self.busy = True
            self.jobs.put((SUGGEST, uses, lambda: self.advisor.suggest(uses)))

    def _on_suggested(self, uses, found):
        self.suggestions[uses] = found
        self.busy = False
        if found is None:
            return
        if not self.touched and self.uses == 0 and found.worthwhile:  # 估着划算: 替他勾上
            self._set_uses(uses)
        if self.uses == uses and not self.picked:
            self._take(found)

    def _take(self, found):
        self.picked, self.estimated = list(found.members), found
        self.wanted += 1

    def _ask_estimate(self):
        """选满了: 估献祭这几个人总分差多少。"""
        self.wanted += 1
        self.estimated = None
        if self.advisor is not None and self.uses and len(self.picked) == self.needed:
            self.busy, key, members = True, self.wanted, tuple(self.picked)
            self.jobs.put((ESTIMATE, key, lambda: self.advisor.estimate(members)))

    # ---------------- 选 ----------------

    @property
    def uses(self):
        return int(self.uses_tabs.current_key() or 0)

    @property
    def needed(self):
        return self.uses * AID_MEMBERS

    @property
    def members(self):
        """点了开始以后要献祭的人(三个一组)。"""
        return tuple(self.picked[:self.needed])

    def _set_uses(self, uses):
        self.uses_tabs.blockSignals(True)
        self.uses_tabs.set_current(str(uses))
        self.uses_tabs.blockSignals(False)

    def _on_uses(self, _key):
        """换用几次: 照这个次数的建议勾(没动过人的话); 自己点过人的只截掉多的。"""
        kept = [name for name in self.picked if name in self.tiles][:self.needed]
        custom = self.touched and any(self.picked) and not self._is_suggested()
        self.touched = True
        self.picked = kept if custom else []
        found = self.suggestions.get(self.uses)
        if self.uses and not custom:
            if found is not None:
                self._take(found)
            else:
                self._ask_suggestion(self.uses)
        else:
            self._ask_estimate()
        self._sync()

    def _is_suggested(self):
        return any(found is not None and set(found.members) == set(self.picked) for found in self.suggestions.values())

    def _on_tile(self, name):
        self.touched = True
        if name in self.picked:
            self.picked.remove(name)
        elif len(self.picked) < self.needed:
            self.picked.append(name)
        self._ask_estimate()
        self._sync()

    # ---------------- 显示 ----------------

    def _sync(self, *_args):
        using = self.uses > 0
        self.grid.setVisible(using and bool(self.tiles))
        self.all_check.setVisible(using and any(tile.rest for tile in self.tiles.values()))
        for name, tile in self.tiles.items():
            tile.setChecked(name in self.picked)
            tile.setVisible(not tile.rest or self.all_check.isChecked() or name in self.picked)
        self.status.setText(self._status_text())
        self.ok_button.setEnabled(not using or len(self.picked) == self.needed)

    def _status_text(self):
        if self.advisor is None:
            return '正在算建议…' if self.busy else '算不出建议'
        if not self.uses:
            if self.busy:
                return '正在算建议…'
            found = self.suggestions.get(1)
            if found is None or found.net is None:
                return ''
            if found.worthwhile:
                return ''
            if found.even and not found.broken:
                return '按你的角色估, 用不用总分差不多'
            why = f'要拆 {found.broken} 支现成的队' if found.broken else f'总分{self._change(found.net)}'
            return f'按你的角色估, 用了{why}, 不用更好'
        text = f'已选 {len(self.picked)}/{self.needed}'
        if len(self.picked) < self.needed:
            return text + (' · 正在算建议…' if self.busy and not self.picked else '')
        if self.estimated is None:
            return text + (' · 正在估分…' if self.busy else '')
        if self.estimated.targets:
            text += ' · 给 ' + '、'.join(label for label, _gain in self.estimated.targets)
        if self.estimated.net is not None:
            text += f' · 总分{self._change(self.estimated.net)}'
        if self.estimated.broken:
            text += f' · 会拆 {self.estimated.broken} 支现成的队'
        return text

    @staticmethod
    def _change(net):
        rounded = round(net / 100) * 100
        return f'估多 {rounded}' if rounded > 0 else f'估少 {-rounded}' if rounded < 0 else '估着差不多'

    def validate(self):
        return not self.uses or len(self.picked) == self.needed
