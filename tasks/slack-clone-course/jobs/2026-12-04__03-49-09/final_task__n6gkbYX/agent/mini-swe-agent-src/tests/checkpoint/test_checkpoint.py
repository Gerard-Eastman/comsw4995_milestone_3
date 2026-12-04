import types

import pytest

from minisweagent import checkpoint
from minisweagent.checkpoint import cli, store
from minisweagent.exceptions import Submitted
from minisweagent.verify import cluster


@pytest.fixture
def app(tmp_path, monkeypatch):
    root = tmp_path / "app"
    (root / "data").mkdir(parents=True)
    monkeypatch.setattr(cluster, "APP", root)
    monkeypatch.setattr(store, "APP", root)
    monkeypatch.setattr(store, "HOME", tmp_path / "ckpt")
    monkeypatch.setattr(store, "INDEX", tmp_path / "ckpt" / "index.json")
    monkeypatch.setattr(checkpoint, "link_on_path", lambda script: None)
    return root


def write(root, files):
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)


def test_snapshot_restore_diff_keep_data(app):
    write(app, {"server.py": "v1", "static/app.js": "a", "data/db.json": "rows", "state.json": "{}", "requirements.txt": "aiohttp", "notes.txt": "n"})
    first = store.snapshot(1, "auto")
    assert first["files"] == ["requirements.txt", "server.py", "static/app.js"]
    write(app, {"server.py": "v2", "extra.py": "new", "data/db.json": "more rows", "state.json": "{\"users\": 1}"})
    assert "server.py: edited, +1 -1" in store.diff(first["n"], stat=True)
    assert "extra.py: added" in store.diff(first["n"], stat=True)
    backup, removed, written = store.restore(first["n"], 5)
    assert (removed, written) == (["extra.py"], ["server.py"])
    assert (app / "server.py").read_text() == "v1"
    assert (app / "data/db.json").read_text() == "more rows"
    assert (app / "state.json").read_text() == '{"users": 1}'
    assert store.find(store.load(), backup["n"])["kind"] == "backup"
    assert store.diff(first["n"]) == f"/app's source files are the same as checkpoint {first['n']}."


def test_auto_checkpoints_are_pruned_but_others_kept(app, monkeypatch):
    monkeypatch.setattr(store, "MAX_AUTO", 2)
    write(app, {"a.py": "0"})
    store.snapshot(0, "manual", "keep me")
    for i in range(1, 5):
        write(app, {"a.py": str(i)})
        store.snapshot(i, "auto")
    kinds = [(c["n"], c["kind"]) for c in store.load()["checkpoints"]]
    assert kinds == [(1, "manual"), (4, "auto"), (5, "auto")]
    assert not (store.HOME / "2").exists()


def test_cli(app, capsys):
    write(app, {"server.py": "v1"})
    assert cli.main(["save", "before", "refactor"]) == 0
    write(app, {"server.py": "v2"})
    assert cli.main(["list"]) == 0
    assert "saved by you, before refactor" in capsys.readouterr().out
    assert cli.main(["restore", "9"]) == 1
    assert cli.main(["restore", "1"]) == 0
    assert (app / "server.py").read_text() == "v1"


class FakeGate:
    """Stands in for the verify harness: records a check with a probe count on every submit.
    A score of None accepts the submit without a check (as the harness does when time is short)."""

    def __init__(self, scores):
        self.gates, self.scores = [], list(scores)

    def execute(self, action, cwd="", *, timeout=None):
        if action["command"] != "submit":
            return {"output": "", "returncode": 0}
        score = self.scores.pop(0)
        if score is None:
            raise Submitted({"role": "exit", "content": "", "extra": {}})
        n_pass, refused = score
        self.gates.append({"fingerprint": cluster.fingerprint(), "n_pass": n_pass, "refused": refused})
        if refused:
            return {"output": "SUBMIT NOT ACCEPTED", "returncode": 1}
        raise Submitted({"role": "exit", "content": "", "extra": {}})


def test_worse_final_check_ships_best_checked_code(app):
    agent = types.SimpleNamespace(config=types.SimpleNamespace(output_path=None), cost=0.0)
    env = checkpoint.CheckpointEnvironment(FakeGate([(44, True), (33, True), (33, False)]), agent)
    write(app, {"server.py": "good"})
    assert "Checkpoint 1 saved (server.py)" in env.execute({"command": "edit"})["checkpoint"]
    env.execute({"command": "submit"})
    write(app, {"server.py": "slow fix", "cache.py": "x"})
    env.execute({"command": "edit"})
    hint = env.execute({"command": "submit"})["checkpoint"]
    assert "fewer than check 1 (44, checkpoint 1)" in hint
    with pytest.raises(Submitted):
        env.execute({"command": "submit"})
    assert (app / "server.py").read_text() == "good"
    assert not (app / "cache.py").exists()


def test_better_final_check_is_kept(app):
    agent = types.SimpleNamespace(config=types.SimpleNamespace(output_path=None), cost=0.0)
    env = checkpoint.CheckpointEnvironment(FakeGate([(30, True), (40, False)]), agent)
    write(app, {"server.py": "v1"})
    env.execute({"command": "submit"})
    write(app, {"server.py": "v2"})
    with pytest.raises(Submitted):
        env.execute({"command": "submit"})
    assert (app / "server.py").read_text() == "v2"


def agent():
    return types.SimpleNamespace(config=types.SimpleNamespace(output_path=None), cost=0.0)


def test_data_writes_make_no_checkpoint(app):
    env = checkpoint.CheckpointEnvironment(FakeGate([]), agent())
    write(app, {"server.py": "v1"})
    assert "Checkpoint 1 saved" in env.execute({"command": "edit"})["checkpoint"]
    write(app, {"state.json": "{1}", "server.log": "x", "data/x.db": "y"})
    assert "checkpoint" not in env.execute({"command": "run"})
    assert len(store.load()["checkpoints"]) == 1


def test_unchecked_final_code_is_kept(app):
    env = checkpoint.CheckpointEnvironment(FakeGate([(44, True), (20, True), None]), agent())
    write(app, {"server.py": "good"})
    env.execute({"command": "submit"})
    write(app, {"server.py": "worse"})
    env.execute({"command": "submit"})
    write(app, {"server.py": "new, never checked"})
    with pytest.raises(Submitted):
        env.execute({"command": "submit"})
    assert (app / "server.py").read_text() == "new, never checked"


def test_accepted_unchanged_after_worse_check_ships_best(app):
    env = checkpoint.CheckpointEnvironment(FakeGate([(44, True), (20, True), None]), agent())
    write(app, {"server.py": "good"})
    env.execute({"command": "submit"})
    write(app, {"server.py": "worse"})
    env.execute({"command": "submit"})
    with pytest.raises(Submitted):
        env.execute({"command": "submit"})
    assert (app / "server.py").read_text() == "good"
