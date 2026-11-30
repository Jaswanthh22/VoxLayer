"""A small Excel formula evaluator, used to refresh cells that depend on an edited cell.

Anything it does not understand raises Unsupported; the caller reports that instead of guessing.
"""
from __future__ import annotations

import fnmatch
import math
import re
from datetime import datetime
from typing import Any, Callable

Cell = tuple[int, int]  # (row, column), both starting at 1
MAX_RANGE = 200_000


class Unsupported(Exception):
    pass


class ExcelError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


TOKEN = re.compile(
    r"""\s*(?:
    (?P<str>"(?:[^"]|"")*")
  | (?P<ref>\$?[A-Z]{1,3}\$?\d{1,7}(?::\$?[A-Z]{1,3}\$?\d{1,7})?)(?![A-Za-z0-9_(!.\[])
  | (?P<func>[A-Z][A-Z0-9.]*)\(
  | (?P<bool>TRUE|FALSE)(?![A-Za-z0-9_(!.])
  | (?P<num>\d+\.?\d*(?:E[-+]?\d+)?|\.\d+)
  | (?P<op><=|>=|<>|[-+*/^&=<>(),%])
)""",
    re.X,
)


def column_number(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - 64
    return n


def column_letters(n: int) -> str:
    out = ""
    while n:
        n, rest = divmod(n - 1, 26)
        out = chr(65 + rest) + out
    return out


def _ref(text: str, offset: Cell) -> Cell:
    m = re.fullmatch(r"(\$?)([A-Z]+)(\$?)(\d+)", text)
    row = int(m[4]) + (0 if m[3] else offset[0])
    col = column_number(m[2]) + (0 if m[1] else offset[1])
    if row < 1 or col < 1:
        raise Unsupported("reference off the sheet")
    return row, col


def parse(text: str, offset: Cell = (0, 0)) -> tuple:
    """Formula text (without '=') to a nested tuple. `offset` shifts relative refs, for shared formulas."""
    tokens, pos = [], 0
    while pos < len(text):
        m = TOKEN.match(text, pos)
        if not m or m.end() == pos:
            if not text[pos:].strip():
                break
            raise Unsupported(text[pos:pos + 12])
        tokens.append((m.lastgroup, m[m.lastgroup]))
        pos = m.end()
    tokens.append(("end", ""))
    at = 0

    def peek() -> tuple[str, str]:
        return tokens[at]

    def take(value: str | None = None) -> tuple[str, str]:
        nonlocal at
        token = tokens[at]
        if value is not None and token[1] != value:
            raise Unsupported(f"expected {value}")
        at += 1
        return token

    def binary(next_level: Callable, ops: set[str]) -> Callable:
        def level() -> tuple:
            node = next_level()
            while peek()[0] == "op" and peek()[1] in ops:
                op = take()[1]
                node = ("bin", op, node, next_level())
            return node
        return level

    def primary() -> tuple:
        kind, value = take()
        if kind == "num":
            node: tuple = ("val", float(value))
        elif kind == "str":
            node = ("val", value[1:-1].replace('""', '"'))
        elif kind == "bool":
            node = ("val", value == "TRUE")
        elif kind == "ref":
            ends = [_ref(part, offset) for part in value.split(":")]
            if len(ends) == 1:
                node = ("cell", ends[0])
            else:
                (r1, c1), (r2, c2) = ends
                box = (min(r1, r2), min(c1, c2), max(r1, r2), max(c1, c2))
                if (box[2] - box[0] + 1) * (box[3] - box[1] + 1) > MAX_RANGE:
                    raise Unsupported("very large range")
                node = ("range", box)
        elif kind == "func":
            if value not in FUNCTIONS:
                raise Unsupported(value)
            args = []
            if peek()[1] != ")":
                args.append(expression())
                while peek()[1] == ",":
                    take()
                    args.append(expression())
            take(")")
            node = ("call", value, args)
        elif value == "(":
            node = expression()
            take(")")
        elif value in "+-" and kind == "op":
            node = ("neg", unary()) if value == "-" else unary()
        else:
            raise Unsupported(value or "end of formula")
        while peek() == ("op", "%"):
            take()
            node = ("bin", "/", node, ("val", 100.0))
        return node

    unary = primary
    power = binary(primary, {"^"})
    product = binary(power, {"*", "/"})
    addition = binary(product, {"+", "-"})
    concat = binary(addition, {"&"})
    expression = binary(concat, {"=", "<>", "<", ">", "<=", ">="})
    tree = expression()
    if peek()[0] != "end":
        raise Unsupported(peek()[1])
    return tree


def boxes(tree: tuple) -> list[tuple[int, int, int, int]]:
    """Every cell area a parsed formula reads."""
    if tree[0] == "cell":
        r, c = tree[1]
        return [(r, c, r, c)]
    if tree[0] == "range":
        return [tree[1]]
    out = []
    for part in tree[1:]:
        for node in part if isinstance(part, list) else [part]:
            if isinstance(node, tuple) and node and isinstance(node[0], str):
                out += boxes(node)
    return out


# --------------------------------------------------------------------------- evaluation

def number(value: Any) -> float:
    if value is None or value == "":
        return 0.0
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, float):
        return value
    try:
        return float(value)
    except ValueError:
        raise ExcelError("#VALUE!") from None


