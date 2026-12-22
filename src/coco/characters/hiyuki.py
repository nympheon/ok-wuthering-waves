import base64
import time

import cv2
import numpy as np

from src.char.BaseChar import SwitchPriority
from src.char.Hiyuki import Hiyuki as NativeHiyuki
from src.coco.characters.base import CocoCharacter

# ---- E 图标空中/地面模板(和 4R22居 绯雪同一份) ----
# 人在空中时 E 图标是「人+竖月牙」(落华), 在地上是「人+横飘带」(白玉切)。48x48 灰度, 取自 2560x1440 原片几帧平均;
# 中间冷却数字那一条和左上角计数遮掉不比。22居 离线验过 2K 和缩到 1080: 图标亮着时对的那张 0.89~1.00、另一张 0.44~0.59;
# 12-22 海墟跑轴记录(720p)上 E 冷却中对的那张 0.72~0.88、另一张 0.35~0.57。白闪那一两帧两张都低, 判不出来
EAIR_TPL_G_B64 = (
    'q6qpuqqoqKebg4KCgoODg4ODg4OEg4J7cnR1d3l7fYCAgYKCgoGAf39+fn5+f39/qrjq5quoqKmkiYKCg4OEhIWGhoaHiId3ZmNlZWZpb3Z6foCB'
    'gICAgH9/fn19fn5/qtLZ6ayoqKiokYGCg4SEhYWGhoeHh4Z2aGZmZmdmZWdtdHl9f4CAf39+fn19fX1+qarP6KmnqKiplYGDhYaGhoaGhoaHh4V1'
    'ZmVmZ2dmZWVlZ2x0e35/f39+fn59fX1+p6bR6Kinp6eok4KFhoaHhoaGhYSFhoV0ZGRmZmdnZmVkZGZobXV/gX9+fn5+fX19p6fQ6Kmmp6eojYWG'
    'h4aGhoaFl6mkkod0ZWRkZGVlZWRkY2RlZmdyf4B/f35+fX1+pqfO56elp6ehiIaHh4eGhofR6NfLuZd0YmRjZGVlZWVkY2NkY2JkcHyAfn19fX6A'
    'pqeytaSmp6eUhoeGh4eIlrT7/Pv8/fW9ZWVjZGRkZGRkZGJiYmFhZG55fXx9fX2AnqalpaSloJOHhIWGhoaDpuHw897e7fv7z3JkYmNkZWVmZWJh'
    'YWFgYWRte319fX1+g46UlZSSioaEg4ODhYWGxdrWpIaHi7Pm/eahbmNkZXWdmH9lYWFhYGFib318fn19fn1+foKEhIOEg4ODhIWn/P366YaGhoZ6'
    'rOz79uDN2cd1Y2JiYWFhYWBgZHN9fX1+fHx9gYODg4ODg4KCgoPP9/f97oWFhYZ1YnCPqbKqg2RhYWJhYWFhYWFhYWh3fn5/fHx/g4SEg4ODgoKB'
    'goC299rrxIOFhYV0Y2RjY2NiYWBgYGBgYWBhYWFhYWJufH6AfX2DhIODg4KCg4OCgYGH3NO5r6aTgoRzYWFgYGBgYF9fXl1eXl5gYGBgYGBneoCA'
    'foCDhIODg4KBgoKCgYKFlceVvvv228SnnJ+hi3tnYlxeXGFma3F1fISJkpufmIR/f4GDhISDjZuptb3Dw8O5tNKj8vv85szWyMTT0uPdrazFycW9'
    'ta2lnZWKf3Vxbnd9gI67y+Lt+Pz79t3IwL28utPW++3i++isnpqWkZKfm21eXF1dXVxaWVpbW1xcXm57gom8+vz8/fz0xLq5ua+nqK7f/P33+++Y'
    'mamnpqqopJeKeWRaXFtaWltbW15hZG16hYaFouf8/vzpt7uvkYOJhYSp3/j79tCkhI2Zn6aop6imp6SJcF1YW1xfYWJkZWl2hYaGho3L+fz5xbuY'
    'hoR7jJ6bt+n7/vz61oVfaHOWoJycoaenqJt4Y2NhYWFjZWdyhoeGhoaFnuX778KkhYTe2azf+Kzl/f38+feNjeDZu+Xwp5mqqaqqnnthYmJiY2Rt'
    'hoeGhoaGhYi28PPBkpPHdH9z9enC/f395vbjp8VpcoXFqmZ/nKmrq66fYGNiYmNqhoiHhoaGhYWGkMDszouEgYVj8PjE/fz8p/Lu2bRobXDQoWRl'
    'aoOoqay4xXBmZWdsh4iHhoaGhoaGhYSNwNilgXyG/N7c+/iel/vx682UhKPJjWpqbG15pq6uw9x5bGtth4eGhoaGhoaGhYWEhImrrpvf6Kb3/MWE'
    'eL3z6eSqn9nDkm5ubm5vdKeusPXLa2ltiIeGh4aGhYWFhISEhISFhIzB0tPhzrfvsoSr3uzRqMLSvWlvbm5vb3qtr+n7oGpuiYmJiYmHhoWFhISE'
    'g4OEhrOLpOvY8/v70ISEuNPj6KXPzXhxb29vb26Us/T93G1wioqKi4qJh4eGhoWFhYOCq4p+pPHj6bXJz5eQopLa+Nrh0odzc3R1dHGF2f39+Xlx'
    'iouMjIuJiIiHhoaGhpfAj4iBw92oibT99pCEt4mapc7x24V5d3V1dHi8+v39+4d0iYyMjIqKiYiHh4eHhpzv4tbr9sOChrT87oR+m8PJwNHd3M6A'
    'fHt6jdn9/P79+HxziYyLi4qKiYmIh4eHiIB2f39+dXWChn6QhYGFgn+KiYR9w/msf5bQ9v39/f781XZ2iIuLi4uKiomIiIiJioqJhoWFhISEg4eC'
    'hoeIiYaFhIOEhsjd2fn9/f79/f37o3Z4iIqKi4uLiomIiIiIiIiIh4aGhYSFhYWGhoeHh4aHhYqlyPD7/f7+/v7+/fzPfXl5iIiKi4uLiYmIiIeI'
    'h4eHh4aGhYWFhYWGhoeGjKG73fP7/P39/v7+/v3+/eOHfHt5iYmLi6Pg1MW2o5eOioiGhoaGhYWJkqO2xNLp8vr9/f39/f3+/v7+/vz+4I6Cfnt6'
    'i4qKi4vV/Pr8/vv18u3n5+fo6u/3/P7+/v7+/f3+/f39/v7+/v7+/PnQjYKCfnx6jIuKi4qb8/v9/f39/f39/f39/f3+/v7+/v79/f39/f39/f39'
    '/v7987eKhoOAfnx6jIuLi4qIsPr+/f39/f39/f39/f39/f39/f39/f39/f39/f39/vzZmoiGhYJ+fXx7i4mLi4qKjsf8/v39/f39/f39/f39/f39'
    '/f39/f39/f39/P3856+OioiHhoOAfn59jIqKioqKi43O/v39/f3+/v7+/fz8/f38/v7+/f39/f38/Oi0kYyLi4qJhoSCgH59jYuLi4mJi4qNxvv8'
    '/f7+/v7+/f39/v38/fz69vv8/PvgsZCJiomKi4qIhoSDgoB9jo2Mi4mIiYyKh7v1/f3+/f39/Pr28OPW1M/b8Pny0qaIh4eHh4iIiomHiImGg4OB'
    'jY2Ni4uKiYmLioqayMrIv7mzppyircro9/744beUiYiIhoeHh4eHiIiHioyIhYWDjY2Mi4uLiYiIiomIi4eVq77L2ev3/Pz32raXioiLiIiIh4iI'
    'h4aGhoeHiImHhoWFjIyMjIuLioiHiIeIiouQsNf4+e7Xw6eTiIeHiIiJiIiHh4eHh4WEhIWFhoaFhYWFi4uMjIyNjIuJh4aGiIqKiYuSkIqJiYmJ'
    'iIiIiImJiIiIiIaEg4OEhISFhYWFhYWFjIyLjIyNjYuKiIaGh4iJioqLioqKiomJiIeHh4iKiYmHhYSDg4SEhISEg4SEhYWFjIyMi4yLiomKiIeH'
    'h4eHhoaIhoSEhIWEg4KBgoSFhIWEhIOEhIWFhYSEg4SFhYSD'
)
EAIR_TPL_A_B64 = (
    'rK2wvautq6icj46OjYyMi4uJhoaHiIZ9dnV1dnh7fHx7eXl4eHh4eHd3d3d2dXJyrrzr6K+trKunlJCQj46Ni4qHhYWIi4l3Z2NjZGZpb3R4eXp6'
    'eXl4d3Z2dnZ2dHJyr9Lc6LCtra2sm5GQjoyLiYaEg4SGiYh2ZmNiYmFhZGdrcHV5enl4dnV0dHV2dHJyr6/T6bOvr6+vnpCOjIuJh4SChISEhoZ1'
    'ZGRkY2JiZWZmZ2t0eXl3dnV0c3R1dHJxr6/U6bKwsLGxnImJiIeFhIKBgoSEg4iBg5SamJF1cmVlZWpsbXR2dnV0c3N0dHJxsK7T6bKxsLKsjoKD'
    'hYaFhIKBgYqqzOz7/Pz89ryWeWVlZ2tqbXBydXV0c3N0dHJwr67R6LKwsa6dg4GBhoeFhYSEsuv8/Pj38vHflJdxZ2ZlaWtsbm9vcXV0dHNzcnFw'
    'sLC5wbCxraOLg4KChIeGhKfm+eS9qJ6Hc2+Ck25oZ2dnbWxvcG9ub3FzdHNycnFwqa+wsq+toI6FhISDg4SLxPLInIeKjIx7bIWXbGZpZmZrbW9w'
    'cG9vb29ydHRzcnFwk5ygpJ6RhYKDhYWFhIbR2JeGhoaIjI5/ipurysCCaGttbnFxcG9vb29vcXR0c3FwkJCRj4SCg4KDiYWGidO0h4iFhYWIi5Gg'
    'npLy+/vMsNKIcXJxcHBvbm5ub3F0c3FxkZKRiYKCg4SUiIWIx6OEhYeGhIWHi6ipcY7j2/TB4P3VdHNzcXFwb29ubm9ydHJykZKOhYKEhJGRhoal'
    'o4GEgoaHhYSHo7aGcJ3m0/rok/jzd3V0c3Jwb29ubW5wc3NykY+GgoKEi6WIhpKsh4SEgoKFhYWctJSvpaDquLaWkvv1fHV0c3JycXBvbm1ucnVz'
    'kIyCgoOFqZWGh56HhoWFhIOEhpyyj4/5/Pz9+q531fvQeHh2dHRzcnFwb29ucHV0j4eBgoSSsIaHh4qFhoaGhoSBmreThcP7/fz68Prd+92VeIqi'
    'eXV0c3JycHBvcHV1jYSCg4auooaIh4aFh4eGh4Wj6tfJ2fX9/Pv6sKry+ql6eH3dhnV0dHRycXBwcHR2ioGBgZC5jIaHh4aFhoeFhYu2wKS69/39'
    'zpGEeNfFxfXmtXi1r3R0dHRzcnJxcXN2iIGCgaWyh4aHhoaFhYWDhpe0qKbb/Pz9y21wovzdfYe22eTT3nZ0dHRzc3JycnJ2h4KChLWnhoaHhoWD'
    'iYqQ4ebk7/nz5+375nNxw+WdfXhve4nE0JNzdHNzc3NzcnN2h4SDkbmjhYaGhn+jxaKJ4O/46eLm+er86Xdy1PKmmaa9vqfAysKSdHNzc3NzcnJ3'
    'hoWEnbyghYSCi7fExaKeuPPxzeHp+ur7w3d20ON3c37eyHZ6nNWydHJycnJycnJ3h4aFprqhhoWCqJubxbCqfcD029a1166Ib3h4vvR9doHzxG10'
    'geCMc3FycXJycXJ3iYeGrLqjhISEf4Cbw6uNe7/f2PTAx6Fydnl5meqmdZfku5CImM6ucnJycXFxcXJ3ioiHr7mmg4ODhIKbwrCQkMrNy/nYyaJ2'
    'eHl6j6PWcrDEup2ZpsLOcnFycXFwcXF2ioiHsbqshIKBg4KawrChqMvNksji3qJ4d3d5j4iMpbHKqnyJnsnhe3JycXFwcHB1i4iIsru1h4KBgYGa'
    'w7C8rsKsfYzD976CeXZ3j4h1kKTKm3Z1jMbglHNycnFwb29zi4mJsLu6mYWCgYCaxbnCp6ajf4ib7NzhtHpzkZ6Ffp7Gm3R0gMLKvnVzcnFwb29z'
    'jIiKqrq8r4aDgn+ax77BnZ6ehISUxdD73ox6y+eqfI/RqW5wmsKi5nlzcXFwb29zj4iKnrO8uJOCgn6b0sCwi6qthHiVwbLa8oJ3yOXMmpu4x6mr'
    'v5x76ZB0cnJxcHB0kYmIk6m8u7GGgX99n6SHdnNxdndxbGyC4pB1eHtqb3Ftd4OEe4iS0LBycnJxcHF2koqGiZy5u72jgn+fs4p5eXl6eXl2dnV1'
    'oHx0dXNycnJzdHN1kbCRrtVycnJxcXN4k4yHh5Onuru5mYq2j3l4d3d3d3d2dXV2dHVzdHNzcnJyc3mcs5SHjvV7cnJyc3Z6lo+Ih4uTuLi4uKCP'
    'enp4d3V2dnZ2dnV1dHR0dHNzcnNzhaqxjZWvjO2YcnJzdXp8lZKLiIaCpLi4uLipinl5eHZ2dnV1dXV1dHR0c3NzdYOhs6CSpbKxlte3cnJyd3t8'
    'lJSOiIaDiLS4t7e2tKOKe3h3dnZ2dXV0c3NzdIGSpbGupaWxsbC0y8DNc3JyeXx8kpKPi4iFhJG4t7e2tLWzsqKRjIWCg4OGi4+eqrGysbCwr6+w'
    'sb3p9rHnc3J3fX19j5CPi4iGg4CkuLe1tbS0tLW0tLWysLKysrKxsbGxsbGxr7Cy0PX9+qP2enR7fH19jY6OjImGg4GGrL21tLOztLOztLSzsrKx'
    'sbGxsrGxsLKyr8Pp+/39+5/yi3l9fX19i4uMjIiGhIKBgaLQubOzs7Ozs7OzsrGxsrKysbKysa/E5fn9/f387Ivcm3x9fn19ioqKioiIhYF/fHuR'
    '0dG6sbSzs7K0srKysrKysrK91Ov7/f38/fvKf3LEoX1+fn19iImJiYiIhoKAfnp5eq/p59LFvrq3tre6ur/N2e36/f7+/v374JtzcnS3mHx9fXx8'
    'iIiIiYmIh4WCf3t4dnR8rd/5+vj2+Pf3+Pv9/v7+/f39+d6gdnBydXioin19fHx7h4eIiIiIiIaFgXx5dnV1dHWJsMzv+/3+/f38/f39++m4kXdz'
    'cXR2enqSgH19fHt7h4eHiIiIiIaGg357eHd2dXV1dXeFmrTM2uHYybiih3x3d3Zzdnh6e3t7e3x8fHt6hoeHiImJiYeGhYJ/e3l3dXR1dXV1dXR0'
    'dHRxcHBydnh4d3h7fHx7e3t7e3t7e3p5h4eHiImJiIeGhIOBgH16dnV0c3JzdXRzcnJycXJ1d3h7fICAfn18fX18fHt7e3p4h4eHh4aHhoWFhIOC'
    'gYB/fXl1c29vb25tbW1ubXB1e4CCgoJ+fX1+fn59fHt7enh3'
)
EAIR_TPL_G = np.frombuffer(base64.b64decode(EAIR_TPL_G_B64), np.uint8).reshape(48, 48)
EAIR_TPL_A = np.frombuffer(base64.b64decode(EAIR_TPL_A_B64), np.uint8).reshape(48, 48)
_ey, _ex = np.mgrid[0:48, 0:48]
EAIR_MASK = ((((_ex - 23.5) ** 2 + (_ey - 23.5) ** 2) < 22 ** 2) & ~((_ey >= 16) & (_ey <= 34))
             & ~((_ex < 14) & (_ey < 14))).astype(np.uint8)
