# Milestone 3 report

- Name(s): Gerard Eastman IV, Genrui Zhang
- UNI(s): gle2107, gz2430

## 1. Implementation

### Improvement 1

- **What it is:** _(memory, to be filled in by Gerard)_
- **Why/how it is new:**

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
     and reports only probes that passed before and fail now.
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

## 2. Experiments

All runs use an empty `/spec`. "Probes" is the number of the 49 harness probes that pass on the
final `/app` in a fresh container. "M2 rules" is our milestone 2 check suite (about 219 rules for
components A to E), which the agent never sees in these runs. Both are computed after the run by
`scoring/grade.sh`; the per-run results are in `scoring/grades/`.

| Setting | Repeat | Job folder | Check results | Cost | Ran checks (times) | Submitted with failures? | Problems |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Baseline | 1 | `2026-11-29__22-00-16` | probes 20/49, M2 rules 7/220 | $0.13 | 0 (no checks given) | yes: 24 probes failing | submitted after 25 steps, 5 minutes |
| Baseline | 2 | `2026-11-29__22-06-10` | probes 8/49, M2 rules 15/218 | $0.12 | 0 (no checks given) | yes: `GET /` fails and 40 probes cannot run | submitted after 23 steps |
| Improvement 1 only | 1 | | | | | | |
| Improvement 1 only | 2 | | | | | | |
| Improvement 2 only | 1 | `2026-11-29__23-11-32` | probes 41/49, M2 rules 22/219 | $0.91 | harness: 6 gates, 10 re-tests | yes: 8 failing, after 5 refusals | no IRC registration, no Redis respawn |
| Improvement 2 only | 2 | `2026-11-29__23-12-12` | probes 34/49, M2 rules 32/219 | $1.27 | harness: 5 gates, 16 re-tests | yes: 7 failing, after 4 refusals | the last fix broke 11 probes that passed in the gate before |
| All improvements | 1 | | | | | | |
| All improvements | 2 | | | | | | |

Practice runs, kept in `tasks/slack-clone-course/jobs/practice/` and not used for the comparison,
because the harness code changed after each of them:

| Run | Job folder | Result | What it led to |
| --- | --- | --- | --- |
| pilot | `2026-11-29__21-59-32` | 95 steps, $1.29, refused twice (43, 47, then 49 of 49), probes 49/49, M2 rules 53/218 | code review fixes (timestamp format, `start.sh` without shebang, resilience waits) |
| vil-1 | `2026-11-29__22-37-17` | 107 steps, $1.57, refused 5 times (17 to 34 probes), M2 rules 9/220 | none |
| vil-2 | `2026-11-29__22-37-57` | 49 steps, $0.38, accepted at the first submit with only 4 probes run | bug: probes blocked by a hanging register request were not counted as failures; fixed before the two formal runs |

## 3. Analysis

### Improvement 1

1. **Does it help?**
2. **Did the agent use it?**
3. **Why or why not?**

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

### Do the improvements work well together?

_(to be filled in after the "All improvements" runs)_

## 4. Replay instructions

- **Files changed or added:**
  - `mini-swe-agent/src/minisweagent/verify/` (new: `__init__.py`, `env.py`, `cluster.py`,
    `deps.py`, `probes.py`)
  - `mini-swe-agent/src/minisweagent/agents/default.py` (`verify_mode` setting and the wrapper)
  - `tasks/slack-clone-course/course-staff-files/final_task/agent_llm_config/mswea-openai-gpt-5.6-luna-no-reasoning.yaml`
    (`verify_mode: "enforce"`, prompt text, `<harness>` block in the observation template)
  - _(improvement 1 files, to be added)_
- **Setup steps:** the usual ones from the README (Docker, `uv`, the key in `dev.env`, the `spec`
  link to `milestone-3-specs`). Improvement 2 needs no extra setup: it is installed with
  `mini-swe-agent` on every run and uses only tools that are in the task image. Keep
  `verify_mode: "enforce"` in the yaml, with the quotes. For a baseline run set it to `"off"`,
  which gives the same prompt and observations as the unmodified repo.
- **Commands:**

  ```bash
  cd tasks/slack-clone-course/student-files
  ln -sfn ../course-staff-files/final_task/environment/milestone-specs/milestone-3-specs spec
  ./run_student_openai.sh 3
  ```

  The harness events of a run are in `<job>/<trial>/agent/verify_events.jsonl`.
