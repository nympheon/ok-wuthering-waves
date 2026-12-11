"""冥歌海墟的信物(12-09 实机「信物一览」, 名字照游戏里的全名): 每层上半、下半的队各带一个, 都是 buff。

- 黄金信物(金): 每期换三个, 各对一种属性的效应; 名字每期都换, 表里按信物一览上从左到右叫「黄金信物1~3」,
  这期各对什么属性打本时点开读(存 cache, 换期作废)。一期每个最多用 2 次;
- 精铸信物(紫): 狂欢者—船长印章(所有属性伤害加深 25%)、四个「—长夜孤灯」(敌人受到最终伤害 +15%, 再各加一样),
  每个最多用 2 次; 眷属-珍奇契约不限次数, 但要世界探索解锁(没解锁按钮是「未解锁」), 不自动挑;
- 漂流信物(蓝): 审判 / 布道 / 游猎-遗落令旗, 不限次数;
- 斑驳信物(绿): 冷凝 / 衍射 / 热熔 / 导电 / 气动 / 湮灭-锈蚀古币(那个属性伤害 +20%), 不限次数。
次数是整个冥歌海墟一期共用的(禁忌海域、再生海域的信物一览上次数一样); 无尽湍渊里都不限次数(列表上是 ∞)。

自动挑: 对得上这队属性的金色 > 船长印章 > 长夜孤灯(编造者 > 慰藉者 > 希冀者 > 镌刻者) > 这队属性的古币 > 审判。
配队时难的层先挑(11 → 1), 次数按每个 2 次算; 打本时按信物一览上读到的次数再挑。
"""
import datetime
import json
import re
from dataclasses import dataclass
from pathlib import Path

from ok import Logger
from src.char.BaseChar import Elements
from src.coco.endgame.characters import ELEMENT_ZH

logger = Logger.get_logger(__name__)

GOLD, PURPLE, BLUE, GREEN = 'gold', 'purple', 'blue', 'green'
TIER_ZH = {GOLD: '金', PURPLE: '紫', BLUE: '蓝', GREEN: '绿'}
TIER_ROWS = {GOLD: '黄金信物', PURPLE: '精铸信物', BLUE: '漂流信物', GREEN: '斑驳信物'}  # 信物一览每排左上的字
LIMITED_USES = 2
AUTO = ''  # 存的选择: 空 = 自动挑
CACHE_FILE = Path('cache') / 'endgame' / 'wastes_tokens.json'


@dataclass(frozen=True)
class Token:
    name: str  # 游戏里的全名(横线照游戏: 紫色的「—」, 别的「-」); 金色是「黄金信物1」(信物一览从左数第几个)
    tier: str
    element: object = None  # 金色、绿色: 对哪个属性的队有用(金色这期还没读过是 None)
    rank: int = 0  # 自动挑的先后, 大的先挑; 0 = 不自动挑
    effect: str = ''  # 效果(下拉里悬停显示)
    unlimited: bool = False  # 紫色里也有不限次数的(眷属-珍奇契约)
    title: str = ''  # 金色: 这期游戏里的名字(读到过才有)

    @property
    def limited(self):
        """一期只能用 2 次(无尽湍渊除外)。"""
        return self.tier in (GOLD, PURPLE) and not self.unlimited

    @property
    def key(self):
        return normalize(self.name)


def normalize(text):
    """比名字用: 去掉横线、点、省略号、空格(OCR 常把「—」认成「一」, 名字里本来没有「一」)。"""
    return re.sub(r'[\s\-—–―一·•.…。]', '', str(text or ''))


