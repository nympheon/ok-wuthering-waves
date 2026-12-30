"""悬浮大地图: 游戏画面左侧一块点得穿的地图, 跟着角色走, 把自定义标记连成一条路线。

截图定位，实景光标开启时读取前台游戏的鼠标相对位移。不读游戏内存、不碰游戏文件、不给游戏发按键。

读坐标、拼图一直在算(约半个核), 所以单独起一个进程, 不和战斗轴抢 Python 的锁:
- host: 主程序这头, 起停那个进程、传设置、收状态
- app: 那个进程的入口
- window: 游戏画面上的那个窗口和热键; editor: 按热键放大、能点的那个; draw: 里面的东西怎么画, arrow: 角色箭头
- worker: 后台线程, 每 0.1 秒看一次画面, 定位、登记底图
- watermark / trust / minimap: 从左下角水印读坐标、读到的信不信、用小地图兜底和取朝向
- search: 刚启动、传送后数字没读清, 照可能的读法拿小地图去对
- maps / whichmap / area: 游戏里有哪几张地图、角色在哪张、读大地图左上角的地区名
- bigmap / marks / world: 认大地图页和比例、认自定义标记、拼底图和存盘
- route: 标记怎么排成一条路线; edits: 玩家标的高低、排的先后、删掉的
- place: 框摆在哪; grab: 找游戏窗口、截屏
- beacon: 游戏画面里钉在下一个点上的光标; aim: 算它在画面的哪里, 用到 eyes(看画面)、mouse(听鼠标)、look(镜头朝哪)、
  camera(怎么投影)、track(角色在哪)、heights(那个点多高)
- workshop: 别人分享的路线, 从工坊仓库下载; 投稿页的地址

所有模板和坐标都按 1440p 量的, 别的分辨率先缩放到 1440p; 只支持 16:9。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
ASSETS = ROOT / 'assets' / 'map_overlay'

# KEEP: 游戏里删掉的自定义标记也留着(游戏最多打 100 个, 想刷的点可能更多)
# CURSOR: 游戏画面里用光标标出下一个点
# SCALE: 图上的东西放大几倍, 不管框多大
# LEFT、TOP: 框的左上角在游戏画面里的位置; SIZE: 框的宽、高是 FRAME_SIZE 的几倍。玩家都能拖; 位置和宽、高都是占画面的比例
ON, SHOWN, ROUTE, KEEP, SCALE, OPACITY = 'on', 'shown', 'route', 'keep', 'scale', 'opacity'
CURSOR = 'cursor'
LEFT, TOP, SIZE = 'left', 'top', 'size'
DEFAULTS = {ON: False, SHOWN: True, ROUTE: True, KEEP: False, CURSOR: False, SCALE: 1.2, OPACITY: 0.62, LEFT: 0.073,
            TOP: 0.276, SIZE: 1.0}
FRAME_SIZE = 0.377, 0.577
SCALE_RANGE, OPACITY_RANGE = (0.4, 3.0), (0.15, 1.0)
SIZE_RANGE = 0.5, 1.6  # 再大就没地方让开定位要看的几处了(见 place)
RANGES = {SCALE: SCALE_RANGE, OPACITY: OPACITY_RANGE, SIZE: SIZE_RANGE,
          LEFT: (0.0, 1 - FRAME_SIZE[0] * SIZE_RANGE[0]), TOP: (0.0, 1 - FRAME_SIZE[1] * SIZE_RANGE[0])}

WIDTH, HEIGHT = 2560, 1440  # 量模板时的画面大小

# 标记的高低: 在高处 / 在地下; 没标是 0
ABOVE, BELOW = 1, -1

# 那个进程报来的状态: 没找到游戏 / 画面不是 16:9 或太小 / 游戏在后台 / 在看画面; FAILED 是起不来
NO_GAME, BAD_SIZE, BACKGROUND, RUNNING, FAILED = 'no_game', 'bad_size', 'background', 'running', 'failed'
LOCAL_ONLY = 'local_only'  # 云游戏和子会话中仍可离线编辑路线
# 玩家叫做的事: 清空底图和标记 / 路线从头规划; 和做完的结果
CLEAR, REPLAN = 'clear', 'replan'
DONE, FILES_BUSY, NO_POSITION, NO_MARKS = 'done', 'files_busy', 'no_position', 'no_marks'


def clean_settings(values):
    """读进来的设置去掉不认识的、超范围的拉回来。"""
    settings = dict(DEFAULTS)
    for key, value in values.items():
        if key in RANGES:
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                low, high = RANGES[key]
                settings[key] = min(high, max(low, float(value)))
        elif key in settings:
            settings[key] = bool(value)
    return settings
