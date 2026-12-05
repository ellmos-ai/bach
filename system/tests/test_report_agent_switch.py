"""tools/report_agent_switch.py: dry-run changes nothing, apply makes the agent, rollback restores byte for byte. A fake GUI API, no network."""
import argparse
import hashlib
import json
import sys
import types
from pathlib import Path

import pytest
from tools import report_agent_switch as switch


class FakeApi:
    """The few GUI endpoints the script uses, in memory."""

    def __init__(self):
        self.blueprints = {}  # id -> row
        self.slots = {}
        self.next_id = 100
        self.calls = []

    def call(self, method, path, body=None):
        self.calls.append((method, path.split("?")[0]))
        if method == "GET" and path == "/api/agent-studio/blueprints":
            return {"blueprints": list(self.blueprints.values())}
        if method == "POST" and path == "/api/agent-studio/blueprints":
            if "id" in body:
                row = self.blueprints[body["id"]]
                row.update(version=row["version"] + 1, governance=body["governance"], title=body["title"])
                return {"id": row["id"]}
            self.next_id += 1
            self.blueprints[self.next_id] = {"id": self.next_id, "version": 1, "name": body["name"], "title": body["title"],
                                             "description": body.get("description", ""), "persona_prompt": body["persona_prompt"],
                                             "governance": body["governance"]}
            return {"id": self.next_id}
        if method == "GET" and path == "/api/system/core-agents":
            return {"configuration_version": "v1", "agents": [dict(slot) for slot in self.slots.values()]}
        if method == "POST" and path.endswith("/materialize"):
            blueprint_id = int(path.split("/")[-2])
            slot_id = f"system-blueprint-{blueprint_id}"
            self.slots[slot_id] = {"id": slot_id, "execution": {"model": body["execution"]["model"]}}
            return {"slot_id": slot_id, "governance_binding": {"legacy": False, "refs": []}}
        if method == "DELETE" and path.startswith("/api/system/core-agents/"):
            self.slots.pop(path.rsplit("/", 1)[-1])
            return {}
        if method == "DELETE" and path.startswith("/api/agent-studio/blueprints/"):
            self.blueprints.pop(int(path.split("?")[0].rsplit("/", 1)[-1]))
            return {"success": True}
        raise AssertionError((method, path))


@pytest.fixture
def world(tmp_path, monkeypatch):
    fake = types.ModuleType("hub._services.governance_binding")
    fake.blueprint_sha256 = lambda row: hashlib.sha256(json.dumps(row["id"]).encode()).hexdigest()
    monkeypatch.setitem(sys.modules, "hub", types.ModuleType("hub"))
    monkeypatch.setitem(sys.modules, "hub._services", types.ModuleType("hub._services"))
    monkeypatch.setitem(sys.modules, "hub._services.governance_binding", fake)
    config = tmp_path / "telegram_chat.json"
    config.write_text(json.dumps({"backend": {"type": "ollama"}, "reports": {"enabled": True, "provider_name": "x", "agent_id": "worker-old"}},
                                 indent=2) + "\n", encoding="utf-8")
    config.chmod(0o600)
    site = tmp_path / "site-packages"
    site.mkdir()
    args = argparse.Namespace(
        name="berichts-agent-test", title="Berichts-Agent Test", backend="ollama", model="model-x", config=str(config),
        template_path=str(tmp_path / "foerderplaner" / "report-provider.json.template"), state_dir=str(tmp_path / "state"),
        bach_system=str(tmp_path), bach_root=str(tmp_path / "bach"), site_packages=str(site), force=False)
    return types.SimpleNamespace(api=FakeApi(), args=args, config=config, site=site, tmp=tmp_path)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def test_the_plan_names_every_step_and_leaves_the_old_agent_alone(world):
    lines = switch.plan_text(world.args, world.api, {}, json.loads(world.config.read_text(encoding="utf-8")))
    text = "\n".join(lines)
    assert "berichts-agent-test-basis: to create" in text and "agent_id=worker-old" in text
    assert "old agent worker-old: untouched" in text and "never the live file" in text
    assert world.api.calls == [], "planning reads nothing and changes nothing"


def test_the_template_holds_placeholders_only():
    def leaves(value):
        if isinstance(value, dict):
            for item in value.values():
                yield from leaves(item)
        elif isinstance(value, list):
            for item in value:
                yield from leaves(item)
        elif isinstance(value, str):
            yield value

    allowed = {"foerderplaner.private-runtime.v1", ".docx", ".txt", ".pdf"}
    assert all(text.startswith("TRAGE-EIN") or text in allowed for text in leaves(switch.TEMPLATE))
    assert "/" not in json.dumps({k: v for k, v in switch.TEMPLATE.items() if k != "source_roots"}).replace("TRAGE-EIN", "")


def test_apply_makes_slot_and_blueprints_and_points_the_config_to_the_slot(world):
    before = sha(world.config)
    switch.apply(world.args, world.api, world.config)
    config = json.loads(world.config.read_text(encoding="utf-8"))
    slot_id = next(iter(world.api.slots))
    assert config["reports"]["agent_id"] == slot_id and config["backend"] == {"type": "ollama"}
    names = {row["name"] for row in world.api.blueprints.values()}
    assert names == {"berichts-agent-test-basis", "berichts-agent-test"}
    agent = next(row for row in world.api.blueprints.values() if row["name"] == "berichts-agent-test")
    assert agent["governance"]["inherits_from"]["blueprint_id"] in world.api.blueprints, "pinned to the base blueprint"
    assert Path(world.args.template_path).is_file()
    if sys.platform != "win32":  # POSIX mode bits only
        assert Path(world.args.template_path).stat().st_mode & 0o777 == 0o600
    assert (world.site / "bach-report-control-root.pth").is_file()
    assert (Path(world.args.state_dir) / "chat-config.before").read_bytes() != world.config.read_bytes()
    assert hashlib.sha256((Path(world.args.state_dir) / "chat-config.before").read_bytes()).hexdigest() == before


