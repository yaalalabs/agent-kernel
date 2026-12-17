---
name: ak-dev-code-quality
description: >
  Code quality standards, formatting, Python style rules (classes over script-style
  functions, configuration-field rules), commit conventions, and PR workflow for
  Open Agent Kernel development. Use this skill when making contributions, formatting
  code, writing commit messages, or preparing pull requests.
license: Apache-2.0
metadata:
  author: yaalalabs
  category: developer
---

# Code Quality & Contribution Conventions

## Code Formatting

Open Agent Kernel (OAK) uses `black` for formatting, `isort` for import sorting, and `ruff` for the typing rules only
(pyupgrade `UP006`/`UP007`/`UP035`/`UP045`; see Type annotations below).
`benchmark/` is the exception: it is a separate project formatted and linted by `ruff format` + `ruff check`
with its own `benchmark/pyproject.toml` (`make lint-benchmark`).

### Auto-format

```bash
# Format ak-py source and tests
make lint

# Format examples and benchmark/ too
make lint-all
```

### Check only (CI mode, no changes)

```bash
make lint-check             # ak-py only
make lint-benchmark-check   # benchmark/ only (ruff check + ruff format)
make lint-check-all         # ak-py + examples + benchmark/
make lock-bounds-check      # every uv.lock against the bounds ak-py/pyproject.toml declares (a report, not a gate)
python scripts/legacy_references.py  # old OAK locations (docs host, GitHub org, chart registry, Terraform namespace)
```

`scripts/legacy_references.py` runs in CI after `make lint-check-all` and fails on any tracked file that still
points at a location OAK left in #1031. Use the current ones listed in `AGENTS.md`, "Where OAK lives".

`lock-bounds-check` runs `.github/scripts/dependency_caps.py bounds`: an example resolves `agentkernel`
from PyPI, whose metadata is the last release, so a bound added to `ak-py/pyproject.toml` is invisible to the
example's `uv lock`, and only an install that pairs the exported lock with the branch wheel notices (the chart
smoke, `examples/k8s/openai-queue-mode/deploy/package.sh`, for `agentkernel`'s base dependencies). A drift it
reports is pulled back with `uv lock --upgrade-package "<package><requirement>"` in that example's folder, unless
the release itself requires otherwise (a floor raised past what the release allows), which only the next release
settles. It is not part of `lint-check-all` for that reason; the dependency update workflow pulls the locks back
on every lock check.

### Auto-format a remote branch (CI)

To apply formatting on a remote branch without running the tools locally, trigger the
**Lint and Commit** GitHub Actions workflow (`.github/workflows/lint-fix.yml`) manually from the
Actions tab (`workflow_dispatch`). It takes two inputs:

- **`lint_target`**: which Makefile target to run — `lint`, `lint-examples`, or `lint-all`
  (default).
- **`branch`**: the branch to format and commit the changes to.

The workflow runs the selected target and pushes a `chore:` commit with any formatting changes
back to the chosen branch. Protected branches (currently `develop`) are rejected before any
changes are made.

### Configuration

In `ak-py/pyproject.toml`:

```toml
[tool.black]
line-length = 150
target-version = ["py312"]

[tool.isort]
profile = "black"
line_length = 150

[tool.ruff.lint]
select = ["UP006", "UP007", "UP035", "UP045"]
```

Examples have no ruff config of their own: the root `Makefile` runs `uvx ruff` over `examples/` in
`--isolated` mode with the same rules (`RUFF_VERSION`/`RUFF_RULES`), so keep those in sync with `ak-py`.

In example projects, line length is 120:

```toml
[tool.black]
line-length = 120
target-version = ["py312"]
```

### Type Checking

```bash
cd ak-py
uv run mypy src/
```

Configuration:
```toml
[tool.mypy]
python_version = "3.12"
warn_return_any = true
warn_unused_configs = true
disallow_untyped_defs = true
disallow_incomplete_defs = true
```

## Commit Convention

Use **Conventional Commits** format:

```
<type>: <short description>
```

### Types

| Type | When to Use |
|------|------------|
| `feat:` | New feature or capability |
| `fix:` | Bug fix |
| `docs:` | Documentation changes only |
| `chore:` | Maintenance, dependencies, config |
| `refactor:` | Code restructuring without behavior change |
| `test:` | Adding or modifying tests |
| `style:` | Formatting-only changes |
| `ci:` | CI configuration and workflow changes |
| `build:` | Build system, packaging, dependency changes |
| `perf:` | Performance improvements |

An optional scope narrows the type: `type(scope): description`, for example `fix(ws): reconnect gateway after broker restart` or `chore(auto): sync skills/docs`.

### Examples

```
feat: add telegram messaging integration
fix: handle empty session in Redis store
docs: update deployment guide for Azure containerized
chore: bump openai-agents dependency to 0.6.5
refactor: extract common guardrail logic to base class
test: add unit tests for CosmosDB session store
```

### Rules

