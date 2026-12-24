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

"""Run the CPU checks for a pull request with one command.

Usage::

    python -m tests.tooling.gate --base upstream/main          # before a pull request
    python -m tests.tooling.gate --base upstream/main --quick  # while editing

Run it with the Python of an environment that has ``infra-quality`` and
``infra-unit_cpu``. ``--skip-unit-tests`` needs only ``infra-quality``; CI uses it
because its unit tests run on every Python version in ``unittest.yml``. A check
that cannot run counts as failed, so a pass means that every listed step ran.
CI also builds the package.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
UNIT_TESTS = Path("tests/unit_tests")
MODULES = ("hypothesis", "mypy", "pytest", "vulture")


@dataclass(frozen=True)
class Step:
    """One check: its name in the summary and the command that runs it."""

    name: str
    command: tuple[str, ...]


@dataclass(frozen=True)
class Result:
    """How one step ended."""

    step: Step
    outcome: str
    seconds: float

    @property
    def passed(self) -> bool:
        """Whether the step ran completely and found nothing that blocks."""
        return self.outcome == "passed"


def related_tests(paths: Iterable[str], root: Path = REPO_ROOT) -> list[str]:
    """Return the unit-test directories that mirror the changed files."""
    found: set[Path] = set()
    for path in paths:
        parts = Path(path).parts
        if parts[:2] == UNIT_TESTS.parts:
            # A data file belongs to the tests above it.
            above = [p for p in Path(path).parents if any((root / p).glob("test_*.py"))]
            candidates = [Path(path).parent] if path.endswith(".py") else above[:1]
        elif parts[:2] == ("tests", "tooling"):
            candidates = [UNIT_TESTS / "tooling"]
        elif parts[:2] == (".agents", "skills"):
            candidates = [UNIT_TESTS / "skills"]
        elif parts[0] in {"rpent", "robots", "components"} and len(parts) > 2:
            candidates = [UNIT_TESTS / parts[0] / parts[1]]
        else:
            candidates = []
        if parts[-1] == "component.toml":
            candidates.append(UNIT_TESTS / "installs")
        found.update(c for c in candidates if (root / c).is_dir())
    kept = [p for p in found if not any(q in p.parents for q in found)]
    return sorted(p.as_posix() for p in kept)


def plan(
    base: str, changed: Sequence[str], *, quick: bool, unit_tests: bool = True
) -> list[Step]:
    """Return the steps to run for a change against ``base``."""
    python = sys.executable
    rules = Step("rules", (python, ".agents/skills/route.py", "check", "--base", base))
    pytest = (python, "-m", "pytest", "-q", "--disable-warnings")
    if quick:
        tests = related_tests(changed)
        return [rules, Step("related tests", (*pytest, *tests))] if tests else [rules]
    steps = [
        rules,
        Step("lint", (python, "-m", "pre_commit", "run", "--all-files")),
        Step("manifests", ("./rpent-install.sh", "check", "--all")),
        Step("minimal install", ("./tests/tooling/minimal_install.sh",)),
        Step("models", (python, "-m", "tests.tooling.model_check")),
        Step("mutation", (python, "-m", "tests.tooling.mutation")),
    ]
    if unit_tests:
        return [*steps, Step("unit tests", (*pytest, UNIT_TESTS.as_posix()))]
    checks = [(UNIT_TESTS / name).as_posix() for name in ("skills", "tooling")]
    return [*steps, Step("tests of the checks", (*pytest, *checks))]


def missing_tools(*, quick: bool, unit_tests: bool = True) -> list[str]:
    """Return the tools that the steps need and this environment lacks."""
    modules, programs = list(MODULES), ["pre-commit", "ruff"]
    if not quick:
        modules.append("mutmut")
        programs.append("java")
        if unit_tests:
            modules.append("torch")
            if sys.platform == "linux":
                programs.append("nono")
    return [m for m in modules if importlib.util.find_spec(m) is None] + [
        p for p in programs if shutil.which(p) is None
    ]


def run(step: Step) -> Result:
    """Run one step, pass its output on, and fail it if it skipped a check."""
    print(f"\n==> {step.name}: {' '.join(step.command)}", flush=True)
    started = time.monotonic()
    skipped = False
    with subprocess.Popen(
        step.command,
        cwd=REPO_ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    ) as process:
        assert process.stdout is not None
        for line in process.stdout:
            print(line, end="", flush=True)
            skipped = skipped or line.startswith("skipped:")
    if process.returncode:
        outcome = f"failed (exit {process.returncode})"
    else:
        outcome = "incomplete (a check was skipped)" if skipped else "passed"
    return Result(step, outcome, time.monotonic() - started)


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, check=True
    ).stdout


def main(argv: Sequence[str] | None = None) -> int:
    """Run the steps and print a summary for the pull request."""
    parser = argparse.ArgumentParser(description="Run the pull request checks.")
    parser.add_argument("--base", required=True, help="the branch the PR targets")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument(
        "--quick", action="store_true", help="only the rules and the related tests"
    )
    scope.add_argument(
        "--skip-unit-tests",
        action="store_true",
        help="run only the unit tests of the checks themselves",
    )
    args = parser.parse_args(argv)
    # Checks start mypy, ruff, and pre-commit by name.
    os.environ["PATH"] = os.pathsep.join(
        [str(Path(sys.executable).parent), os.environ["PATH"]]
    )
    unit_tests = not args.skip_unit_tests
    if missing := missing_tools(quick=args.quick, unit_tests=unit_tests):
        print(
            f"expected {', '.join(missing)} in the environment of {sys.executable}; "
            "see 'Run the Pull Request Checks' in the testing guide",
            file=sys.stderr,
        )
        return 2
    merge_base = _git("merge-base", args.base, "HEAD").strip()
    changed = _git("diff", "--name-only", "--no-renames", merge_base).splitlines()
    changed += _git("ls-files", "--others", "--exclude-standard").splitlines()

    steps = plan(args.base, changed, quick=args.quick, unit_tests=unit_tests)
    results = [run(step) for step in steps]
    print(f"\nGate against {args.base} ({merge_base[:9]}):")
    for result in results:
        print(f"- {result.step.name}: {result.outcome}, {result.seconds:.0f} s")
    if args.quick:
        print("Quick run: models, mutation, and the full unit suite did not run.")
    elif not unit_tests:
        print("The full unit suite did not run (--skip-unit-tests).")
    return 0 if all(result.passed for result in results) else 1


if __name__ == "__main__":
    sys.exit(main())