def text_of(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    return f"{value:.15g}" if isinstance(value, float) else str(value)


def compare(a: Any, b: Any) -> int:
    def blank_as(other: Any) -> Any:
        return "" if isinstance(other, str) else False if isinstance(other, bool) else 0.0

    a = blank_as(b) if a is None else a
    b = blank_as(a) if b is None else b

    def key(v: Any) -> tuple:
        return (2, v) if isinstance(v, bool) else (1, v.lower()) if isinstance(v, str) else (0, v)

    return (key(a) > key(b)) - (key(a) < key(b))


def truth(value: Any) -> bool:
    if isinstance(value, str):
        raise ExcelError("#VALUE!")
    return bool(value)


def criterion(test: Any) -> Callable[[Any], bool]:
    op, operand = "=", test
    if isinstance(test, str):
        m = re.match(r"(<=|>=|<>|=|<|>)?(.*)", test, re.S)
        op, operand = m[1] or "=", m[2]
        try:
            operand = float(operand)
        except ValueError:
            pass

    def check(value: Any) -> bool:
        if isinstance(operand, float):
            if not isinstance(value, float):
                return op == "<>"
            delta = compare(value, operand)
        else:
            if op in {"=", "<>"}:
                same = fnmatch.fnmatchcase(text_of(value).lower(), text_of(operand).lower())
                return same == (op == "=")
            if not isinstance(value, str):
                return False
            delta = compare(value, operand)
        return {"=": delta == 0, "<>": delta != 0, "<": delta < 0, ">": delta > 0, "<=": delta <= 0, ">=": delta >= 0}[op]

    return check


def numbers(args: list[Any]) -> list[float]:
    out = []
    for arg in args:
        if isinstance(arg, list):  # text and blanks inside ranges are ignored, as in Excel
            out += [v for v in arg if isinstance(v, float)]
        else:
            out.append(number(arg))
    return out


def _average(args: list[Any]) -> float:
    values = numbers(args)
    if not values:
        raise ExcelError("#DIV/0!")
    return sum(values) / len(values)


def _sumif(args: list[Any]) -> float:
    if not isinstance(args[0], list):
        raise Unsupported("SUMIF")
    check = criterion(args[1])
    source = args[2] if len(args) > 2 else args[0]
    if not isinstance(source, list) or len(source) != len(args[0]):
        raise Unsupported("SUMIF")
    return math.fsum(v for k, v in zip(args[0], source) if check(k) and isinstance(v, float))


def _round(args: list[Any]) -> float:
    digits = int(number(args[1])) if len(args) > 1 else 0
    scaled = number(args[0]) * 10 ** digits
    return math.copysign(math.floor(abs(scaled) + 0.5 + 1e-9), scaled) / 10 ** digits


def _now() -> float:
    delta = datetime.now() - datetime(1899, 12, 30)
    return delta.days + delta.seconds / 86400


def _flatten(args: list[Any]) -> list[Any]:
    return [v for a in args for v in (a if isinstance(a, list) else [a]) if v is not None]


FUNCTIONS: dict[str, Callable[[list[Any]], Any] | None] = {
    "SUM": lambda a: math.fsum(numbers(a)),
    "AVERAGE": _average,
    "MIN": lambda a: min(numbers(a), default=0.0),
    "MAX": lambda a: max(numbers(a), default=0.0),
    "PRODUCT": lambda a: math.prod(numbers(a)),
    "COUNT": lambda a: float(sum(isinstance(v, float) for v in _flatten(a))),
    "COUNTA": lambda a: float(len(_flatten(a))),
    "COUNTIF": lambda a: float(sum(map(criterion(a[1]), a[0]))),
    "SUMIF": _sumif,
    "ROUND": _round,
    "ABS": lambda a: abs(number(a[0])),
    "AND": lambda a: all(truth(v) for v in _flatten(a)),
    "OR": lambda a: any(truth(v) for v in _flatten(a)),
    "NOT": lambda a: not truth(a[0]),
    "NOW": lambda a: _now(),
    "TODAY": lambda a: float(math.floor(_now())),
    "IF": None,  # lazy, handled in evaluate()
    "IFERROR": None,
}


def evaluate(tree: tuple, get: Callable[[Cell], Any]) -> Any:
    kind = tree[0]
    if kind == "val":
        return tree[1]
    if kind == "cell":
        return get(tree[1])
    if kind == "range":
        r1, c1, r2, c2 = tree[1]
        return [get((r, c)) for r in range(r1, r2 + 1) for c in range(c1, c2 + 1)]
    if kind == "neg":
        return -number(scalar(evaluate(tree[1], get)))
    if kind == "bin":
        _, op, left, right = tree
        a, b = scalar(evaluate(left, get)), scalar(evaluate(right, get))
        if op == "&":
            return text_of(a) + text_of(b)
        if op in {"=", "<>", "<", ">", "<=", ">="}:
            d = compare(a, b)
            return {"=": d == 0, "<>": d != 0, "<": d < 0, ">": d > 0, "<=": d <= 0, ">=": d >= 0}[op]
        x, y = number(a), number(b)
        if op == "/" and y == 0:
            raise ExcelError("#DIV/0!")
        try:
            result = {"+": lambda: x + y, "-": lambda: x - y, "*": lambda: x * y, "/": lambda: x / y, "^": lambda: x ** y}[op]()
        except (OverflowError, ZeroDivisionError):
            raise ExcelError("#NUM!") from None
        if isinstance(result, complex):
            raise ExcelError("#NUM!")
        return result
    name, args = tree[1], tree[2]
    if name == "IF":
        if not 2 <= len(args) <= 3:
            raise Unsupported("IF")
        if truth(scalar(evaluate(args[0], get))):
            return scalar(evaluate(args[1], get))
        return scalar(evaluate(args[2], get)) if len(args) > 2 else False
    if name == "IFERROR":
        try:
            return scalar(evaluate(args[0], get))
        except ExcelError:
            return scalar(evaluate(args[1], get))
    values = [evaluate(arg, get) for arg in args]
    try:
        return FUNCTIONS[name](values)
    except (IndexError, TypeError):
        raise Unsupported(name) from None


def scalar(value: Any) -> Any:
    if isinstance(value, list):
        raise Unsupported("array result")
    return value
