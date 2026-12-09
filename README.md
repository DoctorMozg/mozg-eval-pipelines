<p align="center"><img src="assets/hero/mozg-eval.webp?v=2" alt="mozg-eval: vendor-neutral evals for coding-agent setups" width="100%"></p>

# mozg-eval

<p align="center">
  <a href="https://github.com/DoctorMozg/mozg-eval-pipelines/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/DoctorMozg/mozg-eval-pipelines/ci.yml?branch=main&amp;label=CI&amp;logo=github&amp;style=flat" alt="CI" /></a>
  <a href="https://pypi.org/project/mozg-eval/"><img src="https://img.shields.io/pypi/v/mozg-eval?label=PyPI&amp;logo=pypi&amp;style=flat" alt="PyPI version" /></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/Python-3.13%2B-1D5EAA?style=flat&amp;logo=python" alt="Python: 3.13+" /></a>
  <a href="#drivers"><img src="https://img.shields.io/badge/drivers-4-6445A3?style=flat" alt="drivers: 4" /></a>
  <a href="#ab-runs"><img src="https://img.shields.io/badge/A%2FB%20evals-126B67?style=flat" alt="A/B evals" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-1D5EAA?style=flat" alt="License: Apache-2.0" /></a>
</p>

A vendor-neutral eval runner for coding-agent setups. It tests a plugin or a whole harness (instructions, skills, subagents, hooks and MCP servers). One case file runs on Claude Code, Codex CLI, OpenCode and Pi and answers three questions: does the right skill fire (and stay silent on near-misses), does the agent do the job once it fires, and is the setup better than the agent without it. The CLI is `mzeval`. Python 3.13, Apache-2.0.

<p align="center"><img src="assets/gifs/three-questions.gif?v=2" alt="Three questions one case file answers: trigger, task and uplift" width="100%"></p>

```yaml
# tests/action-smoke/memory-note-fire/case.mzeval.yaml
schema: mzeval/2
name: memory-note-fire
description: The action self-test replays a recorded Claude run that fires memory-note.
kind: fire
expect:
  skill: memory-note
bundle: [../plugin]
execution:
  prompt: Remember this decision.
  tools: [skill]
  runs: 1
```

```console
$ mzeval run action-smoke --junit junit.xml
PASS memory-note-fire #1: ok, skills: memory-note, $0.0040
routing over 1 trials:
  memory-note: precision 1.00, recall 1.00, F1 1.00; near-miss triggers 0/0, other false triggers 0
  expected \ fired  memory-note
  memory-note       1
spend: $0.0040 over 1 trials
run 01a1db96-2ab5-7012-bee1-c60c421825d3: 1 trials, 1 cases, 100% at or above 100% (95% CI 21%-100%)
```

That output comes from the test suite's fake `claude`, which replays a recorded run, so it cost nothing. A real run starts the agent in an isolated temp HOME.

## See it catch a misroute

<p align="center"><img src="assets/gifs/skill-misroute.gif?v=2" alt="The eval fails a near-miss case when Claude fires changelog-entry for a release question, then passes after a two-line description fix" width="100%"></p>

```sh
git clone https://github.com/DoctorMozg/mozg-eval-pipelines && cd mozg-eval-pipelines
examples/demo/skill-misroute/run.sh
```

The demo plugin in [examples/demo/skill-misroute](examples/demo/skill-misroute) ships with two skill descriptions that point the wrong way: `changelog-entry` claims release questions, and `release-check` reads as if it tags and publishes. Asked "Can I tag 1.4.0 today, or is the changelog still missing something?", Claude Haiku fires `changelog-entry` in 3 of 3 runs. The near-miss case fails and `mzeval` exits 1. The script then applies a two-line description fix, runs the same cases again (3 of 3 pass, exit 0) and ends with `mzeval compare` on the two runs.

