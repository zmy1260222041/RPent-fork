# Copyright 2026 The RPent Authors.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Compare the statement parser and the JSON decoder with Python's own parsers.

Hypothesis writes the programs and cuts them into random chunks. ``ast.parse``
and ``json.loads`` read the same text whole and give the expected result. The
programs leave out what the parser strips on purpose: Markdown fences, control
tags such as ``<think>``, and top-level lines that hold only a name.
"""

import ast
import json

import pytest
from hypothesis import event, given
from hypothesis import strategies as st

from rpent.utils.streaming import (
    IncrementalJsonCodeDecoder,
    IncrementalStatementParser,
    ParsedStatement,
    StatementCoalescer,
    same_program,
)

ATOMS = [
    "x",
    "ready",
    "0.1",
    "None",
    "'a'",
    '"b # not a comment"',
    '"a < b"',
    '"</s>"',
    '"桌子"',
    '"""lines\n\n  in a string\nelse: too\n# and this\n"""',
]
GAPS = ["", "", "\n", "\n\n\n", "    \n", "# at column 0\n"]


def _expressions() -> st.SearchStrategy[str]:
    return st.recursive(
        st.sampled_from(ATOMS),
        lambda inner: st.one_of(
            st.tuples(inner, inner).map("({0[0]} < {0[1]})".format),
            st.tuples(inner, inner).map("[{0[0]},\n\n# item\n{0[1]}]".format),
            inner.map("robo.move_delta(dz={})".format),
            inner.map("grasp(\n{}\n)".format),
        ),
        max_leaves=3,
    )


@st.composite
def _statements(draw: st.DrawFn, indent: str = "", depth: int = 0) -> str:
    """Draw one statement at ``indent``, nested at most two blocks deep."""

    def value() -> str:
        return draw(_expressions())

    def body() -> str:
        inner = indent + draw(st.sampled_from(["    ", "  ", "\t"]))
        block = _statements(indent=inner, depth=depth + 1)
        return "".join(
            draw(block) + draw(st.sampled_from([*GAPS, f"{inner}# note\n"]))
            for _ in range(draw(st.integers(1, 2)))
        )

    def head(text: str) -> str:
        return f"{indent}{text}\n{body()}"

    simple = {
        "assign": lambda: f"{indent}x = {value()}\n",
        "call": lambda: f"{indent}robo.move_pose({value()})\n",
        "continued": lambda: f"{indent}x = 1 + \\\n  2\n",
        "semicolon": lambda: f"{indent}x = 1; robo.observe()  # both\n",
        "one_line_if": lambda: f"{indent}if x: y = 1\n{indent}else: y = 2\n",
    }
    blocks = {
        "if": lambda: head(f"if {value()}:"),
        "if_elif_else": lambda: (
            head(f"if {value()}:") + head("elif ready:") + head("else:")
        ),
        "for": lambda: head(f"for x in {value()}:"),
        "for_else": lambda: head("for x in y:") + head("else :"),
        "while": lambda: head(f"while {value()}:"),
        "try_except": lambda: (
            head("try:") + head("except ValueError as exc:") + head("else:")
        ),
        "try_finally": lambda: head("try:") + head("finally:"),
        "with": lambda: head(f"with {value()} as x:"),
        "def": lambda: head("def lift(dz, *, slow=True):"),
        "decorated": lambda: f"{indent}@retry\n{indent}@log(1)\n" + head("def f():"),
        "async_def": lambda: head("async def f():"),
        "class": lambda: head("class Plan:"),
        "match": lambda: (
            f"{indent}match x:\n{indent}  case 1:\n{indent}    pass\n"
            f"\n{indent}  case _:\n{indent}    y = {value()}\n"
        ),
    }
    kinds = simple if depth == 2 else {**simple, **blocks}
    return kinds[draw(st.sampled_from(sorted(kinds)))]()


@st.composite
def programs(draw: st.DrawFn) -> str:
    """Draw a program that parses, with or without a final newline."""
    text = "".join(
        draw(st.sampled_from(GAPS)) + draw(_statements())
        for _ in range(draw(st.integers(1, 4)))
    )
    return text.rstrip("\n") if draw(st.booleans()) else text


@st.composite
def _chunks(draw: st.DrawFn, text: str) -> list[str]:
    cuts = sorted(draw(st.sets(st.integers(0, len(text)), max_size=12)))
    return [text[a:b] for a, b in zip([0, *cuts], [*cuts, len(text)], strict=True)]


def _dump(source: str) -> list[str]:
    return [ast.dump(node) for node in ast.parse(source).body]


