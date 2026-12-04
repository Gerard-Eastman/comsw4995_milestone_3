# Milestone 3 report

- Name(s): Gerard Eastman IV, Genrui Zhang
- UNI(s): gle2107, gz2430

## 1. Implementation

### Improvement 1: requirement-ledger memory

- **What it is:** A checklist memory built into the agent code. It lives in
  `mini-swe-agent/src/minisweagent/memory/` and is switched by `agent.enable_memory` in the Luna yaml.
  When the agent starts, the harness splits the task text from `## Overview` to the end into 76
  numbered requirements (one per bullet of the API contract, plus the Overview paragraphs) and keeps
  them in a ledger file in `/tmp/memory`, outside `/app`. Two parts:
  1. **The `mem` command.** `mem show` prints the full text of the open requirements (`mem show 12-18`
     or `mem show Channels` for some of them), `mem done 12-18` and `mem skip 40` mark them, `mem todo 13`
     reopens one, and `mem note "..."` keeps a short note.
  2. **A `<memory>` block after every command.** It shows how many requirements are done, skipped and
     open, which sections are still open, the agent's last 8 notes, and two facts the harness checks
     in `/app`'s code by itself: how many open items name an endpoint that does not appear anywhere in
     the code yet, and which items the agent marked done although their endpoint is not in the code.
     Every 15 commands the block lists every open requirement.

  The prompt describes the ledger and asks the agent to work through the open sections and to run
  `mem show` before it submits. Memory never refuses anything; it only keeps the task in view.
- **Why/how it is new:** In milestones 1 and 2 the only thing that told the agent what to build was the
  spec text in `/spec`, read once at the start. Nothing kept track of which requirements were done,
  and the agent had no place to write down what it learned. Improvement 2's analysis below shows the
  cost: the agent fixes exactly what a check names and little else, so its apps pass 37 of 49 probes
  but only about 27 of 219 milestone 2 rules. The ledger is a working memory of the whole contract
  that persists through the run, is updated by the agent, and is cross-checked against the code by
  the harness. It works with an empty `/spec` and contains no app code.


### Improvement 2: verification in the loop

- **What it is:** Verification that the harness runs by itself, built into the agent code. It lives in
  `mini-swe-agent/src/minisweagent/verify/` and is hooked into the agent in `agents/default.py`
  (the agent's environment is wrapped, so every command passes through it). It is switched by
  `agent.verify_mode` in the Luna yaml (`"off"`, `"observe"`, `"enforce"`), and the same yaml tells
  the agent about it in the prompt. The agent gets no new command. The harness does four things:
  1. **Submit gate.** When the agent submits, the harness stops the cluster, moves aside everything
     the graded copy of `/app` does not contain (`data`, `venv`, `*.rdb`, as listed in `task.toml`),
     runs `/app/start.sh` on that clean state, and tests the API contract with 49 probes, including
     the SIGKILL of node 1 and of Redis. It also checks `requirements.txt` against what the code
     imports. If anything fails, the submit is refused and the agent sees up to 8 `FAIL` lines
     (request, expected, actual). Then the agent's data is put back and the cluster restarted.
  2. **Regression alarm.** After the agent restarts its cluster, the harness re-runs 16 core probes
     and reports only probes that passed before and fail now. This is one part of the gate's
     harness, not an improvement of its own, and unlike the milestone 2 regression suite the agent
     never runs it: the harness decides when.
  3. **One audit.** When 65% of the time or cost is used and the agent has not submitted yet, the
     harness runs the non-destructive probes once on the running cluster.
  4. **Status line.** Every observation ends with the time and cost used so far.

  Limits that keep it from looping: two refusals are always allowed, more (up to five) only while
  the number of passing probes grows; a refusal needs 6 minutes and $0.45 left; any internal error
  accepts the submit. A failure counts only if it repeats on a second run of that probe. The probe
  code is read once at start-up and lives outside `/app`, so the agent cannot edit its own judge.
  The probes are client-side tests that assert only values written in `instruction.md`; they
  contain no app code.

- **Why/how it is new:** In milestone 2 the agent ran our checks 12 to 108 times per run and still
  submitted with failures in 5 of 22 runs, broke rules that had passed earlier without noticing
  (Run 4-1: 30 rules), and tested only on its old database (Run 3-2). Milestone 2 checks were
  scripts in `/spec` that the agent could choose to run inside its 30-second shell. Here the checks
  are control flow in the harness that the agent cannot skip: the harness decides when to test,
  tests a clean copy of `/app` in a run that may take longer than 30 seconds, shows only failures
  or regressions, and can refuse a submit. It also works with an empty `/spec`. The idea of
  observing before enforcing, of a gate that lets a change through after repeated blocks, and of
  keeping the judge out of reach of the change comes from Anthropic's post "How the Claude Code
  team thinks about verification".

**Storage sentence (added Dec 4).** When the gate is on, the prompt also has a two-line
"Storage" section that tells the agent not to share one SQLite file between the three nodes.
Section 3, "The final setting", gives the reason and the runs.

### Improvement 3: checkpoints with rollback

- **What it is:** Versioning of the agent's code, built into the agent code. It lives in
  `mini-swe-agent/src/minisweagent/checkpoint/` and is switched by `agent.enable_checkpoints`.
  1. **Automatic checkpoints.** After every command, if `/app`'s source files changed (code, scripts,
     HTML/JS/CSS, `requirements.txt`), the harness copies them to `/tmp/checkpoints/N` and says so in a
     one-line `<checkpoint>` block naming the changed files. Data directories, databases, logs and JSON
     files are never copied or touched, because agents keep their data there (one Improvement 2 run
     stored its whole database in `/app/state.json`).
  2. **The `ckpt` command.** `ckpt list`, `ckpt diff N [--stat] [FILE]` (what changed since checkpoint
     N), `ckpt restore N` (the current code is saved first, so a restore can be undone) and
     `ckpt save "label"`.
  3. **With Improvement 2 on**, every harness check is recorded on the checkpoint of the code it
     tested. A check that passes fewer probes than an earlier one adds a hint naming the better
     checkpoint and the `ckpt diff` / `ckpt restore` commands. When a submit is accepted and its check
     passed fewer probes than the best earlier check, the harness restores the best checked code as the
     final `/app`.
