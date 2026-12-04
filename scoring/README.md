# scoring/

Scripts and results for scoring each run's final app. Two scorers, kept apart because they are
not the same measurement:

| Folder | Made by | What it measures | Runs |
| --- | --- | --- | --- |
| `grades-with-m2-rules/` | `grade.sh` (fresh `m3-task:base` container) | the 49 probes **and** the milestone 2 rule suite (`m2-workbench-server/spec/m2`, not in this repo) | the seven Nov 29 runs (`baseline-*`, `vil-*`, `pilot-vil-1`) |
| `grades-probes-all-runs/` | `grade_local.sh` (same steps, no Docker) | the 49 probes only | all ten runs of the five settings, so they share one scorer |

`report.md` uses `grades-probes-all-runs/` to compare settings and `grades-with-m2-rules/` for the milestone 2 rule counts
of the Nov 29 runs. On those runs the two scorers agree on the probes for three of four (8, 41,
34); Baseline 1 is 20 in `grades-with-m2-rules/` and 16 in `grades-probes-all-runs/` (its IRC gateway did not start there).

Labels: `vil-3` and `vil-4` in `grades-with-m2-rules/` are the Improvement 2 runs called `imp2-1` and `imp2-2` in
`grades-probes-all-runs/`; the job folder of every label is in the table in `report.md`.

Other files: `set_setting.sh` switches the three improvements for a setting; `analyze.py` and
`usage.py` read a run's job folder (steps, cost, gates; how the run used `mem` and `ckpt`).
