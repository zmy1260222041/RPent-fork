---
name: code
description: "RPent code, tests, tools, and CI (rpent/, robots/, components/, tests/, .github/, pyproject.toml, setup.py, rpent-install.sh, any .py file): read before writing or changing them, then check and verify the change. Covers RPent's design patterns (extension points, containment, daemon ownership, lazy imports, no unnecessary protection code), code conventions, offline CPU unit-test layout, license headers, and verification evidence. Use before adding or changing a planner, session, toolkit, robot adapter, evaluation hook, CLI/Dashboard path, or test, and to check or verify such a change."
paths:
  - rpent/**
  - robots/**
  - components/**
  - tests/**
  - .github/**
  - pyproject.toml
  - setup.py
  - rpent-install.sh
  - "**/*.py"
---

# Code

RPent's design patterns live in [patterns.md](patterns.md), and the rules CI and reviewers enforce live in [AGENTS.md](../../../AGENTS.md). This skill says what to read before changing code, checks the change afterwards, and guides test selection and verification. Robot integration contracts, packaging extras, and GPU e2e wiring belong to the [robots](../robots/SKILL.md) skill, and docs and README highlights to the [docs](../docs/SKILL.md) skill.

## Write

1. Find the closest current sibling on `main` and start from it (`git log <base> -- <dir>` shows which sibling is recent, so you follow current contracts rather than legacy code).
2. Plug into the extension point the component kind already has (AGENTS.md § Extending RPent) instead of adding robot- or planner-name branches to shared code.
3. Read [patterns.md](patterns.md): its design philosophy first, then the Design, Code, and Tests patterns that apply to the change.
4. Mirror the production module layout under `tests/unit_tests/` (`rpent/`, `robots/<robot>/`, `components/`, `installs/`, `tooling/`, `skills/`), test through the public contract offline on CPU, and mock only external edges ([Testing and CI](https://rpent.readthedocs.io/en/latest/rst_source/development/testing.html)).
5. Keep optional simulator, VLA, and hardware imports inside the function or branch that uses them so `import rpent`, `enumerate_robots()`, and `rpent --help` work in a core-only environment.
6. Pick the strongest check that fits the change (§ Choose a check), and make a wrong state impossible to write before you add a test for it: a `Literal` or an enum instead of a free string, one object instead of two fields that must agree.
7. Change a name or a call across the repository with a tool that edits the syntax tree (`ruff check --select <rule> --fix`, or a LibCST codemod), not with find-and-replace, and delete what the change leaves unused in the same change.
8. While editing, run `python -m tests.tooling.gate --base <base> --quick`. Before you finish, go through [mistakes.md](mistakes.md) and run the full gate (§ Verify).

### Choose a check

Prefer the first row that fits. A tool decides the same way every time; a rule in prose does not.

| The change | The check |
|---|---|
| Rules out a kind of mistake for the whole repository | a type, or a rule in `check.py` or Ruff, with a case in `test_code_check.py` that breaks it |
| Parses, splits, or converts free-form input | a Hypothesis property that compares with an independent answer, such as `ast.parse` in `test_streaming_properties.py` |
| Shares state between threads | a TLA+ model in `tests/formal/` and a Hypothesis state machine that drives the real class, such as `test_duplex_pipeline_model.py` |
| Produces output whose order or timing matters | a golden file that a reviewer can read, such as `statement_timeline.txt` |
| Connects processes, planners, or services | an integration test over a real local transport |
| Can still fail in a run | an error log and a field in the turn or run record that shows what was received |

Proof assistants (Lean, Coq) and SMT solvers (Z3) have no use here yet: the risky code is parsing and thread order, which the rows above cover. Feature rollouts use an opt-in CLI flag, such as `--duplex-pipeline`, because RPent has no shared deployment to run a canary on.

## Check

```bash
python3 .agents/skills/code/check.py              # files changed against main
python3 .agents/skills/code/check.py FILE ...
```

Findings use the shared format of [README.md](../README.md#findings):

| Rule | Severity | Reports |
|---|---|---|
| `code/pre-commit` | major | `pre-commit run --files` (or `ruff` fallback) fails: Ruff lint (`--preview`), format, and `CPY001` headers. Ruff runs with `--fix`, so re-run after it rewrites a file. |
| `code/types` | major | a mypy error in the modules that `[tool.mypy]` in `pyproject.toml` lists. Add a module to the list when you type it; never remove one. |
| `code/unused` | major | a function, class, method, or property that the change adds without a caller, or leaves without one. A use in `tests/` does not count. Code that a registering decorator such as `@tool` or `@field_validator` hands to a framework does not count. If a framework calls it another way, mark the reported line with the `# noqa` code that the finding names, and the reason. |
| `code/convention` | major | on added lines in `rpent/`, `robots/`, and `components/`: `print` outside a command (`rpent/cli/`, `rpent/install/`, a `cli.py`, or a `__main__.py`), `except: pass`, and `raise` inside `except` without `from` |
| `code/robot-branch` | major | an added comparison with a robot's name in `rpent/cli/`, `rpent/dashboard/`, `rpent/planner/`, `rpent/session/`, or `rpent/tools/` |
| `code/attribute-probe` | minor | an added `hasattr` for a name that nothing in the repository defines |
| `code/init` | major | a directory with Python files under `rpent/`, `robots/`, or `components/` without `__init__.py` |
| `code/license` | major or minor | a new Python file without `# Copyright <year> The RPent Authors.` (major), or with a year other than the current one (minor) |
| `code/test-layout` | minor | a new `test_*.py` file placed directly under `tests/unit_tests/` instead of a component subdirectory |
| `code/shell-syntax` | critical | a changed shell script that fails `bash -n` |

`code/types` and `code/unused` need `infra-quality` in the Python that runs the check; without it they print `skipped:`.

Then judge what a script cannot decide, comparing every changed function against its version on `main` ([mistakes.md](mistakes.md) lists the concrete forms):

- [ ] Shared orchestration code (`rpent/cli/`, `rpent/dashboard/`, `rpent/session/`, `rpent/tools/`) gains no branch that names a planner, and neither it nor `rpent/planner/` gains a robot-specific branch in a form that `code/robot-branch` misses, such as a dictionary keyed by robot (patterns.md § Generalize; don't special-case, § Contain component code).
- [ ] Each resource has one owner: owned daemons tear down on partial startup failure via `rpent/robots/runtime.py`, and borrowed external endpoints are never stopped (§ Small abstractions with one owner).
- [ ] No protection code for states callers cannot produce, validation happens once at the owning boundary, and no product code is weakened with `getattr`/`hasattr` for incomplete mocks (§ No unnecessary protection code).
- [ ] Behavior is preserved across affected planners (`api`, `claude_code`, `codex`, `gemini_cli`, `flash`), CLI and Dashboard entry points, and robots, or the difference is named, documented, and tested (§ Preserve behavior).
- [ ] No new field, CLI flag, or prompt variable without a consumer, no new method that only shares its name with a used one, and no drive-by edits outside the task scope.
- [ ] Code conventions hold: type hints on public APIs outside the `[tool.mypy]` list, Google-style docstrings on public APIs, short contract-focused comments, and error messages stating expected vs. found (§ Code).
- [ ] Tests fail without the change, run offline on CPU, use real objects or local loopback transports, and never weaken assertions (§ Tests).

## Verify

Before opening a pull request, run the gate with the Python of an environment that has `infra-quality` and `infra-unit_cpu`, and with Java and `nono` on `PATH` ([CONTRIBUTING.md](../../../CONTRIBUTING.md), [Testing and CI](https://rpent.readthedocs.io/en/latest/rst_source/development/testing.html)):

```bash
python -m tests.tooling.gate --base <branch the PR targets>
```

It runs the area checks, the repository's lint and manifests, a core-only install, the TLA+ models, the mutation score, and the unit suite, and ends with a summary for the PR. Inspect any files rewritten by hooks and run it again. A step that could not run counts as failed. Note that [unittest.yml](../../../.github/workflows/unittest.yml) runs `infra-unit_cpu` across Python 3.10–3.12; one local environment does not cover the whole matrix.

When reporting validation evidence:

- Record the revision or working diff, exact commands, environment, results, artifact paths, and skipped checks with reasons.
- Distinguish a failed check from unavailable prerequisites and from an untested path.
- Keep bounded integration checks (action execution, recorded `finish`, saved artifacts, owned-daemon cleanup) distinct from native task success (`terminated`). Never infer task success from planner prose or a clean exit code.
