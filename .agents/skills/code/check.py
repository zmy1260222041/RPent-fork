#!/usr/bin/env python3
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

"""Check changed RPent code: lint, types, unused code, conventions, layout, and shell.

Usage::

    python3 .agents/skills/code/check.py            # files changed against main
    python3 .agents/skills/code/check.py FILE ...

``pre-commit`` runs Ruff with ``--fix``, so it may rewrite files in place; run
the check again after it does. Type and unused-code checks need the Python that
runs this script to have ``infra-quality`` installed, and are skipped otherwise.
"""

from __future__ import annotations

import ast
import datetime
import importlib.util
import io
import json
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Iterator
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import route  # noqa: E402

HEADER = re.compile(r"# Copyright (\d{4}) The RPent Authors\.")
PACKAGE_ROOTS = ("rpent", "robots", "components")
PACKAGE_DIRS = tuple(f"{name}/" for name in PACKAGE_ROOTS)
STANDALONE_SCRIPT_DIRS = frozenset({"robots/dual_franka/calibration"})
MYPY_ERROR = re.compile(r"^(?P<path>[^:]+):(?P<line>\d+): error: (?P<text>.+)$")
UNUSED = re.compile(
    r"^(?P<path>[^:]+):(?P<line>\d+): "
    r"unused (?P<kind>class|function|method|property) '(?P<name>\w+)'"
)
# vulture skips a line that is marked with the code of its kind of finding.
UNUSED_CODES = {
    "class": "V102",
    "function": "V103",
    "method": "V105",
    "property": "V106",
}
# Ruff rules that hold for new lines while older code still breaks them.
NEW_LINE_RULES = {
    "T201": "use rpent.utils.logging.get_logger() instead of print, or mark output "
    "that belongs on stdout with `# noqa: T201` and the reason",
    "S110": "expected the exception to be handled or raised, found only pass",
    "B904": "raise with `from exc` to keep the original exception",
}
# Decorators that register code for a framework to call.
REGISTERING_DECORATORS = (
    "@tool",
    "@*.tool",
    "@*.toolset",
    "@*_validator",
    "@app.*",
    "@mcp_app.*",
    "@override",
)
# A command writes its result to stdout.
COMMANDS = re.compile(r"rpent/(cli|install)/|.*/(cli|__main__)\.py\Z")
SHARED_CODE = (
    "rpent/cli/",
    "rpent/dashboard/",
    "rpent/planner/",
    "rpent/session/",
    "rpent/tools/",
)


