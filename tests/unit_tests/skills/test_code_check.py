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

from __future__ import annotations

import datetime
import os
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
code_check = runpy.run_path(str(REPO_ROOT / ".agents/skills/code/check.py"))
route = runpy.run_path(str(REPO_ROOT / ".agents/skills/route.py"))


def test_check_init_detects_missing_init_and_passes_repo(tmp_path):
    assert code_check["check_init"](REPO_ROOT) == []

    pkg = tmp_path / "rpent" / "new_pkg"
    pkg.mkdir(parents=True)
    (pkg / "mod.py").write_text("x = 1\n", encoding="utf-8")
    findings = code_check["check_init"](tmp_path)
    assert len(findings) == 1
    assert findings[0].rule == "code/init"
    assert findings[0].path == "rpent/new_pkg"


def test_check_header_validates_rpent_copyright_and_year(tmp_path):
    year = datetime.date.today().year
    good = tmp_path / "good.py"
    good.write_text(f"# Copyright {year} The RPent Authors.\n", encoding="utf-8")
    assert code_check["check_header"]("good.py", tmp_path) == []

    old = tmp_path / "old.py"
    old.write_text("# Copyright 2020 The RPent Authors.\n", encoding="utf-8")
    old_findings = code_check["check_header"]("old.py", tmp_path)
    assert len(old_findings) == 1
    assert old_findings[0].severity == "minor"

    missing = tmp_path / "missing.py"
    missing.write_text("x = 1\n", encoding="utf-8")
    missing_findings = code_check["check_header"]("missing.py", tmp_path)
    assert len(missing_findings) == 1
    assert missing_findings[0].severity == "major"


def test_check_test_layout_flags_top_level_unit_test_file():
    Change = route["Change"]
    top = code_check["check_test_layout"](Change("A", "tests/unit_tests/test_stray.py"))
    assert len(top) == 1
    assert top[0].rule == "code/test-layout"

    nested = code_check["check_test_layout"](
        Change("A", "tests/unit_tests/rpent/cli/test_foo.py")
    )
    assert nested == []


def test_check_shell_syntax_detects_broken_bash_script(tmp_path):
    ok = tmp_path / "ok.sh"
    ok.write_text("#!/usr/bin/env bash\necho hi\n", encoding="utf-8")
    assert code_check["check_shell_syntax"]("ok.sh", tmp_path) == []

    bad = tmp_path / "bad.sh"
    bad.write_text("#!/usr/bin/env bash\nif [[ true; then\n", encoding="utf-8")
    findings = code_check["check_shell_syntax"]("bad.sh", tmp_path)
    assert len(findings) == 1
    assert findings[0].severity == "critical"
    assert findings[0].rule == "code/shell-syntax"


# A repository in which every rule has something to say about the next change.
BASELINE = {
    ".pre-commit-config.yaml": "repos: []\n",
    "pyproject.toml": """\
[tool.mypy]
strict = true
files = ["rpent/geometry.py"]
""",
    "robots/libero/__init__.py": "",
    "robots/libero/cli.py": "",
    "rpent/__init__.py": "",
    "rpent/geometry.py": """\
def area(width: int, height: int) -> int:
    return width * height


def perimeter(width: int, height: int) -> int:
    return 2 * (width + height)
""",
    "rpent/tools/__init__.py": "",
    "rpent/tools/plan.py": """\
from rpent.geometry import area, perimeter


class Tool:
    limit = 3


print("printed before the change")
SIZE = (area(1, 2), perimeter(1, 2), Tool().limit)
""",
}

BROKEN = {
    # A wrong type, and a function that nothing calls any more.
    "rpent/geometry.py": """\
def area(width: int, height: int) -> int:
    return str(width * height)


def perimeter(width: int, height: int) -> int:
    return 2 * (width + height)
""",
    "rpent/tools/plan.py": """\
from rpent.geometry import area


class Tool:
    limit = 3


print("printed before the change")
SIZE = (area(1, 2), Tool().limit)


def never_called(robot, tool):
    print(robot)
    if robot in ("libero", "other"):
        return hasattr(tool, "limits")
    try:
        return tool.limit
    except KeyError:
        raise ValueError(robot)
    except Exception:
        pass
""",
}

SOUND = {
    "rpent/tools/plan.py": """\
from rpent.geometry import area, perimeter


class Tool:
    limit = 3

    def describe(self, robot):
        try:
            return robot.name
        except KeyError as exc:
            raise ValueError("expected a robot with a name") from exc


print("printed before the change")
SIZE = (area(1, 2), perimeter(1, 2), Tool().limit)
Tool().describe(Tool)


@tool
def wave():
    return Listener


class Listener(Handler):
    def emit(self, record):  # noqa: V105 - logging calls it
        return record
""",
    "robots/libero/cli.py": 'print("the result of a command")\n',
}


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        pytest.param(SOUND, [], id="sound"),
        # A review runs these rules on branches that predate the mypy settings.
        pytest.param({**SOUND, "pyproject.toml": ""}, [], id="without mypy settings"),
        pytest.param(
            BROKEN,
            [
                "major rpent/geometry.py:2 code/types",
                "major rpent/geometry.py:5 code/unused",
                "major rpent/tools/plan.py:12 code/unused",
                "major rpent/tools/plan.py:13 code/convention",
                "major rpent/tools/plan.py:14 code/robot-branch",
                "major rpent/tools/plan.py:19 code/convention",
                "major rpent/tools/plan.py:20 code/convention",
                "minor rpent/tools/plan.py:15 code/attribute-probe",
            ],
            id="broken",
        ),
    ],
)
def test_check_reports_each_seeded_violation(
    tmp_path: Path, change: dict[str, str], expected: list[str]
) -> None:
    pytest.importorskip("mypy")
    pytest.importorskip("vulture")
    path = os.pathsep.join([str(Path(sys.executable).parent), os.environ["PATH"]])
    if shutil.which("ruff", path=path) is None:
        pytest.skip("ruff is not installed")

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    _write(tmp_path, BASELINE)
    git("init", "-b", "main")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test")
    git("add", ".")
    git("commit", "-m", "baseline")
    _write(tmp_path, change)

    result = subprocess.run(
        [sys.executable, REPO_ROOT / ".agents/skills/code/check.py", "--base", "main"],
        cwd=tmp_path,
        env={**os.environ, "PATH": path},
        capture_output=True,
        text=True,
    )

    found = [
        line.split(": ", 1)[0]
        for line in result.stdout.splitlines()
        if line.startswith(("critical ", "major ", "minor "))
    ]
    assert found == expected, result.stdout + result.stderr
    assert result.returncode == (1 if expected else 0)