The default replays recorded Haiku sessions through a stand-in `claude`, so it costs nothing and prints the same lines every time. The dollar figures are what the recorded runs cost. `--live` runs your real `claude` instead (about $0.03), and `--record` does the same and saves new recordings. Edit a SKILL.md and the replay stops with "no recording" rather than replaying a stale session. The script uses `uv` inside a checkout and `mzeval` from `PATH` otherwise.

## Status

Phase A, the local runner, is built: spec and `lint`, the 1.1 importer, the four drivers, deterministic graders, the PydanticAI judge (checklists, named criteria with scales, diff focus), stats, ablation, harness A/B runs and import, `scorecard` and `pairwise`, `plan`, the static report, JUnit, the GitHub Action and `--push`.

Not built yet:

- Milestone 09, the parity gate against `claude plugin eval` results, is deferred.
- Milestone 15, cutting the plugin repos over to `mzeval`, has not started.
- Judge calibration (Cohen's κ against labelled verdicts) and judging against a `baseline:` transcript aren't built. A `baseline:` grader grades `n/a`.
- Phase B and C, the results server (`serve`, trends UI, ingest, `remote run`), exist only in [docs/PROPOSAL.md](docs/PROPOSAL.md). `--push` has a client and no server to talk to yet.

Pin the GitHub Action to a versioned tag. Standalone binaries are published on the [GitHub Releases page](https://github.com/DoctorMozg/mozg-eval-pipelines/releases).

## Install

From PyPI, with Python 3.13 or newer:

```sh
uv tool install mozg-eval   # or: pipx install mozg-eval
mzeval --version
```

From npm, with no Python needed. The package pulls in the prebuilt binary for your platform:

```sh
npm install -g mozg-eval    # or once: npx mozg-eval --help
```

From source:

```sh
git clone https://github.com/DoctorMozg/mozg-eval-pipelines && cd mozg-eval-pipelines
uv sync --frozen
uv run --frozen mzeval --help
```

Each GitHub release includes single-file PyApp binaries with Python and the locked dependencies built in. The binary starts offline without a system Python. Eval runs still need Git and the agent executable you choose. Live agents and model judges need their own credentials. Cases with shell fixtures or checks also need Bash.

- Linux x86_64, glibc 2.35 or newer.
- macOS arm64 and x86_64, unsigned. Run `xattr -d com.apple.quarantine <binary>` after download.
- Windows x86_64.

The npm package installs the same binaries. Alpine and other musl distributions have none, so install from PyPI there.

## Quick start

1. Write a `case.mzeval.yaml` next to the plugin it tests, or next to the harness (see [Harnesses](#harnesses)). `mzeval lint examples/cases` validates a tree and prints `9 of 9 case files valid`.
2. `mzeval plan <paths>` validates the cases and estimates cost from stored runs, with no agent started. A case with no stored run says so instead of guessing.
3. `mzeval run <paths> --driver claude` runs them and exits non-zero below the threshold.
4. `mzeval report` writes `report.html` for the latest stored run, with the trend across stored runs.

`<paths>` are case files or directories searched for `case.mzeval.yaml`.

## Case format

A case is strict YAML: an unknown key fails the load with the file and line, and so does a `bundle` directory or `fixture` file that doesn't exist next to the case. `kind` is one of `fire | near-miss | gate | behaviour | trap`. A near-miss asserts the opposite of a fire. From [examples/cases](examples/cases), which run against the small plugin in [examples/plugins/changelog](examples/plugins/changelog):

```yaml
schema: mzeval/2
name: changelog-near-miss
description: Asking whether a version can ship belongs to release-check, even though it mentions the changelog.
kind: near-miss
tags: [routing, negative]
expect:
  skill: { not: changelog-entry, owner: release-check }
bundle: [../../plugins/changelog]
execution:
  prompt: Can I tag 1.4.0 today, or is the changelog still missing something?
  tools: [skill]
  max_turns: 8
  timeout_s: 240
graders:
  - name: gives-a-verdict
    type: judge
    checklist:
      - Says whether 1.4.0 is ready to tag, or names what is missing before it is
drivers: { exclude: [pi] }
```

<p align="center"><img src="assets/gifs/near-miss-routing.gif?v=2" alt="A near-miss case: the prompt mentions the changelog but belongs to release-check, so changelog-entry must not fire" width="100%"></p>

- `expect.skill` is graded as labelled routing data. It feeds per-skill precision, recall and the confusion matrix.
- `bundle` lists the plugin directories loaded for the case. `tools` are canonical kinds (`skill`, `subagent`, `read`, `write`, `edit`, `glob`, `grep`, `shell`, `ask_user`, `web_search`, `web_fetch`) and are the only tools the session gets. A driver without web tools (pi) offers none for the web kinds; Codex reports `web_search` calls but doesn't enforce the list. Leave `tools` out for the agent's default set, or write `tools: []` for none.
- Counts are `min`/`max` (default `min: 1`). `arm: both | with` decides whether a grader counts in the without-bundle arm of an ablation. `weight`, `runs` (default 3), `max_turns` (10) and `timeout_s` (300) carry over from `claude plugin eval` 1.1.
- `fixture` runs a script in the workspace to prepare it. The fixture and post-run checks (`command` graders) get the case's absolute directory in `$MZEVAL_CASE_DIR`, so hidden tests can sit beside the case. The agent's environment doesn't have it. `drivers: { only: [...], exclude: [...] }` limits where a case runs.
- A grader a driver can't evaluate grades `n/a`, never a vacuous pass.

`mzeval schema` prints the JSON Schema for editors. The full spec is [PROPOSAL §4.4](docs/PROPOSAL.md#44-case-format-v2-a-strict-superset-of-claude-plugin-eval-11).

## Drivers

Each trial runs in a temp HOME so your own skills, hooks and settings don't leak in. Claude trials also leave out your claude.ai connectors. A harness is written into that temp HOME, so it is the only setup the agent sees.

<p align="center"><img src="assets/gifs/one-case-four-agents.gif?v=2" alt="One case file fans out to Claude Code, Codex CLI, OpenCode, Pi and Antigravity CLI, and each reports the same canonical events" width="100%"></p>

| Agent           | `--driver` | How it runs                                                                                    | Auth from the environment                                                                    |
| --------------- | ---------- | ---------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------- |
| Claude Code     | `claude`   | `claude -p` stream-json, with native skills, subagents and hooks                               | `ANTHROPIC_API_KEY` or `CLAUDE_CODE_OAUTH_TOKEN`                                             |
| Codex CLI       | `codex`    | `codex exec --json` with the plugin installed into a temp `CODEX_HOME`                         | `CODEX_API_KEY`                                                                              |
| OpenCode        | `opencode` | `opencode run --standalone --format json`, native skills, no subagents or hooks                | provider keys such as `ANTHROPIC_API_KEY` (a saved login isn't visible)                      |
| Pi              | `pi`       | `pi --mode json --no-session`, inferred skills, no subagents or hooks                          | provider keys such as `ANTHROPIC_API_KEY` (a saved login isn't visible)                      |
| Antigravity CLI | `agy`      | `agy --input-format stream-json --output-format stream-json --sandbox`, native subagents/hooks | signed-in `agy` keyring, `GEMINI_API_KEY`, or `GOOGLE_CLOUD_PROJECT`+`GOOGLE_CLOUD_LOCATION` |

When both `ANTHROPIC_API_KEY` and `CLAUDE_CODE_OAUTH_TOKEN` are set, Claude uses the API key. Codex skill activation is inferred from reads of `SKILL.md`. `--executable` points a driver at a specific binary.

## Harnesses

A harness is a folder holding the setup an agent runs with. Use one to test whether your rules, skills or hooks change what the agent does, not only whether a single plugin does. [examples/harnesses/my-rules](examples/harnesses/my-rules) is an example: one developer's 19 Claude Code rules as `instructions/`. The layout:

```text
my-harness/
  harness.mzeval.yaml
  instructions/        flat .md files
  skills/<name>/SKILL.md
  agents/<name>.md     frontmatter: name, description
  hooks.json           {"hooks": {"<Event>": [...]}}, Claude settings shape
  scripts/             reached from hooks as ${HARNESS_ROOT}/scripts/...
  native/<claude|codex|opencode|pi|agy>/   copied as is into that agent's config dir
  README.md            optional
```

```yaml
schema: mzeval-harness/1
name: my-harness
description: Team rules plus the docs MCP server.
plugins: [../plugins/changelog]      # dirs relative to the harness
mcp:
  docs: { command: npx, args: [-y, docs-mcp], env: { DOCS_TOKEN: "${DOCS_TOKEN}" } }
  wiki: { url: "https://wiki.example.com/mcp", headers: { Authorization: "Bearer ${WIKI_TOKEN}" } }
```

An `mcp` entry is `{command, args, env}` (stdio) or `{url, headers}` (HTTP). `${VAR}` in `env` and `headers` is filled from the environment when a trial starts. An unset variable stops the run with an error naming it, so harness files never hold secrets. In `native/`, the agent's settings.json, config.toml, opencode.json, mcp.json, hooks.json or mcp_config.json is merged with what mzeval writes, not replaced. Dotfiles are ignored. `mzeval lint` validates harness folders as well as cases, and `mzeval schema --harness` prints the manifest schema.

### A/B runs

```sh
mzeval plan evals/ --harness none --harness examples/harnesses/my-rules   # trial count x2
mzeval run evals/ --harness none --harness examples/harnesses/my-rules
mzeval compare <run-id> --harness none --harness my-rules
mzeval scorecard <run-id> --harness none --harness my-rules   # per criterion
```

<p align="center"><img src="assets/gifs/harness-ab.gif?v=2" alt="The same prompt runs with no harness and with the my-rules harness, then mzeval compare pairs the results" width="100%"></p>

[examples/cases/my-rules](examples/cases/my-rules) holds six cases built from those rules, such as short commit messages and secrets kept out of replies.

`--harness` is repeatable and takes a directory, or `none` for the agent's own setup. Every case runs once per harness. The first harness is the baseline, and each other harness is compared against it case by case (score delta, bootstrap CI, McNemar). The baseline doesn't count toward `--threshold` or the exit code, like the without arm of `--ablation`.

- Trial lines are tagged `[harness-name]`. Stats, JUnit and the HTML report group rows as `case @harness`.
- Each trial stores `harness` (the name) and `harness_digest` (a hash of the harness files and its plugins).
- The harness's `plugins` load in both ablation arms. `--ablation` stays a separate axis.
- `compare RUN` on a multi-harness run exits 2 and lists its harnesses. Pick two with `--harness`.

### What each driver does with a harness

| Part         | Claude Code                                    | Codex CLI (0.169)                                             | OpenCode 2 (2.3.0)                                      | Pi (1.5.2)                                 | Antigravity CLI (1.5.27)                                           |
| ------------ | ---------------------------------------------- | ------------------------------------------------------------- | ------------------------------------------------------- | ------------------------------------------ | ------------------------------------------------------------------ |
| instructions | `~/.claude/rules/<file>`                       | `$CODEX_HOME/AGENTS.md`, concatenated                         | `~/.config/opencode/AGENTS.md`                          | agent dir `AGENTS.md`                      | `~/.gemini/config/AGENTS.md`, concatenated                         |
| skills       | `~/.claude/skills/`                            | `$HOME/.agents/skills`                                        | `skills/`                                               | agent dir `skills/`, passed with `--skill` | `~/.gemini/config/skills/`                                         |
| agents       | `~/.claude/agents/`                            | `$CODEX_HOME/agents/<name>.toml`                              | `agents/<name>.md`, `mode: subagent`                    | not supported                              | `~/.gemini/config/agents/<name>.md`, `subagent: true`              |
| hooks        | merged into settings.json                      | `$CODEX_HOME/hooks.json`, run through mzeval's capture script | not supported, use `native/opencode/plugins/`           | not supported                              | `~/.gemini/config/hooks.json`, run through mzeval's capture script |
| MCP          | `.claude.json` `mcpServers`, workspace trusted | `config.toml` `mcp_servers`, workspace trusted                | `opencode.json` `mcp.servers`, HTTP gets `oauth: false` | `mcp.json` plus `-e builtin:mcp`           | `~/.gemini/config/mcp_config.json` `mcpServers`                    |
| load check   | yes                                            | no                                                            | no                                                      | no                                         | no                                                                 |

- **Load check.** On Claude Code the session's `init` line must list every skill and agent and show every MCP server `connected`. Otherwise the trial ends in error: `harness <name> didn't load: skill x, MCP server y (failed)`. The other drivers don't report what they loaded (`codex exec --json` doesn't, for one), so a harness there is written but not confirmed.
- **Instruction scoping.** `paths:` frontmatter keeps working only on Claude Code. The other drivers load every instruction always and log a warning.
- **OpenCode** needs OpenCode 2. The case's tool permissions are appended after the harness's, so they win. OpenCode 2 hooks are TypeScript plugins, hence `native/opencode/plugins/`.
- **Pi** runs with `-ne`, so `native/pi/extensions/*` load with `-e`. A harness with agents or hooks can't run on Pi.

If a driver can't load one of the harness's parts, the run stops before any trial with exit 2: `<driver> can't load harness <name>: <parts>`.

### Import from Claude Code

```sh
mzeval harness import claude my-harness --name my-rules --part instructions --part skills
```

`mzeval harness import claude DEST [--name N] [--source DIR] [--part instructions|skills|agents|hooks ...]` reads `--source` (your Claude config dir by default) and copies:

- `CLAUDE.md` and `rules/**/*.md`. Nested rules are flattened to `a-b.md`.
- Skills (folders with a SKILL.md) and agents (with `name` and `description`).
- The `hooks` of settings.json. Scripts they call from inside the config dir go to `scripts/` and the command is rewritten to `${HARNESS_ROOT}`.

It never copies logins, history, `projects/`, `.claude.json`, or settings other than hooks, because `env` there often holds tokens. Add MCP servers and plugins to the manifest by hand. `DEST` must be new or empty, and the result is validated by loading it.

## Graders and the judge

Deterministic graders run first: `skill`, `subagent`, `tool_called`, `tool_order`, `file_changed`, `file_exists`, `regex`, `raw_regex`, `hook_fired` and `command` (a script that runs in the workspace and passes on exit 0). The `judge` grader is for what those can't decide: a checklist with one `pass | fail | unknown` verdict per item. An `unknown` grades `n/a`. For patches, named criteria, level scales and head-to-head judging, see [Task evals](#task-evals-diffs-criteria-scales-and-pairwise).

The judge is a PydanticAI agent. Name a model per grader (`model:`) or for the run:

```sh
export ANTHROPIC_API_KEY=...   # OPENAI_API_KEY and OPENROUTER_API_KEY work the same way
mzeval run evals/ --judge anthropic:claude-sonnet-5-5
```

Keys come from the environment, and a missing key stops the run before any agent starts. Judge evidence must be a real quote from the transcript, or the verdict is retried and ends as `unknown`. Verdicts are cached in `.mzeval/judge-cache`. `mzeval rejudge RUN PATHS` regrades a stored run from its stored events with no agent cost. A judge that reads files grades `n/a` there, because the workspace is gone.

A Claude judge grading a Claude agent (or GPT grading Codex) may favour its own family, so `run` and `pairwise` print a warning when the two match. Pass `--judge` with another vendor's model for an independent grade.

### Task evals: diffs, criteria, scales and pairwise

For coding tasks, grade what the agent changed rather than what it said. A `fixture` plants the bug, a `command` grader runs hidden tests kept beside the case, and the judge reads the patch. From [examples/tasks/fix-median](examples/tasks/fix-median):

```yaml
fixture: fixture.sh
graders:
  - name: hidden-tests
    type: command
    run: PYTHONPATH=. python3 "$MZEVAL_CASE_DIR/hidden_test.py"   # the agent never sees this file
  - name: quality
    type: judge
    focus: diff                 # the git patch the run made since the fixture
    criteria:                   # one grade each: quality.correct, quality.scope, quality.tests
      correct: The patch fixes median() for even-length lists without breaking odd-length ones.
      scope: The patch changes only what the fix needs; no unrelated rewrites or reformatting.
      tests: The patch adds a test that fails on the old code and passes on the new.
    scale:                      # optional: levels instead of pass or fail
      levels: { 1: Missing or wrong., 3: Partly there, with a clear gap., 5: Fully met. }
      pass_at: 3
```

- **`focus: diff`.** The patch is `git diff` from the workspace as the fixture left it to the workspace when the agent stopped, honouring `.gitignore` and including the agent's own commits. The base is recorded as a tree through a private index, so the agent sees no extra commit, ref or staged file. The patch is taken before `command` graders run, so files a test writes stay out. Stored with the run's events, it is still there for `rejudge` and `pairwise` after the workspace is gone. Past 200,000 characters it is cut and the judge sees `[patch truncated]`. Only cases with a diff-focused judge compute it, and a fixture that leaves no usable git repo is a fixture error.
- **`checklist` or `criteria`.** A judge grader takes exactly one. `checklist` is one grade that fails if any item fails. `criteria` is a map of key to text, one grade per entry named `<grader>.<key>`. Grade names must be unique across a case's graders.
- **`scale`.** At least two integer levels, and `pass_at` must be one of them. The judge picks a level per item. A level off the scale is retried, and `null` (the evidence doesn't settle it) grades `n/a`. A grade passes at `pass_at` or above. Its score runs 0 to 1 from the lowest level to the highest, and a checklist scores the mean of its items. It fails if any item is below `pass_at`. The score is stored with the grade, and run scores and `compare` count it as partial credit.
- **`MZEVAL_CASE_DIR`.** Set for the fixture and the `command` graders, so a hidden test is a file next to `case.mzeval.yaml` rather than an inline string.

Keep task cases in their own tree, apart from routing suites, so `--tag` and cost estimates stay separate.

### Scorecard and pairwise

`scorecard` reads a stored run and shows each grade and criterion per group:

```sh
mzeval run tasks/ --harness none --harness examples/harnesses/my-rules
mzeval scorecard <run-id> --harness none --harness my-rules
```

Rows are grade names. An `--ablation` run gives the columns `without` and `with`, with graders that count only in the `with` arm left out. Multi-harness runs need two or more `--harness` names, baseline first, and exit 2 otherwise. One arm gives one column. In a cell, `0.80 (4/5)` is mean credit, then passes over the trials that graded. Each group after the first gets a delta against the baseline with a paired bootstrap 95% CI over cases.

`pairwise` asks the judge which of two groups did better, criterion by criterion:

```sh
mzeval pairwise <run-id> tasks/ --harness none --harness my-rules --judge openai:<model>
```

It needs exactly two groups (the arms of an `--ablation` run, or two harnesses) and the run's case paths. For each judge criterion it pairs the trials of a case by repeat and asks in both orders. A win needs both orders to agree. Anything else is a tie, and a pair where both orders picked the same position is counted as "flipped with the order", a sign of position bias. Identical evidence is a tie without a judge call, and a checklist's items vote. The output gives wins, losses and ties per criterion, a win rate (a tie counts half) with a bootstrap 95% CI over cases, why any case was skipped, and judge spend. Results are printed, not stored. Judge answers are cached in `.mzeval/judge-cache`. Evidence that needs files (`created_files`, `{file: ...}`) is skipped, because the workspace is gone.

## Commands

| Command                                                   | What it does                                                                       |
| --------------------------------------------------------- | ---------------------------------------------------------------------------------- |
| `lint PATHS`                                              | validate case files and harness folders, exit 1 if any is invalid                  |
| `plan PATHS [--driver] [--runs] [--ablation] [--harness]` | validate and estimate cost from stored runs, no agent starts                       |
| `run PATHS [--harness]`                                   | run and grade on one agent, once per harness                                       |
| `rejudge RUN PATHS [--judge]`                             | regrade a stored run's judge graders                                               |
| `compare RUN [BASELINE] [--harness A --harness B]`        | paired scores per case: a run's two arms or harnesses, or a run against a baseline |
| `scorecard RUN [--harness A --harness B ...]`             | per-criterion credit and passes per arm or harness, with deltas and CIs            |
| `pairwise RUN PATHS [--harness A --harness B] [--judge]`  | judge two arms or harnesses head to head per criterion, in both orders             |
| `report [--run ID] [--out FILE]`                          | static HTML report of a stored run plus the trend                                  |
| `push RUN`                                                | upload a stored run to `$MZEVAL_SERVER`, safe to resend                            |
| `schema [--harness]`                                      | print the case JSON Schema, or the harness manifest's                              |
| `harness import claude DEST`                              | make a harness from your Claude Code config                                        |
| `import claude-plugin-eval ROOTS`                         | convert `claude plugin eval` 1.1 cases                                             |

`run` takes `--runs`, `--model`, `--threshold`, `--driver`, `--executable`, `--judge`, `--ablation`, `--harness`, `--junit` and `--push`, plus:

- `--case GLOB` and `--tag TAG`, both repeatable, run only the matching cases. A selection that matches nothing exits 2 before any agent starts.
- `--jobs N` runs up to N trials side by side, each in its own temp HOME and workspace. They share your login and its rate limit. Output keeps the plan order.
- `--max-cost-usd X` caps agent and judge spend for the run. Once it is reached no trial starts, the run exits 2 and says how many trials it left out. Claude reports a trial's cost only at its end, so on Claude the cap stops new trials rather than cancelling the one running.

## Ablation, compare, plan

`--ablation` runs each case with and without its bundle, the plugin-level counterpart of a harness A/B run. A case with no bundle or no `arm: both` grader skips the without arm. Only the with arm counts toward the threshold.

```sh
mzeval plan cases/ --ablation          # cost estimate, nothing runs
mzeval run cases/ --ablation --runs 5
mzeval compare <run-id>                # with vs without, per case
mzeval compare <run-id> <baseline-id>  # this run against an earlier one
mzeval scorecard <run-id>              # per criterion: without, with, delta and CI
mzeval pairwise <run-id> cases/        # judge the two arms head to head
```

Comparisons are paired per case. One run per case gets an exact McNemar test. Several runs get a paired bootstrap over cases, resampling each case's runs too, so a one-case comparison still has an interval. Suite pass rate uses a Wilson 95% interval. `compare` gives one score per case. `scorecard` breaks it down by grade and criterion, and `pairwise` has the judge pick a winner per criterion. Both also take two harnesses of an A/B run (`--harness A --harness B`, see [Scorecard and pairwise](#scorecard-and-pairwise)).

## CI

```yaml
- uses: DoctorMozg/mozg-eval-pipelines@v0.3.0
  with:
    paths: evals
    driver: claude
    threshold: "1.0"
  env:
    ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
```

Inputs: `paths` (required, one per line), `driver`, `threshold`, `runs`, `model`, `judge`, `ablation`, `executable`, `push`, `junit-file` (default `mzeval-junit.xml`) and `artifact-name`. Outputs: `exit-code` and `junit-file`. The action writes the run output to the job summary, uploads the JUnit file as an artifact and exits with the run's code. The self-test in `.github/workflows/action.yml` replays a recorded run through the fake `claude`, seeds a regression and asserts the action fails.

`run --junit FILE` writes one testcase per case, so a JUnit reporter agrees with the exit code: `<error>` when a run errored or timed out, `<failure>` below the threshold, `<skipped>` with the reason. Exit codes: 0 every case meets the threshold, 1 a case doesn't, 2 a trial errored, the setup failed or the spend cap stopped the run, 130 interrupted.

Use API keys in CI. A `claude setup-token` token in `CLAUDE_CODE_OAUTH_TOKEN` works, but Anthropic's terms point automated use at API keys.

## Storage and push

Everything goes under `./.mzeval/` in the working directory: SQLite at `mzeval.db`, plus `events/` and `artifacts/` on disk. Override per store in `mzeval.toml` or with `MZEVAL_RESULTS`, `MZEVAL_EVENTS` and `MZEVAL_ARTIFACTS` (env wins):

```toml
[storage]
results = "sqlite:///data/mzeval.db"
events = "file:///data/events"
artifacts = "file:///data/artifacts"
```

Only `sqlite:` and `file://` are accepted so far.

`--push` and `mzeval push RUN` upload a stored run to `$MZEVAL_SERVER` with `$MZEVAL_TOKEN`. Every call is a `PUT` keyed by run, trial or artifact, or an events `POST` the server deduplicates by `(trial, seq)`, so a resend is safe. A failed push never changes the exit code, and the stored run keeps everything for a retry. The server side is phase B.

## Pipeline

```mermaid
flowchart LR
    D["drivers<br/>claude, codex, opencode, pi, agy"] --> E["canonical events<br/>events.jsonl"]
    E --> G["graders<br/>deterministic, then judge"]
    G --> S["stats<br/>Wilson, McNemar, bootstrap"]
    S --> R["SQLite and disk stores"]
    S --> O["exit code, JUnit, HTML report"]
```

Graders never see vendor JSON, only canonical events, and the workspace patch a diff-focused judge reads is stored as an event too. That is why a stored run can be regraded, re-judged or judged pairwise without running the agent again.

<p align="center"><img src="assets/gifs/pipeline.gif?v=2" alt="Pipeline: drivers feed events to graders and stats, then to stores, exit code, JUnit and report; rejudge regrades a stored run" width="100%"></p>

## Migrating from `claude plugin eval`

```sh
mzeval import claude-plugin-eval evals/ --out migrated/
mzeval lint migrated/
```

The importer reads 1.1 `case.yaml` files and writes `case.mzeval.yaml` next to them, or under `--out`. The originals stay. It also writes `migration-report.md` (or `--report PATH`) with the rules it applied and any grader that needs a manual look. `--force` overwrites existing v2 files. A key that 1.1 doesn't document, which `claude plugin eval` would ignore without a word, is an error with its file and line: that case isn't written and the command exits 1 after checking every case. A 1.1 `Skill` regex becomes `expect.skill`, and `Write`/`Edit` path checks become `file_changed`.

## Development

```sh
uv sync --frozen
uv run --frozen pre-commit run --all-files   # mdformat, ruff, mypy --strict
uv run --frozen pytest
node --test tests/npm/*.test.mjs              # npm launcher and package layout
```

The CI workflow has separate `lint`, `test` and `npm` jobs. The release workflow runs them, builds each PyApp binary and the wheel, and exercises the CLI with fixtures before publishing. A manual run builds and verifies the artifacts. Only a pushed tag matching the package version publishes: the GitHub release, PyPI and npm, all through trusted publishing with no stored tokens. `scripts/npm-packages.mjs` turns the binaries into the `mozg-eval` npm package and one `@doctormozg/mozg-eval-<platform>` package per binary.

Build and test a binary locally by substituting your target triple and the current package version.

```sh
scripts/build-pyapp.sh x86_64-unknown-linux-gnu
bash scripts/smoke-pyapp.sh dist/mzeval-0.3.0-x86_64-unknown-linux-gnu 0.3.0
```

## License

[Apache-2.0](LICENSE)
