import time
from threading import Event

from ok import FeatureSet, FinishedException, Logger, TaskDisabledException
from src.Labels import Labels
from src.char.Aemeath import Aemeath
from src.char.Aalto import Aalto
from src.char.Anna import Anna
from src.char.Augusta import Augusta
from src.char.Baizhi import Baizhi
from src.char.BaseChar import BaseChar, CharType, Elements, get_default_buff_time
from src.char.Brant import Brant
from src.char.Calcharo import Calcharo
from src.char.Camellya import Camellya
from src.char.Cantarella import Cantarella
from src.char.Carlotta import Carlotta
from src.char.Cartethyia import Cartethyia
from src.char.Changli import Changli
from src.char.Chisa import Chisa
from src.char.Chixia import Chixia
from src.char.Ciaccona import Ciaccona
from src.char.Danjin import Danjin
from src.char.Denia import Denia
from src.char.Douling import Douling
from src.char.Encore import Encore
from src.char.Galbrena import Galbrena
from src.char.Rover import Rover
from src.char.Hiyuki import Hiyuki
from src.char.Hsin import Hsin
from src.char.Iuno import Iuno
from src.char.Jianxin import Jianxin
from src.char.Jinhsi import Jinhsi
from src.char.JingRan import JingRan
from src.char.Jiyan import Jiyan
from src.char.Lily import Lily
from src.char.Lingyang import Lingyang
from src.char.Linnai import Linnai
from src.char.Lucilla import Lucilla
from src.char.Lucy import Lucy
from src.char.Lumi import Lumi
from src.char.Luhesi import Luhesi
from src.char.Lupa import Lupa
from src.char.Mortefi import Mortefi
from src.char.Mornye import Mornye
from src.char.Phoebe import Phoebe
from src.char.Phrolova import Phrolova
from src.char.Qingxiao import Qingxiao
from src.char.Qiuyuan import Qiuyuan
from src.char.Rebecca import Rebecca
from src.char.Roccia import Roccia
from src.char.Sanhua import Sanhua
from src.char.ShoreKeeper import ShoreKeeper
from src.char.Suisui import Suisui
from src.char.Suoming import Suoming
from src.char.Taoqi import Taoqi
from src.char.Verina import Verina
from src.char.Xiangliyao import Xiangliyao
from src.char.Xigelika import Xigelika
from src.char.Yinlin import Yinlin
from src.char.Yangyang import Yangyang
from src.char.YangYangSp import YangYangSp
from src.char.Youhu import Youhu
from src.char.Yuanwu import Yuanwu
from src.char.Zani import Zani
from src.char.Zhezhi import Zhezhi
from src.char.CustomCharLoader import (
    TeamCodeSnapshot, team_version_lock, get_custom_team_folder, get_team_key, is_team_char_class, load_team_char_class, normalize_team,
)
from src.coco.characters.base import CocoCharacter
from src.coco.characters.defaults import resolve_default_class, source_preferences
from src.coco.recorder.timing import timed_task_method

logger = Logger.get_logger(__name__)

