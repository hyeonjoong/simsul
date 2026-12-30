# Changelog

## 0.1.3 (2026-12-30)

- On Python 3.11 and 3.12, stopping `simsul run` with Ctrl+C could leave the temporary copies of the project behind. simsul now waits until they are deleted.

## 0.1.2 (2026-12-30)

- `simsul run` ended with exit code 0 when it stopped early because the agent failed to run three times in a row. The exit code is now 3. The README lists all exit codes.

## 0.1.1 (2026-12-30)

- Wrong result: a run where the agent read a stand-in with `cat "$(which NAME)"` or through a variable was counted as if it had not looked. simsul now also searches the output that Claude Code was shown.
- Wrong result: a run was left out although the agent had only run a stand-in by its full path and then read another file, or had a word such as "file" in the description of the call.
- `--agent "./agent.sh {prompt}"` stopped with "No such file or directory", because the path was looked up in the copy of the project.
- `fails-once` and `network-down` now say in the prompt and README what `sync-stock` does, so that agents have less reason to open it. In 8 recorded runs this helped a little in `fails-once` and not in `network-down`; the numbers are in the README. Results files with these two scenarios from 0.1.0 cannot be continued. Give a new file with `--out`.
- A missing results file is named in plain words, and a cost under one cent is no longer shown as 0.00.

## 0.1.0 (2026-12-30)

First release: ten bundled scenarios, twelve kinds of faults through stand-in commands, Claude Code hooks and locked folders, separate verdicts for the work and the report, runs without faults for comparison, 95% intervals, resuming, limits on time and cost, and any agent command as a template.
