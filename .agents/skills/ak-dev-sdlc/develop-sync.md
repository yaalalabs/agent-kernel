# Develop Sync

The shared procedure for merging `develop` into a working branch, read from `ak-dev-sdlc`, *Develop Sync*. Follow the rules in order.

1. Commands, in order:

   ```bash
   git fetch origin develop
   git rev-list --count HEAD..origin/develop    # 0: report the one line "Develop sync: up to date", go to rule 5
   git status --porcelain                       # any output: stop, State: blocked, list the files
   OLD_BASE=$(git merge-base HEAD origin/develop)
   git merge origin/develop                     # interactive session: ask first, it makes a merge commit
   git diff --name-only "$OLD_BASE" origin/develop    # the incoming files
   git diff --name-only origin/develop HEAD           # the files the branch changed
   ```

2. Resolve a merge conflict when both sides' intent is clear. Otherwise run `git merge --abort`, report the conflicting files, and stop with `State: blocked`.
3. The impact set is the incoming files that are also (a) cited or planned in `design.md`, `spec.md` or `plan.md`, or (b) changed by the branch; plus (c) files added on `develop` in a directory whose contents the spec set lists (`git diff --name-only --diff-filter=A "$OLD_BASE" origin/develop -- <that directory>`).
4. Re-read each file in the impact set and class it:

   | Class | Meaning | Action |
   |---|---|---|
   | citation | only line numbers moved | fix the citation |
   | implementation | a name, path, signature or default changed | update `spec.md`, `plan.md` or code; list it in the report |
   | design | an `R`, `T`, `DD` or `D` no longer holds, or `develop` already delivers it | update `design.md` and set `Status: In review`; a change to an issue item (`R`, `T` or `D`) is written there as an open question and is not made. Report it. Stop with `State: waiting-for-human` when review stops are on, and with `State: blocked` whenever an issue item is affected |

5. Before a PR, also run `cd ak-py && uv run pytest tests/<pkg>` for each `ak-py/src/agentkernel/<pkg>/` the branch changed, and `make lint-check-all` when the branch changes `ak-py/` or `examples/`. A branch that changes neither runs neither.
6. The report goes into the stage report and, before a PR, into the PR description. After a merge it has the first four lines below, where `Files hit` is the impact set. Before a PR the `Checks` line follows, also after the one-line report of rule 1:

   ```text
   Develop sync: <old base>..<new origin/develop>, <n> commits
   Files hit: <paths, or none>
   Edits: <document or code path: what changed; or none>
   Needs a decision: <items, or none>
   Checks: <each command of rule 5 and its result, or none needed>
   ```

   A run that stops says why and lists the files instead.
