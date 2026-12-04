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

All runs use an empty `/spec`. "Probes" is the number of the 49 harness probes that pass on the
final `/app` in a fresh container. "M2 rules" is our milestone 2 check suite (about 219 rules for
components A to E), which the agent never sees in these runs. Both are computed after the run by
`scoring/grade.sh`; the per-run results are in `scoring/grades-with-m2-rules/`.

`grade.sh` needs Genrui's milestone 2 suite, which is not in this repo, so the six runs of Dec 2 and
3 have no M2 rule count. To compare all ten runs with one scorer, `scoring/grade_local.sh` runs the
probe half of `grade.sh` the same way (fresh copy of `/app` without `data/`, a fresh Python 3.12
venv, `pip install -r requirements.txt`, `start.sh`, wait for three healthy nodes, gate-tier probes
with the 90 s deadline, failures re-run once) on one machine for every run; results are in
`scoring/grades-probes-all-runs/`. On the four Nov 29 runs it reproduces `grade.sh` exactly for three of them
(8, 41 and 34) and gives 16 instead of 20 for Baseline 1, whose IRC gateway did not start there.
The analysis below uses these re-scored probe counts for all ten runs.

`milestone-3-specs/` is empty (only `.gitkeep`) in every setting, the final one included: all three
improvements live in `mini-swe-agent/` and the prompts yaml, so every run's `/spec` was empty, as
the baseline requires. `spec-copies/<label>/` keeps that (empty) `/spec` for each run, with these
labels: `baseline-1`, `baseline-2`; `vil-3`, `vil-4` (Improvement 2 only); `imp1-1`, `imp1-2`;
`imp3-1`, `imp3-2`; `all-1`, `all-2`; and `practice-*` for the three practice runs.

All settings run the same code; only the three switches differ (`scoring/set_setting.sh`). With a
switch off, that improvement's code does not run and its prompt section is not shown, so the
Baseline and Improvement 2 runs stay valid after Improvements 1 and 3 were added. Baseline and
Improvement 2 ran on Genrui's machine on Nov 29; Improvement 1, Improvement 3 and All improvements
ran on Gerard's Mac (Colima, 4 CPUs, 12 GB) on Dec 2 and 3. Both of us ran two trials at a time.

| Setting | Repeat | Job folder | Check results | Cost | Ran checks (times) | Submitted with failures? | Problems |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Baseline | 1 | `2026-11-29__22-00-16` | probes 20/49 (16/49 re-scored), M2 rules 7/220 | $0.13 | 0 (no checks given) | yes: 24 probes failing | submitted after 25 steps, 5 minutes |
| Baseline | 2 | `2026-11-29__22-06-10` | probes 8/49, M2 rules 15/218 | $0.12 | 0 (no checks given) | yes: `GET /` fails and 40 probes cannot run | submitted after 23 steps |
| Improvement 1 only | 1 | `2026-12-03__00-16-56` | probes 8/49 | $0.37 | 0 (no checks given); `mem` 0 times | yes: `POST /api/workspaces` hangs, 41 probes cannot run | the app stops answering once a workspace is created; 40 steps, 16 minutes |
| Improvement 1 only | 2 | `2026-12-03__00-20-48` | probes 20/49 | $0.40 | 0 (no checks given); `mem show` once | yes: 24 probes failing | no roles, invitations, files or IRC bridge; 45 steps, 15 minutes |
| Improvement 2 only | 1 | `2026-11-29__23-11-32` | probes 41/49, M2 rules 22/219 | $0.91 | harness: 6 gates, 10 re-tests | yes: 8 failing, after 5 refusals | no IRC registration, no Redis respawn |
| Improvement 2 only | 2 | `2026-11-29__23-12-12` | probes 34/49, M2 rules 32/219 | $1.27 | harness: 5 gates, 16 re-tests | yes: 7 failing, after 4 refusals | the last fix broke 11 probes that passed in the gate before |
| Improvement 3 only | 1 | `2026-12-03__00-48-52` | probes 8/49 | $0.07 | 0 (no checks given); `ckpt` 0 times, 5 automatic checkpoints | yes: `POST /api/workspaces` hangs, 41 probes cannot run | submitted after 14 steps, 2.4 minutes |
| Improvement 3 only | 2 | `2026-12-03__00-50-13` | probes 25/49 | $0.40 | 0 (no checks given); `ckpt` 0 times, 23 automatic checkpoints | yes: 24 probes failing | submitted after 46 steps, 7 minutes |
| All improvements | 1 | `2026-12-02__23-25-48` | probes 47/49 | $2.26 | harness: 5 gates, 32 re-tests; `mem show` twice; 44 checkpoints | yes: 2 failing (reactions, read state), accepted with under 6 minutes left | worked the full 45 minutes, the most expensive run |
| All improvements | 2 | `2026-12-02__23-26-54` | probes 43/49 | $0.57 | harness: 6 gates, 13 re-tests; `mem` 0 times; 17 checkpoints | yes: 6 failing, after 5 refusals (the cap) | stopped at 26 minutes with 24 minutes unused |