- **Why/how it is new:** Before, every edit was final: the agent could only go back by retyping old
  code from its context. In Improvement 2 run 2 the gate went from 44 passing probes to 33 because the
  last fix made requests slow, and the gate accepted that worse version. Keeping the best checked
  version is the same idea as early stopping, where the model with the best validation score is kept
  rather than the last one; the code checkpoints follow coding tools such as Claude Code's
  checkpoints and rewind. No milestone 1 or 2 setup had versioning or compared versions by a score.

## 2. Experiments

All runs of the five settings use an empty `/spec`. "Probes" is the number of the 49 harness
probes that pass on the final `/app` in a fresh container. "M2 rules" is our milestone 2 check
suite (about 219 rules for components A to E), which the agent never sees in these runs. Both are computed after the run by
`scoring/grade.sh`; the per-run results are in `scoring/grades-with-m2-rules/`, and every number in
this report comes from there.

As a cross-check, `scoring/grade_local.sh` runs the probe half of `grade.sh` without Docker (fresh
copy of `/app` without `data/`, a fresh Python 3.12 venv, `pip install -r requirements.txt`,
`start.sh`, wait for three healthy nodes, the gate probes with the 90 s deadline, failures re-run
once) on one machine for every run; its results are in `scoring/grades-probes-all-runs/`. It gives
the same probe count as `grade.sh` for 8 of the 10 runs, 16 instead of 20 for Baseline 1 (its IRC
gateway did not start there) and 20 instead of 18 for Improvement 1 run 2. No conclusion below
changes with either scorer. `scoring/README.md` explains the two folders and their labels.

`milestone-3-specs/` was empty (only `.gitkeep`) in every setting of the comparison: all three
improvements live in `mini-swe-agent/` and the prompts yaml, so every run's `/spec` was empty, as
the baseline requires. The submitted folder adds one file, a one-line `README.md` ("There is no
spec for this run: work from instruction.md alone."), because the submission list asks for one.
It gives the agent the same instruction as an empty `/spec`: `instruction.md` says to work from
itself alone when `/spec` is empty. `spec-copies/<label>/` keeps each run's `/spec`, with
these labels: `baseline-1`, `baseline-2`; `vil-3`, `vil-4` (Improvement 2 only); `imp1-1`,
`imp1-2`; `imp3-1`, `imp3-2`; `all-1`, `all-2`; `practice-*` for the three practice runs; and
`m2all-1`, `m2all-2` for the extra setting below, the only runs with a non-empty `/spec`.

All settings run the same code; only the three switches differ (`scoring/set_setting.sh`). With a
switch off, that improvement's code does not run and its prompt section is not shown, so the
Baseline and Improvement 2 runs stay valid after Improvements 1 and 3 were added. Baseline and
Improvement 2 ran on Genrui's machine on Nov 29; Improvement 1, Improvement 3 and All improvements
ran on Gerard's Mac (Colima, 4 CPUs, 12 GB) on Dec 2 and 3, and the extra setting on Dec 3. Both of
us ran two trials at a time.

| Setting | Repeat | Job folder | Check results | Cost | Ran checks (times) | Submitted with failures? | Problems |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Baseline | 1 | `2026-11-29__22-00-16` | probes 20/49, M2 rules 7/220 | $0.13 | 0 (no checks given) | yes: 24 probes failing | submitted after 25 steps, 5 minutes |
| Baseline | 2 | `2026-11-29__22-06-10` | probes 8/49, M2 rules 15/218 | $0.12 | 0 (no checks given) | yes: `GET /` fails and 40 probes cannot run | submitted after 23 steps |
| Improvement 1 only | 1 | `2026-12-03__00-16-56` | probes 8/49, M2 rules 17/219 | $0.37 | 0 harness checks; `mem` 0 times | yes: 41 probes cannot run | node 8000 stops answering after the first workspace is created; 21 requirements name a route that is not in the code |
| Improvement 1 only | 2 | `2026-12-03__00-20-48` | probes 18/49, M2 rules 9/219 | $0.40 | 0 harness checks; `mem show` once | yes: 25 failing, 6 cannot run | no Redis running, a killed node is not restarted |
| Improvement 2 only | 1 | `2026-11-29__23-11-32` | probes 41/49, M2 rules 22/219 | $0.91 | harness: 6 gates, 10 re-tests | yes: 8 failing, after 5 refusals | no IRC registration, no Redis respawn |
| Improvement 2 only | 2 | `2026-11-29__23-12-12` | probes 34/49, M2 rules 32/219 | $1.27 | harness: 5 gates, 16 re-tests | yes: 7 failing, after 4 refusals | the last fix broke 11 probes that passed in the gate before |
| Improvement 3 only | 1 | `2026-12-03__00-48-52` | probes 8/49, M2 rules 6/220 | $0.07 | 0 harness checks; 5 checkpoints, `ckpt` 0 times | yes: 41 probes cannot run | submitted after 14 steps, 2.4 minutes; node 8000 stops answering after the first workspace is created |
| Improvement 3 only | 2 | `2026-12-03__00-50-13` | probes 25/49, M2 rules 9/219 | $0.40 | 0 harness checks; 23 checkpoints, `ckpt` 0 times | yes: 24 failing | submitted after 46 steps, 7 minutes |
| All improvements | 1 | `2026-12-02__23-25-48` | probes 47/49, M2 rules 34/218 | $2.26 | harness: 5 gates, 32 re-tests; `mem show` twice; 56 checkpoints | yes: 2 failing (reactions, read state), after 4 refusals; the fifth submit came with under 6 minutes left, so it was accepted | used 45 of the 50 minutes |
| All improvements | 2 | `2026-12-02__23-26-54` | probes 43/49, M2 rules 37/218 | $0.57 | harness: 6 gates, 13 re-tests; `mem` 0 times; 17 checkpoints | yes: 6 failing, after 5 refusals (the cap) | stopped after 26 minutes with $2.43 unused |

Practice runs, kept in `tasks/slack-clone-course/jobs/practice/` and not used for the comparison,
because the harness code changed after each of them:

| Run | Job folder | Result | What it led to |
| --- | --- | --- | --- |
| pilot | `2026-11-29__21-59-32` | 95 steps, $1.29, refused twice (43, 47, then 49 of 49), probes 49/49, M2 rules 53/218 | code review fixes (timestamp format, `start.sh` without shebang, resilience waits) |
| vil-1 | `2026-11-29__22-37-17` | 107 steps, $1.57, refused 5 times (17 to 34 probes), M2 rules 9/220 | none |
| vil-2 | `2026-11-29__22-37-57` | 49 steps, $0.38, accepted at the first submit with only 4 probes run | bug: probes blocked by a hanging register request were not counted as failures; fixed before the two formal runs |

Extra setting (optional in the milestone README): **milestone 2 spec + all improvements**. Same code
and yaml as All improvements (all three switches on), but `/spec` holds Gerard's milestone 2 setup,
Run 5.3: `README.md`, the specs for `base` and components `a` to `e` with their check scripts, and
`tools/restart.sh` (copied in `spec-copies/m2all-1/` and `m2all-2/`). The agent sees a spec and
checks here, so these runs are kept out of the comparison of the five settings above. These two
runs were scored without Docker: the probes with `grade_local.sh`, and the milestone 2 rules with
`scoring/grade_m2_local.sh`, which runs `grade.sh`'s milestone 2 steps the same way and gives exactly
`grade.sh`'s counts on All 1 and All 2 (34 and 37, with the same failing and skipped rules).

| Setting | Repeat | Job folder | Check results | Cost | Ran checks (times) | Submitted with failures? | Problems |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M2 spec + all improvements | 1 | `2026-12-03__19-15-09` | probes 49/49, M2 rules 85/218 | $2.55 | spec check scripts in 87 commands, `restart.sh` 68 times; harness: 1 gate (49/49), 22 re-tests, 1 audit; `mem` 0 times; 64 checkpoints | no failing probe at the gate; accepted at the first submit | used 85% of the money in 21 minutes |
| M2 spec + all improvements | 2 | `2026-12-03__19-24-31` | probes 49/49, M2 rules 82/218 | $2.70 | spec check scripts in 87 commands, `restart.sh` 85 times; harness: 1 gate (49/49), 19 re-tests, 1 audit; `mem` 0 times; 58 checkpoints | no failing probe at the gate; accepted at the first submit | used 90% of the money in 17 minutes |

More runs, made on Genrui's Mac on Dec 3 and 4 after the tables above, two at a time, with the same
code as the runs above (commit `dc80233`; repeats 5 and 6 of All improvements use the code with the
port fix described in section 3, now on `main`): two more repeats of Improvement 2 only and of All
improvements, and two settings that the milestone does not require, to see which part helps on
top of the gate: **gate + memory** (checkpoints off) and **gate + checkpoints** (memory off). The
last rows use Genrui's milestone 2 setup (Run 5.3, 65 files, `spec-copies/m2-run-5.3/` on branch
`m2-spec`) as `/spec` with all improvements on; that spec contains the milestone 2 rule suite
itself, so its M2 rule count is not a hidden measure there. All were scored with `grade.sh`. Two
runs that started in the same second share a timestamp, so the second job folder carries its label
as a suffix. Labels in `scoring/` and `spec-copies/`, in table order: `imp2-3`, `imp2-4`, `all-3`, `all-4`,
`all-5` and `all-6` (aborted, not scored), `all-7` and `all-8` (repeats 5 and 6), `ab-new-1`,
`ab-old-2`, `ab-new-2` (repeats 7 to 9), `hint-2`, `hint-3`, `hint-4` (storage sentence), `gm-1`,
`gm-2`, `gc-1`, `gc-2`, `m2all-gz-1`, `m2all-gz-2`. Two more runs (one of repeat 8's partner on
the old code, one with the storage sentence) ended in Harbor's `AgentSetupTimeoutError` before
the agent's first step and are not kept.

