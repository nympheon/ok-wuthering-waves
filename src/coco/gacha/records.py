"""唤取记录的本地历史和统计。

历史存 configs/gacha/records.json(不进版本库; 放在子文件夹里, 「导出日志」不会带上):
    {"version": 1, "accounts": [{"read_at": "2026-12-27 01:00:00",
                                 "pools": {"1": [["时间", "名称", 星级, "角色/武器"], ...从旧到新]},
                                 "manual": [[卡池, "日期", "名称", "角色/武器", 花了几抽], ...],
                                 "gaps": {"1": [抽数, "接到哪条读取记录(时间)"]}}]}
manual(手动补录的五星)和 gaps(补录的和读取的之间还抽了几抽)没有就不写, 旧文件也没有。
接口只给 6 个月, 更早的只剩这里有, 所以文件读坏了宁可报错也不覆盖。
玩家编号不能存, 换了号按记录对不对得上来分(_same_account); 最近读的那个号排最前面, 页面显示它。
"""
import json
import os
import re
import time
from collections import Counter
from dataclasses import astuple, dataclass
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

from src.coco.gacha.odds import PITY

# 编号和名字照官方唤取记录页的脚本(12-27 核对)
POOLS = {
    1: '角色活动', 2: '武器活动', 3: '角色常驻', 4: '武器常驻', 5: '新手', 6: '新手自选', 7: '新手自选定向',
    8: '角色新旅', 9: '武器新旅', 10: '角色联动', 11: '武器联动', 12: '角色忆旅', 13: '武器忆旅',
}
# 能出限定的池
CHARACTER_POOLS = (1, 8, 10, 12)
WEAPON_POOLS = (2, 9, 11, 13)
EVENT_POOLS = CHARACTER_POOLS + WEAPON_POOLS
# 这些池里出了下面这些就是歪了
STANDARD_FIVE_STARS = frozenset({
    '安可', '卡卡罗', '维里奈', '凌阳', '鉴心',
    # 武器: 开服五把(库街区 wiki 写着「武器常驻唤取」), 3.0 加的五把(武器编号同是 5 结尾, Game8 列为常驻)
    '浩境粼光', '千古洑流', '停驻之烟', '擎渊怒涛', '漪澜浮录',
    '源能机锋', '镭射切变', '相位涟漪', '脉冲协臂', '玻色星仪',
})
VERSION = 1
KEEP_DAYS = 180  # 官方只留 6 个月
REMIND_DAYS = 30  # 剩这么多天开始提醒


@dataclass(frozen=True)
class Pull:
    time: str
    name: str
    quality: int
    kind: str  # 角色 / 武器


@dataclass(frozen=True)
class ManualStar:
    """手动补录的一个五星。只算早于这个池第一条读取记录那天的(counts), 免得同一段算两遍。"""
    pool: int
    date: str
    name: str
    kind: str
    cost: int


class Account(NamedTuple):
    read_at: str
    pools: dict  # {卡池: [Pull]}, 从旧到新
    manual: tuple = ()  # ManualStar, 从旧到新
    gaps: dict = {}  # {卡池: (抽数, 接到哪条读取记录)}; 不要就地改

    def first_read(self, pool):
        """这个池第一条读取记录的时间, 没有是空的。"""
        pulls = self.pools.get(pool)
        return pulls[0].time if pulls else ''

    def counts(self, star):
        first = self.first_read(star.pool)
        return not first or star.date < first[:10]

    def gap(self, pool):
        """第一条读取记录之前还垫了几抽(手填的)。后来有了更早的读取记录, 这几抽已经在里面, 不再算。"""
        pulls, anchor = self.gaps.get(pool, (0, ''))
        return pulls if anchor and anchor == self.first_read(pool) else 0

    def gap_limit(self, pool):
        """最多能垫多少: 加上读取记录里第一个五星花的, 不能超过 80。"""
        cost = 0
        for pull in self.pools.get(pool, ()):
            cost += 1
            if pull.quality == 5:
                return max(0, PITY - cost)
        return max(0, PITY - 1 - cost) if cost else 0


