"""悬浮图摆在哪、多大: 玩家拖成什么样就什么样(设置里的 LEFT、TOP、SIZE), 整个框都留在游戏画面里。

定位是截桌面看的, 会截到这个框(见 window), 所以拖到哪都让开定位要看的几处。
"""
from . import FRAME_SIZE, HEIGHT, LEFT, SIZE, SIZE_RANGE, TOP, bigmap, minimap, watermark

NEEDED = minimap.BOX, watermark.BOX, bigmap.SLIDER  # 定位要看的, 1440p 的 (x, y, 宽, 高)


def _frame_size(size, width, height):
    return round(FRAME_SIZE[0] * size * width), round(FRAME_SIZE[1] * size * height)


def frame_box(settings, width, height, avoid=True):
    """框在游戏画面里的 (x, y, 宽, 高), 像素; avoid: 让开定位要看的几处, 不让开的只有测试用。"""
    wide, tall = _frame_size(settings[SIZE], width, height)
    most_x, most_y = width - wide, height - tall
    x, y = min(most_x, round(settings[LEFT] * width)), min(most_y, round(settings[TOP] * height))
    if avoid:
        needed = [tuple(value * height / HEIGHT for value in box) for box in NEEDED]

        def clear(at):
            return all(at[0] + wide <= left or at[0] >= left + across or at[1] + tall <= top or at[1] >= top + down
                       for left, top, across, down in needed)

        across = {x} | {int(edge) for left, _, size, _ in needed for edge in (left - wide, left + size + 1)}
        down = {y} | {int(edge) for _, top, _, size in needed for edge in (top - tall, top + size + 1)}
        places = [(a, b) for a in across for b in down if 0 <= a <= most_x and 0 <= b <= most_y and clear((a, b))]
        x, y = min(places, key=lambda at: (at[0] - x) ** 2 + (at[1] - y) ** 2)
    return x, y, wide, tall


def drag_corner(start, corner, target, width, height):
    """拖框的一个角: 对角不动, 宽、高一起变, 碰到画面边就停。返回新的 (LEFT, TOP, SIZE)。

    start: 开始拖时的框, 和 frame_box 返回的一样; corner: 拖的角在不在 (右边, 下边); target: 要把它拖到的 (x, y)。
    """
    screen = width, height
    full = [share * length for share, length in zip(FRAME_SIZE, screen)]  # 一倍时的宽、高
    fixed = [start[axis] + (0 if far else start[axis + 2]) for axis, far in enumerate(corner)]
    pulled = [(target[axis] - fixed[axis]) * (1 if far else -1) for axis, far in enumerate(corner)]
    room = [screen[axis] - fixed[axis] if far else fixed[axis] for axis, far in enumerate(corner)]
    wanted = sum(pull * length for pull, length in zip(pulled, full)) / sum(length ** 2 for length in full)
    size = max(SIZE_RANGE[0], min(SIZE_RANGE[1], wanted, *(space / length for space, length in zip(room, full))))
    left, top = (at - (0 if far else length)
                 for at, far, length in zip(fixed, corner, _frame_size(size, width, height)))
    return left / width, top / height, size