- Use lowercase for commit type and description
- Keep the description under 72 characters
- Use imperative mood ("add feature" not "added feature")
- No period at the end
- Reference the issue number: `feat: add telegram integration (#123)`. A PR opened by automation may have none
- PR titles follow the same format. `.github/workflows/pr-title-check.yaml` fails the PR otherwise, and because `develop` is squash-merge only the title becomes the commit subject

## Pull Request Process

Use `ak-dev-raise-pr` to raise a PR. It merges `develop`, verifies the issue's definition of done, and fills the PR template by the rules below. Every PR needs an issue, except one opened by automation (`ak-dev-sdlc`, *Issue Gate*).

### Base Branch

Branch from and target `develop`, not `main` — CI (`.github/workflows/code-quality.yml`) runs on pull requests against `develop`, and `origin/HEAD` points there.

### Before Submitting

1. **Run tests**: `cd ak-py && uv run pytest`
2. **Run linting**: `make lint-check-all`
<!-- 3. **Run type checks**: `cd ak-py && uv run mypy src/` Enable after all mypy checks are passing -->
4. **Ensure no regressions** — all existing tests must pass

### PR Guidelines

- **One feature/fix per PR** — keep PRs focused
- **Include tests** — new features must have tests
- **Update docs** — if the change affects user-facing behavior
- **Add a changelog fragment**: a change users of OAK would notice adds `changelog.d/<issue>.<type>.md` (types `breaking`, `added`, `changed`, `deprecated`, `removed`, `fixed`, `security`), written for users in one to three sentences; never edit `CHANGELOG.md`. `.github/workflows/changelog-check.yaml` fails `feat`/`fix`/`perf`/`refactor`/`build`/`chore` PRs without one and `!` titles without a `breaking` one; a maintainer's `no-changelog` label skips it. Use `ak-dev-sync-changelog-from-branch` to write it; the rules are in CONTRIBUTING.md, "Changelog entries"
- **Add examples** — for new features, add or update examples
- **Conventional title**: `type: description` or `type(scope): description` using one of the commit types above; the PR Title Check workflow blocks anything else
- **Fill in the PR template**: description, type of change, the definition of done with evidence, deviations, testing done

### Review Workflow

- **Copilot review is on request**: a maintainer adds the `Request Copilot` label to a PR and `.github/workflows/copilot-review-request.yaml` requests a Copilot code review. Nothing is requested automatically, since each review is billed to the `COPILOT_REVIEW_PAT` owner's license. Remove and re-add the label to request another review after new commits. Contributors cannot apply labels; ask a maintainer for one.
- **`Reviewed` label**: maintainers add `Reviewed` once they have gone through a PR. `.github/workflows/reviewed-label-reset.yaml` removes it on every new push so the PR reappears in `is:pr is:open -label:Reviewed`. Contributors should not touch the label.

### PR Types

- **Core changes**: Modifications to `ak-py/src/agentkernel/core/`
- **Integration additions**: New messaging platforms, framework adapters
- **Documentation**: Updates to `docs/`, README files
- **Testing**: New or improved tests
- **Community support**: Bug reports, feature suggestions

## Version Management

### Version Bumping

Handled by publish.yaml workflow. This updates:

This updates:
- `ak-py/pyproject.toml` version field
- Terraform module versions
- Example dependency versions
- `CHANGELOG.md`: before anything is built, `scripts/changelog_fragments.py` validates the pending `changelog.d/` fragments and, while a `breaking` fragment is pending, refuses a version that does not raise the minor version over the last release in `CHANGELOG.md`; a stable production release then compiles the fragments into a new version section with towncrier (`towncrier.toml`), deletes them in the version bump commit, and uses the section as the GitHub release body. Pre-releases only draft it and keep the fragments.

### Version Locations

The version appears in:
- `ak-py/pyproject.toml` → `version = "x.y.z"`
- Terraform modules `version` fields in examples
- `agentkernel` dependency version constraints in example `pyproject.toml` files

## Development Setup

### Prerequisites

- Python 3.12–3.13.x
- `uv` package manager
- Git
- Make

### Setup

```bash
git clone https://github.com/open-agent-kernel/agent-kernel.git
cd agent-kernel
make dev-setup                # Installs pyenv, Python 3.12, uv, then syncs ak-py venv
# or directly: ./scripts/dev-setup.sh
```

Alternatively, set things up manually:

```bash
cd agent-kernel/ak-py
./build.sh                    # Creates venv, installs deps
```

### Running Examples

```bash
cd examples/cli/openai
./build.sh
uv run demo.py
```

### Running Tests

```bash
cd examples/cli/openai
./build.sh
uv run pytest -s
```

## File Organization Conventions

- **Source**: `ak-py/src/agentkernel/` — all package source code
- **Tests**: `ak-py/tests/` — unit tests
- **Examples**: `examples/<mode>/<framework>/` — self-contained demo projects
- **Docs**: `docs/docs/` — Docusaurus documentation
- **Scripts**: `scripts/` — CI/CD and maintenance scripts
- **Terraform**: `ak-deployment/` — Terraform modules

