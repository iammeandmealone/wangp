"""Oris Script (OSL) — a small, total command language for the Oris agent.

Why a language: a chat message is ambiguous, and an LLM plan is hard to audit.
OSL lets a user (or Oris itself) write an explicit program such as

    let jobs = list_jobs(limit = 5)
    if $jobs.count > 0 and not $jobs.failed {
        run wait_for_job(job_id = $jobs.first_id)
    } else {
        say "Nothing to wait for."
    }

and get back a precise answer: it either parses and type-checks, or it fails
with a line and column before anything is queued.

Formal definition
-----------------
Tokens (after dropping whitespace and `# …` comments):

    IDENT   = [A-Za-z_][A-Za-z0-9_]*           (keywords excluded)
    NUMBER  = -?[0-9]+ ( . [0-9]+ )?
    STRING  = " ( [^"\\\\] | \\\\["\\\\nt] )* "
    VAR     = $ IDENT
    PUNCT   = ( ) { } , = . == != < <= > >=

Grammar (EBNF, start symbol `program`):

    program   = { stmt } ;
    stmt      = "let" IDENT "=" call          (* bind a tool result        *)
              | "run" call                    (* run a tool, keep trace    *)
              | "say" value                   (* append a reply line       *)
              | "stop"                        (* end the program           *)
              | "if" expr block [ "else" ( block | ifstmt ) ] ;
    ifstmt    = "if" expr block [ "else" ( block | ifstmt ) ] ;
    block     = "{" { stmt } "}" ;
    call      = IDENT "(" [ arg { "," arg } ] ")" ;
    arg       = IDENT "=" value ;
    value     = STRING | NUMBER | "true" | "false" | "null" | VAR ;
    expr      = or ;
    or        = and { "or" and } ;
    and       = not { "and" not } ;
    not       = "not" not | cmp ;
    cmp       = primary [ CMPOP primary ] ;   CMPOP = == != < <= > >= ;
    primary   = value | "(" expr ")" ;
    VAR       = "$" IDENT { "." IDENT } ;      (* field path into a result *)

Static semantics (checked before anything runs):
  * every `call` must name a tool in the allowed set for the caller's profile;
  * every `$name` must refer to a `let` binding visible at that point. A
    binding made inside an `if` branch is local to that branch.

Dynamic semantics:
  * `let x = f(...)` stores the dict returned by the tool under `x`;
    `$x.a.b` walks dict keys, a missing key yields `null`;
  * `and` / `or` short-circuit; `not` is boolean negation on truthiness;
  * `==` and `!=` compare Python values (null == null); the ordering operators
    need two numbers or two strings, otherwise the program fails with a type
    error (never silently false);
  * truthiness: `null`, `false`, `0`, `""`, `[]` and `{}` are false.

Totality (why every program halts):
  * there are no loops or recursion, so execution is a walk over a finite
    tree; `if` picks one branch;
  * limits enforced at parse time: source length, statement count, block depth;
  * limits enforced at run time: number of tool calls.

Any violation raises `ScriptError(message, line, col)`. The module has no
dependencies so it can be tested in isolation; `oris.run_script` plugs in the
real tool dispatcher.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Callable

MAX_SOURCE_CHARS = 8000
MAX_STATEMENTS = 80
MAX_BLOCK_DEPTH = 4
MAX_TOOL_CALLS = 20
MAX_EXPR_DEPTH = 64  # parenthesis / `not` nesting (parser recursion guard)
MAX_ELIF_DEPTH = 32  # else-if ladder nesting (parser recursion guard)
MAX_AST_DEPTH = 100  # statement+expression tree depth (checker/evaluator guard)

KEYWORDS = {
    "let",
    "run",
    "say",
    "stop",
    "if",
    "else",
    "and",
    "or",
    "not",
    "true",
    "false",
    "null",
}
CMP_OPS = {"==", "!=", "<", "<=", ">", ">="}


class ScriptError(Exception):
    def __init__(self, message: str, line: int = 0, col: int = 0):
        super().__init__(f"line {line}, col {col}: {message}" if line else message)
        self.message = message
        self.line = line
        self.col = col

    def to_dict(self) -> dict:
        return {"message": self.message, "line": self.line, "col": self.col}


# ---------------------------------------------------------------- lexer


@dataclass(frozen=True)
class Token:
    kind: str  # IDENT, KW, NUMBER, STRING, VAR, PUNCT, EOF
    text: str
    value: Any
    line: int
    col: int


_TOKEN_RE = re.compile(
    r"""
    (?P<ws>[ \t\r\n]+|\#[^\n]*)
  | (?P<string>"(?:[^"\\\n]|\\["\\nt])*")
  | (?P<number>-?[0-9]+(?:\.[0-9]+)?)
  | (?P<var>\$[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<punct>==|!=|<=|>=|[(){},=.<>])
""",
    re.VERBOSE,
)

_ESCAPES = {"n": "\n", "t": "\t", '"': '"', "\\": "\\"}


def tokenize(source: str) -> list[Token]:
    if len(source) > MAX_SOURCE_CHARS:
        raise ScriptError(f"source is longer than {MAX_SOURCE_CHARS} characters", 1, 1)
    tokens: list[Token] = []
    pos, line, line_start = 0, 1, 0
    while pos < len(source):
        m = _TOKEN_RE.match(source, pos)
        col = pos - line_start + 1
        if not m:
            raise ScriptError(f"unexpected character {source[pos]!r}", line, col)
        text, kind = m.group(0), m.lastgroup
        if kind == "ws":
            pass
        elif kind == "string":
            body = text[1:-1]
            value = re.sub(r"\\(.)", lambda e: _ESCAPES[e.group(1)], body)
            tokens.append(Token("STRING", text, value, line, col))
        elif kind == "number":
            try:
                value = float(text) if "." in text else int(text)
            except ValueError:
                # e.g. an integer literal past Python's digit cap: a script
                # error, never a bare ValueError escaping tokenize()
                raise ScriptError("number literal is too large", line, col) from None
            if isinstance(value, float) and not math.isfinite(value):
                raise ScriptError("number literal is out of range", line, col)
            tokens.append(Token("NUMBER", text, value, line, col))
        elif kind == "var":
            tokens.append(Token("VAR", text, text[1:], line, col))
        elif kind == "ident":
            k = "KW" if text in KEYWORDS else "IDENT"
            tokens.append(Token(k, text, text, line, col))
        else:
            tokens.append(Token("PUNCT", text, text, line, col))
        newlines = text.count("\n")
        if newlines:
            line += newlines
            line_start = pos + text.rfind("\n") + 1
        pos = m.end()
    tokens.append(Token("EOF", "", None, line, pos - line_start + 1))
    return tokens


# ---------------------------------------------------------------- AST


@dataclass
class Lit:
    value: Any
    at: tuple


@dataclass
class Ref:
    path: list[str]  # ["jobs", "count"]
    at: tuple


@dataclass
class Unary:
    op: str  # "not"
    operand: Any
    at: tuple


@dataclass
class Binary:
    op: str  # and, or, ==, !=, <, <=, >, >=
    left: Any
    right: Any
    at: tuple


@dataclass
class Call:
    tool: str
    args: dict[str, Any]
    at: tuple


@dataclass
class Let:
    name: str
    call: Call
    at: tuple


@dataclass
class Run:
    call: Call
    at: tuple


@dataclass
class Say:
    value: Any
    at: tuple


@dataclass
class Stop:
    at: tuple


@dataclass
class If:
    cond: Any
    then: list
    otherwise: list
    at: tuple


@dataclass
class Program:
    body: list
    source: str = ""
    tools: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- parser


class _Parser:
    def __init__(self, tokens: list[Token]):
        self.toks = tokens
        self.i = 0
        self.statements = 0
        self._expr_depth = 0
        self._elif_depth = 0

    # helpers
    def _push_expr(self, tok: Token) -> None:
        self._expr_depth += 1
        if self._expr_depth > MAX_EXPR_DEPTH:
            raise ScriptError(
                f"expression nested too deeply (max {MAX_EXPR_DEPTH})",
                tok.line,
                tok.col,
            )

    def _pop_expr(self) -> None:
        self._expr_depth -= 1

    def peek(self) -> Token:
        return self.toks[self.i]

    def take(self) -> Token:
        t = self.toks[self.i]
        self.i += 1
        return t

    def at(self, kind: str, text: str | None = None) -> bool:
        t = self.peek()
        return t.kind == kind and (text is None or t.text == text)

    def expect(self, kind: str, text: str | None = None, what: str = "") -> Token:
        t = self.peek()
        if t.kind == kind and (text is None or t.text == text):
            return self.take()
        want = what or (repr(text) if text else kind.lower())
        found = "end of input" if t.kind == "EOF" else repr(t.text)
        raise ScriptError(f"expected {want}, found {found}", t.line, t.col)

    def pos(self) -> tuple:
        t = self.peek()
        return (t.line, t.col)

    # grammar
    def program(self) -> list:
        body = []
        while not self.at("EOF"):
            body.append(self.stmt(depth=0))
        return body

    def block(self, depth: int) -> list:
        if depth + 1 > MAX_BLOCK_DEPTH:
            t = self.peek()
            raise ScriptError(
                f"blocks may nest at most {MAX_BLOCK_DEPTH} deep", t.line, t.col
            )
        self.expect("PUNCT", "{")
        body = []
        while not self.at("PUNCT", "}"):
            if self.at("EOF"):
                self.expect("PUNCT", "}")
            body.append(self.stmt(depth + 1))
        self.take()
        return body

    def stmt(self, depth: int) -> Any:
        t = self.peek()
        self.statements += 1
        if self.statements > MAX_STATEMENTS:
            raise ScriptError(
                f"programs may have at most {MAX_STATEMENTS} statements", t.line, t.col
            )
        at = (t.line, t.col)
        if self.at("KW", "let"):
            self.take()
            name = self.expect("IDENT", what="a variable name").text
            self.expect("PUNCT", "=")
            return Let(name, self.call(), at)
        if self.at("KW", "run"):
            self.take()
            return Run(self.call(), at)
        if self.at("KW", "say"):
            self.take()
            return Say(self.value(), at)
        if self.at("KW", "stop"):
            self.take()
            return Stop(at)
        if self.at("KW", "if"):
            return self.if_stmt(depth)
        raise ScriptError(
            f"expected a statement (let, run, say, stop or if), found {t.text!r}"
            if t.kind != "EOF"
            else "expected a statement",
            t.line,
            t.col,
        )

    def if_stmt(self, depth: int) -> If:
        at = self.pos()
        self.expect("KW", "if")
        cond = self.expr()
        then = self.block(depth)
        otherwise: list = []
        if self.at("KW", "else"):
            self.take()
            if self.at("KW", "if"):
                self._elif_depth += 1
                if self._elif_depth > MAX_ELIF_DEPTH:
                    tok = self.peek()
                    raise ScriptError(
                        f"'else if' chains may nest at most {MAX_ELIF_DEPTH} deep",
                        tok.line,
                        tok.col,
                    )
                try:
                    otherwise = [self.if_stmt(depth)]
                finally:
                    self._elif_depth -= 1
            else:
                otherwise = self.block(depth)
        return If(cond, then, otherwise, at)

    def call(self) -> Call:
        at = self.pos()
        name = self.expect("IDENT", what="a tool name")
        self.expect("PUNCT", "(")
        args: dict[str, Any] = {}
        if not self.at("PUNCT", ")"):
            while True:
                key = self.expect("IDENT", what="an argument name")
                if key.text in args:
                    raise ScriptError(
                        f"argument {key.text!r} given twice", key.line, key.col
                    )
                self.expect("PUNCT", "=")
                args[key.text] = self.value()
                if self.at("PUNCT", ","):
                    self.take()
                    continue
                break
        self.expect("PUNCT", ")")
        return Call(name.text, args, at)

    def value(self) -> Any:
        t = self.peek()
        at = (t.line, t.col)
        if t.kind == "STRING" or t.kind == "NUMBER":
            self.take()
            return Lit(t.value, at)
        if t.kind == "KW" and t.text in ("true", "false", "null"):
            self.take()
            return Lit({"true": True, "false": False, "null": None}[t.text], at)
        if t.kind == "VAR":
            self.take()
            return Ref(t.text[1:].split("."), at)
        raise ScriptError(
            f"expected a value (string, number, true/false/null or $variable), "
            f"found {('end of input' if t.kind == 'EOF' else repr(t.text))}",
            t.line,
            t.col,
        )

    def expr(self) -> Any:
        left = self.and_()
        while self.at("KW", "or"):
            at = self.pos()
            self.take()
            left = Binary("or", left, self.and_(), at)
        return left

    def and_(self) -> Any:
        left = self.not_()
        while self.at("KW", "and"):
            at = self.pos()
            self.take()
            left = Binary("and", left, self.not_(), at)
        return left

    def not_(self) -> Any:
        if self.at("KW", "not"):
            at = self.pos()
            tok = self.take()
            self._push_expr(tok)
            try:
                return Unary("not", self.not_(), at)
            finally:
                self._pop_expr()
        return self.cmp()

    def cmp(self) -> Any:
        left = self.primary()
        t = self.peek()
        if t.kind == "PUNCT" and t.text in CMP_OPS:
            self.take()
            return Binary(t.text, left, self.primary(), (t.line, t.col))
        return left

    def primary(self) -> Any:
        if self.at("PUNCT", "("):
            tok = self.take()
            self._push_expr(tok)
            try:
                e = self.expr()
            finally:
                self._pop_expr()
            self.expect("PUNCT", ")")
            return e
        return self.value()


def parse(source: str) -> Program:
    """Parse source into a Program. Raises ScriptError on any syntax error."""
    tokens = tokenize(source or "")
    parser = _Parser(tokens)
    body = parser.program()
    return Program(body=body, source=source or "")


# ---------------------------------------------------------------- checker


def _walk_calls(body: list, out: list[Call]) -> None:
    for node in body:
        if isinstance(node, (Let, Run)):
            out.append(node.call)
        elif isinstance(node, If):
            _walk_calls(node.then, out)
            _walk_calls(node.otherwise, out)


def _assert_depth_ok(program: Program) -> None:
    """Bound the statement+expression tree depth, iteratively (no recursion
    of its own). The parser guards its own recursion (parens/`not`/else-if);
    this catches left-deep operator chains (`a or a or ...`) whose depth
    would otherwise overflow the recursive checker/evaluator."""
    stack = [(stmt, 1) for stmt in reversed(program.body)]
    while stack:
        node, depth = stack.pop()
        if depth > MAX_AST_DEPTH:
            at = getattr(node, "at", (0, 0)) or (0, 0)
            raise ScriptError(
                f"program is nested too deeply (max {MAX_AST_DEPTH})", at[0], at[1]
            )
        if isinstance(node, If):
            stack.append((node.cond, depth + 1))
            for st in reversed(node.then):
                stack.append((st, depth + 1))
            for st in reversed(node.otherwise):
                stack.append((st, depth + 1))
        elif isinstance(node, Binary):
            stack.append((node.left, depth + 1))
            stack.append((node.right, depth + 1))
        elif isinstance(node, Unary):
            stack.append((node.operand, depth + 1))
        elif isinstance(node, (Let, Run)):
            stack.append((node.call, depth + 1))
        elif isinstance(node, Call):
            for value in node.args.values():
                stack.append((value, depth + 1))
        elif isinstance(node, Say):
            stack.append((node.value, depth + 1))


def check(program: Program, allowed_tools: set[str] | None = None) -> Program:
    """Static checks: known/allowed tools, and every $name is bound in scope."""
    _assert_depth_ok(program)
    calls: list[Call] = []
    _walk_calls(program.body, calls)
    for c in calls:
        if allowed_tools is not None and c.tool not in allowed_tools:
            raise ScriptError(f"unknown or disallowed tool {c.tool!r}", *c.at)

    def check_value(v: Any, scope: set[str]) -> None:
        if isinstance(v, Ref) and v.path[0] not in scope:
            raise ScriptError(
                f"${v.path[0]} is not defined here (bind it with let first)", *v.at
            )

    def check_expr(e: Any, scope: set[str]) -> None:
        if isinstance(e, Ref):
            check_value(e, scope)
        elif isinstance(e, Unary):
            check_expr(e.operand, scope)
        elif isinstance(e, Binary):
            check_expr(e.left, scope)
            check_expr(e.right, scope)

    def walk(body: list, scope: set[str]) -> None:
        scope = set(scope)  # branch-local bindings do not leak out
        for node in body:
            if isinstance(node, Let):
                for v in node.call.args.values():
                    check_value(v, scope)
                scope.add(node.name)
            elif isinstance(node, Run):
                for v in node.call.args.values():
                    check_value(v, scope)
            elif isinstance(node, Say):
                check_value(node.value, scope)
            elif isinstance(node, If):
                check_expr(node.cond, scope)
                walk(node.then, scope)
                walk(node.otherwise, scope)
            # Stop has nothing to check; code after it is still checked, so
            # a typo never hides behind an early stop.

    walk(program.body, set())
    program.tools = sorted({c.tool for c in calls})
    return program


# ---------------------------------------------------------------- interpreter


class _Halt(Exception):
    pass


def _truthy(v: Any) -> bool:
    return bool(v)  # null, false, 0, "", [] and {} are falsy, as in Python


def _lookup(env: dict, path: list[str]) -> Any:
    cur: Any = env.get(path[0])
    for key in path[1:]:
        if isinstance(cur, dict):
            cur = cur.get(key)
        else:
            return None
    return cur


def _ordered(op: str, a: Any, b: Any, at: tuple) -> bool:
    numbers = (
        isinstance(a, (int, float))
        and not isinstance(a, bool)
        and isinstance(b, (int, float))
        and not isinstance(b, bool)
    )
    strings = isinstance(a, str) and isinstance(b, str)
    if not (numbers or strings):
        raise ScriptError(
            f"cannot compare {type(a).__name__} {op} {type(b).__name__}", *at
        )
    return {"<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[op]


def _eval(node: Any, env: dict) -> Any:
    if isinstance(node, Lit):
        return node.value
    if isinstance(node, Ref):
        return _lookup(env, node.path)
    if isinstance(node, Unary):
        return not _truthy(_eval(node.operand, env))
    if isinstance(node, Binary):
        if node.op == "and":
            return _truthy(_eval(node.left, env)) and _truthy(_eval(node.right, env))
        if node.op == "or":
            return _truthy(_eval(node.left, env)) or _truthy(_eval(node.right, env))
        a, b = _eval(node.left, env), _eval(node.right, env)
        if node.op == "==":
            return a == b
        if node.op == "!=":
            return a != b
        return _ordered(node.op, a, b, node.at)
    raise ScriptError("internal: unknown expression")  # pragma: no cover


def run(program: Program, call_tool: Callable[[str, dict], dict]) -> dict:
    """Execute a checked program.

    `call_tool(name, params) -> dict` performs one tool call. Returns
    {"reply": str, "trace": [...], "stopped": bool, "calls": int}. A failure
    raises ScriptError; calls made before the failure stay in the trace the
    caller already holds (the executor records them as they happen).
    """
    _assert_depth_ok(program)  # defense in depth for callers that skip check()
    env: dict[str, Any] = {}
    out: list[str] = []
    trace: list[dict] = []
    stats = {"calls": 0}

    def do_call(c: Call) -> dict:
        if stats["calls"] >= MAX_TOOL_CALLS:
            raise ScriptError(
                f"programs may make at most {MAX_TOOL_CALLS} tool calls", *c.at
            )
        stats["calls"] += 1
        params = {k: _eval(v, env) for k, v in c.args.items()}
        result = call_tool(c.tool, params)
        trace.append({"tool": c.tool, "params": params, "result": result})
        return result

    def exec_body(body: list) -> None:
        for node in body:
            if isinstance(node, Let):
                env[node.name] = do_call(node.call)
            elif isinstance(node, Run):
                do_call(node.call)
            elif isinstance(node, Say):
                v = _eval(node.value, env)
                out.append("" if v is None else str(v))
            elif isinstance(node, Stop):
                raise _Halt()
            elif isinstance(node, If):
                branch = node.then if _truthy(_eval(node.cond, env)) else node.otherwise
                # branch-local bindings: restore the outer environment afterwards
                saved = dict(env)
                try:
                    exec_body(branch)
                finally:
                    env.clear()
                    env.update(saved)

    stopped = False
    try:
        exec_body(program.body)
    except _Halt:
        stopped = True
    return {
        "reply": "\n".join(out),
        "trace": trace,
        "stopped": stopped,
        "calls": stats["calls"],
    }