def check_pre_commit(paths: list[str]) -> list[route.Finding]:
    """Run pre-commit (or ruff fallback) on the changed files."""
    if shutil.which("pre-commit"):
        result = subprocess.run(
            ["pre-commit", "run", "--files", *paths],
            cwd=route.REPO_ROOT,
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            return []
        print(result.stdout + result.stderr)
        return [
            route.Finding(
                "major",
                ".pre-commit-config.yaml",
                None,
                "code/pre-commit",
                "pre-commit failed on the changed files (output above); fix what it reports",
            )
        ]

    py_paths = [p for p in paths if p.endswith(".py")]
    if py_paths and shutil.which("ruff"):
        findings: list[route.Finding] = []
        check_res = subprocess.run(
            ["ruff", "check", "--preview", *py_paths],
            cwd=route.REPO_ROOT,
            capture_output=True,
            text=True,
        )
        if check_res.returncode != 0:
            print(check_res.stdout + check_res.stderr)
            findings.append(
                route.Finding(
                    "major",
                    "pyproject.toml",
                    None,
                    "code/pre-commit",
                    "ruff check --preview failed on changed Python files (output above)",
                )
            )
        fmt_res = subprocess.run(
            ["ruff", "format", "--check", *py_paths],
            cwd=route.REPO_ROOT,
            capture_output=True,
            text=True,
        )
        if fmt_res.returncode != 0:
            print(fmt_res.stdout + fmt_res.stderr)
            findings.append(
                route.Finding(
                    "major",
                    "pyproject.toml",
                    None,
                    "code/pre-commit",
                    "ruff format --check failed on changed Python files (output above)",
                )
            )
        return findings

    print(
        "skipped: pre-commit (and ruff) not installed (uv pip install pre-commit==4.6.2)"
    )
    return []


def check_init(root: Path | None = None) -> list[route.Finding]:
    """Every directory with Python files under rpent/, robots/, components/ needs __init__.py."""
    base = root or route.REPO_ROOT
    findings: list[route.Finding] = []
    for pkg in PACKAGE_ROOTS:
        pkg_dir = base / pkg
        if not pkg_dir.is_dir():
            continue
        for directory in sorted(
            [pkg_dir, *(p for p in pkg_dir.rglob("*") if p.is_dir())]
        ):
            if "__pycache__" in directory.parts:
                continue
            rel_dir = directory.relative_to(base).as_posix()
            if rel_dir in STANDALONE_SCRIPT_DIRS:
                continue
            if (
                any(directory.glob("*.py"))
                and not (directory / "__init__.py").is_file()
            ):
                findings.append(
                    route.Finding(
                        "major",
                        rel_dir,
                        None,
                        "code/init",
                        "has Python files but no __init__.py",
                    )
                )
    return findings


def check_header(path: str, root: Path | None = None) -> list[route.Finding]:
    """Check Apache-2.0 RPent copyright header on a new Python file."""
    base = root or route.REPO_ROOT
    head = (base / path).read_text(encoding="utf-8").splitlines()[:5]
    years = [m[1] for line in head if (m := HEADER.match(line))]
    if not years:
        return [
            route.Finding(
                "major",
                path,
                1,
                "code/license",
                "new file without '# Copyright <year> The RPent Authors.'; "
                "a vendored file keeps its upstream header",
            )
        ]
    year = str(datetime.date.today().year)
    if years[0] != year:
        return [
            route.Finding(
                "minor",
                path,
                1,
                "code/license",
                f"new file carries {years[0]}; use {year} unless it moved from another path",
            )
        ]
    return []


def check_test_layout(change: route.Change) -> list[route.Finding]:
    """New unit tests should mirror module layout instead of sitting directly in tests/unit_tests/."""
    if change.status == "A" and re.fullmatch(
        r"tests/unit_tests/test_\w+\.py", change.path
    ):
        return [
            route.Finding(
                "minor",
                change.path,
                None,
                "code/test-layout",
                "new test file directly under tests/unit_tests/; mirror the component "
                "under tests/unit_tests/{rpent,robots,components,skills}/",
            )
        ]
    return []


def check_shell_syntax(path: str, root: Path | None = None) -> list[route.Finding]:
    """Verify changed shell scripts parse cleanly under bash -n."""
    base = root or route.REPO_ROOT
    result = subprocess.run(
        ["bash", "-n", path], cwd=base, capture_output=True, text=True
    )
    if result.returncode == 0:
        return []
    return [
        route.Finding(
            "critical", path, None, "code/shell-syntax", result.stderr.strip()
        )
    ]


def _has_module(name: str) -> bool:
    if importlib.util.find_spec(name) is not None:
        return True
    print(
        f"skipped: {name} is not installed for {sys.executable} (install infra-quality and run "
        "this script with its Python)"
    )
    return False


def check_types(root: Path | None = None) -> list[route.Finding]:
    """Run mypy on the modules that ``[tool.mypy]`` in pyproject.toml lists."""
    top = root or route.REPO_ROOT
    if "[tool.mypy]" not in (top / "pyproject.toml").read_text(encoding="utf-8"):
        # A branch that predates the type check.
        print("code/types: pyproject.toml has no [tool.mypy], so nothing to check")
        return []
    if not _has_module("mypy"):
        return []
    result = subprocess.run(
        [sys.executable, "-m", "mypy", "--no-error-summary", "--hide-error-context"],
        cwd=top,
        capture_output=True,
        text=True,
    )
    findings = [
        route.Finding("major", m["path"], int(m["line"]), "code/types", m["text"])
        for line in result.stdout.splitlines()
        if (m := MYPY_ERROR.match(line))
    ]
    if result.returncode and not findings:
        output = (result.stdout + result.stderr).strip()
        return [route.Finding("major", "pyproject.toml", None, "code/types", output)]
    return findings


def unused_code(root: Path) -> dict[tuple[str, str], tuple[str, int]]:
    """Map the kind and name of code that nothing in ``root`` uses to its place."""
    packages = [name for name in PACKAGE_ROOTS if (root / name).is_dir()]
    result = subprocess.run(
        [sys.executable, "-m", "vulture", "--min-confidence", "60"]
        + ["--ignore-decorators", ",".join(REGISTERING_DECORATORS), *packages],
        cwd=root,
        capture_output=True,
        text=True,
    )
    # vulture exits 0 without findings and 3 with them.
    if result.returncode not in {0, 3}:
        raise SystemExit(f"error: vulture failed: {result.stderr.strip()}")
    return {
        (m["kind"], m["name"]): (m["path"], int(m["line"]))
        for line in result.stdout.splitlines()
        if (m := UNUSED.match(line))
    }


def check_unused(base: str, root: Path | None = None) -> list[route.Finding]:
    """Report code that the change adds without a caller or leaves without one.

    A use in ``tests/`` does not count.
    """
    if not _has_module("vulture"):
        return []
    top = root or route.REPO_ROOT
    archive = subprocess.run(
        ["git", "archive", route.merge_base(base)],
        cwd=top,
        capture_output=True,
        check=True,
    ).stdout
    with tempfile.TemporaryDirectory() as directory:
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(directory, filter="data")
        before = unused_code(Path(directory))
    return [
        route.Finding(
            "major",
            path,
            line,
            "code/unused",
            f"nothing outside tests uses {kind} {name!r}; delete it, or, if a "
            f"framework calls it, mark this line with `# noqa: {UNUSED_CODES[kind]}` "
            "and the reason",
        )
        for (kind, name), (path, line) in unused_code(top).items()
        if (kind, name) not in before
    ]


def check_new_lines(paths: list[str], root: Path | None = None) -> list[route.Finding]:
    """Run the Ruff rules in NEW_LINE_RULES; the caller keeps the new lines."""
    sources = [p for p in paths if p.endswith(".py") and p.startswith(PACKAGE_DIRS)]
    if not sources:
        return []
    ruff = shutil.which("ruff")
    if ruff is None:
        print("skipped: ruff is not on PATH (install infra-quality)")
        return []
    result = subprocess.run(
        [ruff, "check", "--preview", "--isolated", "--output-format=json"]
        + [f"--select={','.join(NEW_LINE_RULES)}", *sources],
        cwd=root or route.REPO_ROOT,
        capture_output=True,
        text=True,
    )
    if result.returncode not in {0, 1}:
        raise SystemExit(f"error: ruff failed: {result.stderr.strip()}")
    top = (root or route.REPO_ROOT).resolve()
    findings = []
    for item in json.loads(result.stdout):
        path = Path(item["filename"]).resolve().relative_to(top).as_posix()
        code = item["code"]
        if code == "T201" and COMMANDS.match(path):
            continue
        findings.append(
            route.Finding(
                "major",
                path,
                item["location"]["row"],
                "code/convention",
                NEW_LINE_RULES.get(code, item["message"]),
            )
        )
    return findings


def _strings(node: ast.expr) -> Iterator[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        yield node.value
    elif isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        for item in node.elts:
            yield from _strings(item)


def check_robot_branches(path: str, root: Path | None = None) -> list[route.Finding]:
    """Report comparisons with a robot's name in code that all robots share."""
    base = root or route.REPO_ROOT
    robots = {d.name for d in (base / "robots").iterdir() if d.is_dir()}
    tree = ast.parse((base / path).read_text(encoding="utf-8"), filename=path)
    findings = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare):
            values = [node.left, *node.comparators]
        elif isinstance(node, ast.MatchValue):
            values = [node.value]
        else:
            continue
        for name in sorted(robots & {s for v in values for s in _strings(v)}):
            findings.append(
                route.Finding(
                    "major",
                    path,
                    node.lineno,
                    "code/robot-branch",
                    f"shared code compares with robot {name!r}; add a RobotSpec hook "
                    "or field, or a Toolkit method",
                )
            )
    return findings


def check_attribute_probes(path: str, root: Path | None = None) -> list[route.Finding]:
    """Report ``hasattr`` for a name that nothing in the repository defines."""
    base = root or route.REPO_ROOT
    tree = ast.parse((base / path).read_text(encoding="utf-8"), filename=path)
    findings = []
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "hasattr"
            and len(node.args) == 2
        ):
            continue
        for name in _strings(node.args[1]):
            defined = subprocess.run(
                ["git", "grep", "--untracked", "-qE"]
                + [rf"(def|class) {name}\b|\b{name} *(:|=[^=])", "--", *PACKAGE_ROOTS],
                cwd=base,
            )
            if defined.returncode == 1:
                findings.append(
                    route.Finding(
                        "minor",
                        path,
                        node.lineno,
                        "code/attribute-probe",
                        f"nothing here defines {name!r}, so for an RPent object this is "
                        "always False; use the attribute directly",
                    )
                )
    return findings


def main(argv: list[str] | None = None) -> int:
    args = route.check_parser(__doc__.splitlines()[0]).parse_args(argv)
    selection = route.select("code", args)
    changes = selection.changes
    present = [c for c in changes if c.status != "D"]
    findings = check_pre_commit([c.path for c in present]) if present else []
    if any(c.path.startswith(PACKAGE_DIRS) for c in changes):
        findings += check_init()
        findings += check_unused(selection.base)
    if any(c.path.endswith(".py") or c.path == "pyproject.toml" for c in changes):
        findings += check_types()
    new_lines = check_new_lines([c.path for c in present])
    for change in present:
        if change.path.endswith(".py") and change.path.startswith(PACKAGE_DIRS):
            new_lines += check_attribute_probes(change.path)
            if change.path.startswith(SHARED_CODE):
                new_lines += check_robot_branches(change.path)
    findings += selection.relevant(new_lines)
    for change in present:
        if change.status == "A" and change.path.endswith(".py"):
            findings += check_header(change.path)
        findings += check_test_layout(change)
        if change.path.endswith(".sh"):
            findings += check_shell_syntax(change.path)
    return route.report("code", findings)


if __name__ == "__main__":
    raise SystemExit(main())
