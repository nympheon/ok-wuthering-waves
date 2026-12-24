"""悬浮按键框: 打的时候在游戏画面上显示场上这个人这一段按哪些键, 亮着的是正在按的。

开关在设置页「游戏」那一类里, 首页「自动战斗」卡片上的小开关是同一个。自成一套, 跑轴记录开没开都能用:
- watch: 听战斗任务什么时候开打、按了什么键、谁在场上
- flow: 整理成「这一段按了哪些键、接下来该按哪些」, 不依赖 Qt
- row: 画成什么样、怎么动
- bar: 游戏画面上的那个窗口
"""
from ok.util.GlobalConfig import BASIC_GROUP_GAME

SHOW, PLACE = '悬浮按键框', '按键框位置'
# 框顶在画面高度的哪儿: 倒计时底下(头像还会往上探一截) / 增益图标上面, 都不压着游戏自己的字
PLACES = {'上方': 0.189, '下方': 0.745}


def add_settings(basic):
    """开关和位置加进基本设置(Basic Options), 设置页就排在「游戏」那一类里; 位置开着才出现。"""
    basic.default_config.update({SHOW: False, PLACE: '上方'})
    basic.config_description[SHOW] = '战斗时在游戏画面上显示当前角色这一段按哪些键'
    basic.config_type.update({SHOW: {'group': BASIC_GROUP_GAME, 'sub_configs': {True: [PLACE]}},
                              PLACE: {'type': 'drop_down', 'options': list(PLACES)}})
