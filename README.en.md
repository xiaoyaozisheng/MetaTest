# MetaTest (Python · Mutation Testing · Meta-Testing)

<p align="center">
  <a href="https://github.com/xiaoyaozisheng/MetaTest/actions/workflows/metatest.yml"><img src="https://img.shields.io/github/actions/workflow/status/xiaoyaozisheng/MetaTest/metatest.yml?branch=main&label=CI&style=flat-square" alt="CI"></a>
  <img src="https://img.shields.io/badge/license-MIT-blue?style=flat-square" alt="MIT">
  <img src="https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13-blue?style=flat-square" alt="Python 3.10–3.13">
  <img src="https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2Fxiaoyaozisheng%2FMetaTest%2Fbadges%2Fversion.json&amp;style=flat-square" alt="version">
  <img src="https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2Fxiaoyaozisheng%2FMetaTest%2Fbadges%2Fselftest.json&amp;style=flat-square" alt="selftest">
  <img src="https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2Fxiaoyaozisheng%2FMetaTest%2Fbadges%2Ftests.json&amp;style=flat-square" alt="tests">
  <img src="https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2Fxiaoyaozisheng%2FMetaTest%2Fbadges%2Fcoverage.json&amp;style=flat-square" alt="coverage">
</p>

<p align="center">
  <b>English</b> · <a href="README.md">简体中文</a>
</p>

**In one line:** passing tests do not mean effective tests. MetaTest quantifies how many injected defects your suite actually detects, then proves that measurement itself is trustworthy against known-answer benchmarks — and turns the result into a CI exit code.

It injects small mutations into source (`>` → `>=`, statement deletion, swapped return values) and lets your existing tests try to kill them: a killed mutant means the behaviour was really asserted, a surviving mutant is a coverage gap, and the report points at the exact line and context. On top of that it layers flaky / weak-assertion / duplicate-test analysis, a self-check against 17 known-answer benchmark projects, and four adapter families (Python / C / Java / command-level) — one platform that answers "are the tests effective, are they decaying, and can the tool be trusted".

| Document | Contents | Audience |
|----------|----------|----------|
| [Getting started](docs/getting-started.md) | Install, core concepts, first run, reading results, FAQ | Users |
| This file (README) | Positioning, commands, scoring semantics, architecture, security | Developers |
| [简体中文](README.md) | Chinese README | Developers |
| [Configuration](docs/configuration.md) | Every `metatest.yaml` field, interpreter binding, layout inference | Users / Ops |
| [CLI reference](docs/cli.md) | All subcommands, flags, exit-code contract | Users |
| [Adapters & plugins](docs/adapters.md) | Python/C/Java/command integration, plugin contract and safety | Extenders |
| [CI integration](docs/ci.md) | Actions / GitLab templates, the five pre-release gates | Ops |
| [Local console](docs/web-console.md) | Six-page UI, SSE live log, single-file exe | Users |
| [Limitations](docs/limitations.md) | Known gaps and non-goals — read before evaluating | Evaluators |

---

## Quick start

Requires Python 3.10+ and `git` (incremental mode and test selection rely on diffs); the C
examples additionally need `gcc` (plus `cmake` for the CMake one), the Java example needs
Maven and a JDK.

```bash
pip install -e .            # dev install of this repo (for C mutation: pip install -e ".[c]")
metatest selftest           # self-check first: 17 known-answer benchmarks
cd examples/python_demo
metatest allow              # explicitly trust this config (user-level; repo content cannot self-authorize)
metatest run                # mutation run + report (.metatest/report/report.html)
echo $?
```

Optional extras — `PyYAML` is the only runtime dependency:

| extra | Pulls in | When you need it |
|-------|----------|------------------|
| `[c]` | `tree-sitter` + `tree-sitter-c` | Syntax-level C mutation; without it the lexical backend is used |
| `[desktop]` | `pywebview` | Native window via `metatest ui --desktop` |
| `[dev]` | `pytest` + `pytest-cov` | Running this repo's tests / contributing |
| `[full]` | All of the above | One-shot install |

