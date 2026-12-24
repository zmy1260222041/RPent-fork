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

"""Check that the tests notice when the statement parser is broken on purpose.

mutmut changes one operator, constant, or call at a time and runs the tests
against each change. The score is the share of changes that a test or mypy
catches. ``[tool.mutmut]`` in ``pyproject.toml`` names the module and its tests.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
RESULTS = REPO_ROOT / "mutants"
# Raise this floor as the tests improve. Some changes cannot be caught because
# they do not alter behavior, so the score never reaches 1.
MIN_SCORE = 0.88


CAUGHT = frozenset({"killed", "timeout", "caught by type check"})


def missed(results: str) -> tuple[list[str], int]:
    """Return the mutants that nothing caught, and the number of all mutants.

    ``results`` holds one ``name: status`` line per mutant. A mutant that did not
    run, or whose run crashed, was not caught.
    """
    lines = [line.strip() for line in results.splitlines() if line.strip()]
    if not lines:
        raise ValueError("expected at least one mutant, found none")
    return [x for x in lines if x.rsplit(": ", 1)[-1] not in CAUGHT], len(lines)


def _mutmut(*args: str) -> str:
    # mutmut starts mypy by name, so the environment's own copy must come first.
    path = os.pathsep.join([str(Path(sys.executable).parent), os.environ["PATH"]])
    result = subprocess.run(
        [sys.executable, "-m", "mutmut", *args],
        cwd=REPO_ROOT,
        env={**os.environ, "PATH": path},
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise SystemExit(
            f"mutmut {' '.join(args)} failed ({result.returncode}):\n"
            f"{(result.stdout + result.stderr)[-4000:]}"
        )
    return result.stdout


def main() -> int:
    """Run every mutant and compare the score with the floor."""
    shutil.rmtree(RESULTS, ignore_errors=True)
    _mutmut("run", "--max-children", str(os.cpu_count() or 1))
    not_caught, total = missed(_mutmut("results", "--all", "true"))
    score = 1 - len(not_caught) / total
    print(f"mutation score {score:.1%} of {total} (floor {MIN_SCORE:.0%})")
    if score >= MIN_SCORE:
        return 0
    print("Not caught (show one with `python -m mutmut show <name>`):")
    print("\n".join(not_caught))
    return 1


if __name__ == "__main__":
    sys.exit(main())
