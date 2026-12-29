"""Oris Script (OSL): grammar, static checks, runtime semantics and limits.

The language tests use a fake tool dispatcher so they exercise only the
language. The integration tests at the bottom go through oris.run_script.
"""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("WANGP_MODE", "live")
os.environ.setdefault("DATA_DIR", str(Path(__file__).resolve().parents[1] / "data" / "test"))

from app import oris, oscript  # noqa: E402
from app.oscript import ScriptError, check, parse, run, tokenize  # noqa: E402

TOOLS = {"list_jobs", "wait_for_job", "generate_video", "cancel_job"}


def compile_src(src, allowed=TOOLS):
    return check(parse(src), allowed)


def fake(results=None):
    calls = []
    results = results or {}

    def call(name, params):
        calls.append((name, params))
        return results.get(name, {"status": "done"})

    return call, calls


# ---------------------------------------------------------------- lexer

def test_tokens_keep_line_and_column():
    toks = tokenize('let a = x()\nsay "hi"')
    say = [t for t in toks if t.text == "say"][0]
    assert (say.line, say.col) == (2, 1)


def test_string_escapes_and_comments():
    prog = compile_src('say "a\\"b\\n" # trailing comment\n', allowed=TOOLS)
    out = run(prog, fake()[0])
    assert out["reply"] == 'a"b\n'


def test_unexpected_character_is_located():
    with pytest.raises(ScriptError) as e:
        parse("say 'single quotes'")
    assert e.value.line == 1 and e.value.col == 5


def test_source_length_limit():
    with pytest.raises(ScriptError, match="longer than"):
        tokenize("#" + "x" * oscript.MAX_SOURCE_CHARS + "\nsay 1")


# ---------------------------------------------------------------- grammar

@pytest.mark.parametrize("src, fragment", [
    ("let x = list_jobs(", "expected an argument name"),
    ("let x = $y", "expected a tool name"),
    ("let = list_jobs()", "expected a variable name"),
    ("if true { say 1", "expected '}'"),
    ("if true say 1", "expected '{'"),
    ("say", "expected a value"),
    ("frobnicate", "expected a statement"),
    ("run list_jobs(limit=1, limit=2)", "given twice"),
    ("if 1 == 1 == 1 { stop }", "expected '{'"),  # comparisons do not chain
])
def test_syntax_errors_are_precise(src, fragment):
    with pytest.raises(ScriptError, match=fragment):
        parse(src)


def test_nesting_depth_is_bounded():
    deep = "if true {" * (oscript.MAX_BLOCK_DEPTH + 1) + "say 1" + "}" * (oscript.MAX_BLOCK_DEPTH + 1)
    with pytest.raises(ScriptError, match="nest at most"):
        parse(deep)


def test_statement_count_is_bounded():
    with pytest.raises(ScriptError, match="at most"):
        parse("stop\n" * (oscript.MAX_STATEMENTS + 1))


def test_else_if_chain_parses():
    prog = compile_src('if false { say "a" } else if true { say "b" } else { say "c" }')
    assert run(prog, fake()[0])["reply"] == "b"


# ---------------------------------------------------------------- static checks

def test_unknown_or_disallowed_tool_rejected_before_running():
    with pytest.raises(ScriptError, match="disallowed tool 'cancel_job'"):
        compile_src("run cancel_job(job_id = \"x\")", allowed={"list_jobs"})


def test_undefined_variable_rejected():
    with pytest.raises(ScriptError, match=r"\$jobs is not defined"):
        compile_src("say $jobs.count")


def test_branch_local_binding_does_not_leak():
    with pytest.raises(ScriptError, match=r"\$j is not defined"):
        compile_src('if true { let j = list_jobs() }\nsay $j.count')


def test_code_after_stop_is_still_checked():
    with pytest.raises(ScriptError, match="not defined"):
        compile_src("stop\nsay $nope")


def test_tools_are_listed():
    prog = compile_src("let a = list_jobs()\nrun generate_video(prompt = \"x\")")
    assert prog.tools == ["generate_video", "list_jobs"]


# ---------------------------------------------------------------- runtime

def test_let_binds_result_and_refs_walk_fields():
    call, calls = fake({"list_jobs": {"count": 2, "meta": {"first": "abc"}}})
    prog = compile_src('let j = list_jobs(limit = 5)\nrun wait_for_job(job_id = $j.meta.first)')
    run(prog, call)
    assert calls == [("list_jobs", {"limit": 5}), ("wait_for_job", {"job_id": "abc"})]


