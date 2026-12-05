#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Switch the BACH report route to a template-made agent. Dry-run by default; --apply and --rollback change things.

Why: a report agent made by add_worker (dynamic worker) is refused by the report owner (provider_route_unverified): it needs an agent
made from a blueprint (materialized Living slot) whose governance binding is not legacy (inherits_from a pinned parent). This script
makes that agent through the GUI API, points reports.agent_id of the BACH chat configuration to it and writes a PLACEHOLDER template of
the private runtime configuration of the report provider. Nothing is started, no model is loaded, no key is read or written.

  apply:    1 base blueprint, 2 agent blueprint, 3 pin the agent blueprint to the base (inherits_from), 4 materialize the slot with the
            chosen execution profile, 5 reports.agent_id of the chat configuration (backup first), 6 the placeholder template,
            7 optional: make BACH's report client entry point visible to the venv (the operator CLI needs it).
  rollback: restores the chat configuration byte for byte (if nobody changed it since), removes the slot and both blueprints, removes
            the template and the entry point files it wrote. The old agent (a dynamic worker) is never touched by this script.
  The running service reads reports.agent_id at start: restart it afterwards (not done here).

Needs BACH's `system` directory importable (--bach-system) for the pin hash, a device token file for the GUI API and nothing else.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

STATE_NAME = "switch-state.json"
PERSONA = ("Förderbericht-Modellroute des BACH-Berichtshosts. Nur lokal, nur über die Provider-Schnittstelle; "
           "keine eigenen Aufgaben.")
TEMPLATE = {
    "schema_version": "foerderplaner.private-runtime.v1",
    "state_dir": "TRAGE-EIN: absoluter Pfad eines leeren Ordners (Rechte 700) fuer Zwischenstaende",
    "reference_key_file": "TRAGE-EIN: absoluter Pfad einer Datei mit mindestens 32 zufaelligen Bytes (Rechte 600)",
    "source_roots": [{
        "root_id": "TRAGE-EIN: Kurzname ohne Leerzeichen",
        "subject_ref": "TRAGE-EIN: sub_ plus 48 zufaellige Hexzeichen, eine Kennung je Kind",
        "path": "TRAGE-EIN: absoluter Pfad des Akten-Ordners",
        "extensions": [".docx", ".txt", ".pdf"],
        "anonymization_profile": "TRAGE-EIN: Name eines Eintrags aus anonymization_profiles",
    }],
    "templates": [{"template_id": "TRAGE-EIN: Kurzname", "path": "TRAGE-EIN: absoluter Pfad einer .docx-Vorlage"}],
    "anonymization_profiles": {
        "TRAGE-EIN: Profilname": {"profile_id": "TRAGE-EIN", "policy_version": "TRAGE-EIN"},
    },
}


