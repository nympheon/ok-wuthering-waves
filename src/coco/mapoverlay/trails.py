"""按声骸套装分的路线: 换、加、删、整批套用「全部标记」、导入、导出。

「全部标记」(ALL)一直在: 玩家自己标的都走(见 world.Atlas.own), 先后记在标记自己身上(turn)。别的一条走一套, 只走玩家点过的, 存的是标记的 id
(见 world.new_trail); 标记的位置、高低所有路线共用一份。一个点都没有的只有正在走的那条留着, 换走就没了。
一条路线的点可以在好几张地图上, 走到哪张就走哪张的(见 world.Atlas.here)。
预装的路线在 assets/map_overlay/routes/, 和导出的文件一个格式, 提前替每个人装好(见 add_builtin)。当成导入的那样存, 多记一项
builtin: {key 哪个文件, edition 文件的哪一版, first 原来的先后}; 改过的能恢复原样, 删了就记在 Atlas.gone 里, 不再装。
可以选几条一起走(MIX): 点合在一起重新排, 先后另外记(见 world.new_mix), 各条自己的不动。

导出的文件里只有套装名、作者、版本和每个点的坐标、图标、高低、在哪张地图, 按先后排。坐标是游戏左下角显示的, 每个人的都一样。
作者和版本是导出的人自己填的, 可以没有(以前导出的都没有)。实地记过、拖过的点多一项 spot(见 world.new_mark), 以前的版本读的时候会跳过它。
"""
import json
import math
import re
import zlib
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path

from . import ABOVE, ASSETS, BELOW, maps
from .marks import KINDS
from .route import by_hand, groups, plan
from .world import ALL, MIX, SAME, SPOT_FAR, clean_spot, new_mark, new_mix, new_trail, real, signed

SETS = {row['id']: row['name'] for row in json.loads((ASSETS / 'sets' / 'sets.json').read_text(encoding='utf-8'))}
# 换到哪条 / 走哪一套, 没有就新建 / 删 / 导入 / 把「全部标记」整批给哪一套 / 多选: 加上哪条, 已经选了就去掉 / 预装的恢复原样 / 记下作者和版本
USE, ADD, REMOVE, IMPORT, FILL, PICK, RESET, SIGN = CHANGES = 'use', 'add', 'remove', 'import', 'fill', 'pick', 'reset', 'sign'

FORMAT = 'coco_map_route'
MOST_POINTS, MOST_BYTES, FARTHEST = 1000, 1 << 20, 1e6
MOST_AUTHOR = 20
VERSION = re.compile(r'\d{1,3}(\.\d{1,3}){1,2}', re.ASCII)
FIRST_VERSION = '1.0'
POINT = 'x', 'y', 'kind', 'level', 'map'  # 文件里每个点的几项


def name(set_id):
    return '全部标记' if set_id == ALL else SETS.get(set_id, '没见过的套装')


def source(row):
    """listing 的一条是哪来的, 自己的是空的。"""
    return '预装' if 'builtin' in row else '导入' if row['imported'] else ''


def listing(atlas):
    """给界面看的: 每条套装路线 {id, set, imported, count 几个点, maps 见 spread}, 同一套的挨着, 自己的、预装的、导入的。

    导入的文件里写了、或者导出时填过作者和版本的, 多 author、version。
    预装的多两样: builtin 是补一句的说明, 可以是空的; edited 改过没有。
    """
    marks = {mark['id']: mark for mark in atlas.marks}
    rows = [{'id': trail['id'], 'set': trail['set'], 'imported': trail['imported'], 'count': len(trail['stops']),
             'maps': spread([marks[stop] for stop in trail['stops'] if stop in marks]), **signed(trail),
             **({'builtin': builtin().get(_key(trail), {}).get('note', ''), 'edited': _edited(trail)} if _key(trail) else {})}
            for trail in atlas.trails]
    return sorted(rows, key=lambda row: (row['set'], row['imported'], 'builtin' not in row, row['id']))