# ---------- 存盘、合并 ----------

def records_path():
    from ok.util.config import Config
    return Path(Config.config_folder) / 'gacha' / 'records.json'


def load_accounts(path=None):
    """[Account], 最近读的在前; 还没读过是空的, 文件坏了抛 ValueError。"""
    path = Path(path or records_path())
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
        return [Account(account['read_at'],
                        {int(pool): [Pull(*row) for row in rows] for pool, rows in account['pools'].items()},
                        tuple(ManualStar(*row) for row in account.get('manual', ())),
                        {int(pool): (int(pulls), str(anchor))
                         for pool, (pulls, anchor) in account.get('gaps', {}).items()})
                for account in raw['accounts']]
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ValueError(f'本地唤取记录读不了, 没有动它: {path}') from None


def _save_accounts(accounts, path):
    data = {'version': VERSION, 'accounts': []}
    for account in accounts:
        saved = {'read_at': account.read_at,
                 'pools': {str(pool): [astuple(pull) for pull in pulls] for pool, pulls in account.pools.items()}}
        if account.manual:
            saved['manual'] = [astuple(star) for star in account.manual]
        if account.gaps:
            saved['gaps'] = {str(pool): gap for pool, gap in account.gaps.items()}
        data['accounts'].append(saved)
    _write_json(path, data)


def _write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    os.replace(temp, path)


def _by_time(pulls):
    groups = {}
    for pull in pulls:
        groups.setdefault(pull.time, []).append(pull)
    return groups


def merge_pulls(old, new):
    """按时刻合并: 十连是同一秒, 里面有一模一样的记录, 只能整组比。同一秒两边都有取多的(到期时可能只剩半组)。"""
    groups = _by_time(old)
    for stamp, group in _by_time(new).items():
        if len(group) >= len(groups.get(stamp, ())):
            groups[stamp] = group
    return [pull for stamp in sorted(groups) for pull in groups[stamp]]


def _overlap(old, new):
    return any(set(pulls) & set(new.get(pool, ())) for pool, pulls in old.items())


def _conflict(old, new):
    """新读到的那段时间里, 本地有、接口却没给的: 不是同一个号。"""
    for pool, pulls in old.items():
        fresh = new.get(pool)
        if fresh and {pull.time for pull in pulls if pull.time > fresh[0].time} - {pull.time for pull in fresh}:
            return True
    return False


def _same_account(accounts, pools):
    """这次读的是本地第几个号; 都不是返回 None。"""
    for check in (_overlap, lambda old, new: not _conflict(old, new)):
        for index, account in enumerate(accounts):
            if check(account.pools, pools):
                return index
    return None


def _merge_pools(old, new):
    return {pool: merge_pulls(old.get(pool, []), new.get(pool, [])) for pool in sorted({*old, *new})}


def merge_and_save(pools, path=None, read_at=None):
    """把刚读到的并进本地历史, 返回合并后的 Account; 手动补录的原样留着。"""
    path = Path(path or records_path())
    accounts = load_accounts(path)
    index = _same_account(accounts, pools)
    old = accounts.pop(index) if index is not None else Account('', {})
    current = old._replace(read_at=read_at or time.strftime('%Y-%m-%d %H:%M:%S'),
                           pools=_merge_pools(old.pools, pools))
    _save_accounts([current, *accounts], path)
    return current


def _sorted_manual(stars):
    """按日期从旧到新, 同一天的照录的顺序。"""
    return tuple(sorted(stars, key=lambda star: star.date))


def save_manual(manual, gaps, path=None):
    """改最近读的那个号(页面显示的)的补录, 返回改好的 Account。"""
    path = Path(path or records_path())
    accounts = load_accounts(path)
    accounts[0] = accounts[0]._replace(manual=_sorted_manual(manual), gaps=gaps)
    _save_accounts(accounts, path)
    return accounts[0]