_char_dict_raw = {
    Labels.char_anna: {'cls': Anna, 'char_type': CharType.SUB_DPS, 'ring_index': Elements.FIRE, 'buff_time': 16},
    Labels.char_aalto: {'cls': Aalto, 'char_type': CharType.SUB_DPS,
                             'ring_index': Elements.WIND},
    Labels.char_yangyang: {'cls': Yangyang, 'char_type': CharType.SUB_DPS, 'ring_index': Elements.WIND},
    Labels.yangyang_sp: {'cls': YangYangSp, 'char_type': CharType.MAIN_DPS,
                         'ring_index': Elements.HAVOC},
    Labels.char_yinlin: {'cls': Yinlin, 'char_type': CharType.SUB_DPS,
                         'ring_index': Elements.ELECTRIC},
    Labels.char_verina: {'cls': Verina, 'char_type': CharType.HEALER,
                         'ring_index': Elements.SPECTRO},
    Labels.char_shorekeeper: {'cls': ShoreKeeper, 'char_type': CharType.HEALER,
                              'ring_index': Elements.SPECTRO},
    Labels.char_suisui: {'cls': Suisui, 'char_type': CharType.HEALER},
    Labels.char_taoqi: {'cls': Taoqi, 'char_type': CharType.HEALER,
                        'ring_index': Elements.HAVOC},
    (Labels.char_rover, Labels.char_rover_male): {'cls': Rover, 'char_type': CharType.MAIN_DPS},
    Labels.char_encore: {'cls': Encore, 'char_type': CharType.MAIN_DPS,
                         'ring_index': Elements.FIRE},
    Labels.char_jianxin: {'cls': Jianxin, 'char_type': CharType.HEALER,
                          'ring_index': Elements.WIND},
    (Labels.char_sanhua, Labels.char_sanhua2): {'cls': Sanhua, 'char_type': CharType.SUB_DPS,
                                                'ring_index': Elements.ICE},
    (Labels.char_jinhsi, Labels.char_jinhsi2): {'cls': Jinhsi, 'char_type': CharType.MAIN_DPS,
                                                'ring_index': Elements.SPECTRO},
    Labels.char_yuanwu: {'cls': Yuanwu, 'char_type': CharType.SUB_DPS,
                         'ring_index': Elements.ELECTRIC},
    (Labels.chang_changli, Labels.char_changli2): {'cls': Changli, 'char_type': CharType.MAIN_DPS,
                                                   'ring_index': Elements.FIRE},
    Labels.char_chixia: {'cls': Chixia, 'char_type': CharType.MAIN_DPS,
                         'ring_index': Elements.FIRE},
    Labels.char_danjin: {'cls': Danjin, 'char_type': CharType.SUB_DPS,
                         'ring_index': Elements.HAVOC},
    Labels.char_baizhi: {'cls': Baizhi, 'char_type': CharType.HEALER,
                         'ring_index': Elements.ICE},
    Labels.char_calcharo: {'cls': Calcharo, 'char_type': CharType.MAIN_DPS,
                           'ring_index': Elements.ELECTRIC},
    Labels.char_jiyan: {'cls': Jiyan, 'char_type': CharType.MAIN_DPS,
                        'ring_index': Elements.WIND},
    Labels.char_lingyang: {'cls': Lingyang, 'char_type': CharType.MAIN_DPS,
                                'ring_index': Elements.ICE},
    Labels.char_mortefi: {'cls': Mortefi, 'char_type': CharType.SUB_DPS,
                          'ring_index': Elements.FIRE},
    Labels.char_zhezhi: {'cls': Zhezhi, 'char_type': CharType.SUB_DPS,
                         'ring_index': Elements.ICE},
    Labels.char_xiangliyao: {'cls': Xiangliyao, 'char_type': CharType.MAIN_DPS,
                             'ring_index': Elements.ELECTRIC},
    Labels.char_camellya: {'cls': Camellya, 'char_type': CharType.MAIN_DPS,
                           'ring_index': Elements.HAVOC},
    Labels.char_youhu: {'cls': Youhu, 'char_type': CharType.HEALER,
                        'ring_index': Elements.ICE},
    (Labels.char_carlotta, Labels.char_carlotta2): {'cls': Carlotta, 'char_type': CharType.MAIN_DPS,
                                                    'ring_index': Elements.ICE},
    Labels.char_roccia: {'cls': Roccia, 'char_type': CharType.SUB_DPS, 'ring_index': Elements.HAVOC},
    Labels.char_phoebe: {'cls': Phoebe, 'char_type': CharType.SUB_DPS, 'ring_index': Elements.SPECTRO},
    Labels.char_brant: {'cls': Brant, 'char_type': CharType.HEALER, 'ring_index': Elements.FIRE},
    Labels.char_cantarella: {'cls': Cantarella, 'char_type': CharType.HEALER, 'ring_index': Elements.HAVOC},
    (Labels.char_zani, Labels.char_zani2): {'cls': Zani, 'char_type': CharType.MAIN_DPS,
                                            'ring_index': Elements.SPECTRO},
    Labels.char_ciaccona: {'cls': Ciaccona, 'char_type': CharType.SUB_DPS, 'ring_index': Elements.WIND},
    Labels.char_cartethyia: {'cls': Cartethyia, 'char_type': CharType.MAIN_DPS, 'ring_index': Elements.WIND},
    Labels.char_lupa: {'cls': Lupa, 'char_type': CharType.SUB_DPS, 'ring_index': Elements.FIRE},
    Labels.char_phrolova: {'cls': Phrolova, 'char_type': CharType.MAIN_DPS, 'ring_index': Elements.HAVOC},
    Labels.Augusta: {'cls': Augusta, 'char_type': CharType.MAIN_DPS, 'ring_index': Elements.ELECTRIC},
    Labels.char_iuno: {'cls': Iuno, 'char_type': CharType.SUB_DPS,
                       'ring_index': Elements.WIND},
    Labels.char_galbrena: {'cls': Galbrena, 'char_type': CharType.MAIN_DPS, 'ring_index': Elements.FIRE},
    Labels.char_chouyuan: {'cls': Qiuyuan, 'char_type': CharType.SUB_DPS, 'ring_index': Elements.WIND},
    (Labels.char_chisa, Labels.char_chisa2): {'cls': Chisa, 'char_type': CharType.HEALER, 'buff_time': 20,
                                              'ring_index': Elements.HAVOC},
    Labels.char_denia: {'cls': Denia, 'char_type': CharType.SUB_DPS, 'buff_time': 14, 'ring_index': Elements.FIRE},
    Labels.char_douling: {'cls': Douling, 'char_type': CharType.HEALER, 'ring_index': Elements.ELECTRIC},
    (Labels.char_linnai, Labels.char_linnai2): {'cls': Linnai, 'char_type': CharType.SUB_DPS,
                                                'ring_index': Elements.SPECTRO},
    (Labels.char_moning, Labels.char_moning_new): {'cls': Mornye, 'char_type': CharType.HEALER,
                                                   'ring_index': Elements.FIRE},
    Labels.char_aemeath: {'cls': Aemeath, 'char_type': CharType.MAIN_DPS, 'ring_index': Elements.FIRE},
    Labels.char_xigelika: {'cls': Xigelika, 'char_type': CharType.MAIN_DPS, 'ring_index': Elements.WIND},
    Labels.char_luhesi: {'cls': Luhesi, 'char_type': CharType.MAIN_DPS, 'ring_index': Elements.SPECTRO},
    (Labels.char_hiyuki, Labels.char_hiyuki2): {'cls': Hiyuki, 'char_type': CharType.MAIN_DPS,
                                             'ring_index': Elements.ICE},
    Labels.char_lucilla: {'cls': Lucilla, 'char_type': CharType.SUB_DPS, 'ring_index': Elements.ICE,
                          'target_box_short_combat_check': True},
    Labels.char_lucy: {'cls': Lucy, 'char_type': CharType.MAIN_DPS, 'ring_index': Elements.SPECTRO},
    Labels.char_lumi: {'cls': Lumi, 'char_type': CharType.SUB_DPS, 'ring_index': Elements.ELECTRIC},
    Labels.char_rebecca: {'cls': Rebecca, 'char_type': CharType.SUB_DPS, 'ring_index': Elements.ELECTRIC},
    Labels.char_qingxiao: {'cls': Qingxiao, 'char_type': CharType.MAIN_DPS, 'ring_index': Elements.WIND},
    Labels.char_jingran: {'cls': JingRan, 'char_type': CharType.MAIN_DPS, 'ring_index': Elements.FIRE},
    Labels.char_hsin: {'cls': Hsin, 'char_type': CharType.MAIN_DPS, 'ring_index': Elements.ELECTRIC},
    Labels.char_suoming: {'cls': Suoming, 'char_type': CharType.SUB_DPS, 'buff_time': 8,
                         'ring_index': Elements.ELECTRIC},
    Labels.char_lily: {'cls': Lily, 'char_type': CharType.HEALER, 'buff_time': 30,
                      'ring_index': Elements.SPECTRO},
}

