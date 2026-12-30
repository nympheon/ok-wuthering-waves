"""游戏镜头: 从朝向、俯仰和角色位置, 算出世界里的一个点在画面哪里。

2026-12-29 实机量的(大世界里站着、走、跑): 竖直视野 45 度, 俯仰怎么变都不变; 镜头正对着角色身上 EYE 米高的地方, 离它 ARM 米, 左右不偏。
角度都是弧度。朝向和 minimap 一样: 0 = 东, 顺时针为正; 俯仰: 抬头为正。世界坐标: x 往东, y 往南, z 往上, 米。
"""
import math

import numpy as np

WIDE, TALL = 960, 540  # 看画面时缩到这么大(见 look), 下面的像素都是这个大小里的
FOCAL = TALL / 2 / math.tan(math.radians(22.5))
CENTER_X, CENTER_Y = WIDE / 2, TALL / 2
ARM, EYE = 6.9, 1.35
MIDDLE = .9  # 水印上的高度是身体正中的, 脚在它下面这么多米; 怪、机关在配置里的高度是脚下的地面
CLEAR = 1.2  # 抬头看时镜头会落到地上, 被地面顶着往角色靠: 只能比 EYE 低这么多
STEEPEST = math.radians(88)  # 抬头、低头到底
USUAL = math.radians(-7)  # 关掉大地图、跑起来以后, 游戏自己会转回这附近


def axes(yaw, pitch):
    """镜头的 前、右、上。"""
    cy, sy, cp, sp = math.cos(yaw), math.sin(yaw), math.cos(pitch), math.sin(pitch)
    return np.array((cy * cp, sy * cp, sp)), np.array((-sy, cy, 0.)), np.array((-cy * sp, -sy * sp, cp))


def eye(yaw, pitch, feet=(0., 0., 0.)):
    """镜头在哪。feet: 角色脚下。"""
    arm = min(ARM, CLEAR / max(math.sin(pitch), .01))
    return np.asarray(feet, float) + (0, 0, EYE) - arm * axes(yaw, pitch)[0]


def rays(points, yaw, pitch):
    """画面上的点 (n, 2) -> 从镜头看出去的方向, 长度是 1。"""
    front, right, up = axes(yaw, pitch)
    found = (front + ((points[:, 0] - CENTER_X) / FOCAL)[:, None] * right
             - ((points[:, 1] - CENTER_Y) / FOCAL)[:, None] * up)
    return found / np.linalg.norm(found, axis=1)[:, None]


def locate(target, yaw, pitch, feet):
    """世界里的点在镜头的 (右, 下, 前) 各多少米。前大于 0 才在镜头前面, 画面上的位置是 (右, 下) / 前 * 焦距。"""
    front, right, up = axes(yaw, pitch)
    away = np.asarray(target, float) - eye(yaw, pitch, feet)
    return float(away @ right), float(-away @ up), float(away @ front)
