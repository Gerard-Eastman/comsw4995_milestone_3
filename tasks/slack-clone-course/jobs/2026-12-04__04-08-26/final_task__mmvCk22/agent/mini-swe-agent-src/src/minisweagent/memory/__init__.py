"""Requirement-ledger memory for mini-swe-agent (milestone 3, improvement 1).

When the agent starts, the harness splits the task's contract (from "## Overview" to the end) into
numbered requirements and keeps them in a ledger file outside /app. The agent reads and updates it
with the `mem` command (see cli.py). After every command the harness appends a short <memory>
block: how many requirements are done, skipped and open, which sections are still open, which open
items name a route that does not appear in /app's code yet, and the agent's last notes. Every
FULL_EVERY commands the block lists every open requirement. The agent never has to scroll back to
the task text to know what is left.

Switched by `agent.enable_memory` in the prompts yaml. Every hook fails open.
"""

import json
import sys
from pathlib import Path

from minisweagent.memory import ledger

FULL_EVERY = 15


def link_on_path(script: Path) -> str | None:
    """Put `script` on PATH by name (/usr/local/bin, else ~/.local/bin). Returns the link made, if any."""
    for d in (Path("/usr/local/bin"), Path.home() / ".local" / "bin"):
        link = d / script.name
        try:
            if link.is_symlink() and link.resolve() == script.resolve():
                return str(link)
            if not link.exists() and d.is_dir():
                link.symlink_to(script)
                return str(link)
        except OSError:
            continue
    return None


def wrap_memory(env, agent, enabled: bool):
    """Wrap `env` with the memory unless it is switched off."""
    return MemoryEnvironment(env, agent) if enabled else env


class MemoryEnvironment:
    def __init__(self, inner, agent):
        self.inner, self.agent = inner, agent
        self.step = 0
        self.ready = False
        self.last_full = -FULL_EVERY

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def execute(self, action: dict, cwd: str = "", *, timeout: int | None = None) -> dict:
        self.step += 1
        if not self.ready:
            self._guard(self._setup)
        out = self.inner.execute(action, cwd, timeout=timeout)
        if self.ready and (text := self._guard(lambda: self._render(action))):
            out["memory"] = text
        return out

    def serialize(self) -> dict:
        data = self.inner.serialize()
        try:
            state = ledger.load()
            data.setdefault("info", {})["memory"] = {"items": len(state["items"]), "status": state["status"], "notes": state["notes"]}
        except Exception:  # noqa: BLE001
            pass
        return data

    def _setup(self) -> None:
        state = ledger.init(self.agent.extra_template_vars.get("task", ""))
        for name in ("ledger.py", "cli.py"):
            (ledger.HOME / name).write_text((Path(__file__).parent / name).read_text())
        script = ledger.HOME / "mem"
        script.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{ledger.HOME / "cli.py"}" "$@"\n')
        script.chmod(0o755)
        self.ready = bool(state["items"])
        self._event("setup", items=len(state["items"]), on_path=link_on_path(script))

    def _render(self, action: dict) -> str:
        state = ledger.load()
        command = action.get("command", "")
        full = self.step - self.last_full >= FULL_EVERY and not command.lstrip().startswith("mem show")
        if full:
            self.last_full = self.step
        text = ledger.summary(state, ledger.app_source(), full)
        self._event("render", full=full, mem_command=command.lstrip().startswith("mem"),
                    done=sum(v == "done" for v in state["status"].values()),
                    skipped=sum(v == "skip" for v in state["status"].values()), notes=len(state["notes"]))
        self._copy_state(state)
        return text

    def _out_dir(self) -> Path | None:
        out = getattr(self.agent.config, "output_path", None)
        return Path(out).parent if out else None

    def _copy_state(self, state: dict) -> None:
        if (d := self._out_dir()) is not None:
            (d / "memory_ledger.json").write_text(json.dumps(state, ensure_ascii=False, indent=1))

    def _event(self, kind: str, **data) -> None:
        if (d := self._out_dir()) is None:
            return
        with (d / "memory_events.jsonl").open("a") as f:
            f.write(json.dumps({"event": kind, "step": self.step, "cost": round(self.agent.cost, 4), **data}) + "\n")

    def _guard(self, fn):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001  fail open: memory must never break a command
            try:
                self._event("error", error=repr(e))
            except Exception:  # noqa: BLE001
                pass
            return None