char_dict = {}
for keys, value in _char_dict_raw.items():
    value = dict(value)
    value.setdefault('buff_time', get_default_buff_time(value.get('char_type', CharType.MAIN_DPS)))
    template_names = keys if isinstance(keys, tuple) else (keys,)
    value['canonical_name'] = template_names[0]
    value['template_names'] = template_names
    for key in template_names:
        char_dict[key] = value

char_names = char_dict.keys()
_portrait_order = {name: index for index, name in enumerate(char_names)}


def _get_char_type(task, info):
    return info.get('char_type', CharType.MAIN_DPS)


def _get_buff_time(task, info):
    char_type = _get_char_type(task, info)
    return info.get('buff_time', get_default_buff_time(char_type))


def _apply_char_config(task, char, info):
    if char and info:
        char.char_name = info['canonical_name']
        char.set_char_type(_get_char_type(task, info))
        char.set_buff_time(_get_buff_time(task, info))
        char.target_box_short_combat_check = info.get('target_box_short_combat_check', False)
    return char


def _find_registered_char(task, box, info, threshold=0.6):
    template_names = info['template_names']
    if len(template_names) == 1:
        return task.find_one(template_names[0], box=box, threshold=threshold)
    return task.find_best_match_in_box(box, template_names, threshold=threshold)