## Interfaces, self-check and commands

Three entry points over one engine: graphical console (window or browser), startup
self-check (runs automatically in the console and the exe), and the CLI. They share the same
scoring logic — there is no "green in the UI, red in the CLI" divergence.

### Desktop console

The console reuses the CLI engine and verdict semantics and only ever talks to a local
`127.0.0.1` server; closing the window shuts it down:

```bash
pip install -e ".[desktop]"       # desktop dependency (pywebview)
metatest ui --desktop             # native window
metatest ui --project examples/python_demo   # browser mode (original behaviour)
python scripts/build_exe.py       # build dist/MetaTest.exe, double-click to launch
```

Six pages: **Overview** (score ring / status split / per-file scores / report download),
**Mutation** (options + live log + mutant filtering), **Verify** (case-level pass rate /
coverage / mutation / gate), **Quality** (flaky / weak assertions / duplicates / three-axis
score), **Self-check** (per-benchmark verdicts for the 17 cases), **Project** (init / trust
registration / config editing). Bilingual UI, light and dark themes, fully offline assets.
See [docs/web-console.md](docs/web-console.md).

![MetaTest console](docs/screenshots/overview.png)

### Startup self-check: functional + automation + API tests

`metatest precheck` runs the repository's own suite in three focus groups and prints one
verdict (354 cases across the groups; a plain `pytest tests` collects 355 — a few cases
belong to no group):

| Group | Covers | Cases |
|-------|--------|-------|
| `functional` | Config parsing, mutation operators, verdict/scoring, reports, command/Java/C adapters, plugins (incl. security boundary), `init` language detection, JS/TS repo detection, run/quality/flaky positional dirs and locking, compile-failure cache, report quality rebuild, JUnit dir parsing, black/white-box verification, environment doctor, repo hygiene and badge gates, precheck itself | 282 |
| `automation` | Scheduler engine, cache/incremental, quality analysis, selftest runner, test mapping, strategy chain, flaky isolation | 45 |
| `api` | HTTP API contract, security boundary, job pipeline, SSE, interpreter binding | 27 |

> The numbers in this table and in the badges are not hand-written: after every CI run the
> suite writes test counts and coverage into JSON files on the `badges` branch, and the
> badges read them (`scripts/make_badges.py`). Add tests and the badge follows; the
> authoritative value is `metatest precheck --json` → `totals`.

```bash
metatest precheck                        # all three groups; on failure prints the tail of that group
metatest precheck --groups api           # API tests only
metatest precheck --json                 # machine-readable report (for CI)
python scripts/startup_check.py          # standalone script (or double-click startup_check.bat)
```

* **Runs automatically with the console**: `metatest ui` / `MetaTest.exe` start it in the
  background without blocking the UI; a banner shows pass/fail/running and can be expanded for
  per-group detail. `--no-precheck` disables it, `--precheck blocking` waits for completion,
  `--precheck-groups functional,api` limits the groups, `METATEST_PRECHECK=0` also disables it.