Practice runs, kept in `tasks/slack-clone-course/jobs/practice/` and not used for the comparison,
because the harness code changed after each of them:

| Run | Job folder | Result | What it led to |
| --- | --- | --- | --- |
| pilot | `2026-11-29__21-59-32` | 95 steps, $1.29, refused twice (43, 47, then 49 of 49), probes 49/49, M2 rules 53/218 | code review fixes (timestamp format, `start.sh` without shebang, resilience waits) |
| vil-1 | `2026-11-29__22-37-17` | 107 steps, $1.57, refused 5 times (17 to 34 probes), M2 rules 9/220 | none |
| vil-2 | `2026-11-29__22-37-57` | 49 steps, $0.38, accepted at the first submit with only 4 probes run | bug: probes blocked by a hanging register request were not counted as failures; fixed before the two formal runs |

## 3. Analysis

All probe counts in this section are the re-scored ones from `scoring/grades-probes-all-runs/` (one scorer
for every run). "Agent time" is the time from the start of the agent to the accepted submit, rounded.

| Setting | Probes, run 1 / run 2 (of 49) | Mean | Cost, mean | Agent time | Steps |
| --- | --- | --- | --- | --- | --- |
| Baseline | 16 / 8 | 12 | $0.13 | 5 / 4 min | 25 / 23 |
| Improvement 1 only (memory) | 8 / 20 | 14 | $0.39 | 16 / 15 min | 40 / 45 |
| Improvement 2 only (gate) | 41 / 34 | 37.5 | $1.09 | 16 / 18 min | 77 / 95 |
| Improvement 3 only (checkpoints) | 8 / 25 | 16.5 | $0.24 | 2 / 7 min | 14 / 46 |
| All improvements | 47 / 43 | 45 | $1.41 | 45 / 26 min | 115 / 50 |

Two caveats hold for every comparison. First, with two repeats a single bad run moves a mean a
lot: three of the ten apps (Baseline 2, Improvement 1 run 1, Improvement 3 run 1) stop answering
early in the probe run, so most of their probes cannot run. Second, in the settings with the gate
the agent is shown failing probes, so probes measure those runs partly on what they were trained
against; in the settings without the gate the agent never sees a probe.

### Improvement 1: requirement-ledger memory

Runs compared: Baseline 1 and 2 against Improvement 1 only 1 and 2 (no gate in any of them), plus
how All improvements 1 and 2 used the ledger.

| | Baseline 1 | Baseline 2 | Improvement 1, run 1 | Improvement 1, run 2 |
| --- | --- | --- | --- | --- |
| Steps | 25 | 23 | 40 | 45 |
| Cost | $0.13 | $0.12 | $0.37 | $0.40 |
| Agent time | 4.8 min | 4.3 min | 15.8 min | 14.6 min |
| `mem` commands | - | - | 0 | 1 (`mem show`) |
| Requirements marked done | - | - | 0 of 76 | 0 of 76 |
| Full open list shown | - | - | 3 times | 3 times |
| Probes on final app (of 49) | 16 | 8 | 8 | 20 |

1. **Does it help?** Not measurably for the final app. The probe mean goes from 12 to 14, inside
   the noise: each pair has one run whose app hangs (Baseline 2 on `GET /`, Improvement 1 run 1
   on `POST /api/workspaces`). What changed clearly is how long the agent works before it stops:
   with the ledger in view both runs worked about 15 minutes and 40 to 45 steps instead of 5
   minutes and 25 steps, at three times the cost. Without a gate, that extra work still ended in a
   submit with 24 or more probes failing.