def test_missing_field_is_null_not_an_error():
    call, _ = fake({"list_jobs": {"count": 0}})
    prog = compile_src('let j = list_jobs()\nsay $j.nothing')
    assert run(prog, call)["reply"] == ""


def test_truthiness_rules():
    prog = compile_src(
        'if 0 { say "zero-true" } else { say "zero-false" }\n'
        'if "" { say "empty-true" } else { say "empty-false" }\n'
        'if null { say "null-true" } else { say "null-false" }\n'
        'if 1 { say "one" }'
    )
    assert run(prog, fake()[0])["reply"] == "zero-false\nempty-false\nnull-false\none"


def test_and_or_not_follow_precedence():
    # not binds tighter than and, and is tighter than or
    prog = compile_src('if false or true and not false { say "yes" } else { say "no" }')
    assert run(prog, fake()[0])["reply"] == "yes"
    prog = compile_src('if (false or true) and false { say "yes" } else { say "no" }')
    assert run(prog, fake()[0])["reply"] == "no"


def test_and_short_circuits_on_missing_refs_without_error():
    call, calls = fake({"list_jobs": {"count": 0}})
    prog = compile_src('let j = list_jobs()\nif $j.count > 0 and $j.missing.deep == "x" { run cancel_job(job_id="a") }')
    run(prog, call)
    assert [c[0] for c in calls] == ["list_jobs"]


def test_equality_and_ordering():
    prog = compile_src('if 2 > 1 and "b" >= "a" and null == null and 1 != "1" { say "ok" }')
    assert run(prog, fake()[0])["reply"] == "ok"


def test_ordering_across_types_is_a_type_error():
    prog = compile_src('let j = list_jobs()\nif $j.count < "3" { say "x" }')
    with pytest.raises(ScriptError, match="cannot compare"):
        run(prog, fake({"list_jobs": {"count": 1}})[0])


def test_stop_ends_the_program():
    call, calls = fake()
    run(compile_src("run list_jobs()\nstop\nrun generate_video(prompt = \"no\")"), call)
    assert [c[0] for c in calls] == ["list_jobs"]


def test_branch_bindings_are_restored_and_shadowing_reverts():
    call, _ = fake({"list_jobs": {"v": "outer"}, "wait_for_job": {"v": "inner"}})
    prog = compile_src(
        'let x = list_jobs()\n'
        'if true { let x = wait_for_job(job_id = "a") say $x.v }\n'
        'say $x.v'
    )
    assert run(prog, call)["reply"] == "inner\nouter"


def test_call_budget_is_enforced():
    body = "run list_jobs()\n" * (oscript.MAX_TOOL_CALLS + 1)
    with pytest.raises(ScriptError, match="at most 20 tool calls"):
        run(compile_src(body), fake()[0])


def test_every_program_halts_within_its_size():
    # No loops or recursion: a deep if-chain runs a bounded number of statements.
    prog = compile_src("if true { if true { if true { if true { say 1 } } } }")
    assert run(prog, fake()[0])["reply"] == "1"


# ---------------------------------------------------------------- Oris integration

def _session():
    return oris.create_session("script-test")["id"]


def test_check_failure_writes_nothing():
    sid = _session()
    before = len(oris.get_session(sid)["messages"])
    res = oris.run_script(sid, "let x = cancel_job(job_id = \"a\")", profile="media")
    assert res["ok"] is False and res["stage"] == "check"
    assert "disallowed" in res["error"]["message"]
    assert len(oris.get_session(sid)["messages"]) == before  # nothing recorded on a check failure


def test_successful_script_records_user_and_assistant_messages():
    sid = _session()
    res = oris.run_script(sid, 'let j = list_jobs(limit = 3)\nsay "checked"')
    assert res["ok"] is True
    assert res["reply"].startswith("checked")
    assert res["steps"] and res["steps"][0]["tool"] == "list_jobs"
    msgs = oris.get_session(sid)["messages"]
    assert msgs[-2]["role"] == "user" and msgs[-2]["content"].startswith("[script]")
    assert msgs[-1]["role"] == "assistant"


def test_runtime_failure_keeps_the_trace_so_far():
    sid = _session()
    res = oris.run_script(sid, 'let j = list_jobs()\nif $j.count < "x" { say "no" }')
    assert res["ok"] is False and res["stage"] == "run"
    assert res["steps"][0]["tool"] == "list_jobs"
