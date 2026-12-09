# Token Use

Rules that keep a run small, read from the stage skills. Whatever a run reads early is paid for again on every later call of that run.

1. **A reference file of a skill is read only when the skill says so.** `ak-dev-architecture` and `ak-dev-testing-conventions` keep their long parts in reference files, about 75,000 and 36,000 tokens. Each `SKILL.md` says which file to read for which change. The catalogue of test files is searched, never read whole.
2. **GitHub output is filtered where it is fetched.** A `gh` call names the fields it needs with `--json` or `--jq`. Unfiltered API output is not read: one inline review comment has about 3,000 tokens of it.
3. **The diff of a PR starts at the merge base. A diff between two commits of its branch is limited to the files of the PR**, and a hunk that the base branch made in one of them is skipped: the diff otherwise includes what a merge of the base branch brought in.
4. **An added file is read once**, in full. Its diff is the same text again.
5. **Independent read commands go into one call.**
6. **What the run already holds is not fetched again** (a file, an issue body, a command output), unless a step says to.