# ---------- 导出、导入、提醒 ----------

def export_account(account, path):
    """存成和本地历史一样的格式: 只有读取时间、每抽的时间、名称、星级、种类, 和手动补录的。"""
    _save_accounts([account], Path(path))


def _check_text(*texts):
    if not all(isinstance(text, str) and 0 < len(text) <= 40 for text in texts):
        raise ValueError


def _check_number(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError


def _checked_manual(raw):
    stars = []
    for pool, day, name, kind, cost in raw:
        _check_number(pool, 1, 99)
        _check_number(cost, 1, PITY)
        _check_text(name, kind)
        stars.append(ManualStar(pool, str(datetime.strptime(day, '%Y-%m-%d').date()), name, kind, cost))
    return _sorted_manual(stars)


def _checked_account(raw):
    now = datetime.now().replace(microsecond=0)
    read_at = min(datetime.fromisoformat(raw['read_at']), now)
    pools = {}
    for pool, rows in raw['pools'].items():
        pulls = []
        for stamp, name, quality, kind in rows:
            stamp = str(datetime.strptime(stamp, '%Y-%m-%d %H:%M:%S'))
            _check_number(quality, 3, 5)
            _check_text(name, kind)
            pulls.append(Pull(stamp, name, quality, kind))
        pools[int(pool)] = sorted(pulls, key=lambda pull: pull.time)
    manual, gaps = _checked_manual(raw.get('manual', ())), {}
    for pool, (pulls, anchor) in raw.get('gaps', {}).items():
        _check_number(pulls, 0, PITY - 1)
        gaps[int(pool)] = pulls, str(datetime.strptime(anchor, '%Y-%m-%d %H:%M:%S'))
    if not any(pools.values()) and not manual:
        raise ValueError
    return Account(str(read_at), pools, manual, gaps)


def _merge_manual(old, new):
    """同一个池同一天同名的是同一条, 以本地的为准(可能改过抽数); 文件里多出来的才加。"""
    left = Counter((star.pool, star.date, star.name) for star in old)
    added = []
    for star in new:
        key = star.pool, star.date, star.name
        if left[key]:
            left[key] -= 1
        else:
            added.append(star)
    return _sorted_manual((*old, *added))


def _merge_account(old, new):
    # 同一秒两边一样多的用本地的: 十连里的先后以官方给的为准
    merged = Account(max(old.read_at, new.read_at), _merge_pools(new.pools, old.pools),
                     _merge_manual(old.manual, new.manual))
    # 两边都填过的用本地的, 只要还接得上
    gaps = {pool: gap for source in (new.gaps, old.gaps) for pool, gap in source.items()
            if gap[1] == merged.first_read(pool)}
    return merged._replace(gaps=gaps)


class ForeignNames(ValueError):
    """别的工具用外文导出的: 名字和本地的对不上, 也认不出歪没歪。"""


def _other_tool_rows(raw):
    """别的抽卡工具导出的 -> (卡池, 时间, 名称, 星级, 种类, 物品编号), 数字可能写成字符串。

    WaveTools / WWGF: {"info": {"uid"}, "list": [{"gacha_id": "0001", "item_id", "rank_type", "name", "time"}]}
    wuwa-gacha-tool: {"uid", "1": [{"resourceId", "qualityLevel", "resourceType", "name", "time"}]}, 键是卡池编号
    """
    if 'list' in raw:
        for row in raw['list']:
            yield row['gacha_id'], row['time'], row['name'], row['rank_type'], row.get('item_type'), row['item_id']
        return
    for pool, rows in raw.items():
        if pool == 'uid':
            continue
        for row in rows:
            if not row.get('isMock'):  # 它自己补的假记录, 时间是编的
                yield (pool, row['time'], row['name'], row['qualityLevel'], row.get('resourceType'),
                       row['resourceId'])


def _other_tool_account(raw):
    """转成 Account; 玩家编号、物品编号都不留。文件里没有读取时间, 用最后一抽的, 免得缺口提醒算晚了。"""
    pools = {}
    for pool, stamp, name, quality, kind, item in _other_tool_rows(raw):
        pool = int(pool)
        if pool not in POOLS:
            raise ValueError
        _check_text(name)
        if not re.search('[\u4e00-\u9fff]', name):
            raise ForeignNames
        if kind not in ('角色', '武器'):
            kind = '角色' if int(item) < 100000 else '武器'
        pools.setdefault(pool, []).append([stamp, name, int(quality), kind])
    # 官方给的是从新到旧, 工具大多照抄; 十连是同一秒, 只能整个倒过来
    if not any(rows[0][0] < rows[-1][0] for rows in pools.values()):
        for rows in pools.values():
            rows.reverse()
    return _checked_account({'read_at': max(rows[-1][0] for rows in pools.values()), 'pools': pools})


def _read_export(source):
    """导出的文件(自己的或者别的工具的) -> [Account]。"""
    try:
        raw = json.loads(Path(source).read_text(encoding='utf-8-sig'))
        if 'version' not in raw:
            return [_other_tool_account(raw)]
        if raw['version'] != VERSION or not raw['accounts']:
            raise ValueError
        return [_checked_account(account) for account in raw['accounts']]
    except ForeignNames:
        raise ValueError('只能导入中文名称的记录, 没有导入') from None
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
        raise ValueError('这不是导出的抽卡记录, 没有导入') from None


def _apart(old, new):
    """每个池两边的时间都不交叉: 可能是同一个号隔了很久的两段, 光看记录分不出来。"""
    return all(not pulls or not new.get(pool) or new[pool][-1].time < pulls[0].time or pulls[-1].time < new[pool][0].time
               for pool, pulls in old.items())


def import_file(source, path=None, ask_same=None):
    """把导出的文件并进本地历史, 返回 (本地所有的号, 是不是有对不上本地的)。文件不对抛 ValueError, 本地不动。

    ask_same: 没有相同的记录、时间又不交叉时, 问是不是页面显示的那个号: True 并进去, False 单独存, None 不导入(返回 None)。
    """
    incoming = _read_export(source)
    path = Path(path or records_path())
    accounts = load_accounts(path)
    had_local, unmatched = bool(accounts), False
    for account in incoming:
        # 只认有相同记录的: 文件可能是很久以前的, 不能像刚读到的那样按「有没有缺」来猜
        index = next((i for i, old in enumerate(accounts) if _overlap(old.pools, account.pools)), None)
        if index is None and ask_same and had_local and _apart(accounts[0].pools, account.pools):
            same = ask_same()
            if same is None:
                return None
            index = 0 if same else None
        if index is None:
            unmatched = had_local
            accounts.append(account)
        else:
            accounts[index] = _merge_account(accounts[index], account)
    accounts.sort(key=lambda account: account.read_at, reverse=True)
    _save_accounts(accounts, path)
    return accounts, unmatched


def days_to_gap(read_at, now=None):
    """再过几天不读, 上次读取之后抽的就开始从官方那边消失; 负数是已经过了。"""
    return KEEP_DAYS - ((now or datetime.now()) - datetime.fromisoformat(read_at)).days


# ---------- 统计 ----------

@dataclass(frozen=True)
class FiveStar:
    name: str
    kind: str
    time: str
    cost: int  # 从同一个池上一个五星之后数起
    limited: bool
    lost: tuple = ()  # 限定的才有: 上一个限定之后歪掉的 FiveStar, 花的抽数算在这个头上
    manual: bool = False  # 手动补录的

    @property
    def total(self):
        return self.cost + sum(star.cost for star in self.lost)


@dataclass(frozen=True)
class PoolStats:
    pool: int
    pulls: int
    stars: tuple  # FiveStar, 从旧到新
    last: str = ''  # 最后一条读取记录的时间

    @property
    def name(self):
        return POOLS.get(self.pool, f'卡池 {self.pool}')

    @property
    def spent(self):
        """出了五星的抽数, 不算末尾还垫着的。"""
        return sum(star.cost for star in self.stars)

    @property
    def pity(self):
        return self.pulls - self.spent

    @property
    def limited(self):
        return sum(star.limited for star in self.stars)

    @property
    def guaranteed(self):
        """上一个五星歪了, 下一个必为限定。"""
        return self.pool in EVENT_POOLS and bool(self.stars) and not self.stars[-1].limited

    @property
    def average(self):
        return _average(self.spent, len(self.stars))


def _average(spent, count):
    return spent / count if count else None


def pool_stats(pool, pulls, manual=(), gap=0):
    """manual: 这个池补录的五星, 在读取的记录之前; gap: 两段之间还垫了几抽, 算在读取的第一个五星头上。"""
    found = [(star.name, star.kind, star.date, star.cost, True) for star in manual]
    cost = gap
    for pull in pulls:
        cost += 1
        if pull.quality == 5:
            found.append((pull.name, pull.kind, pull.time, cost, False))
            cost = 0
    stars, lost = [], []
    for name, kind, stamp, spent, by_hand in found:
        limited = pool in EVENT_POOLS and name not in STANDARD_FIVE_STARS
        star = FiveStar(name, kind, stamp, spent, limited, tuple(lost) if limited else (), by_hand)
        stars.append(star)
        lost = [] if limited else [*lost, star]
    total = sum(star.cost for star in manual) + gap + len(pulls)
    return PoolStats(pool, total, tuple(stars), pulls[-1].time if pulls else '')


@dataclass(frozen=True)
class Summary:
    pools: tuple  # PoolStats, 只有抽过的池

    @property
    def total(self):
        return sum(stats.pulls for stats in self.pools)

    def pool(self, number):
        return next((stats for stats in self.pools if stats.pool == number), None)

    def coin_flips(self):
        """角色活动池的小保底: (没歪几次, 一共几次)。"""
        stats = self.pool(1)
        stars = stats.stars if stats else ()
        won = sum(star.limited and not star.lost for star in stars)
        return won, won + sum(not star.limited for star in stars)

    def average_all(self):
        return _average(sum(stats.spent for stats in self.pools), sum(len(stats.stars) for stats in self.pools))

    def average_limited(self, pools):
        """这些池里出五星花的抽数 / 限定个数: 歪掉的都算在限定头上, 最后一个限定之后又歪的也算进去(用户定的口径)。
        还没出过限定的池不算。"""
        chosen = [stats for stats in self.pools if stats.pool in pools and stats.limited]
        return _average(sum(stats.spent for stats in chosen), sum(stats.limited for stats in chosen))

    def stars(self, kind, limited):
        """一类五星(角色 / 武器, 限定 / 常驻), 新的在前。"""
        found = [star for stats in self.pools for star in stats.stars if star.kind == kind and star.limited == limited]
        return sorted(reversed(found), key=lambda star: star.time, reverse=True)


def summarize(account):
    manual = {}
    for star in account.manual:
        if account.counts(star):
            manual.setdefault(star.pool, []).append(star)
    pools = sorted({*manual, *(pool for pool, pulls in account.pools.items() if pulls)})
    return Summary(tuple(pool_stats(pool, account.pools.get(pool, []), manual.get(pool, ()), account.gap(pool))
                         for pool in pools))


# ---------- 抽卡预期里填的 ----------

def _inputs_path():
    return records_path().with_name('forecast.json')


def load_inputs(path=None):
    """上次填的; 没有或者坏了是空的(重填就行)。"""
    try:
        inputs = json.loads(Path(path or _inputs_path()).read_text(encoding='utf-8'))
        return inputs if isinstance(inputs, dict) else {}
    except (OSError, ValueError):
        return {}


def save_inputs(inputs, path=None):
    _write_json(Path(path or _inputs_path()), inputs)