@timed_task_method('portrait_scan')
def find_best_portrait(task, box, threshold):
    """Scan the full catalog, preserving the serial matcher's tie break."""
    executor = getattr(task, 'executor', None)
    run = getattr(getattr(executor, '_axis_recording', None), 'run', None)
    if (type(getattr(executor, 'feature_set', None)) is not FeatureSet
            or (run is not None and run.settings.get('reads'))):
        # Detailed replays observe both the individual searches and the winner.
        return task.find_best_match_in_box(box, char_names, threshold=threshold)

    frame = task.frame
    if frame is None:
        return None
    try:
        # FeatureSet applies limit per template, then sorts all hits by position.
        hits = task.find_feature(list(char_names), box=box, frame=frame, threshold=threshold, limit=1)
        return max(hits, key=lambda hit: (hit.confidence, -_portrait_order[hit.name]), default=None)
    except (TaskDisabledException, FinishedException):
        raise
    except Exception as error:
        logger.warning(f'批量匹配头像失败，在同一帧逐项复核：{error}')
        hits = (task.find_one(name, box=box, frame=frame, threshold=threshold) for name in char_names)
        return max((hit for hit in hits if hit), key=lambda hit: hit.confidence, default=None)


# 刚被切下场的人, 头像蒙大约 1 秒的灰、压着换人冷却的数字, 自己的模板认不出, 会被认成别人: 长离、莉莉 -> 忌炎,
# 0.60~0.74 分(12-20、12-21 实机; 59 个头像模拟灰层最高 0.754)。真换了人的头像多在 0.9 以上, 最低的坎特蕾拉 0.80。
DOUBT_SCORE = 0.78  # 新认出来的人不到这个分, 又比原来的低: 先留着原来的人
DOUBT_SECONDS = 1.5  # 一直是同一个人超过这么久才换(比灰的那 1 秒长)
DOUBT_GAP = 1.0  # 隔这么久没看, 重新算


def _keep_old_char(old_char, match):
    """这格原来是 old_char, 这一帧最像的是 match: 该不该先留着原来的人。"""
    if not old_char or old_char.char_name not in char_names:
        return False
    doubt, old_char.slot_doubt = getattr(old_char, 'slot_doubt', None), None
    if match.confidence >= DOUBT_SCORE or match.confidence >= old_char.confidence:
        return False
    name = char_dict[match.name]['canonical_name']
    if name == old_char.char_name:  # 还是他, 只是看不清: 留着原来的高分
        return True
    now = time.monotonic()
    if doubt is None or doubt[0] != name or now - doubt[2] > DOUBT_GAP:
        doubt = (name, now, now)
    if now - doubt[1] > DOUBT_SECONDS:
        return False
    old_char.slot_doubt = (name, doubt[1], now)
    return True


def get_char_by_pos(task, box, index, old_char):
    highest_confidence = 0
    info = None
    name = "unknown"
    match = None
    if old_char and old_char.confidence > 0.92 and old_char.char_name in char_names:
        info = char_dict.get(old_char.char_name)
        match = _find_registered_char(task, box, info, threshold=0.85)
    if not match:
        match = find_best_portrait(task, box, threshold=0.6)
    if match:
        if _keep_old_char(old_char, match):
            return old_char
        info = char_dict[match.name]
        cls = info['cls']
        if (old_char and old_char.char_name == info['canonical_name']
                and (isinstance(old_char, cls) or is_team_char_class(type(old_char)))):
            return _apply_char_config(task, old_char, info)
        return _apply_char_config(task, cls(task, index, char_name=info['canonical_name'],
                                            confidence=match.confidence,
                                            ring_index=info.get('ring_index', -1),
                                            char_type=_get_char_type(task, info),
                                            buff_time=_get_buff_time(task, info)), info)
    task.log_info(task.tr('could not find char {index} {info} {highest_confidence}').format(index=index, info=info, highest_confidence=highest_confidence))
    if old_char:
        return old_char
    if task.debug:
        task.screenshot(f'could not find char {index}')
    return BaseChar(task, index, char_name=name)


