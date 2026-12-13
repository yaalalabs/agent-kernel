# Develop Sync

The procedure for merging `develop` into a working branch, read from `ak-dev-sdlc`, *Develop Sync*.

1. Commands, in order:

   ```bash
   git fetch origin develop
   git rev-list --count HEAD..origin/develop    # 0: report the one line "Develop sync: up to date", go to rule 5
   git status --porcelain                       # any output: stop, State: blocked, list the files
   OLD_BASE=$(git merge-base HEAD origin/develop)
   git diff --name-only "$OLD_BASE" origin/develop    # the incoming files
   git diff --name-only "$OLD_BASE" HEAD              # the files the branch changed
   ```

2. Build the impact set (rule 3) and class each file in it (rule 4) before merging, reading the incoming version with `git show origin/develop:<path>`. Then run `git merge origin/develop -m "Merge develop into <branch> (impact: <paths, or none>)"` and make the edits of rule 4. In an interactive session, ask first: the merge makes a commit. Resolve a merge conflict when both sides' intent is clear. Otherwise run `git merge --abort`, report the conflicting files, and stop with `State: blocked`.
3. The impact set is the incoming files that are also (a) cited or planned in `design.md`, `spec.md` or `plan.md`, or (b) changed by the branch; plus (c) files added on `develop` in a directory whose contents the spec set lists (`git diff --name-only --diff-filter=A "$OLD_BASE" origin/develop -- <that directory>`).
4. The classes. A file that fits no class needs no action:

   | Class | Meaning | Action |
   |---|---|---|
   | citation | only line numbers moved | fix the citation |
   | implementation | a name, path, signature or default changed | update `spec.md`, `plan.md` or code; list it in the report |
   | design | an `R`, `T`, `DD` or `D` no longer holds, or `develop` already delivers it | update `design.md` and set `Status: In review`; a change to an issue item (`R`, `T` or `D`) is written there as an open question (on the short path, in the issue) and is not made. After every file's action, commit the edits and stop with `State: waiting-for-human` when review stops are on, and with `State: blocked` and `Next: ak-dev-write-spec` (`ak-dev-create-issue` on the short path) whenever an issue item is affected: that skill applies the requester's answer |

5. Before a PR, also run the full suite (`cd ak-py && uv run pytest`) when the branch changes a file under `ak-py/` that is not Markdown, and `make lint-check-all` when it changes such a file under `ak-py/` or `examples/`.
6. The report goes into the stage report and, before a PR, the PR description. After a merge it has the first four lines, where `Files hit` is the impact set. Before a PR the `Checks` line follows, also after the one-line report of rule 1:

   ```text
   Develop sync: <old base>..<new origin/develop>, <n> commits
   Files hit: <paths, or none>
   Edits: <document or code path: what changed; or none>
   Needs a decision: <items, or none>
   Checks: <each command of rule 5 and its result, or none needed>
   ```

   A run that stops says why and lists the files instead.