| Setting | Repeat | Job folder | Check results | Cost | Ran checks (times) | Submitted with failures? | Problems |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Improvement 2 only | 3 | `2026-12-03__18-59-52_imp2-3` | probes 32/49, M2 rules 36/218 | $1.62 | harness: 0 gates (the gate raised an error), 20 re-tests | yes: 14 failing, 3 cannot run; the only submit was accepted unchecked | the gate could not free the cluster ports and failed open (fixed afterwards, see below); 116 steps, 18 minutes |
| Improvement 2 only | 4 | `2026-12-03__19-19-14` | probes 27/49, M2 rules 4/220 | $0.65 | harness: 6 gates, 8 re-tests | yes: 19 failing, after 5 refusals (the cap) | the `auth.login` probe failed at every gate (a register request in it got no answer within 5 s), and almost every milestone 2 rule fails the same way |
| All improvements | 3 | `2026-12-03__18-59-52` | probes 44/49, M2 rules 52/218 | $1.13 | harness: 6 gates, 11 re-tests; `mem show` once; 27 checkpoints | yes: 5 failing, after 5 refusals | the last gate fell from 44 to 14 probes; the harness shipped the code of the 44-probe gate |
| All improvements | 4 | `2026-12-03__19-19-14_all-4` | probes 40/49, M2 rules 47/218 | $1.09 | harness: 6 gates, 11 re-tests; `mem` 0 times; 33 checkpoints | yes: 9 failing, after 5 refusals | first submit only after 56 steps |
| All improvements (with the port fix) | aborted | `2026-12-04__02-41-58` | not scored (run aborted) | $0.39 | harness: 2 gates (20 and 25 probes), 7 re-tests | no submit | Docker on the Mac stopped after 10 minutes and ended the trial (`NetworkConnectionError`); the gates ran without a gate error |
| All improvements (with the port fix) | aborted | `2026-12-04__02-41-58_all-6` | not scored (run aborted) | $1.00 | harness: 1 gate (24 probes), 9 re-tests | no submit | Docker on the Mac stopped after 10 minutes and ended the trial (`NetworkConnectionError`); the gates ran without a gate error |
| All improvements (with the port fix) | 5 | `2026-12-04__02-53-41` | probes 23/49, M2 rules 14/219 | $0.47 | harness: 3 gates, 7 re-tests; 24 checkpoints | yes: 20 failing, after 2 refusals | gates 18, 21, 17; final-version check: restored |
| All improvements (with the port fix) | 6 | `2026-12-04__02-53-41_all-8` | probes 25/49, M2 rules 7/220 | $0.84 | harness: 5 gates, 10 re-tests; 25 checkpoints | yes: 16 failing, after 4 refusals | gates 13, 18, 21, 23, 9; final-version check: restored |
| All improvements (with the port fix) | 7 | `2026-12-04__03-49-09` | probes 26/49, M2 rules 4/220 | $0.98 | harness: 5 gates, 14 re-tests; 27 checkpoints | yes: 18 failing, after 4 refusals | gates 20, 4, 21, 26, 25; final-version check: restored; SQLite |
| All improvements (code before the port fix) | 8 | `2026-12-04__04-08-26` | probes 36/49, M2 rules 7/220 | $0.97 | harness: 5 gates, 17 re-tests; 32 checkpoints | yes: 8 failing, after 4 refusals | gates 25, 28, 31, 36, 6; final-version check: restored; SQLite; started together with repeat 9 |
| All improvements (with the port fix) | 9 | `2026-12-04__04-08-26_ab-new-2` | probes 34/49, M2 rules 45/218 | $1.27 | harness: 4 gates, 14 re-tests; 37 checkpoints; `mem show` twice | yes: 14 failing, after 3 refusals | gates 26, 30, 34, 34; final-version check: kept; SQLite |
| All improvements + storage sentence | 1 | `2026-12-04__04-33-19` | probes 41/49, M2 rules 35/160 | $0.63 | harness: 6 gates, 9 re-tests; 20 checkpoints | yes: 8 failing, after 5 refusals | gates 23, 25, 30, 33, 40, 41; final-version check: kept; no SQLite; the `clients` rule file stopped at its first rule, so M2 rules are of 160 |
| All improvements + storage sentence | 2 | `2026-12-04__04-44-38` | probes 42/49, M2 rules 42/218 | $1.06 | harness: 4 gates, 8 re-tests; 30 checkpoints | yes: 6 failing, after 3 refusals | gates 34, 38, 42, 41; final-version check: restored; no SQLite |
| All improvements + storage sentence | 3 | `2026-12-04__04-44-38_hint-4` | probes 41/49, M2 rules 42/218 | $1.02 | harness: 6 gates, 7 re-tests; 32 checkpoints | yes: 8 failing, after 5 refusals | gates 23, 27, 32, 34, 37, 41; final-version check: kept; no SQLite |
| Gate + memory | 1 | `2026-12-03__19-36-58_gm-1` | probes 33/49, M2 rules 6/220 | $1.24 | harness: 3 gates, 17 re-tests; `mem show` 3 times | yes: 2 refusals, then accepted because the count did not grow | the last gate read 4 probes (login and speed probes timed out) but the same app passes 33 in a fresh container |
| Gate + memory | 2 | `2026-12-03__19-55-49` | probes 44/49, M2 rules 37/218 | $0.68 | harness: 6 gates, 5 re-tests; `mem` 0 times | yes: 5 failing, after 5 refusals | none |
| Gate + checkpoints | 1 | `2026-12-03__19-36-58` | probes 28/49, M2 rules 5/220 | $0.57 | harness: 5 gates, 15 re-tests; 27 checkpoints | yes: 14 failing, 7 cannot run, after 4 refusals | the last gate fell from 28 to 9 probes; the harness shipped the code of the 28-probe gate; `auth.login` failed at every gate |
| Gate + checkpoints | 2 | `2026-12-03__19-55-50` | probes 42/49, M2 rules 43/218 | $0.64 | harness: 6 gates, 7 re-tests; 25 checkpoints | yes: 7 failing, after 5 refusals | none |
| Genrui's M2 spec + all improvements | 1 | `2026-12-03__20-10-42` | probes 49/49, M2 rules 206/218 | $3.02 | spec checks; harness: 0 gates, 21 re-tests; 40 checkpoints | never submitted | reached the $3 limit after 127 steps without a submit; the app left in `/app` still passes every probe |
| Genrui's M2 spec + all improvements | 2 | `2026-12-03__20-10-42_m2all-gz-2` | probes 49/49, M2 rules 218/218 | $2.31 | spec checks; harness: 1 gate (49/49), 19 re-tests; 40 checkpoints | no failing probe at the gate; accepted at the first submit | 28 minutes, 113 steps |