def picked(atlas):
    """选着哪几条, 是它们的 id; 走「全部标记」是空的。"""
    now, mix = atlas.trail, atlas.mix  # 界面线程在读的时候, 后台可能正在换
    if now == MIX:
        return mix['of'] if mix else []
    return [now] * (now != ALL)


def mixed(atlas):
    """给界面看的: 几条一起走的 {of 哪几条, count 一共几个点, maps 见 spread}, 不是就是 None。"""
    mix = atlas.mix
    if atlas.trail != MIX or not mix:
        return None
    stops = set(mix['stops'])
    return {'of': mix['of'], 'count': len(stops), 'maps': spread([mark for mark in atlas.marks if mark['id'] in stops])}


def spread(marks):
    """这些标记分别在哪张地图: [[地图, 几个]]。"""
    counts = Counter(mark['map'] for mark in marks)
    return [[map_id, counts[map_id]] for map_id in sorted(counts, key=maps.rank)]


def where(places):
    """places: 见 spread。说给玩家听的; 都在大世界就不用说, 是空的。"""
    if [map_id for map_id, _ in places] in ([], [maps.WORLD]):
        return ''
    if len(places) == 1:
        return f'都在{maps.name(places[0][0])}'
    return ', '.join(f'{maps.name(map_id)} {count}' for map_id, count in places)


def lost(atlas):
    """清空底图和标记会丢掉几个游戏里已经删了、扫不回来的标记。"""
    used = atlas.used()
    return sum(mark['kept'] and mark['id'] not in used for mark in atlas.marks)


def _mine(trails, set_id):
    """这一套自己的那条(不是导入的), 没有是 None。"""
    return next((trail for trail in trails if trail['set'] == set_id and not trail['imported']), None)


def change(atlas, what, target, order=(), place=None, reached=()):
    """换、加、删、导入一条, 整批套用, 或者多选。返回变没变。

    target: 路线的 id; ADD 是哪一套; IMPORT 是 read_file 给的; FILL 是 [哪一套, 已经有点了要不要换掉];
    SIGN 是 [路线的 id, 作者, 版本]。
    order: 「全部标记」现在自动排好的先后, 是标记的 id, 可以不全(见 route.Route.planned)。
    place、reached: 角色在哪(不知道是 None)、到过的标记, 几条合在一起时照着排。
    """
    trails, before = atlas.trails, picked(atlas)
    of = before  # 选着哪几条
    if what == USE and (target == ALL or any(trail['id'] == target for trail in trails)):
        of = [target] * (target != ALL)
    elif what == ADD and target in SETS:
        mine = _mine(trails, target)
        if mine is None:
            mine = new_trail(_next_id(atlas), target)
            trails = [*trails, mine]
        of = [mine['id']]
    elif what == RESET:
        return _reset(atlas, target, place, reached)
    elif what == SIGN:
        number, author, version = target
        trails = [{**trail, 'author': author, 'version': version} if trail['id'] == number else trail for trail in trails]
    elif what == REMOVE:
        trails, of = _without(atlas, target), [number for number in of if number != target]
    elif what == IMPORT:
        trails = [*trails, _bring_in(atlas, target)]
        of = [trails[-1]['id']]
    elif what == PICK:
        full = {trail['id'] for trail in trails if trail['stops']}  # 还没有点的不能一起走
        if target in full:
            of = [number for number in of if number in full and number != target] + [target] * (target not in of)
    elif what == FILL and target[0] in SETS and atlas.own(atlas.marks):
        set_id, replace = target
        mine = _mine(trails, set_id)
        if mine is None or not mine['stops'] or replace:
            # 换掉也算新的一条, 到过的重新记
            whole = new_trail(_next_id(atlas), set_id, [mark['id'] for mark in _everything(atlas.own(atlas.marks), order)])
            trails, of = [*(trail for trail in trails if trail is not mine), whole], [whole['id']]
    trails = [trail for trail in trails if trail['stops'] or trail['id'] in of]
    if trails == atlas.trails and of == before:
        return False
    left = {'', *map(_key, trails)}  # 空的: 不是预装的
    atlas.gone = [*atlas.gone, *(_key(trail) for trail in atlas.trails if _key(trail) not in left)]
    atlas.trails = trails
    if of != before:
        _choose(atlas, of, _together(atlas, of, place, reached) if len(of) > 1 else ())
    return True