# ---- 金色: 按信物一览上的位置叫; 这期的名字、属性打本时读(cache), 还没读过时用 12-09 实机这期的 ----
GOLD_COUNT = 3
GOLD_DEFAULT = (
    ('那倒映彼方的明镜', Elements.HAVOC),  # 虚湮效应
    ('那灵感涌现的巧技', Elements.ELECTRIC),  # 电磁效应
    ('那点燃永夜的炬火', Elements.WIND),  # 风蚀效应
)
GOLD_DEFAULT_UNTIL = datetime.datetime(2026, 12, 21, 4, 0)  # 12-09 再生海域刷新时间读的「11天13小时」, 过了换期
# 读金色信物的说明认属性: 说明里出现这些字就是对这个属性的(先认效应名, 再认属性名)
GOLD_KEYWORDS = (
    (Elements.HAVOC, ('虚湮', '湮灭')),
    (Elements.ELECTRIC, ('电磁', '导电')),
    (Elements.WIND, ('风蚀', '气动')),
    (Elements.FIRE, ('聚爆', '热熔')),
    (Elements.ICE, ('霜渐', '冷凝')),
    (Elements.SPECTRO, ('光噪', '衍射')),
)
_LAMP = '敌人受到最终伤害 +15%, '
PURPLE_TOKENS = (  # 信物一览里从左到右
    Token('眷属-珍奇契约', PURPLE, effect='召唤一个声骸协同作战(世界探索解锁)', unlimited=True),
    Token('狂欢者—船长印章', PURPLE, rank=90, effect='所有属性伤害加深 25%'),
    Token('镌刻者—长夜孤灯', PURPLE, rank=81, effect=_LAMP + '敌人受到震谐伤害 +50%'),
    Token('希冀者—长夜孤灯', PURPLE, rank=82, effect=_LAMP + '对集谐·干涉、集谐·偏移状态的敌人最终伤害 +15%'),
    Token('编造者—长夜孤灯', PURPLE, rank=84, effect=_LAMP + '声骸技能最终伤害 +25%'),
    Token('慰藉者—长夜孤灯', PURPLE, rank=83, effect=_LAMP + '给敌人加异常效应时最终伤害 +15%(30 秒)'),
)
BLUE_TOKENS = (
    Token('审判-遗落令旗', BLUE, rank=40, effect='放变奏技能后全队暴击伤害 +40%(15 秒)'),
    Token('布道-遗落令旗', BLUE, effect='每次普攻伤害让下一次普攻伤害加深 4%, 最多 5 层(15 秒)'),
    Token('游猎-遗落令旗', BLUE, effect='每次造成伤害让下一次重击伤害加深 4%, 最多 5 层(15 秒)'),
)
# 绿色古币在信物一览里从左到右的属性(格子按位置认)
GREEN_ORDER = (Elements.ICE, Elements.SPECTRO, Elements.FIRE, Elements.ELECTRIC, Elements.WIND, Elements.HAVOC)
GREEN_TOKENS = tuple(Token(f'{ELEMENT_ZH[element]}-锈蚀古币', GREEN, element, rank=50,
                           effect=f'{ELEMENT_ZH[element]}伤害 +20%') for element in GREEN_ORDER)
GOLD_RANK = 100


def gold_name(index):
    """第 index 个(从 0 数)金色信物在表里的名字。"""
    return f'黄金信物{index + 1}'


def gold_element(text):
    """金色信物的说明 → 对哪个属性(认不出 None)。"""
    for element, words in GOLD_KEYWORDS:
        if any(word in str(text or '') for word in words):
            return element
    return None


def gold_tokens(gold=None):
    """这期的金色信物(从左到右): gold = [(游戏里的名字, 属性)](打本时读到的, 没读到的位置是 ('', None))。"""
    gold = list(gold or ())
    tokens = []
    for index in range(max(GOLD_COUNT, len(gold))):
        title, element = gold[index] if index < len(gold) else ('', None)
        effect = f'对{ELEMENT_ZH[element]}属性的队有用' if element in ELEMENT_ZH else '这期的还没读过(开一次自动海墟会读)'
        tokens.append(Token(gold_name(index), GOLD, element, rank=GOLD_RANK, effect=effect, title=title or ''))
    return tuple(tokens)


def catalog(gold=None):
    """这期全部信物(金、紫、蓝、绿的顺序, 和信物一览一样)。"""
    return gold_tokens(gold) + PURPLE_TOKENS + BLUE_TOKENS + GREEN_TOKENS


