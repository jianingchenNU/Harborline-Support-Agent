"""The policy expression language: tokenizer, recursive-descent parser, load-time type checker
and interpreter. Rule text is never handed to Python; only the operators and functions below
exist (constitution II, plan.md §5).

Grammar (lowest precedence first)::

    expr       := or_expr
    or_expr    := and_expr ("or" and_expr)*
    and_expr   := not_expr ("and" not_expr)*
    not_expr   := "not" not_expr | comparison
    comparison := additive (("==" | "!=" | "<" | "<=" | ">" | ">=" | "in" | "not" "in") additive)?
    additive   := unary (("+" | "-") unary)*
    unary      := "-" unary | primary
    primary    := NUMBER | STRING | "true" | "false" | NAME | NAME "(" args? ")"
                | "(" expr ")" | "[" (expr ("," expr)*)? "]"

Numbers are Decimal (integers stay int); there is no float anywhere. `and`/`or` short-circuit.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, localcontext
from enum import StrEnum
from typing import cast

from common.money import CurrencyMismatchError, Money, minor_units


class ExprError(Exception):
    """Syntax or type error in an expression (raised at load time)."""


class ExprRuntimeError(Exception):
    """Evaluation error (missing value, currency mismatch, ...)."""


class T(StrEnum):
    BOOL = "bool"
    NUM = "number"
    MONEY = "money"
    STR = "string"
    DATE = "date"
    STR_LIST = "list[string]"
    NUM_LIST = "list[number]"


Value = (
    bool | int | Decimal | str | date | Money | tuple[str, ...] | tuple[int | Decimal, ...] | None
)


# --- AST --------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Lit:
    value: bool | int | Decimal | str
    type: T


@dataclass(frozen=True, slots=True)
class Name:
    name: str


@dataclass(frozen=True, slots=True)
class ListLit:
    items: tuple[Expr, ...]


@dataclass(frozen=True, slots=True)
class Unary:
    op: str  # "not" | "-"
    operand: Expr


@dataclass(frozen=True, slots=True)
class Binary:
    op: str  # and or + - == != < <= > >= in "not in"
    left: Expr
    right: Expr


@dataclass(frozen=True, slots=True)
class Call:
    func: str
    args: tuple[Expr, ...]


Expr = Lit | Name | ListLit | Unary | Binary | Call


# --- tokenizer --------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class _Tok:
    kind: str  # NUM STR NAME OP KW EOF
    text: str
    pos: int


_KEYWORDS = frozenset({"and", "or", "not", "in", "true", "false"})
_TOKEN_RE = re.compile(
    r"(?P<ws>\s+)"
    r"|(?P<num>\d+(?:\.\d+)?)"
    r"|(?P<str>'[^'\\\n]*'|\"[^\"\\\n]*\")"
    r"|(?P<name>[A-Za-z_][A-Za-z0-9_]*)"
    r"|(?P<op>==|!=|<=|>=|<|>|\+|-|\(|\)|\[|\]|,)"
)


def _tokenize(text: str) -> list[_Tok]:
    toks: list[_Tok] = []
    pos = 0
    while pos < len(text):
        m = _TOKEN_RE.match(text, pos)
        if m is None:
            raise ExprError(f"unexpected character {text[pos]!r} at position {pos}")
        kind = m.lastgroup
        tok_text = m.group()
        if kind == "num":
            toks.append(_Tok("NUM", tok_text, pos))
        elif kind == "str":
            toks.append(_Tok("STR", tok_text[1:-1], pos))
        elif kind == "name":
            toks.append(_Tok("KW" if tok_text in _KEYWORDS else "NAME", tok_text, pos))
        elif kind == "op":
            toks.append(_Tok("OP", tok_text, pos))
        pos = m.end()
    toks.append(_Tok("EOF", "", len(text)))
    return toks


# --- parser -----------------------------------------------------------------------------------
_COMPARE_OPS = frozenset({"==", "!=", "<", "<=", ">", ">="})


class _Parser:
    def __init__(self, text: str) -> None:
        self._toks = _tokenize(text)
        self._i = 0

    def _peek(self, offset: int = 0) -> _Tok:
        return self._toks[min(self._i + offset, len(self._toks) - 1)]

    def _next(self) -> _Tok:
        tok = self._toks[self._i]
        self._i += 1
        return tok

    def _at(self, kind: str, text: str | None = None) -> bool:
        tok = self._peek()
        return tok.kind == kind and (text is None or tok.text == text)

    def _expect(self, kind: str, text: str) -> None:
        if not self._at(kind, text):
            raise ExprError(f"expected {text!r} at position {self._peek().pos}{self._found()}")
        self._next()

    def _found(self) -> str:
        tok = self._peek()
        return ", found end of expression" if tok.kind == "EOF" else f", found {tok.text!r}"

    def parse(self) -> Expr:
        node = self._or()
        if not self._at("EOF"):
            raise ExprError(f"unexpected {self._peek().text!r} at position {self._peek().pos}")
        return node

    def _or(self) -> Expr:
        node = self._and()
        while self._at("KW", "or"):
            self._next()
            node = Binary("or", node, self._and())
        return node

    def _and(self) -> Expr:
        node = self._not()
        while self._at("KW", "and"):
            self._next()
            node = Binary("and", node, self._not())
        return node

    def _not(self) -> Expr:
        if self._at("KW", "not"):
            self._next()
            return Unary("not", self._not())
        return self._comparison()

    def _comparison(self) -> Expr:
        left = self._additive()
        tok = self._peek()
        if tok.kind == "OP" and tok.text in _COMPARE_OPS:
            self._next()
            return Binary(tok.text, left, self._additive())
        if self._at("KW", "in"):
            self._next()
            return Binary("in", left, self._additive())
        if self._at("KW", "not") and self._peek(1).kind == "KW" and self._peek(1).text == "in":
            self._next()
            self._next()
            return Binary("not in", left, self._additive())
        return left

    def _additive(self) -> Expr:
        node = self._unary()
        while self._at("OP", "+") or self._at("OP", "-"):
            op = self._next().text
            node = Binary(op, node, self._unary())
        return node

    def _unary(self) -> Expr:
        if self._at("OP", "-"):
            self._next()
            return Unary("-", self._unary())
        return self._primary()

    def _primary(self) -> Expr:
        tok = self._next()
        if tok.kind == "NUM":
            return Lit(Decimal(tok.text) if "." in tok.text else int(tok.text), T.NUM)
        if tok.kind == "STR":
            return Lit(tok.text, T.STR)
        if tok.kind == "KW" and tok.text in ("true", "false"):
            return Lit(tok.text == "true", T.BOOL)
        if tok.kind == "NAME":
            if self._at("OP", "("):
                self._next()
                return Call(tok.text, self._args(")"))
            return Name(tok.text)
        if tok.kind == "OP" and tok.text == "(":
            node = self._or()
            self._expect("OP", ")")
            return node
        if tok.kind == "OP" and tok.text == "[":
            return ListLit(self._args("]"))
        where = "end of expression" if tok.kind == "EOF" else repr(tok.text)
        raise ExprError(f"unexpected {where} at position {tok.pos}")

    def _args(self, close: str) -> tuple[Expr, ...]:
        items: list[Expr] = []
        if self._at("OP", close):
            self._next()
            return ()
        while True:
            items.append(self._or())
            if self._at("OP", ","):
                self._next()
                continue
            self._expect("OP", close)
            return tuple(items)


def parse(text: str) -> Expr:
    """Parse expression text into an AST, or raise ExprError."""
    return _Parser(text).parse()


# --- functions --------------------------------------------------------------------------------
FX_NAME = "fx_to_usd"


@dataclass(frozen=True, slots=True)
class _Func:
    check: Callable[[Sequence[T]], T]
    run: Callable[[Sequence[Value], Mapping[str, Value]], Value]
    none_ok: bool = False  # whether a missing (None) argument is allowed


def _sig(name: str, params: Sequence[T], result: T) -> Callable[[Sequence[T]], T]:
    def check(args: Sequence[T]) -> T:
        if len(args) != len(params):
            raise ExprError(f"{name}() takes {len(params)} argument(s), got {len(args)}")
        for i, (got, want) in enumerate(zip(args, params, strict=True), start=1):
            if got != want:
                raise ExprError(f"{name}() argument {i} must be {want}, got {got}")
        return result

    return check


def _check_min(args: Sequence[T]) -> T:
    if len(args) < 2:
        raise ExprError(f"min() takes at least 2 arguments, got {len(args)}")
    first = args[0]
    if first not in (T.MONEY, T.NUM) or any(a != first for a in args):
        raise ExprError("min() arguments must all be money or all be numbers")
    return first


def _check_present(args: Sequence[T]) -> T:
    if len(args) != 1:
        raise ExprError(f"present() takes 1 argument(s), got {len(args)}")
    return T.BOOL


def _run_present(args: Sequence[Value], _env: Mapping[str, Value]) -> Value:
    return args[0] is not None


def _run_days_between(args: Sequence[Value], _env: Mapping[str, Value]) -> Value:
    a, b = _date(args[0]), _date(args[1])
    return (b - a).days


def _run_usd(args: Sequence[Value], env: Mapping[str, Value]) -> Value:
    money = _money(args[0])
    fx = _num(env[FX_NAME])
    with localcontext() as ctx:
        ctx.prec = 60
        return Decimal(money.amount_minor).scaleb(-minor_units(money.currency)) * Decimal(fx)


def _run_min(args: Sequence[Value], _env: Mapping[str, Value]) -> Value:
    best = args[0]
    for arg in args[1:]:
        if _lt(arg, best):
            best = arg
    return best


def _run_pct(args: Sequence[Value], _env: Mapping[str, Value]) -> Value:
    money, rate = _money(args[0]), _num(args[1])
    with localcontext() as ctx:
        ctx.prec = 60
        minor = (Decimal(money.amount_minor) * Decimal(rate) / Decimal(100)).quantize(
            Decimal(1), rounding=ROUND_HALF_UP
        )
    return Money(amount_minor=int(minor), currency=money.currency)


# The policy's own sanctions list (case-folded names), put into the run environment by the
# engine. Not a valid identifier in rule text, so a rule cannot read or shadow it.
SANCTIONS_ENV = "<sanctions>"


def _run_sanctioned(args: Sequence[Value], env: Mapping[str, Value]) -> Value:
    names = env.get(SANCTIONS_ENV)
    if not isinstance(names, tuple):
        raise ExprRuntimeError("sanctioned(): the policy has no sanctions list")
    value = args[0]
    return value is not None and _str(value).strip().casefold() in names


def uses_function(node: Expr, func: str) -> bool:
    """True if `node` calls `func` anywhere."""
    match node:
        case Lit() | Name():
            return False
        case ListLit():
            return any(uses_function(item, func) for item in node.items)
        case Unary():
            return uses_function(node.operand, func)
        case Binary():
            return uses_function(node.left, func) or uses_function(node.right, func)
        case Call():
            return node.func == func or any(uses_function(a, func) for a in node.args)


FUNCTIONS: dict[str, _Func] = {
    # days_between(a, b) = b - a in whole days (signed)
    "days_between": _Func(_sig("days_between", (T.DATE, T.DATE), T.NUM), _run_days_between),
    # usd(m) = m in USD major units, exact Decimal, using the fx_to_usd fact
    "usd": _Func(_sig("usd", (T.MONEY,), T.NUM), _run_usd),
    "min": _Func(_check_min, _run_min),
    # pct(m, n) = n % of m, rounded half-up to the currency's minor unit
    "pct": _Func(_sig("pct", (T.MONEY, T.NUM), T.MONEY), _run_pct),
    # sanctioned(x) = destination x is on the sanctions list (None -> false)
    "sanctioned": _Func(_sig("sanctioned", (T.STR,), T.BOOL), _run_sanctioned, none_ok=True),
    # present(x) = x is not missing (None); guards an optional fact: `present(x) and x == 'v'`
    "present": _Func(_check_present, _run_present, none_ok=True),
}


# --- type checker -----------------------------------------------------------------------------
def check(node: Expr, env: Mapping[str, T]) -> T:
    """Return the static type of `node`; raise ExprError for unknown names/functions, wrong
    arity or operand types."""
    match node:
        case Lit():
            return node.type
        case Name():
            if node.name not in env:
                raise ExprError(f"unknown identifier {node.name!r}")
            return env[node.name]
        case ListLit():
            types = {check(item, env) for item in node.items}
            if not types or types == {T.STR}:
                return T.STR_LIST
            if types == {T.NUM}:
                return T.NUM_LIST
            raise ExprError("list items must all be strings or all be numbers")
        case Unary():
            inner = check(node.operand, env)
            if node.op == "not":
                if inner != T.BOOL:
                    raise ExprError(f"'not' needs a boolean, got {inner}")
                return T.BOOL
            if inner not in (T.NUM, T.MONEY):
                raise ExprError(f"unary '-' needs a number or money, got {inner}")
            return inner
        case Binary():
            return _check_binary(node, env)
        case Call():
            func = FUNCTIONS.get(node.func)
            if func is None:
                raise ExprError(f"unknown function {node.func!r}")
            return func.check([check(arg, env) for arg in node.args])


def _check_binary(node: Binary, env: Mapping[str, T]) -> T:
    left, right = check(node.left, env), check(node.right, env)
    op = node.op
    if op in ("and", "or"):
        if left != T.BOOL or right != T.BOOL:
            raise ExprError(f"'{op}' needs booleans, got {left} and {right}")
        return T.BOOL
    if op in ("+", "-"):
        if left != right or left not in (T.NUM, T.MONEY):
            raise ExprError(f"'{op}' needs two numbers or two money values, got {left}, {right}")
        return left
    if op in ("==", "!="):
        if left != right or left in (T.STR_LIST, T.NUM_LIST):
            raise ExprError(f"'{op}' needs two values of the same type, got {left}, {right}")
        return T.BOOL
    if op in ("<", "<=", ">", ">="):
        if left != right or left not in (T.NUM, T.MONEY, T.DATE):
            raise ExprError(f"'{op}' needs two numbers, money values or dates, got {left}, {right}")
        return T.BOOL
    # in / not in
    if not ((left == T.STR and right == T.STR_LIST) or (left == T.NUM and right == T.NUM_LIST)):
        raise ExprError(f"'{op}' needs a value and a list of that type, got {left}, {right}")
    return T.BOOL


# --- interpreter ------------------------------------------------------------------------------
def run(node: Expr, env: Mapping[str, Value]) -> Value:
    """Evaluate a type-checked AST against concrete values."""
    match node:
        case Lit():
            return node.value
        case Name():
            return env[node.name]
        case ListLit():
            # check() guarantees a homogeneous list of strings or of numbers
            return cast(Value, tuple(_present(run(item, env)) for item in node.items))
        case Unary():
            value = _present(run(node.operand, env))
            if node.op == "not":
                return not _bool(value)
            if isinstance(value, Money):
                return -value
            return -_num(value)
        case Binary():
            return _run_binary(node, env)
        case Call():
            func = FUNCTIONS[node.func]
            args = [run(arg, env) for arg in node.args]
            if not func.none_ok:
                args = [_present(a, f"argument of {node.func}()") for a in args]
            return func.run(args, env)


def _run_binary(node: Binary, env: Mapping[str, Value]) -> Value:
    op = node.op
    if op == "and":
        return _bool(_present(run(node.left, env))) and _bool(_present(run(node.right, env)))
    if op == "or":
        return _bool(_present(run(node.left, env))) or _bool(_present(run(node.right, env)))
    left = _present(run(node.left, env), _describe(node.left))
    right = _present(run(node.right, env), _describe(node.right))
    try:
        if op == "+":
            if isinstance(left, Money):
                return left + _money(right)
            return _num(left) + _num(right)
        if op == "-":
            if isinstance(left, Money):
                return left - _money(right)
            return _num(left) - _num(right)
    except CurrencyMismatchError as exc:
        raise ExprRuntimeError(f"currency mismatch in '{op}': {exc}") from None
    if op == "==":
        return _eq(left, right)
    if op == "!=":
        return not _eq(left, right)
    if op == "<":
        return _lt(left, right)
    if op == ">":
        return _lt(right, left)
    if op == "<=":
        return not _lt(right, left)
    if op == ">=":
        return not _lt(left, right)
    if not isinstance(right, tuple):
        raise ExprRuntimeError(f"'{op}' needs a list on the right")
    found = left in right
    return found if op == "in" else not found


def _describe(node: Expr) -> str:
    return node.name if isinstance(node, Name) else "operand"


def _present(value: Value, what: str = "operand") -> Value:
    if value is None:
        raise ExprRuntimeError(f"{what} is missing (None)")
    return value


def _eq(a: Value, b: Value) -> bool:
    if isinstance(a, Money) or isinstance(b, Money):
        ma, mb = _money(a), _money(b)
        if ma.currency != mb.currency:
            raise ExprRuntimeError(
                f"currency mismatch in comparison: {ma.currency} vs {mb.currency}"
            )
        return ma.amount_minor == mb.amount_minor
    return a == b


def _lt(a: Value, b: Value) -> bool:
    try:
        if isinstance(a, Money):
            return a < _money(b)
        if isinstance(a, date) and isinstance(b, date):
            return a < b
        return _num(a) < _num(b)
    except CurrencyMismatchError as exc:
        raise ExprRuntimeError(f"currency mismatch in comparison: {exc}") from None


def _bool(value: Value) -> bool:
    if not isinstance(value, bool):
        raise ExprRuntimeError(f"expected a boolean, got {type(value).__name__}")
    return value


def _num(value: Value) -> int | Decimal:
    if isinstance(value, bool) or not isinstance(value, int | Decimal):
        raise ExprRuntimeError(f"expected a number, got {type(value).__name__}")
    return value


def _money(value: Value) -> Money:
    if not isinstance(value, Money):
        raise ExprRuntimeError(f"expected money, got {type(value).__name__}")
    return value


def _date(value: Value) -> date:
    if not isinstance(value, date):
        raise ExprRuntimeError(f"expected a date, got {type(value).__name__}")
    return value


def _str(value: Value) -> str:
    if not isinstance(value, str):
        raise ExprRuntimeError(f"expected a string, got {type(value).__name__}")
    return value


__all__ = [
    "FUNCTIONS",
    "SANCTIONS_ENV",
    "Binary",
    "Call",
    "Expr",
    "ExprError",
    "ExprRuntimeError",
    "ListLit",
    "Lit",
    "Name",
    "T",
    "Unary",
    "Value",
    "check",
    "parse",
    "run",
    "uses_function",
]