## 3. Analysis

### Improvement 1

Runs compared: Baseline 1 and 2 against Improvement 1 only 1 and 2. The last two columns show how the
ledger was used inside the All improvements runs.

| | Baseline 1 | Baseline 2 | Improvement 1, run 1 | Improvement 1, run 2 | All, run 1 | All, run 2 |
| --- | --- | --- | --- | --- | --- | --- |
| Steps | 25 | 23 | 40 | 45 | 115 | 50 |
| Minutes | 5 | 4 | 16 | 15 | 45 | 26 |
| Cost | $0.13 | $0.12 | $0.37 | $0.40 | $2.26 | $0.57 |
| `mem` commands | - | - | 0 | 1 (`show`) | 2 (`show`) | 0 |
| Requirements marked done or skipped (of 76) | - | - | 0 | 0 | 0 | 0 |
| Probes on final app (of 49) | 20 | 8 | 8 | 18 | 47 | 43 |
| M2 rules on final app | 7 | 15 | 17 | 9 | 34 | 37 |

1. **Does it help?** Not alone. The mean is 13 probes and 13 milestone 2 rules, against 14 and 11
   for the baseline, and the two repeats cross the two baselines on both measures. The agent worked
   three times longer than the baseline (15 minutes against 5), but the apps are not better.
   Inside All improvements the picture is different; see the last section.
2. **Did the agent use it?** It saw it; it rarely operated it. The `<memory>` block came after every
   command in all four runs, and the full list of open requirements was shown 3 to 8 times per run.
   The agent ran `mem` three times in four runs, always `mem show`, and never marked a requirement
   or wrote a note, so the ledger said "0/76 requirements done" from the first step to the last.
   Each time it did read the ledger, its next step followed it. Improvement 1 run 2, step 42: "I'll
   query the ledger's remaining open items to target the most valuable missing endpoint group
   rather than making unfocused changes", and step 43 adds the missing frontend hooks. All run 1,
   step 42: "The ledger confirms the most valuable remaining gap is bidirectional IRC bridging",
   and after the second `mem show` (step 56) it builds the PATCH and DELETE routes for user groups
   and the route that revokes an invitation.
3. **Why or why not?** Three reasons.
   - Memory never refuses anything. Both Improvement 1 runs submitted with over 85% of the money
     and two thirds of the time unused, one with 21 requirements whose route was not in the code. This matches what we found
     for Improvement 2: a refusal changes what the agent does, a note often does not.
   - The agent does no bookkeeping. Marking a requirement costs a command and gives the agent
     nothing back, so it never did it, and a counter that never moves carries no information.
     The ledger should close items from evidence the harness can see, not from the agent's word.
   - Two flaws in the command. `mem show` prints all 76 requirements, about 21,500 characters,
     and the agent's shell output is cut above 10,000, so the middle of the list is hidden. And
     the `[route not in code]` mark appears only in the periodic list, not in `mem show`: in All
     run 1, step 56, the agent filtered `mem show` for that mark and found nothing.

   **Consistency:** the two Improvement 1 runs agree on behaviour (16 and 15 minutes, 40 and 45
   steps, three times the baseline's) but not on the result (8 and 18 probes; 17 and 9 milestone 2
   rules, in the opposite order), and the four runs with memory split two and two on whether the
   agent read the ledger at all.