# 图标的笔画(模板里最亮的两成): 看这些点有多亮, 分 E 还有没有次数
EAIR_STROKE_G, EAIR_STROKE_A = ((tpl >= np.percentile(tpl[EAIR_MASK > 0], 82)) & (EAIR_MASK > 0)
                                for tpl in (EAIR_TPL_G, EAIR_TPL_A))


class Hiyuki(CocoCharacter, NativeHiyuki):
    # 在场/阶段总超时 (秒)
    FIELD_TIME_OUT: float = 16.0
    # Linnai BUFF 时长 (秒)
    LINNAI_FIELD_TIME_OUT: float = 18.0
    # hold_liberation 长按的总超时 (秒)
    HOLD_LIB_TIME_OUT: float = 8.0
    # lib1 CD ≤ 此值 (秒) 才进 perform_standard
    STANDARD_LIB_CD_MAX: float = 3.5
    # 入场起手普攻时长 (秒)
    INTRO_NORMAL_ATTACK_TIME: float = 1.0
    # 共鸣后接的普攻时长 (秒)
    POST_RES_NORMAL_ATTACK_TIME: float = 0.3
    # 放完大招后、切人前的 settle (秒)
    POST_LIB_SETTLE: float = 0.5
    # 归刃(二段大招)枯霜放完就放: 枯霜给 1 点归刃, 而武霜只有开大给的 3 点, 一次预求身只攒得出一次枯霜。
    # 没看到枯霜图标亮过的话, 居合够这么多刀也放: 第 4 刀起没有武霜, 再居合也攒不出枯霜了
    LIB2_KENDO_COUNT: int = 4
    # 枯霜图标从淬寒满一直亮到枯霜第 132F(主伤害打出来、归刃到手)才灭。灭了这么久才算放完, 免得特效挡一帧就按 R 把它打断
    LIB2_HEAVY_GONE: float = 0.2
    # lib2 CD 等待时间 (秒)
    HOLD_LIB_CD_WAIT: float = 1.5
    # 按住 R 这么久之内不判脱战: 蓄力 1.6~3.5 秒 HUD 还在, 接着收刀演出 HUD 一灭就锁不到怪, 那一刻去找怪会判成脱战。
    # 实机从按住到 HUD 灭最长 5.2 秒; 过了还没放出来就照常判, 怪死光了不干按着
    HOLD_LIB_NO_CHECK: float = 6.0
    # 收刀演出每次 6.0 秒(时停), 演完 HUD 才回来。等到这么久还没回来 = 怪死完出结算了
    LIB2_ANIMATION_CAP: float = 8.0
    # 重击/大招前等"重新锁定敌人(has_long_action2)"的最长等待 (秒): 超时仍未锁上则跳过本次, 不空招
    WAIT_LOCK_TIME_OUT: float = 2.0
    # 一大(最多 16s) + 二大(最多 16s) 一次上场可能超过默认 30 秒
    PERFORM_HARD_TIMEOUT = 40.0

    # ---- 原地居合(照 4R22居 绯雪的打法): 闪避进架势 -> 居合 -> 认到出刀马上跳, 跳后马上砸回地面 ----
    # 居合第 1 帧就扣寒意、出伤害, 后面往前冲的那段(帧表 居合-2, 没锁到怪时冲很远)能被跳/E 打断。
    # 砸回地面: E 好了跳后接落华; 没好就出刀那下左键按着跳, 空中长按普攻是下落攻击。光跳的话人要在空中飘一下才落地。
    # 闪避进架势前人要在地上: 空中架势出刀后跳不了(再跳是二段跳), 往前冲那段打不断。
    # 架势里不连点左键: 连续居合每一刀都往前冲, 所以每一刀都从闪避进架势起手。
    # 闪避键是披风(hiyuki_right) = 这下闪避能进架势; 架势里左键是居合图标(hiyuki_left)。
    # 两个图标亮 0.87~0.98、不亮 0.30~0.59: 原来的 0.5 会把不亮当成亮
    IAI_ICON_THRESHOLD: float = 0.75
    IAI_ICON_VARIANCE: float = 0.01
    # 闪避/左键/跳/E 每下按住多久(task.click 按下抬起之间一帧都没有, 游戏有时不收)
    IAI_KEY_HOLD: float = 0.05
    # 闪避后这几个时刻点左键: 架势第 30F(0.50s)才出得了刀, 早点的游戏会缓存
    IAI_TAPS = (0.10, 0.25, 0.40)
    # 闪避后这么久左键还没变居合图标、披风也没灭 = 没进架势(闪避被吞/寒意不够): 不跳, 这么久之内不再试
    IAI_STANCE_TIMEOUT: float = 0.35
    IAI_SKIP_AFTER_MISS: float = 1.0
    # 早于这个时刻的图标变化不算出刀(闪避后 0.2s 左右居合图标会闪一下)
    IAI_CAST_EARLIEST: float = 0.42
    # 一直没读到出刀: 从 IAI_RETAP_FROM 起每 IAI_RETAP_EVERY 补点一下左键, 到 IAI_CAST_TIMEOUT 按出了刀算
    IAI_RETAP_FROM: float = 0.62
    IAI_RETAP_EVERY: float = 0.12
    IAI_CAST_TIMEOUT: float = 0.95
    # 已经在架势里(没经过闪避)点一下左键后, 最多等这么久出刀信号; 没等到就不跳
    IAI_FOLLOW_WAIT: float = 0.30
    # 跳: 认到出刀后 IAI_JUMP_AFTER, 而且不早于闪避后 IAI_JUMP_MIN。跳早了会把还没出手的居合顶掉
    # (22居 实机: 出刀在闪避后 0.52~0.60s; 0.566s 跳 12 局只成 2 局, 0.616s 跳一直正常)
    IAI_JUMP_AFTER: float = 0.02
    IAI_JUMP_MIN: float = 0.62
    # 跳后这么久按 E: 空中 E 是落华, 往下砸、给 75 寒意, 落地就能再闪避进架势
    IAI_E_AFTER_JUMP: float = 0.09
    # 跳起到落地 / 落华砸到地面要这么久。没落地不闪下一刀(会进空中架势, 出刀后再跳就是二段跳, 越飘越高),
    # 也不点普攻(空中普攻会续空)
    IAI_LAND: float = 0.75
    IAI_E_LAND: float = 0.55
    # E 没好: 第 3 下左键改成从闪避后这一刻按住, 跳起来变下落攻击(22居 那几刀居合也是左键按着跳的)。
    # 地上长按普攻是重击(松手往前突进), 所以按住到跳只留 0.17s(22居 按下到跳 0.09~0.15s);
    # 到 IAI_RETAP_FROM 还没认到出刀就松开, 照常补点, 跳后不砸
    IAI_HOLD_AT: float = 0.45
    # 跳后这么久松开左键(22居 跳后 0.57s 松)
    IAI_PLUNGE_RELEASE: float = 0.57
    # 跳起到砸回地面、落地那一下打出来: 22居 跳后 0.70~0.72s 落地, 落地 0.09s 内闪避会把落地那一下打断(少 22 寒意),
    # 手打都在跳后 0.78~0.81s 才闪
    IAI_PLUNGE_LAND: float = 0.80
    # 闪避进架势前 E 图标是落华样式(人在空中)就等落地。落华第 16F 就给寒意, 披风亮的时候人还在往下砸, 上面那些
    # 按时间估的落地有时早了: 12-22 海墟白玉切+落华之后早 0.01s 闪避, 进了空中居合, 人冲出去。读框照 22居(4K hcenter 坐标)
    IAI_AIR_CENTER = (3247.5, 1932.0)
    IAI_AIR_HALF = 84
    # 一张 >= IAI_AIR_MIN 且比另一张高 IAI_AIR_MARGIN 才算, 不然当读不出来(读不出来不等)
    IAI_AIR_MIN: float = 0.55
    IAI_AIR_MARGIN: float = 0.12
    # 笔画亮度到这么多 = E 还有次数: 亮着 240~255, 用完了最高 210(2K 录屏和 720p 记录一样)。开完一段大招 E 有两次,
    # 放掉一次图标照样亮着、上面却有冷却数字, 只看冷却会当成没好
    IAI_E_LIT: int = 225
    # 自己跳起来/落华的落地只差一点点, 先等这么久; 还没落地就是在飘着, 砸下来(iai_drop)
    IAI_GROUND_WAIT: float = 0.30
    # 砸了还没落地(站在怪身上/读错了)就照闪, 出刀后当在空中: 不跳; 这么久之内不再等也不再砸
    IAI_GROUND_SKIP: float = 3.0
    # 飘在空中(白玉切挑上天; 空中普攻/空中居合之后): 砸回地面(iai_drop)。连点左键的话先打两段空中普攻, 越打越飘:
    # 12-22 海墟三次空中居合都是白玉切之后飘着等不到落地。
    # E 还有次数按落华: 白玉切后 0.65s 才接得出来, 0.5s 左右按的游戏会缓存; 每 IAI_DROP_E_EVERY 按一下, 按到图标暗掉
    IAI_DROP_E: float = 0.45
    IAI_DROP_E_EVERY: float = 0.10
    # E 没次数就按住左键(空中长按普攻 = 下落攻击)。按下 0.3s 才算长按, 所以离地前就按下: 0.65s 能接招时已经是长按,
    # 直接出下落攻击, 不会先冒一段空中普攻
    IAI_DROP_PRESS: float = 0.15
    # 按到读出落地马上松(地上接着按就成了重击, 松手往前冲)。最多按这么久: 飘着的时候按下, 可能先多出一段空中普攻再砸,
    # 到落地要 1.6s; 图标一直读不出来的话按估的落地时间松
    IAI_DROP_CAP: float = 2.0
    IAI_DROP_BLIND: float = 0.9
    # 白玉切 0.41~0.46s 后 E 图标才变空中样式: 过了这么久还是地面样式 = 没被挑起来
    IAI_DROP_LIFT: float = 0.75
    # 落地后再等这么久才闪: 落地那一下第 4F 才打出来, 闪早了少 22 寒意
    IAI_DROP_SETTLE: float = 0.09
    # 地面 E(白玉切)把人挑上天(动作 120F): 这么久之内算在空中, 出刀后不跳(二段跳), 有 E 就按落华砸下来
    IAI_LAUNCH_AIR: float = 2.5
    # click_resonance 按到读出冷却数字才停: 只有一次 E 时放出来 0.04~0.23s 就读到; 还有第二次的话图标亮着数字认不出, 会接着按,
    # 超过 IAI_E_TWICE 可能连落华也按出来了
    IAI_E_SEEN: float = 0.2
    IAI_E_TWICE: float = 0.5

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.lib_permission = True
        self.reset_lib2()
        self.reset_iai()

    def switch_out(self, con_full=False):
        """角色切出时重置状态"""
        # 原生版切出会清零刀数，加固版保留本次预求身进度。
        count = self.lib2_count
        super().switch_out(con_full)
        self.lib2_count = count
        self.reset_iai()

    def reset_lib2(self):
        """归刃的进度跟着预求身走: 换人、这波怪打完都不清(预求身和攒的层数也还在), 归刃放掉、变回常世身才清。"""
        self.lib2_count = 0     # 这次预求身出了几刀居合
        self.lib2_heavy_at = 0  # 枯霜图标最后一次亮着是什么时候(0 = 没亮过)

    def lib2_due(self):
        """该放归刃了: 枯霜图标亮过、灭了有一会儿 = 枯霜放掉了; 还亮着就先放枯霜。"""
        if self.lib_heavy_available():
            return False
        if self.lib2_heavy_at:
            return time.time() - self.lib2_heavy_at >= self.LIB2_HEAVY_GONE
        return self.lib2_count >= self.LIB2_KENDO_COUNT

    def reset_iai(self):
        self.iai_air_until = 0.0     # 跳起来/落华: 估计这一刻之前还在空中
        self.iai_launched_at = -1.0  # 最近一次地面 E(白玉切)的时刻
        self.iai_skip_until = 0.0    # 没进架势: 这一刻之前不再试
        self.iai_ground_skip_until = 0.0  # 等落地等满过: 这一刻之前不再等
        self.iai_ground_waited = 0.0      # 这一刀闪避前等落地等了多久
        self.iai_count = 0

    def do_perform(self):
        if self.has_intro:
            self.continues_normal_attack(self.INTRO_NORMAL_ATTACK_TIME)

        if self.has_long_action() and self.task.get_cd('liberation') <= self.STANDARD_LIB_CD_MAX:
            self.perform_standard()

        if self.has_long_action2():
            lib_success = self.perform_lib()
            if lib_success:
                self.sleep(self.POST_LIB_SETTLE)
                self.switch_next_char()
                return

            elif self.lib_permission and self.has_long_action2() and self.liberation_available():
                if self.hold_liberation():
                    self.sleep(self.POST_LIB_SETTLE)
                    self.switch_next_char()
                    return

        self.switch_next_char()

    def perform_standard(self):
        self.reset_lib2()  # 在常世身: 上一次预求身的进度作废
        timeout = self.FIELD_TIME_OUT
        if self.has_intro and self.check_outro() == 'char_linnai':
            timeout = self.LINNAI_FIELD_TIME_OUT

        while self.has_long_action() and self.time_elapsed_accounting_for_freeze(self.last_perform) < timeout:
            self.click_echo(time_out=0)
            self.click_resonance(send_click=False, time_out=0)

            if self.liberation_available():
                if self.click_liberation():
                    self.logger.debug('hiyuki perform lib1')
                    return

            if self.is_mouse_forte_full():
                self.task.click(key="right")
                self.heavy_click_forte(check_fun=self.is_mouse_forte_full)
                # 重击后大招一般马上亮; 等不到别耗满整段在场时间
                self.task.wait_until(self.liberation_available, post_action=self.click_with_interval, time_out=3.0)
                if self.click_liberation():
                    self.logger.debug('hiyuki perform lib1')
                    return
            else:
                self.click(interval=0.1)
            self.sleep(0.05)

    def perform_lib(self):
        start = time.time()
        timeout = self.FIELD_TIME_OUT
        if self.has_intro and self.check_outro() == 'char_linnai':
            timeout = self.LINNAI_FIELD_TIME_OUT

        is_timeout = False

        while self.has_long_action2() and self.time_elapsed_accounting_for_freeze(start) < timeout:
            self.f_break()
            self.click_echo(time_out=0)

            is_timeout = self.time_elapsed_accounting_for_freeze(start) >= timeout - 0.5
            lib2_due = self.lib2_due()
            if self.lib_permission and self.task.use_liberation and (lib2_due or is_timeout):
                count = self.lib2_count
                if self.liberation_available():
                    if self.hold_liberation():
                        self.logger.info(f'hiyuki perform lib2 (iai: {count}, due: {lib2_due}, timeout: {is_timeout})')
                        return True
                elif self.iai_floating() and not self.task.has_cd('liberation'):
                    # 人在空中大招图标是灰的: 先砸回地面, 落地就放
                    self.iai_drop()
                    continue

            # 披风亮着、人在地上: E 留到居合跳起来再按(空中 E = 落华), 不在地上按出白玉切把人挑上天
            iai_ready = self.iai_can_start()
            in_air = self.iai_in_air()
            res_resonance = None
            if not iai_ready or self.iai_launched():
                # 注意确认 click_resonance 的返回值类型，防止 TypeError
                res_resonance = self.click_resonance(send_click=False, time_out=0)
            if res_resonance and res_resonance[0]:
                self.note_resonance_cast(res_resonance[1], in_air)
                if is_timeout:
                    break
                if self.iai_launched():
                    # 白玉切把人挑上天了: 接落华或者下落攻击砸回地面
                    self.iai_drop()
            elif self.lib_heavy_available():
                if is_timeout:
                    break
                if self.wait_locked(self.WAIT_LOCK_TIME_OUT):
                    self.heavy_click_forte(check_fun=self.lib_heavy_available)
                if self.task.wait_until(self.liberation_available, post_action=self.click, time_out=0.5):
                    if self.wait_locked(self.WAIT_LOCK_TIME_OUT) and self.hold_liberation():
                        self.logger.info('hiyuki perform lib2 (after heavy)')
                        return True
                self.sleep(0.1)
            elif iai_ready:
                self.iai_in_place()
                if is_timeout:
                    break
            elif self.iai_airborne():
                # 跳起来/落华还没落地: 不点普攻(空中普攻会续空), 等落地
                self.wait_iai_landed()
            elif self.in_iai_stance():
                # 已经在架势里(没经过闪避): 点一下出刀, 认到了马上跳; 不连点
                self.iai_follow_up()
            elif self.iai_floating():
                # 飘在空中: 不点普攻(空中普攻会续空), 砸回地面
                self.iai_drop()
            else:
                self.click()

            self.sleep(0.05)

        # 循环外的兜底判定: 到点了还没放。没锁着怪(怪刚死、新的还没出来)就不放, 进度留着下次上场接着放
        if self.lib_permission and self.task.use_liberation and self.has_long_action2():
            self.wait_iai_landed()  # 刚跳起来的话大招图标还是灰的
            if self.liberation_available() and self.hold_liberation():
                self.logger.warning('hiyuki perform lib2 (final fallback)')
                return True

        return False

    def lib_heavy_available(self):
        """枯霜能放(淬寒 3 层满)。亮过就记下来, 见 lib2_due。"""
        lit = bool(self.task.find_one('hiyuki_lib_forte', threshold=0.7))
        if lit:
            self.lib2_heavy_at = time.time()
        return lit

    def wait_locked(self, time_out):
        """等到重新锁定敌人(has_long_action2 为真)再返回 True; 等满 time_out 仍未锁上返回 False。

        期间用 post_action=self.click 持续普攻——既维持/重新锁定敌人, 又不空转。
        用于重击/大招前: 避免在"敌人刚死、新敌未锁"的窗口里空放。
        """
        return bool(self.task.wait_until(self.has_long_action2, post_action=self.click, time_out=time_out))

    # ---------------- 原地居合 ----------------

    def iai_icon(self, name):
        return bool(self.task.find_one(name, threshold=self.IAI_ICON_THRESHOLD,
                                       horizontal_variance=self.IAI_ICON_VARIANCE,
                                       vertical_variance=self.IAI_ICON_VARIANCE))

    def iai_stance_ready(self):
        """闪避键是披风: 这下闪避能进居合架势(寒意 >=100, 刚打过普攻/E/居合/变奏)。"""
        return self.iai_icon('hiyuki_right')

    def in_iai_stance(self):
        """左键是居合图标: 在架势里, 这时点左键就是居合。"""
        return self.iai_icon('hiyuki_left')

    def iai_airborne(self):
        """自己跳起来/按出落华之后还没落地。"""
        return time.time() < self.iai_air_until

    def iai_launched(self):
        """刚被地面 E(白玉切)挑在空中。"""
        return self.iai_launched_at > 0 and time.time() - self.iai_launched_at < self.IAI_LAUNCH_AIR

    def iai_can_start(self):
        """这一轮出原地居合: 披风亮着、没在跳起来的半空、刚才没失手。"""
        if time.time() < self.iai_skip_until or self.iai_airborne():
            return False
        return self.iai_stance_ready()

    def note_resonance_cast(self, duration=0.0, in_air=False):
        """主循环放出了 E(按了 duration 秒)。按的时候人在空中(in_air)是落华, 往下砸; 在地上是白玉切, 挑上天。
        按过 IAI_E_TWICE 才停、图标已经是空中样式还暗了 = 白玉切之后又接出了落华。"""
        now = time.time()
        style, lit = self.iai_e_read()
        twice = duration >= self.IAI_E_TWICE and style != 'G' and not lit
        if in_air or twice or self.iai_airborne() or self.iai_launched():
            self.iai_launched_at = -1.0
            self.iai_air_until = max(self.iai_air_until, now + self.IAI_E_LAND)
        else:
            # 图标还没变空中样式 = 刚放出来, 前面按的那些没收
            self.iai_launched_at = now - (min(duration, self.IAI_E_SEEN) if style == 'G' else duration)

    def wait_to(self, at, each=None):
        """等到 at 这一刻, 每来一帧调一次 each。
        不走框架的 sleep: 它会判战斗, 没锁到怪时原地点中键找怪, 跳的时机就乱了。"""
        while True:
            left = at - time.time()
            if left <= 0:
                return
            if left > 0.03:
                self.task.next_frame()
                if each is not None:
                    each()
            else:
                time.sleep(left)

    def wait_iai_landed(self):
        self.wait_to(self.iai_air_until)

    def iai_e_read(self):
        """读 E 图标: (样式, 亮没亮)。样式 'A' 空中(落华) / 'G' 地面(白玉切), 读不出来是 None; 亮着 = 还有次数。"""
        frame = self.task.frame
        if frame is None:
            return None, False
        h, w = frame.shape[:2]
        if h <= 0 or w <= 0:
            return None, False
        s = h / 2160.0
        (cx, cy), half = self.IAI_AIR_CENTER, self.IAI_AIR_HALF
        x1 = int(w / 2 + (cx - half - 1920) * s)
        x2 = int(w / 2 + (cx + half - 1920) * s)
        y1 = int((cy - half) * s)
        y2 = int((cy + half) * s)
        if x1 < 0 or y1 < 0 or x2 > w or y2 > h or x2 - x1 < 8:
            return None, False
        roi = cv2.cvtColor(np.ascontiguousarray(frame[y1:y2, x1:x2, :3]), cv2.COLOR_BGR2GRAY)
        roi = cv2.resize(roi, (56, 56), interpolation=cv2.INTER_AREA)
        found = []
        for tpl in (EAIR_TPL_G, EAIR_TPL_A):
            res = cv2.matchTemplate(roi, tpl, cv2.TM_CCOEFF_NORMED, mask=EAIR_MASK)
            _, score, _, at = cv2.minMaxLoc(np.nan_to_num(res, nan=-1.0, posinf=-1.0, neginf=-1.0))
            found.append((score, at))
        (g, g_at), (a, a_at) = found
        if a >= self.IAI_AIR_MIN and a - g >= self.IAI_AIR_MARGIN:
            style, (x, y), stroke = 'A', a_at, EAIR_STROKE_A
        elif g >= self.IAI_AIR_MIN and g - a >= self.IAI_AIR_MARGIN:
            style, (x, y), stroke = 'G', g_at, EAIR_STROKE_G
        else:
            return None, False
        return style, bool(np.median(roi[y:y + 48, x:x + 48][stroke]) >= self.IAI_E_LIT)

    def iai_air_read(self):
        """E 图标是空中样式('A')还是地面样式('G'); 读不出来返回 None。"""
        return self.iai_e_read()[0]

    def iai_e_ready(self):
        """E 还能放: 图标亮着。读不出图标才看冷却。"""
        style, lit = self.iai_e_read()
        return lit if style else self.resonance_available()

    def iai_in_air(self):
        """人在空中(出刀后不能跳, 再跳是二段跳): 看 E 图标, 读不出来才按白玉切的时间估。"""
        read = self.iai_air_read()
        return read == 'A' or (read is None and self.iai_launched())

    def iai_floating(self):
        """人飘在空中: 不是自己跳起来/落华正在落地的那一段, 刚才也没砸失手。"""
        return (not self.iai_airborne() and time.time() >= self.iai_ground_skip_until
                and self.iai_air_read() == 'A')

    def iai_ground_gate(self):
        """闪避进架势前: 人在空中就等落地, 读到一帧地面就放行; IAI_GROUND_WAIT 还没落地就砸下来。在地上或读不出来不等。
        等了多久记在 iai_ground_waited(日志里那一刀前面的 g0.xx)。"""
        self.iai_ground_waited = 0.0
        if time.time() < self.iai_ground_skip_until or self.iai_air_read() != 'A':
            return
        start = time.time()
        try:
            while time.time() - start < self.IAI_GROUND_WAIT:
                self.task.next_frame()
                if self.iai_air_read() == 'G':
                    return
            if self.iai_drop():
                self.wait_iai_landed()
        finally:
            self.iai_ground_waited = time.time() - start

    def iai_drop(self):
        """人飘在空中: 砸回地面再说(空中架势出的居合打不断, 会冲出去; 归刃也要在地上放)。
        E 还有次数就按落华(E), 没有就按住左键到落地(A, 下落攻击)。读到落地返回 True。"""
        start = time.time()
        hold_at = next_e = lifted_at = start
        if self.iai_launched():
            hold_at = max(start, self.iai_launched_at + self.IAI_DROP_PRESS)
            next_e = max(start, self.iai_launched_at + self.IAI_DROP_E)
            # 白玉切离地前 E 图标还是地面样式, 这时读到的地面不算落地
            lifted_at = self.iai_launched_at + self.IAI_DROP_LIFT
        self.iai_launched_at = -1.0
        known = lit = seen_air = landed = holding = False
        how = '-'
        try:
            while True:
                style, bright = self.iai_e_read()
                if style:
                    known, lit = True, bright
                    seen_air = seen_air or style == 'A'
                now = time.time()
                if style == 'G' and (seen_air or now >= lifted_at):
                    landed = True
                    break
                if now >= hold_at + (self.IAI_DROP_CAP if known else self.IAI_DROP_BLIND):
                    break
                if lit and not holding:
                    if now >= next_e:
                        how = 'E'
                        self.iai_press_e()
                        next_e = now + self.IAI_DROP_E_EVERY
                elif how == '-' and now >= hold_at and not self.in_iai_stance():
                    # 居合图标亮着不按: 这时按左键又是一刀空中居合, 只等落地
                    how = 'A'
                    self.task.mouse_down(key='left')
                    holding = True
                self.task.next_frame()
        finally:
            if holding:
                self.task.mouse_up(key='left')
        now = time.time()
        if landed:
            self.iai_air_until = now + self.IAI_DROP_SETTLE
        else:
            self.iai_ground_skip_until = now + self.IAI_GROUND_SKIP
            if not known:
                self.iai_air_until = now + self.IAI_GROUND_WAIT
        self.logger.info(f'hiyuki drop {how} {now - start:.2f}{"" if landed else " still in the air"}')
        return landed

    def tap_mouse(self, key='left'):
        self.task.mouse_down(key=key)
        try:
            time.sleep(self.IAI_KEY_HOLD)
        finally:
            self.task.mouse_up(key=key)

    def iai_jump(self):
        self.task.send_key(self.task.key_config.get('Jump Key') or 'space', down_time=self.IAI_KEY_HOLD)

    def iai_press_e(self):
        self.send_resonance_key(down_time=self.IAI_KEY_HOLD)
        self.record_resonance_use()

    def iai_in_place(self):
        """闪避进架势 -> 点左键出居合 -> 认到出刀马上打断往前冲的那段。返回进没进架势。

        出刀信号(都要先见过进架势: 居合图标亮过、披风灭过):
          R: 披风又亮了 = 出刀了, 寒意还够下一刀
          L: 居合图标灭了 = 最后一刀出去了
          T: 都没读到, 到 IAI_CAST_TIMEOUT 按出了刀算
        E 没好的时候第 3 下左键改成从 IAI_HOLD_AT 按住, 一直按到跳起来(见 iai_cancel)。
        """
        self.wait_iai_landed()
        self.iai_ground_gate()
        if not self.has_long_action2():
            # 怪没了/没锁到: 不出这一刀, 免得冲出去
            return False
        launched = self.iai_in_air()
        # 跳后接不了落华就按着左键跳; 人在空中(砸了还没落地)不跳, 也不按住
        plunge = not launched and not self.iai_e_ready()
        t0 = time.time()
        self.tap_mouse('right')
        taps = list(self.IAI_TAPS[:-1] if plunge else self.IAI_TAPS)
        next_retap = self.IAI_RETAP_FROM
        left_seen = False
        cape_gone = False
        holding = False
        how = 'T'
        try:
            while True:
                now = time.time() - t0
                if taps and now >= taps[0]:
                    taps.pop(0)
                    self.tap_mouse('left')
                    continue
                if plunge and not holding and now >= self.IAI_HOLD_AT:
                    self.task.mouse_down(key='left')
                    holding = True
                    continue
                self.task.next_frame()
                left = self.in_iai_stance()
                cape = self.iai_stance_ready()
                left_seen = left_seen or left
                cape_gone = cape_gone or not cape
                now = time.time() - t0
                # 居合图标在架势外也可能亮着(上一刀的连续居合), 光看它分不出闪避被吞了没有, 披风也得灭过
                stance_seen = left_seen and cape_gone
                if stance_seen and now >= self.IAI_CAST_EARLIEST:
                    if cape:
                        how = 'R'
                        break
                    if not left:
                        how = 'L'
                        break
                if not stance_seen and now > self.IAI_STANCE_TIMEOUT:
                    self.iai_skip_until = time.time() + self.IAI_SKIP_AFTER_MISS
                    self.logger.info(f'hiyuki iai no stance {now:.2f}')
                    return False
                if now >= self.IAI_CAST_TIMEOUT:
                    break
                if now >= next_retap:
                    if holding:
                        # 按着还没认到出刀: 地上再按下去就成了重击, 松开照常补点, 这一刀跳后不砸
                        self.task.mouse_up(key='left')
                        holding = plunge = False
                    self.tap_mouse('left')
                    next_retap += self.IAI_RETAP_EVERY
                    continue
                time.sleep(0.005)
            # 按着的左键交给 iai_cancel 松
            hold, holding = holding, False
            gate = f'g{self.iai_ground_waited:.2f} ' if self.iai_ground_waited else ''
            self.iai_cancel(t0 + self.IAI_JUMP_MIN, launched, f'{gate}{how}{time.time() - t0:.2f}', hold)
            return True
        finally:
            if holding:
                self.task.mouse_up(key='left')

    def iai_follow_up(self):
        """已经在架势里(居合图标亮着、披风没亮): 点一下左键出刀, 认到出刀马上打断; 没认到不跳。
        披风亮着(刚失手、还没到重试的时候)就什么都不按: 这时点左键是连续居合, 出了刀也认不出来。"""
        if self.iai_stance_ready() or not self.has_long_action2():
            return False
        launched = self.iai_in_air()
        t0 = time.time()
        self.tap_mouse('left')
        how = None
        while time.time() - t0 < self.IAI_FOLLOW_WAIT:
            self.task.next_frame()
            if self.iai_stance_ready():
                how = 'R'
                break
            if not self.in_iai_stance():
                how = 'L'
                break
        if how is None:
            return False
        self.iai_cancel(0.0, launched, f'F{how}{time.time() - t0:.2f}')
        return True

    def iai_cancel(self, jump_floor, launched, note, holding=False):
        """出刀后打断居合往前冲的那段, 再砸回地面:
          在地上 -> 跳。左键按着(holding)就按到空中变下落攻击再松(JA); 没按着就跳后 E 好了接落华(JE), 没有 E 只跳(J)
          人在空中(砸了还没落地) -> 只按 E(落华), 没有 E 就不动(再跳是二段跳)
        第 3 刀攒满淬寒, JA 按着的左键直接就是枯霜。这时那波怪死了的话主循环就退出了, 看不到枯霜图标亮过,
        下次上场不知道枯霜放了没有: 等松手的时候顺便看着(lib2_heavy_at)
        """
        try:
            self.wait_to(max(time.time() + self.IAI_JUMP_AFTER, jump_floor))
            self.iai_count += 1
            self.lib2_count += 1
            if launched:
                cancel = '-'
                if self.iai_e_ready():
                    self.iai_press_e()
                    self.iai_launched_at = -1.0
                    self.iai_air_until = time.time() + self.IAI_E_LAND
                    cancel = 'E'
            else:
                jump_at = time.time()
                self.iai_jump()
                self.iai_air_until = jump_at + self.IAI_LAND
                cancel = 'J'
                if holding:
                    self.iai_air_until = jump_at + self.IAI_PLUNGE_LAND
                    self.wait_to(jump_at + self.IAI_PLUNGE_RELEASE, self.lib_heavy_available)
                    holding = False
                    self.task.mouse_up(key='left')
                    cancel = 'JA'
                else:
                    self.wait_to(jump_at + self.IAI_E_AFTER_JUMP)
                    if self.iai_e_ready():
                        self.iai_press_e()
                        self.iai_air_until = time.time() + self.IAI_E_LAND
                        cancel = 'JE'
            self.logger.info(f'hiyuki iai{self.iai_count} {note} {cancel}')
        finally:
            if holding:
                self.task.mouse_up(key='left')

    def hold_liberation(self):
        if not self.task.use_liberation:
            return False
        last_click = 0
        self.logger.debug('hold_liberation start')
        start = time.time()
        try:
            try:
                while self.task.in_team()[0] and (self.liberation_available() or self.task.get_cd('liberation') <= self.HOLD_LIB_CD_WAIT) and time.time() - start < self.HOLD_LIB_TIME_OUT:
                    self.task.in_liberation = time.time() - start < self.HOLD_LIB_NO_CHECK
                    if time.time() - start > last_click:
                        self.task.send_key_down(self.get_liberation_key())
                        last_click += 0.2
                    self.sleep(0.05)
            finally:
                self.task.send_key_up(self.get_liberation_key())  # 按着的时候怪死了会抛脱战, 不松的话 R 一直按着
            if time.time() - start < self.HOLD_LIB_TIME_OUT:
                self.reset_lib2()  # 按满了还没放出来的话进度留着, 下次接着放
            self.task.in_liberation = True
            self.wait_lib2_animation()
        finally:
            self.task.in_liberation = False
        self.add_freeze_duration(start, time.time() - start)
        self.logger.info(f'hold_liberation end {time.time() - start}')
        return True

    def wait_lib2_animation(self):
        """等收刀演出放完、HUD 回来。这一刀常把一波怪清光, 新的一波在演完后 1.2 秒左右刷出来(12-22 海墟), 等满了再找怪正好赶上。"""
        start = time.time()
        while not self.task.in_team()[0]:
            if time.time() - start > self.LIB2_ANIMATION_CAP:
                self.task.in_liberation = False
                self.task.raise_not_in_combat('hiyuki lib2 animation too long, the boss was killed by it')
            self.task.stop_after_fight()  # 自动打本: 这一刀打死了 Boss, 结算页出来了就不等满
            self.task.next_frame()

    def get_switch_priority(self, current_char=None, has_intro=False, target_low_con=False):
        if has_intro and current_char and current_char.char_name in {'char_linnai', 'char_lucilla'}:
            return SwitchPriority.MUST
        return super().get_switch_priority(current_char, has_intro, target_low_con)