@given(st.data(), programs(), st.booleans())
def test_statements_are_the_program_python_parses(
    data: st.DataObject, program: str, as_tool_call: bool
) -> None:
    parser = IncrementalStatementParser()
    stream = IncrementalJsonCodeDecoder(parser) if as_tool_call else parser
    text = json.dumps({"code": program}) if as_tool_call else program

    statements: list[ParsedStatement] = []
    for chunk in data.draw(_chunks(text)):
        statements += stream.feed(chunk)
    statements += stream.flush()

    event(f"{len(statements)} statements")
    assert [node for item in statements for node in _dump(item.source)] == _dump(
        program
    )
    assert [item.index for item in statements] == list(range(len(statements)))
    assert parser.unparsed_tail.strip() == ""


@given(programs())
def test_coalescing_keeps_the_program_and_ends_chunks_at_robot_calls(
    program: str,
) -> None:
    parser = IncrementalStatementParser()
    coalescer = StatementCoalescer()
    statements = parser.feed(program) + parser.flush()
    live = [chunk for item in statements for chunk in coalescer.push(item)]
    rest = coalescer.flush()

    assert same_program(program, [chunk.source for chunk in live + rest])
    assert [chunk.index for chunk in live + rest] == list(range(len(live + rest)))
    assert coalescer.coalesced_count == len(statements) - len(live + rest)
    for chunk in live:
        last = ast.parse(chunk.source).body[-1]
        assert "robo." in ast.unparse(last)


_JSON_TEXT = st.text(
    st.characters(exclude_categories=()) | st.sampled_from('"\\/\n\t{}[]:,😀'),
    max_size=12,
)
_JSON_VALUES = st.recursive(
    st.none() | st.booleans() | st.integers() | _JSON_TEXT,
    lambda inner: (
        st.lists(inner, max_size=3) | st.dictionaries(_JSON_TEXT, inner, max_size=3)
    ),
    max_leaves=5,
)
_OTHER_ARGUMENTS = st.dictionaries(
    _JSON_TEXT.filter(lambda key: key != "code"), _JSON_VALUES, max_size=2
)


class _TextSink(IncrementalStatementParser):
    """A parser that keeps the decoded text instead of splitting it."""

    def __init__(self) -> None:
        super().__init__()
        self.text = ""

    def feed(self, delta: str, *, now: float | None = None) -> list[ParsedStatement]:
        self.text += delta
        return []


@given(
    st.data(),
    _OTHER_ARGUMENTS,
    _JSON_TEXT,
    _OTHER_ARGUMENTS,
    st.booleans(),
    st.sampled_from([None, 2]),
)
def test_decoded_code_is_what_json_loads_returns(
    data: st.DataObject,
    before: dict[str, object],
    code: str,
    after: dict[str, object],
    ascii_only: bool,
    indent: int | None,
) -> None:
    arguments = json.dumps(
        {**before, "code": code, **after}, ensure_ascii=ascii_only, indent=indent
    )
    _check_decoded(data.draw(_chunks(arguments)))


@pytest.mark.parametrize(
    "arguments",
    [
        json.dumps({'\\"é': ['"}', "\\", {"code": "]"}], "code": "robo.a()"}),
        json.dumps({"code": "\ud800\udc00 \udbff\udfff \udbff\udbff \ud800"}),
        r'{"c\u006fde": "robo.a()\/", "after": "\\"}',
    ],
    ids=["skipped values", "surrogate limits", "escaped key"],
)
def test_decoder_handles_rare_escapes(arguments: str) -> None:
    _check_decoded(list(arguments))


@pytest.mark.parametrize("arguments", ['["code"]', '{"code": 5}', '{"code"}'])
def test_decoder_finds_no_code_in_other_shapes(arguments: str) -> None:
    sink = _TextSink()
    decoder = IncrementalJsonCodeDecoder(sink)
    decoder.feed(arguments)
    decoder.flush()

    assert sink.text == ""


def _check_decoded(chunks: list[str]) -> None:
    sink = _TextSink()
    decoder = IncrementalJsonCodeDecoder(sink)
    for chunk in chunks:
        decoder.feed(chunk)
    decoder.flush()

    assert sink.text == json.loads("".join(chunks))["code"]


def test_same_program_compares_code_and_ignores_layout() -> None:
    received = "for z in [1]:\n    robo.a(z)\n\n    robo.b(z)\nrobo.finish()\n"

    assert same_program(received, ["for z in [1]:\n  robo.a(z)\n  robo.b(z)  # c"]) is (
        False
    )
    assert same_program(
        received, ["for z in [1]:\n  robo.a(z)\n  robo.b(z)  # c", "robo.finish()"]
    )
    assert not same_program(received, ["for z in [1]:", "robo.finish()"])
    assert same_program("robo.a(", ["anything"])
    assert same_program('python(code="robo.a()")', ["robo.a()"])
    assert same_program("python\nx = robo.a()\nx\n", ["x = robo.a()"])
    too_deep = "x = " + " + ".join(["1"] * 5000)
    assert same_program(too_deep, [too_deep])