def test_rollback_restores_the_config_byte_for_byte_and_removes_everything_it_made(world):
    before = sha(world.config)
    switch.apply(world.args, world.api, world.config)
    switch.rollback(world.args, world.api)
    assert sha(world.config) == before
    assert not world.api.slots and not world.api.blueprints
    assert not Path(world.args.template_path).exists()
    assert not list(world.site.iterdir()), "entry point files removed"
    assert not (Path(world.args.state_dir) / switch.STATE_NAME).exists()
    methods = [call for call in world.api.calls if call[0] == "DELETE"]
    assert methods[0][1].startswith("/api/system/core-agents/"), "the slot goes before the blueprints"


def test_rollback_refuses_when_the_config_changed_since_apply_unless_forced(world):
    before = sha(world.config)
    switch.apply(world.args, world.api, world.config)
    changed = json.loads(world.config.read_text(encoding="utf-8"))
    changed["extra"] = "someone edited this meanwhile"
    world.config.write_text(json.dumps(changed), encoding="utf-8")
    with pytest.raises(SystemExit, match="changed since"):
        switch.rollback(world.args, world.api)
    assert world.api.slots, "nothing was removed"
    world.args.force = True
    switch.rollback(world.args, world.api)
    assert sha(world.config) == before and not world.api.slots


def test_apply_refuses_to_run_twice_and_never_reuses_existing_blueprints(world):
    switch.apply(world.args, world.api, world.config)
    with pytest.raises(SystemExit, match="state file exists"):
        switch.apply(world.args, world.api, world.config)
    world2 = argparse.Namespace(**{**vars(world.args), "state_dir": str(world.tmp / "state2")})
    with pytest.raises(SystemExit, match="already exists"):
        switch.apply(world2, world.api, world.config)


def test_a_second_apply_after_a_midway_abort_is_refused_and_rollback_still_cleans_up(world):
    before = sha(world.config)
    real_call = world.api.call

    def failing(method, path, body=None):
        if path.endswith("/materialize"):
            raise RuntimeError("connection lost")
        return real_call(method, path, body)

    world.api.call = failing
    with pytest.raises(RuntimeError):
        switch.apply(world.args, world.api, world.config)
    state_file = Path(world.args.state_dir) / switch.STATE_NAME
    backup = Path(world.args.state_dir) / "chat-config.before"
    state_after_abort = state_file.read_bytes()
    assert world.api.blueprints, "the abort left blueprints behind"

    world.api.call = real_call
    with pytest.raises(SystemExit, match="state file exists"):
        switch.apply(world.args, world.api, world.config)
    assert state_file.read_bytes() == state_after_abort, "the state is not replaced by created={}"
    assert sha(backup) == before, "the backup of the original configuration survives"

    switch.rollback(world.args, world.api)
    assert not world.api.blueprints and not world.api.slots
    assert sha(world.config) == before
    assert not state_file.exists()


def test_a_blueprint_name_clash_stops_before_anything_is_written(world):
    switch.apply(world.args, world.api, world.config)
    world2 = argparse.Namespace(**{**vars(world.args), "state_dir": str(world.tmp / "state2")})
    with pytest.raises(SystemExit, match="already exists"):
        switch.apply(world2, world.api, world.config)
    assert not (world.tmp / "state2").exists(), "no state and no backup for a run that stopped at the name check"


@pytest.mark.parametrize("name", ["report-provider.json", "report-provider.json.template.bak", "x", ""])
def test_a_template_path_without_the_template_ending_is_refused(world, tmp_path, name):
    token = tmp_path / "token"
    token.write_text("t", encoding="utf-8")
    argv = ["--device-token-file", str(token), "--config", str(world.config), "--template-path", str(tmp_path / name)]
    with pytest.raises(SystemExit, match="must end in .template"):
        switch.main(argv)


def test_a_second_apply_after_a_failed_one_keeps_the_backup_and_rollback_cleans_up(world):
    before = world.config.read_bytes()
    world.site.rmdir()
    world.site.write_text("not a directory", encoding="utf-8")  # the entry point step fails after the configuration was written
    with pytest.raises(OSError):
        switch.apply(world.args, world.api, world.config)
    assert world.config.read_bytes() != before
    with pytest.raises(SystemExit, match="rollback"):
        switch.apply(world.args, world.api, world.config)
    assert (world.tmp / "state" / "chat-config.before").read_bytes() == before, "the retry must not overwrite the backup"
    world.args.site_packages = None
    switch.rollback(world.args, world.api)
    assert world.config.read_bytes() == before
    assert world.api.blueprints == {} and world.api.slots == {}


def test_the_plan_says_that_apply_refuses_an_existing_blueprint(world):
    rows = {"berichts-agent-test": {"id": 1}}
    text = "\n".join(switch.plan_text(world.args, world.api, rows, json.loads(world.config.read_text(encoding="utf-8"))))
    assert "berichts-agent-test: EXISTS" in text and "reused" not in text
