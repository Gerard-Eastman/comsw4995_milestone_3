"""Checkpoints with rollback for mini-swe-agent (milestone 3, improvement 3).

After every command, if /app's source files changed, the harness saves a checkpoint of them (data,
venvs, databases and uploads are never copied or touched) and says so in a one-line <checkpoint>
block. The agent can list, diff and restore checkpoints with the `ckpt` command (cli.py), so a
change that broke working code can be undone instead of debugged from scratch.

With the submit gate on (verify_mode "enforce"), every harness check is recorded on the checkpoint
of the code it tested. A check that passes fewer probes than an earlier one gets a hint naming the
better checkpoint. When a submit is accepted after a check that passed fewer probes than an
earlier check, the harness restores the best checked code as the final /app.

Switched by `agent.enable_checkpoints` in the prompts yaml. Every hook fails open.
"""

import json
import sys
from pathlib import Path

from minisweagent.checkpoint import store
from minisweagent.exceptions import Submitted
from minisweagent.memory import link_on_path

BIN_FILES = {"store.py": Path(__file__).parent / "store.py", "cli.py": Path(__file__).parent / "cli.py",
             "cluster.py": Path(__file__).parent.parent / "verify" / "cluster.py"}


def wrap_checkpoints(env, agent, enabled: bool):
    """Wrap `env` with checkpoints unless they are switched off."""
    return CheckpointEnvironment(env, agent) if enabled else env


class CheckpointEnvironment:
    def __init__(self, inner, agent):
        self.inner, self.agent = inner, agent
        self.step = 0
        self.ready = False
        self.seen_gates = 0
        self.best: dict | None = None  # best harness check so far: {"gate", "n_pass", "n"}

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def execute(self, action: dict, cwd: str = "", *, timeout: int | None = None) -> dict:
        self.step += 1
        if not self.ready:
            self._guard(self._setup)
        try:
            out = self.inner.execute(action, cwd, timeout=timeout)
        except Submitted:
            if self.ready:
                self._guard(self._on_accept)
            raise
        if self.ready and (note := self._guard(self._after_step)):
            out["checkpoint"] = note
        return out

    def serialize(self) -> dict:
        data = self.inner.serialize()
        try:
            data.setdefault("info", {})["checkpoints"] = {"index": store.load(), "best_check": self.best}
        except Exception:  # noqa: BLE001
            pass
        return data

    # ------------------------------------------------------------------ hooks
    def _setup(self) -> None:
        bin_dir = store.HOME / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        for name, src in BIN_FILES.items():
            (bin_dir / name).write_text(src.read_text())
        script = bin_dir / "ckpt"
        script.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{bin_dir / "cli.py"}" "$@"\n')
        script.chmod(0o755)
        self.ready = True
        self._event("setup", on_path=link_on_path(script))

    def _after_step(self) -> str:
        notes = []
        index = store.load()
        fp = store.fingerprint()
        current = store.by_fingerprint(index, fp)
        if current is None and store.source_files():
            previous = index["checkpoints"][-1] if index["checkpoints"] else None
            current = store.snapshot(self.step, "auto")
            files = store.changed(previous, current)
            shown = ", ".join(files[:4]) + (f" and {len(files) - 4} more" if len(files) > 4 else "")
            undo = f" `ckpt restore {previous['n']}` undoes it;" if previous else ""
            notes.append(f"Checkpoint {current['n']} saved ({shown or 'no file changes'}).{undo} `ckpt list` shows all.")
            self._event("auto", n=current["n"], files=files)
        for gate in self._new_gates():  # a check that ran during this command tested the current code
            notes += self._on_gate(gate, current)
        self._copy_index()
        return "\n".join(notes)

    def _on_gate(self, gate: dict, current: dict | None) -> list[str]:
        number = self.seen_gates
        if current is None:
            self._event("gate_unmatched", gate=number)
            return []
        store.mark_gate(current["n"], number, gate["n_pass"])
        notes = []
        if self.best and gate["n_pass"] < self.best["n_pass"]:
            notes.append(
                f"Harness check {number} passed {gate['n_pass']} probes, fewer than check {self.best['gate']} "
                f"({self.best['n_pass']}, checkpoint {self.best['n']}). `ckpt diff {self.best['n']} --stat` shows what changed "
                f"since then; `ckpt restore {self.best['n']}` goes back to it."
            )
        if self.best is None or gate["n_pass"] > self.best["n_pass"]:
            self.best = {"gate": number, "n_pass": gate["n_pass"], "n": current["n"]}
        self._event("gate", gate=number, n_pass=gate["n_pass"], n=current["n"], best=self.best)
        return notes

    def _on_accept(self) -> None:
        """A submit was accepted. If its harness check passed fewer probes than an earlier one, ship the better code."""
        gates = self._gates()
        if not gates or self.best is None:
            return
        final = gates[-1]
        checked_now = len(gates) > self.seen_gates  # the gate ran on this submit, so on the current code
        if not checked_now:  # accepted without a new check: only trust the last check if the code is unchanged
            marked = [c for c in store.load()["checkpoints"] if c["gate"] == len(gates)]
            if not marked or marked[-1]["fingerprint"] != store.fingerprint():
                self._event("final_unchecked", best=self.best)
                return
        if final["n_pass"] >= self.best["n_pass"]:
            self._event("final_kept", n_pass=final["n_pass"], best=self.best)
            return
        backup, removed, written = store.restore(self.best["n"], self.step)
        self._event("final_restored", final_pass=final["n_pass"], best=self.best, backup=backup["n"], removed=removed, written=written)
        self._copy_index()

    # ------------------------------------------------------------------ helpers
    def _verify_env(self):
        env = self.inner
        while env is not None:
            if "gates" in vars(env):
                return env
            env = vars(env).get("inner")
        return None

    def _gates(self) -> list[dict]:
        v = self._verify_env()
        return v.gates if v is not None else []

    def _new_gates(self) -> list[dict]:
        gates = self._gates()
        new = gates[self.seen_gates :]
        for gate in new:
            self.seen_gates += 1
            yield gate

    def _out_dir(self) -> Path | None:
        out = getattr(self.agent.config, "output_path", None)
        return Path(out).parent if out else None

    def _copy_index(self) -> None:
        if (d := self._out_dir()) is not None:
            (d / "checkpoint_index.json").write_text(json.dumps(store.load(), indent=1))

    def _event(self, kind: str, **data) -> None:
        if (d := self._out_dir()) is None:
            return
        with (d / "checkpoint_events.jsonl").open("a") as f:
            f.write(json.dumps({"event": kind, "step": self.step, "cost": round(self.agent.cost, 4), **data}) + "\n")

    def _guard(self, fn):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001  fail open: checkpoints must never break a command
            try:
                self._event("error", error=repr(e))
            except Exception:  # noqa: BLE001
                pass
            return None