def _choose(atlas, of, stops):
    """改成走这几条; stops: 不止一条时, 合起来的先后。"""
    if len(of) > 1:
        atlas.mix = new_mix(atlas.trails, of, stops)
        atlas.trail = MIX
    else:
        atlas.trail = of[0] if of else ALL
        atlas.mix = None


def settle(atlas):
    """标记删掉以后, 几条一起走的那条也跟着去掉; 剩下不到两条就不算一起走了。"""
    if atlas.trail != MIX:
        return
    stops = {trail['id']: trail['stops'] for trail in atlas.trails}
    of = [number for number in atlas.mix['of'] if stops.get(number)]
    left = {stop for number in of for stop in stops[number]}
    _choose(atlas, of, [stop for stop in atlas.mix['stops'] if stop in left])


def _together(atlas, of, place, reached):
    """几条的点合起来怎么走: 一片一片就近排, 到过的留在前面; 角色在的这张地图从离他最近的走起。"""
    marks, stops = {mark['id']: mark for mark in atlas.marks}, {trail['id']: trail['stops'] for trail in atlas.trails}
    whole = {stop: turn for turn, stop in enumerate(dict.fromkeys(stop for number in of for stop in stops[number]))}
    found = []
    for piece in groups([marks[stop] for stop in whole if stop in marks]):
        piece = sorted(piece, key=lambda mark: whole[mark['id']])
        found += [mark for mark in piece if mark['id'] in reached]
        found += shorter([mark for mark in piece if mark['id'] not in reached],
                         place if piece[0]['map'] == atlas.map else None)
    return [mark['id'] for mark in found]


def _next_id(atlas):
    atlas.last_trail += 1
    return atlas.last_trail


def _without(atlas, number):
    """去掉这条。导入时替它补上的标记, 别的路线没用到、游戏里也没有的, 跟着去掉。"""
    gone = next((trail for trail in atlas.trails if trail['id'] == number), None)
    if gone is None:
        return atlas.trails
    rest, alone = [], set(gone['added'])
    for trail in atlas.trails:
        if trail is gone:
            continue
        shared = [mark for mark in trail['stops'] if mark in alone]
        alone -= set(shared)
        # 另一条导入的也走这几个: 以后跟着它
        rest.append({**trail, 'added': trail['added'] + shared} if shared and trail['imported'] else trail)
    marks = [mark for mark in atlas.marks if mark['id'] not in alone or not mark['kept'] or mark['turn']]
    if len(marks) != len(atlas.marks):
        atlas.marks = marks
    return rest


