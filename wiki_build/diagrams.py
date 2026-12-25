"""PlantUML / mermaid 시퀀스·상태 다이어그램을 풀어 쓴 텍스트로 바꾼다 (spec §4.1-5).

알아볼 수 없는 줄이 하나라도 있으면 None을 돌려주고, 호출자는 원본 코드만 남긴다.
"""
import re

BLOCKS = ("alt", "else", "opt", "loop", "par", "and", "group", "break", "critical", "option", "rect")
DECLARATION = re.compile(r"(?:participant|actor|boundary|control|entity|database|collections|queue)\s+(.+)")
NAME = r'(?:"[^"]*"|\[\*\]|[\w.]+)'
MESSAGE = re.compile(
    rf"(?P<left>{NAME})\s*(?P<arrow>(?:<<?|[ox])?[-.]+(?:\[[^\]]*\])?(?:up|down|left|right|u|d|l|r)?[-.]*(?:>>?|[)x])?)"
    rf"\s*[+-]?(?P<right>{NAME})\s*(?:(?:\+\+|--)\s*)?(?::\s*(?P<label>.*))?")
# 텍스트에 옮길 것이 없는 줄
IGNORED = re.compile(
    r"(?:@startuml|@enduml|autonumber|autoactivate|hide|show|scale|skinparam|style|classDef|class|linkStyle|"
    r"activate|deactivate|destroy|create|newpage|direction|left to right|top to bottom|box|end box)(?!\w).*|[{}]|--|\|\|.*")


def _unquote(text: str) -> str:
    text = text.strip()
    return text[1:-1] if len(text) >= 2 and text[0] == text[-1] == '"' else text


def _alias(rest: str, language: str):
    """`"L1 Controller" as C`, `C as "L1 Controller"`, mermaid의 `C as L1 Controller` → (별칭, 이름)."""
    rest = re.sub(r"\s*(<<.*?>>|#\w+|order\s+\d+)\s*$", "", rest)
    left, sep, right = rest.partition(" as ")
    if not sep:
        return _unquote(rest), _unquote(rest)
    if language == "plantuml" and (left.strip().startswith('"') or not right.strip().startswith('"')):
        return _unquote(right), _unquote(left)
    return _unquote(left), _unquote(right)


def convert(code: str, language: str):
    source = [line.strip() for line in code.splitlines()]
    if language == "mermaid":
        head = next((i for i, line in enumerate(source) if line and not line.startswith("%%")), None)
        if head is None or not re.fullmatch(r"sequenceDiagram|stateDiagram(-v2)?", source[head]):
            return None
        source = source[head + 1:]
    names, output, depth, number, skip_until = {}, [], 0, 0, None

    def emit(text):
        output.append("  " * depth + text)

    for line in source:
        if skip_until:
            if re.fullmatch(skip_until, line):
                skip_until = None
            elif skip_until.startswith("end ?note"):
                emit(f"  {line}")
            continue
        if not line or line.startswith(("'", "%%")):
            continue
        if line.startswith("/'"):
            skip_until = None if line.endswith("'/") else r".*'/"
            continue
        if line.startswith("<style>"):
            skip_until = r".*</style>"
            continue
        if re.fullmatch(r"skinparam\b.*\{", line):
            skip_until = r"\}"
            continue
        word = line.split()[0]
        note = re.fullmatch(r"[Nn]ote\b([^:]*)(?::\s*(.*))?", line)
        state = re.fullmatch(r'state\s+(.+?)(\s*\{)?', line)
        if note:
            emit(f"(note) {note[2]}" if note[2] is not None else "(note)")
            if note[2] is None:
                skip_until = r"end ?note"
        elif declared := DECLARATION.fullmatch(line):
            alias, name = _alias(declared[1], language)
            names[alias] = name
        elif state and ":" not in state[1]:
            alias, name = _alias(state[1], "plantuml")
            names[alias] = name
        elif word in BLOCKS:
            if word in ("else", "and", "option"):
                depth = max(0, depth - 1)
            emit(f"[{line}]")
            depth += 1
        elif line == "end":
            depth = max(0, depth - 1)
            emit("[end]")
        elif line.startswith("==") or line.startswith("title ") or line.startswith("..."):
            if text := line.removeprefix("title ").strip("=. "):
                emit(f"[{text}]")
        elif message := MESSAGE.fullmatch(line):
            left, right = (_unquote(message[k]) for k in ("left", "right"))
            arrow = message["arrow"]
            if arrow.startswith("<") and not arrow.endswith((">", ")", "x")):
                left, right = right, left
            number += 1
            label = f": {message['label'].strip()}" if message["label"] else ""
            emit(f"{number}. {names.get(left, left)} -> {names.get(right, right)}{label}")
        elif described := re.fullmatch(rf"(?:state\s+)?({NAME})\s*:\s*(.+)", line):
            emit(f"{names.get(described[1], _unquote(described[1]))}: {described[2]}")
        elif not IGNORED.fullmatch(line):
            return None
    return output if number else None