def describe_char_code_source(char):
    """Return a concise Chinese label for the code implementation currently backing `char`."""
    if char is None:
        return ''
    explicit = getattr(type(char), '_echodesk_code_source', None)
    if explicit:
        return str(explicit)
    if is_team_char_class(type(char)):
        return '队伍代码'
    if isinstance(char, CocoCharacter):
        return 'coco'
    return '原生'


def request_char_reload(executor, team=None):
    """GUI changes only notify the task thread. Never replace a running character here."""
    expected = set(normalize_team(team)) if team is not None else None
    queued = False
    for task in (*getattr(executor, 'onetime_tasks', ()), *getattr(executor, 'trigger_tasks', ())):
        pending = getattr(task, '_char_reload_requested', None)
        if not isinstance(pending, Event):
            continue
        if expected is not None and not hasattr(task, 'code_tags'):
            members = {type(c).__name__ for c in task.chars if c is not None}
            if members != expected:
                continue
        pending.set()
        queued = True
    return queued


_COMBAT_STATE = (
    'last_switch_time', 'last_switch_in_time', 'last_full_con_switch_time', 'last_buff_time',
    'last_outro_time', 'last_perform', 'last_res', 'last_echo', 'last_liberation',
    'has_intro', 'has_sub_dps_intro', 'current_con', 'has_tool_box',
    '_liberation_available', '_resonance_available', '_echo_available',
)


def has_team_snapshots(task):
    overrides = getattr(task, 'team_code_overrides', None)
    return isinstance(overrides, dict) and any(isinstance(value, TeamCodeSnapshot) for value in overrides.values())


def apply_team_char_classes(task, chars):
    """Resolve the recognized team, returning None if it misses a prepared endgame lineup."""
    infos = [char_dict.get(char.char_name) if char is not None else None for char in chars]
    recognized_team = None
    team = None
    override = None
    if len(chars) == 3 and all(infos):
        builtin_classes = [info['cls'] for info in infos]
        if len(set(builtin_classes)) == 3:
            recognized_team = normalize_team(builtin_classes)
            overrides = getattr(task, 'team_code_overrides', None)
            if isinstance(overrides, dict):
                override = overrides.get(get_team_key(recognized_team))
            if override is not None:
                team = recognized_team
    if has_team_snapshots(task) and not isinstance(override, TeamCodeSnapshot):
        return None
    # Read the whole lineup in one revision, then instantiate outside the lock.
    if isinstance(override, TeamCodeSnapshot):
        resolved = override.classes
    elif recognized_team is not None:
        with team_version_lock:
            if override is None:
                folder = get_custom_team_folder(recognized_team)
                if any((folder / f'{member}.py').is_file() for member in recognized_team):
                    team = recognized_team
            if team is not None:
                resolved = {cls.__name__: load_team_char_class(cls, team, override) for cls in builtin_classes}
    preferences = source_preferences() if team is None else {}
    for index, (char, info) in enumerate(zip(chars, infos)):
        if info is None:
            continue
        builtin_cls = info['cls']
        desired_cls = resolve_default_class(builtin_cls, preferences) if team is None else resolved[builtin_cls.__name__]
        if type(char) is desired_cls:
            char._echodesk_code_source = describe_char_code_source(char)
            continue
        replacement = desired_cls(
            task,
            char.index,
            char_name=char.char_name,
            confidence=char.confidence,
            ring_index=char.ring_index,
            char_type=char.char_type,
            buff_time=char.buff_time,
        )
        from_same_team = recognized_team is not None and is_team_char_class(type(char), recognized_team)
        reloading_team_code = from_same_team and is_team_char_class(desired_cls, recognized_team)
        if reloading_team_code and not isinstance(override, TeamCodeSnapshot):
            replacement.__dict__.update(char.__dict__)
        else:
            for field in _COMBAT_STATE:
                setattr(replacement, field, getattr(char, field))
        replacement.is_current_char = char.is_current_char
        replacement._echodesk_code_source = describe_char_code_source(replacement)
        chars[index] = _apply_char_config(task, replacement, info)
    return chars


def is_float(s):
    try:
        float(s)
        return True
    except ValueError:
        return False
