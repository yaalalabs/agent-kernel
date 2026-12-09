# Token Use

Rules that keep a run small, read from the stage skills. Whatever a run reads early is paid for again on every later call of that run.

1. **A long skill is read by section, as a file.** Starting it as a skill loads all of it: `ak-dev-architecture` has about 80,000 tokens and `ak-dev-testing-conventions` about 40,000. List the sections with `grep -n '^## ' .agents/skills/<skill>/SKILL.md` and read them by line range:
   - `ak-dev-architecture`: always `Design Principles`, `House Patterns for New Features` and `Core Abstractions`. `Directory Structure` when the change adds a file that is not a test. Any other section only when its heading names a changed file, a folder that holds one, or the subject of the change.
   - `ak-dev-testing-conventions`: every section except `Test File Organization`, a catalogue. Of that one, read only the lines that `grep -n '<folder>' .agents/skills/ak-dev-testing-conventions/SKILL.md` prints for each folder the change touches (`sandbox`).
2. **GitHub output is filtered where it is fetched.** A `gh` call names the fields it needs with `--json` or `--jq`. Unfiltered API output is not read: one inline review comment has about 3,000 tokens of it.
3. **The diff of a PR starts at the merge base. A diff between two commits of its branch is limited to the files of the PR**: it otherwise includes everything a merge of the base branch brought in.
4. **An added file is read once**, in full. Its diff is the same text again.
5. **Independent read commands go into one call.**
6. **What the run already holds is not fetched again** (a file, an issue body, a command output), unless a step says to.
