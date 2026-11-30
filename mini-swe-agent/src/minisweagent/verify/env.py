"""Verification-in-the-loop: checks that the harness runs by itself and the agent cannot skip.

`VerifyingEnvironment` wraps the agent's environment. The agent still only has its bash action;
the harness adds four behaviours around it:

1. Submit gate. When the agent submits, the harness stops the cluster, parks everything the
   grader's copy of /app would lack, boots /app/start.sh on that clean state, runs the contract
   probes (including the destructive ones) and the dependency check, then restores the agent's
   state. A failing submit is refused with a short list of failures (enforce mode).
2. Regression alarm. After the agent restarts its cluster, a fast probe set is re-run; only
   probes that passed on an earlier run and fail now are reported.
3. One audit. When 65% of the time or cost budget is used and no gate has run yet, the full
   non-destructive probe set is run once on the live cluster.
4. Status line. Each observation carries the time and cost used, which only the harness knows.

Modes: "off" (this class is not used), "observe" (the gate runs silently at submit and is only
logged; nothing is shown and nothing is refused), "enforce" (all four behaviours).
Every hook fails open: an internal error is logged and the agent's action proceeds as usual.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

from minisweagent.exceptions import Submitted
from minisweagent.verify import cluster

HERE = Path(__file__).parent
WORK = Path("/tmp/harness")
TIME_LIMIT = 3000  # task.toml agent timeout; /app/timer.sh counts down from the same number
GATE_MIN_SECONDS = 270  # below this the gate is skipped: a replay could be cut off by the timeout
REFUSE_MIN_SECONDS = 360  # a refusal must leave the agent time to act on it
REFUSE_MIN_COST = 0.45
BASE_REFUSALS = 2  # always allowed; further ones only while the number of passing probes grows
MAX_REFUSALS = 5
BOOT_WAIT = 30
SHOWN_LINES = 8
ALARM_MIN_INTERVAL = 45
AUDIT_FRACTION = 0.65
PROBE_PYTHON = "/opt/test-venv/bin/python"  # ships with the task image; has a websockets client


class VerifyingEnvironment:
    def __init__(self, inner, agent, mode: str):
        self.inner, self.agent, self.mode = inner, agent, mode
        self.step = 0
        self.refusals = 0
        self.gates: list[dict] = []
        self.events: list[dict] = []
        self.live_pass: dict[str, int] = {}  # probe id -> last step at which it passed on the live cluster
        self.shown: Counter = Counter()
        self.last_pids: frozenset[int] = frozenset()
        self.last_alarm = 0.0
        self.last_check_step: int | None = None
        self.audit_done = False
        self.cluster_proc = None  # the start.sh the harness launched after its last gate
        self.started = time.time()
        # the judge is read once at start-up, so later edits to the installed files have no effect
        self.sources = {name: (HERE / name).read_text() for name in ("probes.py", "deps.py")}
        self.base_dists = WORK / "base_dists.json"
        self._guard(self._snapshot_base)

    def __getattr__(self, name):
        return getattr(self.inner, name)

    # ------------------------------------------------------------------ entry point
    def execute(self, action: dict, cwd: str = "", *, timeout: int | None = None) -> dict:
        self.step += 1
        try:
            out = self.inner.execute(action, cwd, timeout=timeout)
        except Submitted as submitted:
            try:
                refusal = self._on_submit(submitted)
            except Exception as e:  # noqa: BLE001  fail open: a harness bug must never block a submit
                self._event("gate_error", error=repr(e))
                raise submitted from None
            if refusal is None:
                raise
            return refusal
        if self.mode == "enforce":
            notes = self._guard(self._after_step) or []
            out["harness"] = "\n".join([*notes, self._status_line()])
        return out

    def serialize(self) -> dict:
        data = self.inner.serialize()
        data.setdefault("info", {})["verify"] = {"mode": self.mode, "refusals": self.refusals, "gates": self.gates, "events": len(self.events)}
        return data

    # ------------------------------------------------------------------ small helpers
    def _guard(self, fn):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            self._event("hook_error", hook=getattr(fn, "__name__", "?"), error=repr(e))
            return None

    def _event(self, kind: str, **data) -> None:
        event = {"event": kind, "step": self.step, "elapsed": round(self._elapsed()), "cost": round(self.agent.cost, 4), **data}
        self.events.append(event)
        out = getattr(self.agent.config, "output_path", None)
        try:
            with (Path(out).parent if out else WORK).joinpath("verify_events.jsonl").open("a") as f:
                f.write(json.dumps(event, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def _elapsed(self) -> float:
        age = cluster.container_age()
        return age if age is not None else time.time() - self.started

    def _cost_left(self) -> float:
        limit = self.agent.config.cost_limit
        return limit - self.agent.cost if limit > 0 else float("inf")

    def _status_line(self) -> str:
        line = f"[harness] time {self._elapsed() / 60:.0f}/{TIME_LIMIT // 60} min"
        if (limit := self.agent.config.cost_limit) > 0:
            line += f" | cost ${self.agent.cost:.2f}/${limit:.2f}"
        if self.last_check_step is not None:
            line += f" | harness last tested the cluster at step {self.last_check_step}"
        return line

    def _env(self) -> dict[str, str]:
        return os.environ | getattr(self.inner.config, "env", {})

    def _script(self, name: str) -> Path:
        WORK.mkdir(parents=True, exist_ok=True)
        fd, path = tempfile.mkstemp(suffix=".py", dir=WORK)
        os.write(fd, self.sources[name].encode())
        os.close(fd)
        return Path(path)

    def _probes(self, tier: str, deadline: float, only: list[str] | None = None) -> list[dict]:
        script, out = self._script("probes.py"), WORK / f"probes-{self.step}-{time.time():.0f}.json"
        python = PROBE_PYTHON if Path(PROBE_PYTHON).exists() else sys.executable
        cmd = [python, str(script), "--tier", tier, "--deadline", str(deadline), "--out", str(out)]
        try:
            subprocess.run(cmd + (["--only", ",".join(only)] if only else []), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=deadline + 100)
            return sorted(json.loads(out.read_text())["results"], key=lambda r: r["order"])
        finally:
            script.unlink(missing_ok=True)

    def _app_python(self) -> str | None:
        if (cluster.APP / "venv").exists() or (cluster.APP / ".venv").exists():
            return None  # the app brings its own interpreter; the clean boot covers that case
        return shutil.which("python3", path=self._env().get("PATH"))

    def _snapshot_base(self) -> None:
        if not self.base_dists.exists() and (python := self._app_python()):
            script = self._script("deps.py")
            subprocess.run([python, str(script), "--snapshot", str(self.base_dists)], stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
            script.unlink(missing_ok=True)

    def _deps(self) -> list[dict]:
        if not (python := self._app_python()):
            return []
        script = self._script("deps.py")
        try:
            r = subprocess.run([python, str(script), "--check", "--base", str(self.base_dists)], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
            return json.loads(r.stdout)["fails"]
        finally:
            script.unlink(missing_ok=True)

    @staticmethod
    def _failures(results: list[dict]) -> list[dict]:
        """Failed probes, plus what kept other probes from running: a failed setup request or a cluster too slow to finish."""
        fails, seen = [], set()
        for r in results:
            if r["status"] == "fail":
                fails.append(r)
            elif r["status"] == "skip" and r["msg"] not in seen:
                seen.add(r["msg"])
                if r["msg"].startswith("setup step failed"):
                    fails.append({**r, "msg": f"could not run: {r['msg']}"})
                elif "time limit" in r["msg"] and "slow" not in seen:
                    seen.add("slow")
                    fails.append({**r, "id": "speed", "area": "Performance", "msg": "the cluster answered too slowly for the probes to finish (requests hang or take seconds); every request must return promptly."})
        return fails

    def _lines(self, fails: list[dict]) -> list[str]:
        """At most SHOWN_LINES failure lines; items already shown twice give way to ones not shown yet."""
        order = sorted(range(len(fails)), key=lambda i: (self.shown[fails[i]["id"]] >= 2, i))
        picked = [fails[i] for i in sorted(order[:SHOWN_LINES])]
        for f in picked:
            self.shown[f["id"]] += 1
        lines = [f"FAIL {f['id']} [{f['area']}] {f['msg']}"[:330] for f in picked]
        rest = Counter(f["area"] for f in fails if f not in picked)
        if rest:
            lines.append(f"+{sum(rest.values())} more failing in: " + ", ".join(f"{a} ({n})" for a, n in rest.items()))
        return lines

    # ------------------------------------------------------------------ 1. submit gate
    def _on_submit(self, submitted: Submitted) -> dict | None:
        """Return a refusal observation, or None to accept the submit."""
        time_left = TIME_LIMIT - self._elapsed()
        fp = cluster.fingerprint()
        last = self.gates[-1] if self.gates else None
        outside_app = last and any(f["id"].startswith("deps.") for f in last["fails"])  # fixable without touching /app sources
        if last and last["fingerprint"] == fp and last["refused"] and not outside_app:
            if self.mode == "enforce" and self.refusals < BASE_REFUSALS and time_left >= REFUSE_MIN_SECONDS and self._cost_left() >= REFUSE_MIN_COST:
                self.refusals += 1
                self._event("submit_refused", reason="unchanged", refusals=self.refusals)
                text = f"SUBMIT NOT ACCEPTED. /app has not changed since the last harness check, so the same {last['n_fail']} failures remain. Fix at least the first failures listed in that check, then run the submit command again."
                return {"output": text, "returncode": 1, "exception_info": "", "extra": {"harness_event": "submit_refused"}}
            return self._accept(submitted, "unchanged since the last refused check")
        if time_left < GATE_MIN_SECONDS:
            return self._accept(submitted, "not checked: too little time left for a clean replay")
        gate = self._run_gate(fp)
        progress = last is None or gate["n_pass"] > last["n_pass"]
        refuse = (
            self.mode == "enforce"
            and gate["n_fail"] > 0
            and (self.refusals < BASE_REFUSALS or (progress and self.refusals < MAX_REFUSALS))
            and TIME_LIMIT - self._elapsed() >= REFUSE_MIN_SECONDS
            and self._cost_left() >= REFUSE_MIN_COST
        )
        gate["refused"] = refuse
        self.gates.append(gate)
        self._event("gate", **{k: v for k, v in gate.items() if k != "fails"}, fails=[f["id"] for f in gate["fails"]])
        self.last_check_step = self.step
        if not refuse:
            return self._accept(submitted, f"checked: {gate['n_pass']} passed, {gate['n_fail']} failed")
        self.refusals += 1
        state = "Your data is back in place and the harness started /app/start.sh again" + (
            f" (PID {gate['pid']}, output: /tmp/harness/start.log)" + ("." if gate["restarted"] else "; it does not answer /api/health on all three nodes yet.")
            if gate["pid"]
            else ", but it could not be executed."
        )
        text = "\n".join(
            [
                f"SUBMIT NOT ACCEPTED (harness check {len(self.gates)}). The harness stopped your cluster, ran /app/start.sh on a clean copy of /app (empty /app/data, as the grader starts it) and tested the API contract: {gate['n_pass']} probes passed, {gate['n_fail']} failed"
                + (f", {gate['n_skip']} could not run because an earlier step failed." if gate["n_skip"] else "."),
                *self._lines(gate["fails"]),
                f"{state} PIDs you saved before are gone. Fix the failures, the first ones first, then run the submit command again.",
            ]
        )
        return {"output": text, "returncode": 1, "exception_info": "", "extra": {"harness_event": "submit_refused"}}

    def _accept(self, submitted: Submitted, how: str) -> None:
        self._event("submit_accepted", how=how, refusals=self.refusals)
        if submitted.messages:
            submitted.messages[0].setdefault("extra", {})["verify"] = {"mode": self.mode, "verified": how, "refusals": self.refusals}
        return None

    def _run_gate(self, fp: str) -> dict:
        t0 = time.time()
        n = len(self.gates) + 1
        fails: list[dict] = []
        results: list[dict] = []
        restarted, proc = False, None
        if not (cluster.APP / "start.sh").is_file():
            fails.append({"id": "boot.start_sh", "area": "Boot", "msg": "/app/start.sh does not exist; the verifier launches the service by executing it."})
        elif cluster.kill_group(self.cluster_proc) or not cluster.stop_cluster():
            raise RuntimeError("could not free the cluster ports")
        else:
            if not os.access(cluster.APP / "start.sh", os.X_OK):
                fails.append({"id": "boot.executable", "area": "Boot", "msg": "/app/start.sh is not executable (chmod +x /app/start.sh); the verifier launches the service by executing it."})
            moved = cluster.move_aside(f"gate-{n}")
            try:
                log = WORK / f"replay-{n}.log"
                proc = cluster.start_cluster(self._env(), log)
                up = cluster.wait_healthy(BOOT_WAIT, proc)
                if len(up) < len(cluster.NODE_PORTS):
                    down = " ".join(f":{p}" for p in cluster.NODE_PORTS if p not in up)
                    fails.append({"id": "boot.health", "area": "Boot", "msg": f"after /app/start.sh on a clean /app (empty /app/data), GET /api/health did not return 200 {{\"status\":\"ok\"}} on {down} within {BOOT_WAIT} s. Last output of start.sh: {cluster.tail(log) or '(none)'}"})
                fails += self._guard(self._deps) or []
                if up:
                    results = self._probes("gate", 45)
                    retry = [r["id"] for r in results if r["status"] == "fail"]
                    if retry and time.time() - t0 < 75:  # a failure must repeat before it counts
                        again = {r["id"]: r for r in self._probes("gate", 30, retry)}
                        for r in results:
                            if r["id"] in again and again[r["id"]]["status"] == "pass":
                                r["status"], r["msg"] = "flaky", ""
                    fails += self._failures(results)
                    if proc is not None and proc.poll() is not None:
                        fails.insert(0, {"id": "boot.foreground", "area": "Boot", "msg": f"/app/start.sh exited (code {proc.returncode}) while the cluster was still being tested; it must stay in the foreground and keep the cluster alive."})
            finally:
                cluster.kill_group(proc)  # it may own no port (crash loop, still installing) and would outlive the gate
                cluster.stop_cluster()
                cluster.restore(moved)
                self.cluster_proc = cluster.start_cluster(self._env(), WORK / "start.log")
                restarted = len(cluster.wait_healthy(15, self.cluster_proc)) == len(cluster.NODE_PORTS)
                self.last_pids = cluster.node_pids()
        counts = Counter(r["status"] for r in results)
        return {
            "gate": n,
            "step": self.step,
            "fingerprint": fp,
            "seconds": round(time.time() - t0, 1),
            "n_pass": counts["pass"] + counts["flaky"],
            "n_fail": len(fails),
            "n_skip": counts["skip"] - sum(f["status"] == "skip" for f in fails if "status" in f),
            "n_error": counts["error"],
            "restarted": restarted,
            "pid": self.cluster_proc.pid if self.cluster_proc else None,
            "fails": [{"id": f["id"], "area": f["area"], "msg": f["msg"]} for f in fails],
        }

    # ------------------------------------------------------------------ 2. regression alarm, 3. audit
    def _after_step(self) -> list[str]:
        notes = []
        used = max(self._elapsed() / TIME_LIMIT, self.agent.cost / self.agent.config.cost_limit if self.agent.config.cost_limit > 0 else 0)
        if not self.audit_done and not self.gates and used >= AUDIT_FRACTION:
            self.audit_done = True
            notes += self._audit()
        pids = cluster.node_pids()
        if pids and pids != self.last_pids and time.time() - self.last_alarm >= ALARM_MIN_INTERVAL and len(cluster.healthy_ports(0.7)) == len(cluster.NODE_PORTS):
            self.last_pids, self.last_alarm = pids, time.time()
            notes += self._alarm()
        return notes

    def _record_live(self, results: list[dict]) -> None:
        for r in results:
            if r["status"] == "pass":
                self.live_pass[r["id"]] = self.step
        self.last_check_step = self.step

    def _alarm(self) -> list[str]:
        results = self._probes("fast", 10)
        broken = [r for r in results if r["status"] in ("fail", "skip") and r["id"] in self.live_pass and "time limit" not in r["msg"]]
        if broken:  # a regression must repeat, a few seconds later, before it is reported
            time.sleep(4)
            again = {r["id"]: r for r in self._probes("fast", 8, [r["id"] for r in broken])}
            broken = [r for r in broken if again.get(r["id"], r)["status"] in ("fail", "skip") and "time limit" not in again.get(r["id"], r)["msg"]]
        counts = Counter(r["status"] for r in results)
        self._event("alarm", n_pass=counts["pass"], n_fail=counts["fail"], n_skip=counts["skip"], regressions=[r["id"] for r in broken])
        failing = [r for r in broken if r["status"] == "fail"] or broken[:1]  # a skip is a consequence of a failed setup step
        report = [r for r in failing if self.shown[("reg", r["id"])] < 3][:4]
        lines = []
        for r in report:
            self.shown[("reg", r["id"])] += 1
            lines.append(f"- {r['id']} [{r['area']}] passed at step {self.live_pass[r['id']]}, now: {r['msg']}"[:300])
        self._record_live(results)
        if not lines:
            return []
        if len(broken) > len(report):
            lines.append(f"- {len(broken) - len(report)} more checks that passed earlier fail or cannot run now.")
        return ["REGRESSION: the harness re-tested the cluster after your restart. Checks that passed earlier fail now:", *lines]

    def _audit(self) -> list[str]:
        head = f"HARNESS AUDIT (runs once, {AUDIT_FRACTION:.0%} of the time or cost budget is used)."
        if not cluster.healthy_ports(1.0):
            self._event("audit", running=False)
            return [f"{head} Nothing answers GET /api/health on 127.0.0.1:8000-8002, so the cluster is not running. When you submit, the harness starts /app/start.sh on a clean /app and tests the API contract; a failing submit is not accepted."]
        results = self._probes("audit", 25)
        fails = (self._guard(self._deps) or []) + self._failures(results)
        counts = Counter(r["status"] for r in results)
        self._event("audit", running=True, n_pass=counts["pass"], n_fail=len(fails), n_skip=counts["skip"], fails=[f["id"] for f in fails])
        self._record_live(results)
        if not fails:
            return [f"{head} All {counts['pass']} contract probes pass on the running cluster."]
        return [
            f"{head} Contract probes on the running cluster: {counts['pass']} passed, {len(fails)} failed.",
            *self._lines(fails),
            "The same probes run on a clean /app when you submit, and a failing submit is not accepted.",
        ]