## Python Style Guidelines

- Python 3.12+ features are encouraged (`match` statements, `type` aliases)
- Use type hints for all function signatures, in the modern style (see Type annotations below)
- Use `logging.getLogger("ak.<module>")` for logger names
- Use async/await for all I/O operations
- Prefer `BaseModel` (Pydantic) for data models
- Use `ABC` and `@abstractmethod` for interfaces
- Keep line length under 150 characters (120 for examples)

### Type annotations

`ak-py/src`, `ak-py/tests` and `examples/` use PEP 585/604 annotations (`typing.List`, `typing.Callable` and the other generic aliases are deprecated since Python 3.9; `Optional`/`Union` are only superseded). Write new code and doc snippets the same way:

- Built-in generics: `list[str]`, `dict[str, Any]`, `tuple[int, ...]`, `type[Agent]`, `collections.deque`. Never `typing.List`/`Dict`/`Tuple`/`Type`/`Deque`.
- Unions: `str | None` and `A | B`, never `Optional`/`Union`. Quote a forward reference as a whole (`"rtc.Room | None"`), never `"rtc.Room" | None`, which raises `TypeError` wherever the annotation is evaluated.
- Abstract types come from `collections.abc`: `Callable`, `Mapping`, `Iterable`, `Iterator`, `Sequence`, `Generator`, `AsyncGenerator`, `AsyncIterator`, `Awaitable`, `Coroutine`.
- `typing` is still the home of `Any`, `ClassVar`, `Literal`, `Annotated`, `TYPE_CHECKING`, `Self`, `TypedDict`, `TypeVar` and `cast`.
- Type aliases use the `type` statement: `type AgentReply = AgentReplyText | AgentReplyImage | AgentReplyAny`.

`make lint-check` / `make lint-check-all` enforce these rules with ruff, and `make lint` / `make lint-all` rewrite the annotations. Ruff can't safely delete the `from typing import ...` names it leaves unused, so the check keeps failing on them (`UP035`) until you remove them by hand.

### Classes, not script-style functions

Feature logic is written as classes, not as procedural module-level functions. This is a house rule for maintainability (see the House Patterns section of `ak-dev-architecture`), not a stylistic preference:

- A new component is an ABC plus concrete subclasses, a `*Factory` for selection, an orchestrating class (`*Manager`, `*Handler`, `*Runner`, `*Consumer`) for control flow, and Pydantic models for data. State lives on instances, never on module globals.
- Do not write a chain of top-level functions that thread state through arguments, or a `main()`-style function that wires a feature together. Wrap it in a class with a `run()`/`create()`/`execute()` method so callers can subclass, compose, and mock it.
- Module-level functions are reserved for small, stateless, genuinely shared utilities that belong to no single class (`resolve_dotted`, `require_extra`), and for the plain Python tool functions that framework tool builders bind. A helper that only makes sense next to one class is a method of that class (`@staticmethod`/`@classmethod` when it needs no instance).
- When two classes start sharing logic, lift it into a base class or a shared component rather than copying it or extracting a loose function.

### Configuration fields

- New knobs go through `AKConfig` (`ak-py/src/agentkernel/core/config/`, one module per section); never read `os.environ` or module constants for behavior a user should control.
- Reuse an existing config model before defining a new one (`_QueuesConfig`, `_ResponseStoreConfig`, the `_RedisConfig`/`_DynamoDBConfig`/... connection models); subclass to change defaults only. Do not add an `enabled` flag or duplicate `type` selector when the presence of already-configured components can enable the feature.
- Every field has a real `description` (they become user docs) and a default that keeps existing YAML and `AK_*` env vars valid. A field nothing reads is a defect, not future-proofing.

## Logging

### Logger Hierarchy

- **OAK Logger** (`"ak"`): Parent logger for all OAK components
  - Child loggers like `"ak.api"`, `"ak.runtime"`, etc. inherit from this
  - Propagation is disabled at the OAK level to prevent logs from bubbling to the root
  - Use `logging.getLogger("ak.<module>")` for OAK components

### Log Levels

The following log levels are supported (in order of verbosity):

- **TRACE** (`agentkernel.core.TRACE`, value 5): one line per request-path stage (`TraceStage`), for benchmarking
- **DEBUG**: Detailed information for diagnosing problems
- **INFO**: General information about program execution
- **WARNING**: Something unexpected happened
- **ERROR**: Due to a more serious problem, the software has not been able to perform some function
- **CRITICAL**: A serious error, indicating that the program itself may be unable to continue running

A trace point is one `%`-style call, nothing else: `self._log.log(TRACE, "[%s] request_id=%s", TraceStage.AGENT_DONE, request_id)`.
Only trace lines carry a `[STAGE]` tag; `TraceLine.parse` (`core/logger.py`) reads them back, so the call shape and the parser change together.
An optional message goes before the id, never after: `"[%s] message=\"%s\" request_id=%s"`. A client can supply the request id, so it is always the last field and parses to end of line.