### Improvement 2

Runs compared: Baseline 1 and 2 against Improvement 2 only 1 and 2.

| | Baseline 1 | Baseline 2 | Improvement 2, run 1 | Improvement 2, run 2 |
| --- | --- | --- | --- | --- |
| Steps | 25 | 23 | 77 | 95 |
| Cost | $0.13 | $0.12 | $0.91 | $1.27 |
| Submit commands | 1 | 1 | 6 | 5 |
| Refused submits | - | - | 5 | 4 |
| Probes passing at each gate | - | - | 26, 28, 32, 35, 38, 41 | 32, 37, 41, 44, 33 |
| Probes on final app (of 49) | 20 | 8 | 41 | 34 |
| M2 rules on final app | 7 | 15 | 22 | 32 |

1. **Does it help?** Yes. Our main evidence is the milestone 2 rule suite, because the agent never
   sees it: the mean goes from 11 rules (7 and 15) to 27 (22 and 32). The probe count goes from a
   mean of 14 to 37.5, but the refusals list exactly these probes, so a higher probe count mostly
   shows that the gate did its job, not that the app is close to done. The repeats agree in
   direction: both improvement runs beat both baselines on both measures. Two repeats are too few
   to say more than that. The absolute level is still low: 22 and 32 of about 219 rules, roughly
   10 to 15%. This number is somewhat pessimistic, since some milestone 2 rules follow conventions
   of our milestone 2 spec that an agent with an empty `/spec` cannot know, and several apps stop
   answering during the suite, which fails every later rule.
2. **Did the agent use it?** It could not avoid it, and it acted on it. In run 1 the agent
   submitted at step 49 after its own checks; the gate found 22 failures and refused. The agent
   then fixed failures and resubmitted five more times, and the passing count rose at every gate.
   The transcripts show the refusal text (`SUBMIT NOT ACCEPTED (harness check N)`) and the next
   thought working on the listed items. In the pilot the thought after the first refusal reads
   "The clean-copy harness exposed six focused defects. I'll inspect the exact role/join/
   private-channel logic". The re-test after restarts ran 10 and 16 times and reported a
   regression once (run 2). The audit never fired, because every run submitted before 65% of the
   budget (it fired only in the extra setting, at the end of this section).
