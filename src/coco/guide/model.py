"""Small line-oriented notation shared by the text and visual editors."""
import re
from dataclasses import dataclass, field

SAMPLE = """@队伍 高速合轴示例
# 行首是角色号位。可在这里加 @角色 1 安娜 等独立声明。
[开场 1]
3 Q E

[开场 2]
2 E R

[循环 A]
1 A1 A2(第二刀出手就切)
2 E(立即切回)
1 A3 A4(第四段出手后接 R) R
3 E 重击(看到白光松手)

[循环 B]
1 E A×4
2 Q R
3 E
"""

_ACTION = re.compile(r'(?:A(?:[×*X]?[1-9][0-9]?)?|长?[EQR]|F|重击|闪|跳)', re.I)
_NOTE = re.compile(r'[(（]([^()（）#\r\n]+)[)）]')
_SECTION = re.compile(r'\[\s*(开场|循环)\s*([^\[\]]*?)\s*\]')


@dataclass(frozen=True)
class Action:
    token: str
    note: str = ''
    start: int = field(default=0, compare=False)
    end: int = field(default=0, compare=False)

    def render(self):
        if not _ACTION.fullmatch(self.token):
            raise ValueError(f'无法识别动作「{self.token}」')
        if re.search(r'[()（）#\r\n]', self.note):
            raise ValueError('提示请写在一行内，不能包含括号或 #')
        return self.token + (f'({self.note.strip()})' if self.note.strip() else '')


@dataclass(frozen=True)
class Turn:
    slot: int
    actions: tuple[Action, ...]
    line: int


@dataclass(frozen=True)
class Section:
    name: str
    turns: tuple[Turn, ...]


@dataclass(frozen=True)
class Plan:
    name: str
    members: dict[int, str]
    sections: tuple[Section, ...]
    loop_start: int


def _actions(line, number, offset, pos):
    while pos < len(line):
        if line[pos].isspace():
            pos += 1
            continue
        token = _ACTION.match(line, pos)
        if not token:
            raise ValueError(f'第 {number} 行，第 {pos + 1} 列：无法识别「{line[pos:].split()[0]}」')
        start, pos = token.span()
        note = _NOTE.match(line, pos)
        if note:
            pos = note.end()
        if pos < len(line) and not line[pos].isspace():
            raise ValueError(f'第 {number} 行，第 {pos + 1} 列：动作间请加空格，提示请用成对括号')
        key = token.group().upper().replace('*', '×').replace('X', '×')
        yield Action(key, note[1].strip() if note else '', offset + start, offset + pos)


def parse(text: str) -> Plan:
    """Keep source offsets in Python characters, including comments and line endings."""
    name = ''
    members = {}
    sections = []
    heading = ''
    turns = []
    loop_start = 0
    cursor = 0
    for number, raw in enumerate(text.splitlines(keepends=True), 1):
        offset, cursor = cursor, cursor + len(raw)
        line = raw.partition('#')[0].rstrip()
        body = line.strip()
        if not body:
            continue
        prefix = f'第 {number} 行：'
        if body.startswith('@'):
            fields = body.split(maxsplit=2)
            if heading:
                raise ValueError(prefix + '队伍与角色声明应写在第一段前')
            if fields[0] == '@队伍' and len(fields) >= 2 and not name:
                name = body[3:].strip()
            elif fields[0] == '@角色' and len(fields) == 3 and fields[1] in ('1', '2', '3'):
                slot = int(fields[1])
                if slot in members or fields[2] in members.values():
                    raise ValueError(prefix + '角色或号位重复')
                members[slot] = fields[2]
            else:
                raise ValueError(prefix + '声明格式为 @队伍 名称 或 @角色 1 角色名')
            continue
        match = _SECTION.fullmatch(body)
        if match:
            if heading:
                if not turns:
                    raise ValueError(prefix + f'上一段「{heading}」没有动作')
                sections.append(Section(heading, tuple(turns)))
                turns = []
            heading = f'{match[1]} {match[2]}'.strip()
            if any(s.name == heading for s in sections):
                raise ValueError(prefix + '段名重复，请用不同的编号或名称')
            if match[1] == '开场':
                if len(sections) != loop_start or loop_start == 2:
                    raise ValueError(prefix + '最多两段开场，且应放在循环之前')
                loop_start += 1
            elif len(sections) - loop_start >= 2:
                raise ValueError(prefix + '最多两段循环')
            continue
        if not heading:
            raise ValueError(prefix + '请先填写 [开场] 或 [循环]')
        slot = re.match(r'\s*([123])\s+', line)
        if not slot:
            raise ValueError(prefix + '请以号位 1、2 或 3 开头，后面用空格分隔动作')
        actions = tuple(_actions(line, number, offset, slot.end()))
        turns.append(Turn(int(slot[1]), actions, number))
    if heading and not turns:
        raise ValueError(f'第 {number} 行：「{heading}」没有动作')
    if not heading or loop_start > len(sections):
        raise ValueError('请至少编写一个 [循环] 段')
    sections.append(Section(heading, tuple(turns)))
    return Plan(name, members, tuple(sections), loop_start)