* **Reports**: `~/.metatest/precheck_last.json` (latest), `precheck_history.jsonl` (history),
  `precheck.log` (this run's log).
* **Exit codes**: 0 pass; 3 case failures; 2 environment unavailable (no pytest / no cases collected).
* **Bare exe**: when no pytest suite or pytest-capable interpreter is found it degrades to
  "17 built-in benchmarks + HTTP self-probe", still covering the functional and API lines,
  with `mode: builtin` in the report.
* **Runtime**: 195–257 s measured on our machines for all three groups (the engine/compile
  benchmarks in `automation` dominate); budget 4–5 minutes on slower hardware. Use
  `--precheck-groups functional,api` (~1 min) for a faster loop.

Optional Windows logon hook: create a Task Scheduler task triggered at logon, program = the
Python interpreter, arguments = `scripts\startup_check.py --quiet`; the equivalent `schtasks`
command is in [docs/cli.md](docs/cli.md#metatest-precheck).

### CLI exit codes

| Code | Meaning |
|------|---------|
| 0 | Success and quality gate satisfied |
| 1 | Quality gate failed (mutation score below threshold / flaky / too many weak assertions) |
| 2 | Platform or configuration error (invalid config, missing environment, baseline tests failed, untrusted config) |
| 3 | Self-check failed (the platform itself is untrustworthy — CI must fail) |

### Common commands

```bash
metatest init [dir]                      # write metatest.yaml (detect language + infer layout + register trust)
metatest run [--incremental --diff-ref main]   # full or incremental mutation assessment
metatest run --test-selection            # run only tests covering mutated lines (Python/pytest)
metatest verify                          # black/white-box verification: case-level pass/fail + coverage + mutation (--mode/--runs/--cases/--target)
metatest verify --baseline auto          # baseline diff: new failures / score delta; --fail-on-regression for gating
metatest doctor [--probe-run]            # runtime diagnosis: interpreter / pytest-cov / JUnit / coverage path / cache
metatest selftest [--list]               # meta-test self-check
metatest flaky --runs 3 --isolate        # flaky detection + isolation classes (standalone flaky vs order-dependent)
metatest quality [--strict]              # weak assertion / duplicate test / flaky analysis
metatest report --results results.json --format html --out report.html
metatest ci github                       # emit the official GitHub Actions template
metatest ci gitlab                       # emit the official GitLab CI template
metatest ui [--desktop --project DIR]    # local console (native window / browser)
metatest precheck [--groups ...]         # startup self-check: functional + automation + API
metatest plugins template                # export the plugin template (new operators/adapters)
metatest allow / deny                    # register or revoke trust for a config (user-level store)
```

Full reference: [docs/cli.md](docs/cli.md).

### Examples (`examples/`)

Each example runs out of the box with `metatest allow && metatest run` and doubles as living
documentation of the adapter protocol:

| Directory | Adapter | Notes |
|-----------|---------|-------|
| `python_demo` | python | AST mutation + pytest; tiered discount / stepped shipping business semantics |
| `c_demo` | c (CMake) | `metatest-cmake.yaml`, CMake + CTest pipeline |
| `c_geom` / `c_string_utils` | c (plain gcc) | Single build command + `exit_code` result format, minimal reproducible projects |
| `command_demo` | command | Command-level integration for any language: build/test command plus result format |
| `java_demo` | java | Maven multi-module Surefire aggregation; `frontend/` is vitest + rule-based mutation sharing the Java rule set |

## Contributing: pre-commit and pre-release checks

The repo ships `.githooks/pre-commit`, which scans the **staging area** (local absolute paths,
secret shapes, internal code names, accidentally tracked artifacts) with zero third-party
dependencies:

```bash
python scripts/install_hooks.py      # once per machine; --uninstall to remove
```

Use `git commit --no-verify` for a confirmed false positive; the same scan runs in CI
(see [docs/ci.md](docs/ci.md)). The scanner decides "what will be published" via `git ls-files`
and **exits with code 2 (cannot determine) when git is unusable — it never silently falls back
to walking the working tree**, which would flag `.vscode/` or `*.egg-info/` as tracked junk.
The internal code-name list comes from `METATEST_SENSITIVE_NAMES` or a `.sensitive-names` file
at the repo root (never committed).

This repository's own gates — five lines, and skipping one leaks release-level defects to users:

| Line | Command | Status |
|------|---------|--------|
| Unit / API | `python -m pytest tests -q` | 355 cases (354 passed + 1 skipped), ubuntu/windows/macos × py3.10–3.13 |
| Install smoke | `python scripts/smoke_install.py` | Fresh venv: `pip install .` → console script → `selftest` → example `run` |
| Sensitive scan | `python scripts/scan_sensitive.py` | Full tracked-file scan; also runs pre-commit (above), exit code 2 = cannot determine |
| Self mutation | `metatest run --incremental --allow-commands` | Meta gate: mutation-testing our own tests |
| Line coverage | `pytest --cov=metatest --cov-fail-under=73` | Floor 73% (current baseline ≈75%) |

## Core concepts

### Mutation testing

Generate small mutations of the source (e.g. `>` → `>=`, statement deletion, return-value
replacement) and run the suite against each mutant:

| Status | Meaning |
|--------|---------|
| killed | Tests failed — the mutation was detected (good) |
| survived | Tests passed — **a gap** (the report shows the location and context) |
| timeout | Execution timed out (tracked separately) |
| equivalent | Equivalent mutant (manually marked or heuristically flagged; excluded from scoring) |
| error | Build/execution error (excluded from scoring but reported) |

`Mutation Score = killed / (killed + survived + timeout)`, with equivalent mutants removed
from the denominator.

### Meta-test self-check (the differentiator)

`metatest selftest` runs 17 built-in known-answer benchmarks and verifies the platform never
reports a failure as a pass and never mistakes a skip for success:

| Type | Known answer |
|------|--------------|
| py_must_fail / c_must_fail / command_must_fail | Tests must fail → platform must report fail |
| py_must_pass / c_must_pass / command_must_pass | Tests must pass → platform must report pass |
| py_skip / py_all_skipped | Skip ≠ pass → must report pass_with_skips / all_skipped |
| py_timeout | Must time out → must report timeout and kill the process |
| py_weak_assert | Weak assertions must be flagged by quality analysis |
| py_flaky | Alternating failures must be caught by flaky detection |
| py_mutant_kill / c_mutant_kill / py_mutant_survive | The given mutant must be killed / must survive |
| py_equivalent_manual | Manually marked equivalent mutant → equivalent (excluded from the denominator) |
| py_equivalent_suspect | Return-value mutant inside a dunder → must carry the "suspected equivalent" heuristic tag |
| c_lexical_guard | Zero mutants and zero errors inside macros/strings/comments (lexical false-positive guard) |

A failed self-check exits 3, so CI fails: when the platform is untrustworthy, none of its
conclusions are trustworthy.

### Adapter protocol (multi-language)

Common interface: `detect() / prepare() / generate_mutants() / run_tests() / parse_result() / cleanup()`

- **python**: AST mutation + pytest/unittest, JUnit XML as the unified result input
- **c**: tree-sitter mutation engine (lexical fallback without the dependency); gcc / Make / CMake+CTest
- **java**: Maven/Gradle production baseline — recursive multi-module Surefire/Gradle JUnit XML
  aggregation, per-test filtering (`-Dtest` / `--tests`, automatic fallback to the full run when
  nothing matches), compile failures separated from test failures (compile errors are recorded
  as ERROR and excluded from scoring), stale reports cleared before each run; built-in 4-class
  rule mutation (relational / arithmetic / boolean / conditional constants) with generic
  parameters masked. See `examples/java_demo`
- **command**: command-level integration for any project — provide build/test commands and a
  result format and you get flaky detection, result validation and reports; with
  `mutation.rule_files` you also get **rule-based mutation** (universalmutator-style, any
  language). JS/vitest example: `examples/java_demo/frontend`
- **Strategy registry**: picks a mutation strategy per language (C: llvm_ir plugin slot →
  tree_sitter → fallback; Java: java_rule); `--strategy` overrides it, and the report includes
  the selection chain plus per-engine scores (`engine_scores`)
- **Third-party**: add operators or adapters via the plugin template (see
  [docs/adapters.md](docs/adapters.md))

### One scoring yardstick

In this repository "how effective are the tests" is always answered with the **mutation score**;
E2E suites act only as a regression net and baseline gate and **do not** contribute. Both demo
projects share one business semantics (tiered discount + stepped shipping) with aligned
operators, so their scores are directly comparable:

| Layer | Demo | Test style | Mutation engine |
|-------|------|------------|-----------------|
| Java backend | `examples/java_demo` | JUnit (`mvn test`) | Built-in Java rules (controller/service layers) |
| JS frontend | `examples/java_demo/frontend` | vitest (JUnit XML output) | command adapter + `rules/js-rules.yaml` (same rule set as Java) |

Aggregation and gating:

```bash
python scripts/unified_report.py                    # aggregate both demo projects
python scripts/unified_report.py <project-dir> --json out.json
python scripts/unified_report.py --fail-under 80    # CI gate: exit 1 below 80%
```

Scoring rules:

1. Mutation score = killed / (killed + survived + timeout); equivalents and errors stay out of the denominator
2. Assert on **literals**, never on the constant under test — otherwise mutating a threshold
   (e.g. free-shipping 200→201) drifts input and expectation together and the mutant survives
   (a trap we hit in the frontend demo)
3. The cache key includes a test-suite fingerprint (cache v2): changing only tests still forces
   a full rerun instead of reusing stale verdicts
4. Cross-stack comparison requires aligned operators: the frontend rule file swaps the same
   symbols as the built-in Java rules

### Test quality analysis

- **Flaky detection**: run the same test N times and measure instability
- **Weak assertions**: execute-without-asserting / always-true / self-comparing assertions /
  unconditional skips
- **Duplicate tests**: cases with identical normalized ASTs
- **High coverage, low mutation score**: coverage says "executed", mutation score says "verified"
- **C quality analysis** (tree-sitter weak-assertion detection) and a **three-axis quality
  score** (adequacy / redundancy / maintainability, sixth_sense-style) feed into the report
- Every finding ships as an actionable recommendation

## Architecture

```
metatest/
├── precheck.py     # startup self-check: functional/automation/API group scheduling + report
├── cli/            # CLI entry points (run/verify/doctor/init/allow/deny/python/selftest/flaky/
│                   #   quality/report/plugins/ci/precheck/ui)
├── core/           # scheduler engine, sandbox, cache, incremental selection, quality analysis
├── adapters/       # python / c / java / command adapters + plugin registration
├── mutators/       # python AST, c tree-sitter, java rule mutators
├── metatests/      # known-answer benchmark library (17 cases, see docs/selftest.md)
├── plugins/        # plugin loading and templates (four extension points: operators/adapters/
│                   #   strategies/report formats, with version compatibility declarations)
├── report/         # HTML / JSON / JUnit XML reports
└── web/            # local console: HTTP API + SSE log + static front-end assets
```

> Packaged delivery: `metatest ui --desktop` opens the console in a native window, and
> `python scripts/build_exe.py` produces `dist/MetaTest.exe` (PyInstaller one-file, ~29 MB,
> no console window, double-click to run). If the window backend is unavailable it falls back
> to browser mode; the console reuses the CLI's entire verdict logic rather than a second
> implementation.

The rest of the repository:

```
scripts/            # gates and delivery: scan_sensitive / install_hooks / smoke_install /
                    #   startup_check / unified_report / build_exe / make_icon / make_og_image
examples/           # 6 runnable examples: python / c (CMake, gcc) / command / java (+ vitest frontend)
metatest-landing/   # static landing site (home / console shots / docs / sample report, with og-image)
tests/              # 355 cases: platform API, adapters, plugin security, repo hygiene, web API
docs/               # user documentation + screenshots
```

Performance design: incremental mode (assess only mutations related to the diff, file-level and
function-level) · parallel execution · one isolated sandbox directory per mutant · timeout
termination · result cache (unchanged code is reused, second runs finish in seconds).

## Compatibility

Windows 10/11, Linux and macOS (Python 3.10+; CI covers 3.10/3.11/3.12/3.13 ×
ubuntu/windows/macos). On Windows the full CLI path, the 17/17 self-check, all three precheck
groups and the packaged exe have been exercised.

C mutation has two backends: with `tree-sitter` installed it works at syntax level, otherwise it
automatically falls back to lexical level (zero mutants inside macros/strings/comments).
Forcing `--strategy tree_sitter` without the dependency raises a "install `metatest[c]`" error
instead of a bare ImportError.

For Python projects, writing `test_cmd` as `python -m pytest` makes MetaTest resolve bare
`python` to an interpreter that can import pytest (on machines with several Pythons, the one on
PATH frequently lacks the test dependencies — the number one cause of "0 baseline test cases");
an absolute path is used as-is. To pin an interpreter: `metatest python --set <path>`
(user-level binding, or Project → Python interpreter in the UI).

## Security (read this)

MetaTest executes the commands configured in metatest.yaml. The trust rule is **repository
content cannot authorize itself** (an attacker could commit a config with `trust: true`, so that
field no longer grants execution rights):

- Trust lives in the **user-level** `~/.metatest/trusted.json` (key = absolute config path,
  value = content fingerprint), registered automatically by `metatest init`, explicitly by
  `metatest allow`, and revoked by `metatest deny`;
- Editing the config (even one comment line) invalidates trust and requires reconfirmation;
- Everything else **refuses to execute commands** by default (exit code 2); use `--allow-commands`
  or `METATEST_ALLOW_COMMANDS=1` (CI) to allow a single run;
- **Plugin directories obey the same trust rule**: `plugins.dirs` in `metatest.yaml` executes
  arbitrary code, so it is only loaded when the config is trusted (`commands_allowed`), and
  skipped with a warning otherwise; symlinked directories are not loaded, and a plugin calling
  `sys.exit()` cannot take the host process down;
- Every test command runs in an isolated sandbox directory, the working tree is not polluted,
  and the process tree is killed on timeout.

## All documentation

The table at the top is a role-based entry point; this is the complete index (Chinese unless noted):

- [Getting started](docs/getting-started.md) (condensed: concepts, first run, reading results, FAQ)
- [Acceptance record](docs/acceptance.md) (item-by-item verification against the PRD)
- [Configuration](docs/configuration.md)
- [CLI reference](docs/cli.md)
- [Black/white-box verification (`metatest verify`)](docs/verification.md)
- [Adapter protocol and plugins](docs/adapters.md)
- [Meta-test self-check](docs/selftest.md)
- [CI integration and release gates](docs/ci.md)
- [Limitations](docs/limitations.md)
- [Local web console](docs/web-console.md)
- [AI read loop (GitHub MCP + local AST index)](docs/mcp-ai-loop.md)
- [Real-defect benchmark (BugsInPy / MetaFL)](docs/bugbench.md)
- [Ecosystem map (universalmutator / Mull / flakeguard / sixth_sense)](docs/ecosystem.md)

## Roadmap

- ✅ M0–M3 (this repo): Python CLI + Python/C mutation + scheduler/sandbox/cache + reports + CI exit codes + meta-test self-check + flaky/weak-assertion/duplicate detection + plugin template
- ✅ Packaged delivery: local web console (bilingual / light-dark themes / SSE live log) + single-file exe
- ✅ Java production baseline: Maven/Gradle builds, multi-module JUnit XML aggregation, test filtering with fallback, compile-failure separation, offline/batch flags (`examples/java_demo`)
- ✅ Engineering gates: pre-commit staged sensitive scan + install smoke + 3-platform × py3.10–3.13 matrix + coverage floor
- ⏳ M4: deep syntax-level adapters for Java/JS/Go (Java awaits tree-sitter-java and JaCoCo test selection), hosted web reports, LLM-assisted equivalent-mutant detection, SaaS hosting (see PRD 4.3)