3. **Why or why not?** The baseline stops early: both baselines submitted after about 5 minutes
   and $0.13, sure that the work was done. The gate turns that early submit into a list of
   concrete failures, and the model is good at fixing a failure once it is named. Three limits
   showed up:
   - The gate stops paying off when the probes pass. In the pilot all 49 probes passed at
     $1.29, the agent stopped with $1.71 unused, and only 53 of 218 milestone 2 rules passed. The
     49 probes are coarser than a real grader.
   - The last change can break things. In run 2 the gate went 44, then 33: the fix for the last
     5 failures made requests slow, and because the count did not grow the gate accepted the
     submit (the cap that prevents loops). A better rule would refuse a submit that is worse
     than the previous one.
   - The agent may ignore a note that does not block it. In practice run vil-2 the harness
     reported three times that register no longer answered; the agent went on and submitted.
     Refusals change behaviour; notes alone do not always.

   **Consistency:** the two runs behave alike (4 and 5 refusals, a higher count at every gate until
   run 2's last one) and both beat both baselines; they disagree on which measure they do better
   on (run 1 has more probes, run 2 more milestone 2 rules).

### Improvement 3

Runs compared: Baseline 1 and 2 against Improvement 3 only 1 and 2. The last two columns show the
checkpoints inside the All improvements runs.

| | Baseline 1 | Baseline 2 | Improvement 3, run 1 | Improvement 3, run 2 | All, run 1 | All, run 2 |
| --- | --- | --- | --- | --- | --- | --- |
| Steps | 25 | 23 | 14 | 46 | 115 | 50 |
| Cost | $0.13 | $0.12 | $0.07 | $0.40 | $2.26 | $0.57 |
| Checkpoints saved by the harness | - | - | 5 | 23 | 56 | 17 |
| `ckpt` commands | - | - | 0 | 0 | 0 | 0 |
| Harness checks recorded on a checkpoint | - | - | - | - | 4 | 5 |
| Final check against the best earlier check | - | - | - | - | 47 against 45 | 43 against 38 |
| Probes on final app (of 49) | 20 | 8 | 8 | 25 | 47 | 43 |
| M2 rules on final app | 7 | 15 | 6 | 9 | 34 | 37 |

1. **Does it help?** We could not measure a gain. Alone, the mean is 16.5 probes and 7.5 milestone 2
   rules, against 14 and 11 for the baseline; run 1 is the shortest run we have (14 steps, 2.4
   minutes). In All improvements the rollback had nothing to do: in both runs the final check was
   the best one, so the harness kept the final code.
2. **Did the agent use it?** The automatic part ran; the command was never used. The harness saved
   a checkpoint after every command that changed the code (5 to 56 per run) and showed the
   `<checkpoint>` block each time. In the All runs every harness check was recorded on the
   checkpoint of the code it tested, and at the accepted submit the harness compared the final
   check with the best earlier one (the `final_kept` event in `checkpoint_events.jsonl`). The
   agent never ran `ckpt list`, `diff` or `restore`. In All run 2 it took over the word but not the
   command (step 34: "I'll submit this checkpoint to obtain the next harness result").
3. **Why or why not?** Rollback is insurance, and in these runs the accident did not happen. The
   number of passing probes rose at every check (34, 38, 42, 45, 47 and 21, 24, 28, 31, 38, 43), so
   the last version was always the best. The accident is real: in Improvement 2 run 2 the count
   fell from 44 to 33 at the last check, and with checkpoints on the harness would have shipped
   the version that passed 44. The agent itself fixes forward. When a check names the failure, it
   edits the code again and has no reason to go back. Without the gate there is no score to
   compare versions, so only the manual undo is left, and runs of 14 to 46 steps did not need it.
   The part that does not depend on the agent, shipping the best checked version, is covered by the
   unit tests in `mini-swe-agent/tests/checkpoint` (a worse final check ships the best code; an
   unchecked or a better final version is kept).

   **Consistency:** the automatic part behaved the same in all four runs (no errors, every refused
   check recorded on its checkpoint); the two Improvement 3 runs differ a lot in length (14 and 46
   steps) and result (8 and 25 probes), as the two baselines do (20 and 8).

### Do the improvements work well together?

Means of the two repeats of each setting:

| | Baseline | Improvement 1 only | Improvement 2 only | Improvement 3 only | All improvements |
| --- | --- | --- | --- | --- | --- |
| Probes on final app (of 49) | 14 | 13 | 37.5 | 16.5 | 45 |
| M2 rules on final app | 11 | 13 | 27 | 7.5 | 35.5 |
| Cost | $0.13 | $0.39 | $1.09 | $0.24 | $1.41 |

Yes, with a caveat about how sure we can be.

- **All improvements is the best setting in these first two runs per setting** (the later repeats
  in "More repeats, and which part helps on top of the gate" below narrow this: over 6 runs All
  averages 37.0 probes against 33.5 for the gate alone, and the ranges overlap). Both All runs beat both runs of every other setting on
  both measures: at least 43 probes against at most 41, and at least 34 milestone 2 rules against
  at most 32. It is also the most consistent pair (34 and 37 rules; Improvement 2 alone gave 22
  and 32, the baseline 7 and 15). Against the baseline the app passes three times as many rules.
- **Only the gate helps alone.** Memory and checkpoints never refuse a submit, so alone the agent
  still submits after 2 to 16 minutes and they have little time to matter. The gate keeps the
  agent working; then the other two have a job. In All run 1 the agent read the ledger twice before
  its first submit and built what it listed (IRC bridging, group and invitation routes); its first
  harness check passed 34 probes, against 26 and 32 for the gate alone. Checkpoints recorded every
  check and would have shipped the best version if the last one had been worse.
- **The three do not get in each other's way.** The memory, checkpoint and harness blocks appear
  together after a command, no improvement logged an error in any run, and every run ended with a
  normal submit.
- **How sure we are.** Not very, about the size of the gain over the gate alone. There are two
  repeats per setting. All run 2 never ran `mem` or `ckpt` and looks like a gate run, yet it
  scored 37. The Improvement 2 runs and the All runs ran on different machines. So we claim that
  All is at least as good as the gate alone and was better in both repeats, not a number.
- **The cost.** All run 1 used $2.26 of the $3 limit and 45 of the 50 minutes. The absolute level
  is still low: about 16% of the milestone 2 rules pass.

The closest comparison is with the gate alone, since both settings have it and All adds the ledger
and checkpoints:

| | Improvement 2, run 1 | Improvement 2, run 2 | All, run 1 | All, run 2 |
| --- | --- | --- | --- | --- |
| First submit | step 49, 8 min | step 66, 12 min | step 79, 32 min | step 19, 9 min |
| Probes passing at each gate | 26, 28, 32, 35, 38, 41 | 32, 37, 41, 44, 33 | 34, 38, 42, 45, 47 | 21, 24, 28, 31, 38, 43 |
| Accepted | 16 min, cap reached | 18 min, no progress | 45 min, under 6 min left | 26 min, cap reached |
| Cost | $0.91 | $1.27 | $2.26 | $0.57 |
| Probes on final app (of 49) | 41 | 34 | 47 | 43 |
| M2 rules on final app | 22 | 32 | 34 | 37 |

The run that used the ledger (All run 1) built IRC bridging, file attachments, cross-node WebSocket
delivery and Redis restart handling before its first submit at 32 minutes; then the gate took it
from 34 to 47. The run that ignored the ledger (All run 2) behaved like an Improvement 2 run: it
submitted at 9 minutes with 21 probes passing and climbed one refusal at a time. The three parts do
different jobs: the gate makes the agent finish, the ledger widens what it builds before the gate
starts listing failures, and checkpoints make the end safe if the last fix is a bad one.

**Consistency:** the two All runs agree on the outcome (both above both gate-only runs on both
measures) but not on how they got there (45 versus 26 minutes, $2.26 versus $0.57, ledger read or
ignored).

What we would change next, from these runs: refuse a submit that is worse than the previous gate
(Improvement 2 run 2), or ship the best checkpoint, which our harness now does; cap refusals by the
time left instead of by count (All run 2 stopped with 24 minutes unused); and let the ledger mark
requirements itself from the gate's probe results, so the counter means something without the
agent's bookkeeping.

### More repeats, and which part helps on top of the gate

Runs compared: all Improvement 2 only runs against all All improvements runs, and the two extra
settings gate + memory and gate + checkpoints (table "More runs" in section 2).

| | Improvement 2 only | Gate + memory | Gate + checkpoints | All improvements |
| --- | --- | --- | --- | --- |
| Probes on final app (of 49), each run | 41, 34, 32, 27 | 33, 44 | 28, 42 | 47, 43, 44, 40, 23, 25 |
| Mean | 33.5 | 38.5 | 35.0 | 37.0 |
| M2 rules on final app, each run | 22, 32, 36, 4 | 6, 37 | 5, 43 | 34, 37, 52, 47, 14, 7 |
| Mean | 23.5 | 21.5 | 24.0 | 31.8 |

1. **With more repeats, All improvements is ahead of the gate alone on average, but not in every
   run.** With 6 and 4 runs the probe mean is 37.0 against 33.5 and the M2 rule mean 31.8
   against 23.5. The first four All runs end at 40 to 47 probes; repeats 5 and 6 end at 23 and
   25, so the ranges overlap (23 to 47 against 27 to 41). The run-to-run spread is larger than
   the gap between the two settings, and point 7 shows where most of it comes from.
2. **Checkpoints now have a case where they changed the result.** In All improvements run 3 the
   gates read 31, 34, 36, 41, 44 and then 14, and in gate + checkpoints run 1 they read 18, 21, 25,
   28 and then 9. Both times `checkpoint_events.jsonl` records `final_restored`: the harness
   shipped the code of the best gate, and that app scores 44 and 28 in a fresh container, exactly
   the best gate's count. Without checkpoints a run ships whatever its last version is, as
   Improvement 2 run 2 did (44, then 33).
3. **A low last gate is not always a broken app.** Gate + memory run 1 ended on a gate that read 4
   (the login and speed probes timed out and 43 probes could not run), but its final app passes
   33 probes in a fresh container. That gate ran while the other trial on the same machine was in
   its own gate. So gate readings are noisy under load, and shipping the best checked version is
   the safer rule either way.
4. **Memory still shows no measurable effect.** Gate + memory ends at 33, 44 probes, inside the range
   of the gate alone. In the four new runs with memory on, `mem show` ran 4 times and no item was
   ever marked done.
5. **Three apps score 4 to 6 M2 rules although they pass 27 to 33 probes** (Improvement 2 run 4,
   gate + memory run 1, gate + checkpoints run 1). In all three the `auth.login` probe failed at
   every gate with "POST /api/auth/register: no response (timeout after 5 s)" and the agent never
   fixed it. Almost every milestone 2 rule registers and logs in first, so one slow endpoint fails
   most of the suite. The probe count hides this, the hidden rules do not. All improvements
   repeats 5 and 6 show the same failure (14 and 7 rules).
6. **The gate failed open once, and we fixed the cause.** In Improvement 2 run 3 the only submit
   was accepted unchecked: `verify_events.jsonl` ends with `gate_error: could not free the cluster
   ports`. The agent had restarted its cluster about ten times by killing only the node PIDs, so
   `start.sh`'s supervisor loops from the earlier starts kept running and took the ports back.
   `stop_cluster` now also stops processes with the exact command line of one it already stopped,
   and waits until the ports stay free (`mini-swe-agent/tests/verify/test_stop_cluster.py`
   reproduces the case; with that run's real `/app` the old code leaves the ports taken again
   after 3 s, the new code leaves nothing running). All improvements repeats 5 and 6 are the
   first full runs on the fixed code. They went through 3 and 5 gates without a gate error (11
   gates with the two aborted runs), and both ended on a low last gate (17 after 21, and 9 after
   23), where `final_restored` shipped the best checked version. Because they scored low, we
   checked that the fix is not the reason. Run on the same final app, the gate's steps give the
   same counts with the old and the new `stop_cluster`: 44 and 44 passing probes for All run 3's
   app, 21 and 21 for repeat 5's, 23 or 24 for repeat 6's (two gates each); only the first stop
   takes 2.3 s instead of 0.8 s. Two apps scored the evening before score the same again on the
   same machine (44 and 42). And the changed code first runs at a run's first submit, long after
   the design choice of point 7.
7. **One early design choice of the agent explains most of the spread.** In its first three
   steps the agent either puts all state into one SQLite file that the three nodes share, or it
   never uses SQLite. Of the 14 scored runs with the gate on (gate only, the two extra settings
   and All), six never use SQLite and end at 41 to 47 probes (mean 43.5) and 22 to 52 M2 rules.
   Eight use SQLite and end at 23 to 40 probes (mean 30.3) and 4 to 47 M2 rules, and five of
   those eight have the `auth.login` timeout of point 5 through the whole run; no run without
   SQLite has it. The six runs without the gate (Baseline, Improvement 1 only, Improvement 3
   only) all use SQLite. The choice is made before the first submit, so the gate cannot
   influence it, and the settings are not balanced on it: All improvements has three runs
   without SQLite and three with it, Improvement 2 only one and three. Within each group the
   settings differ little (without SQLite: 41 for the gate alone, 44 and 42 for the two extra
   settings, 43 to 47 for All; with SQLite: 27 to 34, 33 and 28, 23 to 40). So the gap between
   All improvements and the gate alone in point 1 may come from this choice and not from the
   improvements. What the gate does not do is make the agent give up a design that keeps failing:
   in the five runs with the timeout it refused 2 to 5 submits and the agent kept the SQLite file.

**Consistency:** the four gate-only runs agree that the gate lifts the result well above the
baseline (27 to 41 probes against 8 and 20) but spread widely on the hidden rules (4 to 36); the
All improvements runs spread as widely (23 to 47 probes, 7 to 52 rules). With this model one run
tells little, and a fair comparison of settings needs enough runs to balance the storage choice
of point 7.

### The final setting: one prompt sentence about storage

Runs compared: the five All improvements runs of Dec 4 (repeats 5 to 9) against three runs of the
same night with one more section in the prompt, shown only when the gate is on (`verify_mode:
"enforce"`), so the Baseline, Improvement 1 and Improvement 3 settings do not see it:

> ## Storage
>
> Do not store data in a SQLite file shared by the three nodes: their writes block each other and
> requests time out. Keep state in memory or in Redis.

It comes from point 7 above: the gate reports the timeout at every check, but the agent does not
give up the SQLite design, so we tell it before it starts.

| | All, repeats 5 to 9 | All + storage sentence, 1 to 3 |
| --- | --- | --- |
| Uses a shared SQLite file | 5 of 5 | 0 of 3 |
| Probes on final app (of 49) | 23, 25, 26, 36, 34 | 41, 42, 41 |
| M2 rules on final app | 14, 7, 4, 7, 45 | 35, 42, 42 |
| Cost | $0.47, $0.84, $0.98, $0.97, $1.27 | $0.63, $1.06, $1.02 |
| Agent time (minutes) | 11, 15, 19, 24, 19 | 11, 13, 10 |

1. **The sentence changes the design and the result.** No run with it uses SQLite, and all three
   end at 41 or 42 probes and 35 to 42 M2 rules, the level of the earlier runs that happened to
   avoid SQLite (41 to 47). The five runs without it, made in the same hours on the same machine,
   all use SQLite and end at 23 to 36 probes; four of them pass 14 M2 rules or fewer.
2. **It is cheaper in time.** With the sentence the agent needs 10 to 13 minutes; without it 11 to
   24, because every gate on a slow app takes about a minute.
3. **Old and new gate code behave alike.** Repeat 8 (code before the port fix) and repeat 9
   (with it) ran side by side with SQLite apps: 36 and 34 probes, 4 and 3 refusals, no gate error.
4. **Limits.** Three runs, one night, one machine. The sentence is specific to this task (three
   nodes, one host), not a general harness feature; a general version would be a gate that
   names the design problem when the same timeout repeats. The numbers in the tables of sections
   2 and 3 for Improvement 2 only and All improvements were measured before the sentence
   existed, so the committed final setting is "All improvements + storage sentence".

**Consistency:** the three runs agree within one probe (41, 42, 41) and choose the same kind of
storage; the runs without the sentence agree on SQLite but spread from 23 to 36.

### Extra setting: milestone 2 spec + all improvements

Runs compared: All improvements 1 and 2 (empty `/spec`) against milestone 2 spec + all improvements
1 and 2 (`/spec` holds Gerard's milestone 2 setup, Run 5.3). Same code, same yaml, all three
switches on. The milestone 2 rules we score with are Genrui's milestone 2 suite, a different spec
from the one these runs saw, so they stay unseen here too.

| | All, run 1 | All, run 2 | M2 spec + all, run 1 | M2 spec + all, run 2 |
| --- | --- | --- | --- | --- |
| Steps | 115 | 50 | 122 | 124 |
| Cost | $2.26 | $0.57 | $2.55 | $2.70 |
| Commands running a spec check script | - | - | 87 | 87 |
| `restart.sh` runs | - | - | 68 | 85 |
| Submits (refused) | 5 (4) | 6 (5) | 1 (0) | 1 (0) |
| Accepted | 45 min | 26 min | 21 min | 17 min |
| Probes passing at each gate | 34, 38, 42, 45, 47 | 21, 24, 28, 31, 38, 43 | 49 | 49 |
| `mem` / `ckpt` commands | 2 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |
| Checkpoints saved | 56 | 17 | 64 | 58 |
| Probes on final app (of 49) | 47 | 43 | 49 | 49 |
| M2 rules on final app (of 218) | 34 | 37 | 85 | 82 |

1. **What changes with a spec?** The agent tests itself. It ran the spec's check scripts in 87 of
   its commands in each run and the spec's `restart.sh` 68 and 85 times, then submitted once. The
   gate passed all 49 probes at the first submit, so it never refused, and the re-test after
   restarts (22 and 19 times) never found a regression. These are the only runs in which the audit
   fired: both reached 65% of the money ($1.97) before their first submit, and the audit found 47
   probes passing and none failing on the running cluster. Both final apps pass all 49 probes and
   85 and 82 of the 218 milestone 2 rules, against 34 and 37 for All improvements: more than twice
   as many rules the agent never ran. Every component gains (channels 22 and 20 of 58, against 1
   and 8; clients 14 and 11 of 59, against 3 and 2). The spec spells out details of the contract
   that `instruction.md` leaves open, and its checks make the agent test them; the rules test the
   same details.
2. **Do the improvements still help?** Little, in these two runs. With the spec's checks the gate
   becomes a last confirmation on a clean copy of `/app`, which the milestone 2 setup did not have,
   instead of the thing that keeps the agent working. The agent never ran `mem` or `ckpt`; the
   harness saved checkpoints after code changes (64 and 58; the 40 newest automatic ones are kept),
   but with a single gate there was nothing to compare or roll back. Nothing got in the way either:
   no improvement logged an error and both runs ended with a normal submit.
3. **The cost.** Running the spec's checks is expensive: $2.55 and $2.70 in 21 and 17 minutes. Run 2
   submitted with $0.30 left, below the $0.45 a refusal needs, so the gate could not have refused it
   had a probe failed. A spec and the gate compete for the same money.

These runs do not change our final setup. The milestone README defines All improvements, the final
setup that is replayed for the hidden tests, as the baseline's empty `/spec` plus every
improvement, and offers the milestone 2 setup only as an extra setting. So `milestone-3-specs/`
holds no spec, only the one-line `README.md`. What the runs do show is how much a detailed spec still adds on top of a better agent:
with two runs each, 83.5 against 35.5 milestone 2 rules is the largest difference in this study.

## 4. Replay instructions

- **Files changed or added:**
  - Improvement 1: `mini-swe-agent/src/minisweagent/memory/` (new: `__init__.py`, `ledger.py`, `cli.py`)
  - Improvement 2: `mini-swe-agent/src/minisweagent/verify/` (new: `__init__.py`, `env.py`, `cluster.py`,
    `deps.py`, `probes.py`)
  - Improvement 3: `mini-swe-agent/src/minisweagent/checkpoint/` (new: `__init__.py`, `store.py`, `cli.py`)
  - `mini-swe-agent/src/minisweagent/agents/default.py`: the three settings (`enable_memory`,
    `verify_mode`, `enable_checkpoints`) and the wrappers around the agent's environment
  - `tasks/slack-clone-course/course-staff-files/final_task/agent_llm_config/mswea-openai-gpt-5.6-luna-no-reasoning.yaml`:
    the three switches, one prompt section per improvement (shown only when it is on), and the
    `<memory>`, `<checkpoint>` and `<harness>` blocks in the observation template
  - `mini-swe-agent/tests/memory/`, `mini-swe-agent/tests/checkpoint/`: tests (`pytest tests/memory tests/checkpoint`)
  - `scoring/`: `set_setting.sh` (switches a setting), `grade.sh` (scores a finished run: the probes
    and our milestone 2 suite, which is kept outside this repo), `grade_local.sh` (the probe half
    without Docker, the cross-check), `grade_m2_local.sh` (the milestone 2 half without Docker, used
    for the extra setting), `analyze.py` and `usage.py` (facts and improvement usage per
    run), and the results in `grades-with-m2-rules/` and `grades-probes-all-runs/`
    (`scoring/README.md` explains the two)
  - `spec-copies/`: each run's `/spec` (empty except for the extra setting's `m2all-*`)
- **Setup steps:** the usual ones from the README (Docker, `uv`, the key in `dev.env`, the `spec`
  link to `milestone-3-specs`). Leave `milestone-3-specs/` as committed (only the one-line
  `README.md` saying there is no spec): the final setup gives the agent no spec files, only the
  three improvements. The improvements need no extra
  setup: they are installed with `mini-swe-agent` on every run, use only the Python that runs the
  agent, and keep their files in `/tmp`, outside `/app`. The committed yaml is the final setup: All improvements with the storage sentence (section 3,
  "The final setting"). To run another
  setting, switch it first from the repo root:

  ```bash
  scoring/set_setting.sh all        # baseline | imp1 | imp2 | imp3 | all
  ```

  With all three switched off (`baseline`), the agent gets exactly the prompt and observations of the
  unmodified repo. For the extra setting, keep `all` and copy `spec-copies/m2all-1/` into
  `milestone-3-specs/` first (its `README.md` replaces ours); afterwards restore the folder with
  `git clean -fd` and `git checkout --` on it.
- **Commands:**

  ```bash
  cd tasks/slack-clone-course/student-files
  ln -sfn ../course-staff-files/final_task/environment/milestone-specs/milestone-3-specs spec
  ./run_student_openai.sh 3
  ```

  Per run, the improvements log to `<job>/<trial>/agent/`: `memory_events.jsonl` and
  `memory_ledger.json` (Improvement 1), `verify_events.jsonl` (Improvement 2), `checkpoint_events.jsonl`
  and `checkpoint_index.json` (Improvement 3). `python3 scoring/usage.py <job>` summarises them.