def find_token(name, tokens):
    """按名字找(全名、金色这期的名字、OCR 出来缺字/省略号的前半截都行); 找不到 None。"""
    key = normalize(name)
    if not key:
        return None
    keys = [(token, token.key, normalize(token.title)) for token in tokens]
    for token, full, title in keys:
        if key in (full, title):
            return token
    if len(key) >= 2:
        matches = [token for token, full, title in keys if full.startswith(key) or (title and title.startswith(key))]
        if len(matches) == 1:
            return matches[0]
    return None


def preference(element, tokens):
    """这队(主C 属性 element)自动挑信物的先后: [Token], 先挑的在前。金色、绿色只挑对得上属性的。"""
    result = [token for token in tokens if token.rank > 0
              and (token.tier not in (GOLD, GREEN) or (element is not None and token.element == element))]
    return sorted(result, key=lambda token: -token.rank)


def left(token, supply, endless=False):
    """这个信物还能用几次: supply = {全名: 次数}(没记的按 2 次); 不限次数的(蓝、绿、无尽湍渊)给个大数。"""
    if endless or not token.limited:
        return 99
    return supply.get(token.name, LIMITED_USES)


def spend(token, supply, endless=False):
    if token is not None and token.limited and not endless:
        supply[token.name] = left(token, supply) - 1


def choose(element, supply, tokens, wanted=AUTO, endless=False):
    """一支队带哪个: (Token 或 None, 提示)。wanted = 用户给这格选的全名: 次数够就用它, 用完了按自动挑并提示。"""
    note = ''
    if wanted:
        token = find_token(wanted, tokens)
        if token is not None and left(token, supply, endless) > 0:
            return token, ''
        note = f'{wanted}这期没有了' if token is None else f'{token.name}两次用完了'
    for token in preference(element, tokens):
        if left(token, supply, endless) > 0:
            return token, f'{note}, 改带{token.name}' if note else ''
    return None, note


def token_tip(token):
    """下拉里悬停的说明。"""
    head = f'{TIER_ZH[token.tier]}色 · {token.name}' + (f'(这期: {token.title})' if token.title else '')
    uses = '一期最多用 2 次(无尽湍渊不限)' if token.limited else '不限次数'
    return '\n'.join(part for part in (head, token.effect, uses) if part)


# ---- 打本时读到的本期金色信物(换期了会自己覆盖) ----

def load_gold(path=None, now=None):
    """[(游戏里的名字, 属性)](从左到右): 读过且没过期的; 没读过时 12-09 这期还没过用内置的; 都没有 []。"""
    path = path or CACHE_FILE
    now = now or datetime.datetime.now()
    raw = {}
    try:
        with open(path, encoding='utf-8') as file:
            raw = json.load(file)
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        logger.warning(f'endgame: read {path} failed: {e}')
    raw = raw if isinstance(raw, dict) else {}
    gold = []
    for item in raw.get('gold') if isinstance(raw.get('gold'), list) else ():
        if isinstance(item, list) and len(item) == 2 and isinstance(item[0], str):
            gold.append((item[0], Elements.__members__.get(item[1]) if isinstance(item[1], str) else None))
    if gold and not _expired(raw.get('expires'), now):
        return gold
    return list(GOLD_DEFAULT) if now < GOLD_DEFAULT_UNTIL else []


def _expired(expires, now):
    if not isinstance(expires, str):
        return False
    try:
        return now >= datetime.datetime.fromisoformat(expires)
    except ValueError:
        return True


def save_gold(gold, refresh=None, path=None, now=None):
    """存这期的金色信物 [(名字, 属性)]; refresh = 地图上读到的离刷新还有多久(记过期时间, 换期以后不用)。"""
    path = Path(path or CACHE_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {'gold': [[title, element.name if element is not None else None] for title, element in gold]}
    if refresh is not None:
        data['expires'] = ((now or datetime.datetime.now()) + refresh).isoformat(timespec='minutes')
    with open(path, 'w', encoding='utf-8') as file:
        json.dump(data, file, ensure_ascii=False, indent=1)