def _bring_in(atlas, data):
    """导入的变成新的一条。已经有的标记直接用, 只有还没实地记过、文件里又写着的补上; 缺的标记补上, 游戏里没有所以要留着(kept)。"""
    marks, stops, added, taken, cells = list(atlas.marks), [], [], set(), defaultdict(list)
    for mark in marks:  # 按 SAME 米一格分好, 只跟旁边几格的比
        cells[mark['map'], mark['x'] // SAME, mark['y'] // SAME].append(mark)
    for x, y, kind, level, map_id in data['points']:
        near = [(math.dist((x, y), (mark['x'], mark['y'])), mark['id']) for column in (-1, 0, 1) for row in (-1, 0, 1)
                for mark in cells.get((map_id, x // SAME + column, y // SAME + row), ()) if mark['id'] not in taken]
        away, number = min(near, default=(math.inf, None))
        if away > SAME:
            atlas.last_id += 1
            number = atlas.last_id
            marks.append(new_mark(number, x, y, kind, 0, kept=True, level=level, map=map_id))
            added.append(number)
        stops.append(number)
        taken.add(number)
    if added:
        atlas.marks = marks
    known = {mark['id'] for mark in marks if mark.get('spot')}
    _measure(atlas, {number: spot for number, spot in zip(stops, _spots(data)) if spot and number not in known})
    return new_trail(_next_id(atlas), data['set'], stops, True, added) | signed(data)


def _spots(data):
    """data 里每个点真的在哪, 没写的是 None。"""
    return data.get('spots') or [None] * len(data['points'])


def _measure(atlas, spots):
    """记下这些标记真的在哪。spots: 标记的 id -> 见 world.new_mark 的 spot。"""
    if spots:
        atlas.marks = [{**mark, 'spot': spots[mark['id']]} if mark['id'] in spots else mark for mark in atlas.marks]


# --- 预装的 -------------------------------------------------------------------------------

@lru_cache(maxsize=1)
def builtin():
    """预装的路线: 文件名 -> {set, points, note 补一句的说明, edition 内容变了它就变}。坏的跳过。"""
    found = {}
    for path in sorted((ASSETS / 'routes').glob('*.json')):
        try:
            data = read_file(path)
            note = json.loads(path.read_text(encoding='utf-8')).get('note', '')
        except (OSError, ValueError):
            continue
        content = data['points'], *([data['spots']] if 'spots' in data else [])
        found[path.stem] = {**data, 'note': note, 'edition': zlib.crc32(''.join(map(repr, content)).encode())}
    return found


def _key(trail):
    """预装的是哪个文件, 别的是空的。"""
    return trail.get('builtin', {}).get('key', '')


def _edited(trail):
    return trail['stops'] != trail['builtin']['first']


def _tagged(trail, key, first):
    return {**trail, 'builtin': {'key': key, 'edition': builtin()[key]['edition'], 'first': list(first)}}


def add_builtin(atlas):
    """装上还没有的, 玩家删掉的不再装。自己导入过同一条的, 就认成它; 新版换过内容的跟着换, 玩家改过的留着他的。返回变没变。"""
    before = atlas.trails
    if any(_key(trail) and _key(trail) not in builtin() for trail in before):  # 这一版不带了: 当成导入的
        atlas.trails = [{key: value for key, value in trail.items() if key != 'builtin'}
                        if _key(trail) and _key(trail) not in builtin() else trail for trail in before]
    for key, data in builtin().items():
        trail = next((trail for trail in atlas.trails if _key(trail) == key), None)
        if trail is None:
            same = next(((trail, first) for trail in atlas.trails if (first := _same(atlas, trail, data))), None)
            if same:
                _swap(atlas, same[0], _tagged(same[0], key, same[1]))
                atlas.gone = [gone for gone in atlas.gone if gone != key]  # 删了又自己导入回来的
            elif key not in atlas.gone:
                fresh = _bring_in(atlas, data)
                atlas.trails = [*atlas.trails, _tagged(fresh, key, fresh['stops'])]
        elif trail['builtin'].get('edition') != data['edition'] and not _edited(trail):
            _reset(atlas, trail['id'])
    return atlas.trails is not before


def have(atlas, data):
    """data 这条(见 parse)是不是已经有了, 自己的、预装的、导入的都算。先后可以不一样。"""
    return any(_match(atlas, trail, data) for trail in atlas.trails)


def untouched(atlas, number):
    """这条是不是和预装的一模一样, 先后也一样: 没改过的预装路线, 或者导出来又导入的。每个人都有, 不用传到工坊。"""
    trail = _find(atlas, number)
    if trail is None:
        return False
    marks = {mark['id']: mark for mark in atlas.marks}
    return any(trail['stops'] == _match(atlas, trail, data)
               and all(marks[stop].get('spot') in (None, spot) for stop, spot in zip(trail['stops'], _spots(data)))
               for data in builtin().values())


def _same(atlas, trail, data):
    """导入的这条是不是就是预装的 data, 见 _match。"""
    return [] if not trail['imported'] or _key(trail) else _match(atlas, trail, data)


def _match(atlas, trail, data):
    """这条走的是不是就是 data 的那些点: 是就照 data 的先后给出标记的 id, 不是给空的。先后可以改过。"""
    if trail['set'] != data['set'] or len(trail['stops']) != len(data['points']):
        return []
    marks, first = {mark['id']: mark for mark in atlas.marks if mark['id'] in set(trail['stops'])}, []
    for x, y, _, _, map_id in data['points']:
        away, number = min(((math.dist((x, y), (mark['x'], mark['y'])), mark['id']) for mark in marks.values()
                            if mark['map'] == map_id), default=(math.inf, None))
        if away > SAME:
            return []
        first.append(number)
        del marks[number]
    return first


def _swap(atlas, old, new):
    atlas.trails = [new if trail is old else trail for trail in atlas.trails]


def _reset(atlas, number, place=None, reached=()):
    """预装的这条恢复成文件里的样子, 编号不变。返回变没变。"""
    trail = next((trail for trail in atlas.trails if trail['id'] == number), None)
    if trail is None or _key(trail) not in builtin():
        return False
    data, first = builtin()[_key(trail)], trail['builtin']['first']
    known = {mark['id'] for mark in atlas.marks}
    if trail['builtin'].get('edition') == data['edition'] and known.issuperset(first):
        if not _edited(trail):
            return False
        _swap(atlas, trail, {**trail, 'stops': list(first)})
    else:  # 换了内容, 或者有标记给删了: 重新来一遍
        at = atlas.trails.index(trail)
        measured = [mark for mark in atlas.marks if mark.get('spot') and mark['id'] in {*trail['stops'], *first}]
        atlas.trails = _without(atlas, number)
        fresh = {**_bring_in(atlas, data), 'id': number}
        marks = {mark['id']: mark for mark in atlas.marks}
        _measure(atlas, {stop: old['spot'] for stop in fresh['stops'] for old in measured  # 玩家实地记过的留着
                         if old['map'] == marks[stop]['map']
                         and math.dist((old['x'], old['y']), (marks[stop]['x'], marks[stop]['y'])) <= SAME})
        atlas.trails = [*atlas.trails[:at], _tagged(fresh, _key(trail), fresh['stops']), *atlas.trails[at:]]
    of = picked(atlas)
    if len(of) > 1 and number in of:
        _choose(atlas, of, _together(atlas, of, place, reached))
    return True


# --- 导出和导入的文件 ---------------------------------------------------------------------

def one_line(text, most):
    """别人写的字: 只留一行看得见的, 不是字就是空的。尖括号去掉, 不然 Qt 会当成网页来显示。"""
    if not isinstance(text, str):
        return ''
    text = ' '.join(''.join(char if char.isprintable() else ' ' for char in text).split())
    return re.sub('[<>]', '', text)[:most].strip()


def clean_version(text):
    """1.0、1.2.3 这样的; 前面带个 v 也行, 别的都是空的。"""
    text = one_line(text, 20).removeprefix('v').removeprefix('V')
    return text if VERSION.fullmatch(text) else ''


def _find(atlas, number):
    """这条路线, 「全部标记」是 None。在游戏里刚删掉的抛 ValueError。"""
    trail = next((trail for trail in atlas.trails if trail['id'] == number), None)
    if trail is None and number != ALL:
        raise ValueError('这条路线刚被删掉了')
    return trail


def points(atlas, number):
    """这条的点 [[x, y, 图标, 高低, 地图]], 按先后排, 和 parse 给的一样。一个都没有抛 ValueError。"""
    return [[mark[key] for key in POINT] for mark in _stops(atlas, number)]


def _stops(atlas, number):
    trail, marks = _find(atlas, number), {mark['id']: mark for mark in atlas.marks}
    stops = [marks[stop] for stop in trail['stops']] if trail else _everything(atlas.own(atlas.marks))
    if not stops:
        raise ValueError('这条路线还没有点')
    return stops


def write_file(atlas, number, path, author=None, version=None):
    """导出一条路线。author、version 不给就用它自己记着的, 都没有就不写。"""
    trail = _find(atlas, number)
    rows = [json.dumps({**{key: mark[key] for key in (*POINT, 'spot') if key in mark}, **_moved_far(mark)})
            for mark in _stops(atlas, number)]
    who = signed(trail or {})
    who = signed({'author': one_line(who.get('author') if author is None else author, MOST_AUTHOR),
                  'version': clean_version(who.get('version') if version is None else version)})
    head = json.dumps({FORMAT: 1, 'set': name(trail['set'] if trail else ALL), **who}, ensure_ascii=False)
    Path(path).write_text(head[:-1] + ', "points": [\n' + ',\n'.join(rows) + '\n]}\n', encoding='utf-8')


def _moved_far(mark):
    """拖得太远, spot 读的时候会不要(见 parse): 就当点本来标在那里。"""
    x, y = real(mark)
    return {} if math.dist((x, y), (mark['x'], mark['y'])) <= SPOT_FAR else {'x': x, 'y': y}


def _everything(marks, order=()):
    """「全部标记」按先后, 一张地图接一张: 玩家排过的照他的, 再照 order(见 change), 剩下的接在后面就近走。"""
    found, turns = [], {number: turn for turn, number in enumerate(order)}
    for piece in sorted(groups(marks), key=lambda piece: maps.rank(piece[0]['map'])):
        known = [mark for mark in piece if not mark['turn'] and mark['id'] in turns]
        first = by_hand(piece) + sorted(known, key=lambda mark: turns[mark['id']])
        first = first or [min(piece, key=real)]
        rest = [mark for mark in piece if mark not in first]
        found += first + _nearby(first[-1], rest)
    return found


def _nearby(start, marks):
    return [marks[index] for index in plan(real(start), list(map(real, marks)))]


def shorter(marks, start=None):
    """从离 start (x, y) 最近的走起, 后面的就近排; 不知道 start 就第一个不动。"""
    if not marks:
        return []
    first = marks[0] if start is None else min(marks, key=lambda mark: math.dist(start, real(mark)))
    return [first] + _nearby(first, [mark for mark in marks if mark is not first])


def read_file(path):
    """读别人导出的, 见 parse。读不了抛 OSError。"""
    with open(path, 'rb') as file:
        return parse(file.read(MOST_BYTES + 1))


def parse(content):
    """content: 导出的文件的字节。{set 哪一套, points [[x, y, 图标, 高低, 地图]], author, version}, 有写着真位置的多一项 spots(见 world.new_mark, 没写的点是 None)。

    以前导出的没写地图, 算大世界; 没写作者、版本, 或者写得不对, 是空的。
    内容不对抛 ValueError(说给玩家听的)。工坊仓库收投稿时照同样的规矩查(那边的 scripts/routes.py), 这里改了那边也要改。
    """
    try:
        data = json.loads(content.decode('utf-8-sig')) if len(content) <= MOST_BYTES else {}
        title, points = data['set'], [[row['x'], row['y'], row['kind'], row['level'], row.get('map', maps.WORLD)]
                                      for row in data['points']]
        right = data[FORMAT] == 1 and isinstance(title, str) and 0 < len(points) <= MOST_POINTS and all(
            all(type(place) in (int, float) and abs(place) < FARTHEST for place in point[:2])
            and point[2] in KINDS and point[3] in (ABOVE, 0, BELOW) and type(point[4]) is int for point in points)
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        right = False
    if not right:
        raise ValueError('这不是导出的路线, 或者文件坏了')
    known = {name(set_id): set_id for set_id in (ALL, *SETS)}
    if title not in known:
        raise ValueError(f'这一版还没有「{title[:20]}」, 更新后再导入')
    if any(point[4] not in maps.NAMES for point in points):
        raise ValueError('里面有这一版还没有的地图, 更新后再导入')
    spots = [clean_spot(row.get('spot')) for row in data['points']]
    spots = [spot if spot and math.dist(spot[:2], point[:2]) <= SPOT_FAR else None for spot, point in zip(spots, points)]
    return {'set': known[title], 'points': points, 'author': one_line(data.get('author'), MOST_AUTHOR),
            'version': clean_version(data.get('version')), **({'spots': spots} if any(spots) else {})}
