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

"""Record when each streamed statement reaches the robot.

``golden/statement_timeline.txt`` shows, for each model reply, the line after
which the parser emits a statement (``->``) and the robot receives a chunk
(``=>``). A diff in that file is a change in when or what the robot runs, so
review it like code. Rewrite the file after an intended change with::

    RPENT_UPDATE_GOLDEN=1 pytest tests/unit_tests/rpent/utils/test_streaming_timeline.py
"""

import json
import os
from pathlib import Path

from rpent.utils.streaming import (
    IncrementalJsonCodeDecoder,
    IncrementalStatementParser,
    ParsedStatement,
    StatementCoalescer,
)

GOLDEN = Path(__file__).parent / "golden" / "statement_timeline.txt"

REPLIES = {
    "setup code waits for the next robot call": """\
height = 0.2
target = [0.4, 0.0, height]
robo.move_pose(xyz=target)
print("done")
""",
    "a blank line stays inside its loop": """\
for z in [0.1, 0.2]:
    robo.move_delta(dz=z)

    robo.observe()
robo.finish()
""",
    "else belongs to the if above it": """\
if ready:
    robo.close_gripper()

else:
    robo.observe()
robo.finish()
""",
    "two short branches and a call over several lines": """\
if ready: robo.open_gripper()
else: robo.observe()
robo.move_pose(
    xyz=[0.1, 0.2, 0.3],
)
robo.finish()
""",
    "brackets nested over several lines": """\
points = [
    (0.1, 0.2),
    (0.3, (0.4)),
]
robo.follow(points)
""",
    "text around a Markdown fence is not code": """\
Move up first.
```python
robo.move_delta(dz=0.1)
```
Then wait for the camera.
""",
    "an open block runs when its fence closes": """\
```
while not robo.at_goal():
    robo.step()
```
""",
    "thinking and control tags are not code": """\
<think>
The cup is < 5 cm away. </Think>robo.observe()
<INTERRUPT>robo.stop()
""",
    "XML envelope": """\
<tool_call>
<function=python>
<parameter=code>
robo.observe()
</parameter>
</function>
</tool_call>
""",
    "a call that wraps the program": """\
python(code="x = 1\\nrobo.move_delta(dz=x)\\nrobo.finish()")
""",
    "a JSON tool call that wraps the program": """\
{"tool": "code", "input": {"code": "robo.observe()\\nrobo.finish()"}}
""",
    "a data dictionary is not a tool call": """\
{"name": "cup", "arguments": {"code": "robo.observe()"}}
robo.finish()
""",
    "an unfinished tag and a missing newline": """\
robo.observe()
ok = 1 <""",
    "an unfinished call stays in the tail": """\
robo.observe()
robo.move_pose(xyz=[0.1,
""",
}


def _show(kind: str, item: ParsedStatement) -> str:
    assert item.start_t is not None and item.done_t is not None
    return (
        f"      {kind} #{item.index} "
        f"[{item.start_t:g}..{item.done_t:g}] {item.source!r}\n"
    )


def _timeline(title: str, reply: str) -> str:
    """Feed ``reply`` one character at a time; the clock shows the line number."""
    parser = IncrementalStatementParser()
    coalescer = StatementCoalescer()
    out = [f"== {title}\n"]

    def record(statements: list[ParsedStatement]) -> None:
        for item in statements:
            out.append(_show("->", item))
            out.extend(_show("=>", chunk) for chunk in coalescer.push(item))

    lines = reply.splitlines(keepends=True)
    for number, line in enumerate(lines, start=1):
        out.append(f"{number:3} | {line.rstrip()}\n")
        for char in line:
            record(parser.feed(char, now=number))
    out.append("end |\n")
    record(parser.flush(now=len(lines) + 1))
    out.extend(_show("=>", chunk) for chunk in coalescer.flush())

    notes = {
        "merged": coalescer.coalesced_count,
        "interrupt": parser.consume_interrupt(),
        "thinking": parser.thinking_text,
        "tail": parser.unparsed_tail,
    }
    assert not parser.consume_interrupt()
    out.extend(f"      {name}: {value!r}\n" for name, value in notes.items() if value)
    return "".join(out)


def test_timeline_matches_the_golden_file() -> None:
    actual = "\n".join(_timeline(*item) for item in REPLIES.items())
    if os.environ.get("RPENT_UPDATE_GOLDEN"):
        GOLDEN.write_text(actual, encoding="utf-8")
    assert actual == GOLDEN.read_text(encoding="utf-8")


def test_tool_call_arguments_keep_statement_times() -> None:
    parser = IncrementalStatementParser()
    decoder = IncrementalJsonCodeDecoder(parser)
    first, second = json.dumps({"code": "robo.a()\nrobo.b('😀')"}).split("\\n")

    assert decoder.feed(first, now=1.0) == []
    assert decoder.feed("\\n", now=2.0) == [ParsedStatement(0, "robo.a()", 1.0, 2.0)]
    assert decoder.feed(second, now=3.0) == []
    assert decoder.feed("trailing text", now=4.0) == []
    assert decoder.flush(now=5.0) == [ParsedStatement(1, "robo.b('😀')", 3.0, 5.0)]