class Api:
    def __init__(self, base: str, token: str) -> None:
        self.base, self.token = base.rstrip("/"), token

    def call(self, method: str, path: str, body: object | None = None) -> dict:
        data = None if body is None else json.dumps(body).encode("utf-8")
        request = urllib.request.Request(self.base + path, data=data, method=method, headers={
            "Authorization": "Bearer " + self.token, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                text = response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            raise SystemExit(f"{method} {path} -> HTTP {exc.code}: {exc.read().decode('utf-8', 'replace')[:300]}") from None
        return json.loads(text) if text else {}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def blueprint_rows(api: Api) -> dict[str, dict]:
    data = api.call("GET", "/api/agent-studio/blueprints")
    return {row["name"]: row for value in data.values() if isinstance(value, list) for row in value if isinstance(row, dict)}


def write_json_atomic(path: Path, value: object) -> None:
    payload = (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    tmp = path.with_name(path.name + ".tmp")
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
    tmp.write_bytes(payload)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def load_state(state_dir: Path) -> dict:
    path = state_dir / STATE_NAME
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def save_state(state_dir: Path, state: dict) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    write_json_atomic(state_dir / STATE_NAME, state)


def entrypoint_files(site_packages: Path) -> tuple[Path, Path, Path]:
    dist = site_packages / "bach_report_control-0.0.dist-info"
    return dist, dist / "METADATA", site_packages / "bach-report-control-root.pth"


def plan_text(args: argparse.Namespace, api: Api, rows: dict, config: dict) -> list[str]:
    reports = config.get("reports") or {}
    lines = [(f"chat configuration: reports.enabled={reports.get('enabled')} provider={reports.get('provider_name')} "
              f"agent_id={reports.get('agent_id')}")]
    for name in (args.name + "-basis", args.name):
        lines.append(f"blueprint {name}: " + ("EXISTS: --apply will refuse, choose another --name" if name in rows else "to create"))
    lines.append(f"materialize slot with backend={args.backend} model={args.model} mode=safe think=false")
    lines.append(f"set reports.agent_id -> the new slot (backup of the configuration first) in {args.config}")
    lines.append(f"write placeholder template {args.template_path} (never the live file {Path(args.template_path).with_suffix('')})")
    lines.append("entry point files in " + args.site_packages if args.site_packages else "entry point: not requested")
    lines.append("old agent " + str(reports.get("agent_id")) + ": untouched; restart of the service needed afterwards")
    return lines


def apply(args: argparse.Namespace, api: Api, config_path: Path) -> None:
    sys.path.insert(0, args.bach_system)
    from hub._services.governance_binding import (
        blueprint_sha256,
    )

    state_dir = Path(args.state_dir)
    state = load_state(state_dir)
    if state:
        # Also a half-finished earlier apply: a second one would replace the state by created={} and the backup by the
        # already changed configuration, and the blueprints made so far could no longer be rolled back.
        raise SystemExit("a state file exists (applied, or an earlier apply stopped midway); run --rollback first")
    rows = blueprint_rows(api)
    for name in (args.name + "-basis", args.name):
        if name in rows:
            raise SystemExit(f"blueprint {name} already exists; choose another --name (this script owns what it creates)")
    config = json.loads(config_path.read_text(encoding="utf-8"))
    state = {"config_before_sha256": sha256(config_path), "config_path": str(config_path), "applied": False, "created": {}}
    backup = state_dir / "chat-config.before"
    state_dir.mkdir(parents=True, exist_ok=True)
    backup.write_bytes(config_path.read_bytes())
    os.chmod(backup, 0o600)
    save_state(state_dir, state)

    api.call("POST", "/api/agent-studio/blueprints", {
        "name": args.name + "-basis", "title": "Berichtsroute Basis", "persona_role": "task_worker",
        "persona_prompt": "Gemeinsame Grundlage der Berichtsroute.", "modus": "casualis",
        "governance": {"tool_whitelist": ["task_manage"]}})
    base = blueprint_rows(api)[args.name + "-basis"]
    state["created"]["base_blueprint"] = {"id": base["id"]}
    save_state(state_dir, state)
    pin = {"blueprint_id": base["id"], "version": base["version"], "sha256": blueprint_sha256(base)}

    api.call("POST", "/api/agent-studio/blueprints", {
        "name": args.name, "title": args.title, "description": "Modellroute des Berichtshosts; keine eigenen Aufgaben.",
        "persona_role": "task_worker", "persona_prompt": PERSONA, "modus": "casualis", "contractus": {"turns": 6},
        "governance": {"tool_whitelist": ["task_manage"]}})
    agent = blueprint_rows(api)[args.name]
    state["created"]["agent_blueprint"] = {"id": agent["id"]}
    save_state(state_dir, state)
    api.call("POST", "/api/agent-studio/blueprints", {
        "id": agent["id"], "expected_version": agent["version"], "name": args.name, "title": agent["title"],
        "description": agent.get("description") or "", "persona_role": "task_worker", "persona_prompt": agent["persona_prompt"],
        "modus": "casualis", "contractus": {"turns": 6},
        "governance": {"tool_whitelist": ["task_manage"], "inherits_from": pin}})
    agent = blueprint_rows(api)[args.name]
    snapshot = api.call("GET", "/api/system/core-agents")
    result = api.call("POST", f"/api/agent-studio/blueprints/{agent['id']}/materialize", {
        "expected_version": agent["version"], "configuration_version": snapshot["configuration_version"],
        "execution": {"backend": args.backend, "model": args.model, "mode": "safe", "think": False}})
    slot_id = result.get("slot_id")
    binding = result.get("governance_binding") or {}
    if not slot_id or binding.get("legacy") is True:
        raise SystemExit(f"materialize gave no usable slot or a legacy binding: {slot_id} {binding}")
    state["created"]["slot_id"] = slot_id
    save_state(state_dir, state)

    config.setdefault("reports", {})["agent_id"] = slot_id
    write_json_atomic(config_path, config)
    state["config_after_sha256"] = sha256(config_path)
    save_state(state_dir, state)

    template = Path(args.template_path)
    if not template.exists():
        template.parent.mkdir(parents=True, exist_ok=True)
        write_json_atomic(template, TEMPLATE)
        state["created"]["template"] = str(template)
    if args.site_packages:
        dist, metadata, pth = entrypoint_files(Path(args.site_packages))
        if not dist.exists() and not pth.exists():
            dist.mkdir()
            metadata.write_text("Metadata-Version: 2.1\nName: bach-report-control\nVersion: 0.0\n", encoding="utf-8")
            (dist / "entry_points.txt").write_text(
                "[ellmos.report_clients]\nbach-control = bach_report_client:create_report_control_client\n", encoding="utf-8")
            pth.write_text(str(Path(args.bach_root).resolve()) + "\n", encoding="utf-8")
            state["created"]["entry_point"] = args.site_packages
    state["applied"] = True
    save_state(state_dir, state)

    print("readback:")
    slot = next((s for s in api.call("GET", "/api/system/core-agents")["agents"] if s.get("id") == slot_id), None)
    execution = (slot or {}).get("execution") or {}
    print("  slot", slot_id, "found" if slot else "MISSING", "| model:", execution.get("model") or (slot or {}).get("model"))
    print("  governance binding:", json.dumps(binding, ensure_ascii=False)[:200])
    print("  chat configuration agent_id:", json.loads(config_path.read_text(encoding="utf-8"))["reports"]["agent_id"])
    print("done. Restart the service so it reads the new reports.agent_id.")


def rollback(args: argparse.Namespace, api: Api) -> None:
    state_dir = Path(args.state_dir)
    state = load_state(state_dir)
    if not state:
        raise SystemExit("no state file: nothing to roll back")
    created = state.get("created", {})
    config_path = Path(state["config_path"])
    if config_path.is_file() and state.get("config_after_sha256") and sha256(config_path) != state["config_after_sha256"] \
            and not args.force:
        raise SystemExit("the chat configuration changed since --apply; nothing rolled back (use --force to restore anyway)")
    backup = state_dir / "chat-config.before"
    if backup.is_file() and state.get("config_after_sha256"):
        config_path.write_bytes(backup.read_bytes())
        print("chat configuration restored:", "byte-identical" if sha256(config_path) == state["config_before_sha256"] else "DIFFERS")
    slot_id = created.get("slot_id")
    if slot_id:
        snapshot = api.call("GET", "/api/system/core-agents")
        if any(s.get("id") == slot_id for s in snapshot["agents"]):
            api.call("DELETE", f"/api/system/core-agents/{slot_id}", {"configuration_version": snapshot["configuration_version"]})
            print("slot removed:", slot_id)
    rows = {row["id"]: row for row in blueprint_rows(api).values()}
    for key in ("agent_blueprint", "base_blueprint"):
        entry = created.get(key)
        if entry and entry["id"] in rows:
            api.call("DELETE", f"/api/agent-studio/blueprints/{entry['id']}?expected_version={rows[entry['id']]['version']}")
            print("blueprint removed:", entry["id"])
    if created.get("template") and Path(created["template"]).is_file():
        Path(created["template"]).unlink()
        print("template removed")
    if created.get("entry_point"):
        dist, metadata, pth = entrypoint_files(Path(created["entry_point"]))
        for target in (dist / "entry_points.txt", metadata, pth):
            target.unlink(missing_ok=True)
        if dist.is_dir():
            dist.rmdir()
        print("entry point files removed")
    (state_dir / STATE_NAME).unlink(missing_ok=True)
    print("rollback done (the old agent was never touched). Restart the service so it reads the restored configuration.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="print the plan (default)")
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--rollback", action="store_true")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--device-token-file", required=True, help="file with a device token of the target GUI (value never printed)")
    parser.add_argument("--config", default=str(Path.home() / ".config/bach/telegram_chat.json"), help="BACH chat configuration")
    parser.add_argument("--bach-system", help="BACH's system directory (for the pin hash)")
    parser.add_argument("--bach-root", help="BACH checkout root (holds bach_report_client.py); only for --site-packages")
    parser.add_argument("--site-packages", help="venv site-packages to make the report client entry point visible (optional)")
    parser.add_argument("--state-dir", default=str(Path.home() / ".bach/a13-report-agent-switch"))
    parser.add_argument("--name", default="berichts-agent-lokal")
    parser.add_argument("--title", default="Berichts-Agent lokal")
    parser.add_argument("--backend", default="ollama")
    parser.add_argument("--model", default="qwen3.8:27b-mlx", help="execution model of the report agent (check that it fits the reserve)")
    parser.add_argument("--template-path", default=str(Path.home() / ".config/foerderplaner/report-provider.json.template"))
    parser.add_argument("--force", action="store_true", help="rollback even if the chat configuration changed meanwhile")
    args = parser.parse_args(argv)
    api = Api(args.base_url, Path(args.device_token_file).read_text(encoding="utf-8").strip())
    config_path = Path(args.config)
    if not args.template_path.endswith(".template"):
        raise SystemExit("--template-path must end in .template (the live file next to it is never written)")
    if args.rollback:
        rollback(args, api)
        return 0
    if args.apply and not args.bach_system:
        raise SystemExit("--apply needs --bach-system")
    if args.apply and args.site_packages and not args.bach_root:
        raise SystemExit("--site-packages needs --bach-root")
    config = json.loads(config_path.read_text(encoding="utf-8"))
    rows = blueprint_rows(api)
    print("plan:")
    for line in plan_text(args, api, rows, config):
        print("  -", line)
    if not args.apply:
        print("dry-run only; nothing changed. Add --apply to execute (--rollback undoes it).")
        return 0
    apply(args, api, config_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