2. **Did the agent use it?** As a display, yes; as a tool, almost never. In four runs with memory
   on (Improvement 1 only and All improvements) `mem` ran three times in 250 steps, always
   `mem show`, and no run ever marked a requirement done or wrote a note, so the counter stayed at
   0 of 76. But the thoughts show the agent reading the block to choose its next task. Improvement
   1 run 2, step 43: "The ledger confirms the remaining highest-impact browser gap is the pinned
   initial DOM contract", after which it built that. All improvements run 1, step 42: "The ledger
   confirms the most valuable remaining gap is bidirectional IRC bridging", and at step 56 it
   filtered `mem show` for routes not in the code yet. All improvements run 2 and Improvement 1
   run 1 never mention it.
3. **Why or why not?** The part of the ledger the agent reacted to is the part that updates
   itself: the count of open items whose endpoint is not in `/app` yet, and the open sections.
   Marking items done is bookkeeping that gives a model without reasoning nothing in return, so it
   skipped it and went on writing code. And the ledger never blocks anything: like the harness
   notes in practice run vil-2, information alone does not stop an early submit; only the gate
   does. Two lessons for a next version: the ledger should mark items itself (from the code and
   from the probes the gate runs) instead of asking the agent to, and `mem show` should print the
   same "route not in code" markers as the block (the agent noticed their absence at step 57 of
   All improvements run 1).

   **Consistency:** the two Improvement 1 runs agree on behaviour (about 15 minutes and 40 to 45
   steps each, three times the baseline's) but not on the result (8 and 20 probes), and the four
   runs with memory split two and two on whether the agent used the ledger at all.

### Improvement 2: verification in the loop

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
   mean of 14 (12 with Baseline 1 re-scored) to 37.5, but the refusals list exactly these probes, so a higher probe count mostly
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
   budget.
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

### Improvement 3: checkpoints with rollback

Runs compared: Baseline 1 and 2 against Improvement 3 only 1 and 2 for the tool alone; All
improvements 1 and 2 for the part that works with the gate.

| | Baseline 1 | Baseline 2 | Improvement 3, run 1 | Improvement 3, run 2 | All, run 1 | All, run 2 |
| --- | --- | --- | --- | --- | --- | --- |
| Steps | 25 | 23 | 14 | 46 | 115 | 50 |
| Cost | $0.13 | $0.12 | $0.07 | $0.40 | $2.26 | $0.57 |
| Checkpoints saved | - | - | 5 | 23 | 44 | 17 |
| `ckpt` commands | - | - | 0 | 0 | 0 | 0 |
| Gate results recorded on checkpoints | - | - | - | - | 34, 38, 42, 45, 47 | 21, 24, 28, 31, 38, 43 |
| Final-version check | - | - | - | - | kept (47 is the best) | kept (43 is the best) |
| Probes on final app (of 49) | 16 | 8 | 8 | 25 | 47 | 43 |

1. **Does it help?** Alone, not measurably: the probe mean goes from 12 to 16.5, and run 1
   submitted after 14 steps and 2.4 minutes an app that hangs on `POST /api/workspaces`. Checkpoints
   are insurance against a change that makes the app worse, and nothing alone tells the agent
   that has happened, so there is nothing to roll back to. With the gate, they would have
   mattered in Improvement 2 run 2, which went from 44 probes to 33 at the last gate and shipped
   the worse version; with checkpoints the harness would have shipped the 44-probe code. That case
   did not happen again: in both All improvements runs every gate passed more probes than the one
   before, so the final-version check correctly kept the last version both times.
2. **Did the agent use it?** The automatic part ran in all four runs: 5, 23, 44 and 17 checkpoints,
   each gate result recorded on the code it tested, and no errors in `checkpoint_events.jsonl`.
   The agent itself never ran `ckpt`, and the "fewer probes than check N" hint never fired.
3. **Why or why not?** Rollback is worth something only after a regression the agent notices.
   When All improvements run 2 broke channel creation for a few steps (the re-test after a
   restart reported `ch.create`, `ch.join`, then `msg.post` regressions at steps 25 to 29), the
   agent fixed forward and was back to 13 passing re-tests by step 31, without looking at a diff.
   A model without reasoning tends to fix forward rather than restore. The part that does not
   depend on the agent (shipping the best checked version) is the one we expect to pay off, but
   two repeats with no late regression cannot show it; it is covered by the unit tests in
   `mini-swe-agent/tests/checkpoint` (a worse final check ships the best code; an unchecked or a
   better final version is kept).

   **Consistency:** the automatic part behaved the same in all four runs (no errors, every gate
   recorded); the two Improvement 3 runs differ a lot in length (14 and 46 steps) and result (8 and
   25 probes), as the two baselines do (16 and 8).

### Do the improvements work well together?

Runs compared: Improvement 2 only 1 and 2 against All improvements 1 and 2. Both have the gate;
All adds the ledger and checkpoints.

| | Improvement 2, run 1 | Improvement 2, run 2 | All, run 1 | All, run 2 |
| --- | --- | --- | --- | --- |
| First submit | step 49, 8 min | step 66, 12 min | step 79, 32 min | step 19, 9 min |
| Probes passing at each gate | 26, 28, 32, 35, 38, 41 | 32, 37, 41, 44, 33 | 34, 38, 42, 45, 47 | 21, 24, 28, 31, 38, 43 |
| Accepted | 16 min, cap reached | 18 min, no progress | 45 min, under 6 min left | 26 min, cap reached |
| Cost | $0.91 | $1.27 | $2.26 | $0.57 |
| Probes on final app (of 49) | 41 | 34 | 47 | 43 |

Against memory alone (14) and checkpoints alone (16.5), All improvements is far ahead (45), but
most of that gap is the gate's: the closer comparison is with the gate alone, in the table above.

Yes, as far as two repeats can show. Both All runs end above both Improvement 2 runs (mean 45 vs
37.5), neither ends on a regression, and the best run of the whole study (47 of 49) is an All run.
The run that used the ledger (All run 1) worked through IRC bridging, file attachments,
cross-node WebSocket delivery and Redis restart handling before its first submit at 32 minutes,
and its first gate already passed 34 probes; then the gate took it to 47. The run that ignored the
ledger (All run 2) behaved like an Improvement 2 run: it submitted at 9 minutes with 21 probes and
climbed one refusal at a time. The three parts do different jobs: the gate makes the agent finish,
the ledger widens what it builds before the gate starts listing failures, and checkpoints make the
end safe if the last fix is a bad one. They do not get in each other's way, but they cost: the blocks add a few lines to every
observation (and the full open list every 15 commands), and All run 1 is the most expensive run
($2.26), still under the $3 cap.

What we would change next, from these runs: refuse a submit that is worse than the previous gate
(Improvement 2 run 2) or ship the best checkpoint, which our harness now does; cap refusals by
remaining time instead of count (All run 2 stopped with 24 minutes unused); and let the ledger
mark requirements itself from the gate's probe results, so the counter means something without
the agent's bookkeeping.

**Consistency:** the two All runs agree on the outcome (47 and 43, both above both gate-only runs)
but not on how they got there (45 versus 26 minutes, $2.26 versus $0.57, ledger used or ignored).
We could not run the milestone 2 suite on the Dec 2 and 3 runs, so for
those the probe count is the only measure of the final app.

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
  - `scoring/`: `set_setting.sh` (switches a setting), `grade.sh` (scores a finished run: probes and
    the milestone 2 suite), `grade_local.sh` (the probe half without Docker, used to score all ten runs
    the same way), `analyze.py` and `usage.py` (facts and improvement usage per run), `grades-with-m2-rules/` and
    `grades-probes-all-runs/` (results; `scoring/README.md` explains the two)
- **Setup steps:** the usual ones from the README (Docker, `uv`, the key in `dev.env`, the `spec`
  link to `milestone-3-specs`). Leave `milestone-3-specs/` empty, as committed: the final setup
  gives the agent no spec files, only the three improvements. The improvements need no extra setup: they are installed with
  `mini-swe-agent` on every run, use only the Python that runs the agent, and keep their files in
  `/tmp`, outside `/app`. The committed yaml is the final setup ("All improvements"). To run another
  setting, switch it first from the repo root:

  ```bash
  scoring/set_setting.sh all        # baseline | imp1 | imp2 | imp3 | all
  ```

  With all three switched off (`baseline`), the agent gets exactly the prompt and observations of the
  unmodified repo.
- **Commands:**

  ```bash
  cd tasks/slack-clone-course/student-files
  ln -sfn ../course-staff-files/final_task/environment/milestone-specs/milestone-3-specs spec
  ./run_student_openai.sh 3
  ```

  Per run, the improvements log to `<job>/<trial>/agent/`: `memory_events.jsonl` and
  `memory_ledger.json` (Improvement 1), `verify_events.jsonl` (Improvement 2), `checkpoint_events.jsonl`
  and `checkpoint_index.json` (Improvement 3). `python3 scoring/usage.py <job>` summarises them.
