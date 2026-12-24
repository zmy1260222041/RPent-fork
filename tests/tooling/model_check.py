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

"""Check the TLA+ models in ``tests/formal`` with TLC.

TLC visits every order in which the threads of a model can take their steps. It
must find no violation in the design that the code uses, and it must find one in
each known-bad variant, which shows that the rules can fail.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path

MODELS = Path(__file__).resolve().parents[1] / "formal"
TLC_URL = "https://github.com/tlaplus/tlaplus/releases/download/v1.7.4/tla2tools.jar"
TLC_SHA256 = "936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88"
TLC_OK = 0
TLC_INVARIANT_VIOLATED = 12


@dataclass(frozen=True)
class Case:
    """One TLC run: a model, its constants, a rule, and whether the rule holds."""

    model: str
    constants: tuple[tuple[str, str], ...]
    invariant: str
    holds: bool

    def __str__(self) -> str:
        values = ", ".join(f"{name}={value}" for name, value in self.constants)
        return f"{self.model}({values}) {self.invariant}"

    def config(self) -> str:
        """Render the TLC configuration file."""
        constants = "".join(f"  {name} = {value}\n" for name, value in self.constants)
        return (
            f"SPECIFICATION Spec\nCONSTANTS\n{constants}"
            f"INVARIANTS TypeOK {self.invariant}\nCHECK_DEADLOCK FALSE\n"
        )


CASES = tuple(
    Case(
        "speculation",
        (("MaxAttempts", "5"), ("CheckIdentity", check_identity)),
        invariant,
        holds=check_identity == "TRUE",
    )
    for check_identity in ("TRUE", "FALSE")
    for invariant in ("CommitsFreshPlan", "NoOrphanStream")
)


def fetch_tlc(cache: Path) -> Path:
    """Return the pinned TLC jar, downloading it into ``cache`` when needed."""
    jar = cache / f"tla2tools-{TLC_SHA256[:12]}.jar"
    if not jar.is_file():
        with urllib.request.urlopen(TLC_URL, timeout=60) as response:
            data = response.read()
        found = hashlib.sha256(data).hexdigest()
        if found != TLC_SHA256:
            raise RuntimeError(
                f"{TLC_URL}: expected SHA-256 {TLC_SHA256}, found {found}"
            )
        cache.mkdir(parents=True, exist_ok=True)
        partial = jar.with_suffix(f".{os.getpid()}")
        partial.write_bytes(data)
        partial.replace(jar)
    return jar


def run(case: Case, jar: Path) -> str | None:
    """Run one case; return None if TLC agrees with it, else TLC's report."""
    with tempfile.TemporaryDirectory() as directory:
        # TLC looks for the configuration next to the model.
        shutil.copy(MODELS / f"{case.model}.tla", directory)
        (Path(directory) / "case.cfg").write_text(case.config(), encoding="utf-8")
        result = subprocess.run(
            [
                *("java", "-XX:+UseParallelGC", "-cp", str(jar), "tlc2.TLC"),
                *("-workers", "auto", "-metadir", directory),
                *("-config", "case.cfg", f"{case.model}.tla"),
            ],
            cwd=directory,
            capture_output=True,
            text=True,
            timeout=300,
        )
    expected = TLC_OK if case.holds else TLC_INVARIANT_VIOLATED
    if result.returncode == expected and (
        case.holds or f"Invariant {case.invariant} is violated" in result.stdout
    ):
        return None
    return f"expected exit code {expected}, found {result.returncode}\n{result.stdout}"


def main() -> int:
    """Run every case and report the ones that TLC decides otherwise."""
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    jar = fetch_tlc(cache / "rpent")
    failed = 0
    for model in sorted(
        {m.stem for m in MODELS.glob("*.tla")} - {c.model for c in CASES}
    ):
        print(f"{model}: expected a case in {Path(__file__).name}, found none")
        failed += 1
    for case in CASES:
        report = run(case, jar)
        outcome = "holds" if case.holds else "is violated, as it must be"
        print(f"{case}: {outcome if report is None else 'UNEXPECTED ' + report}")
        failed += report is not None
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
