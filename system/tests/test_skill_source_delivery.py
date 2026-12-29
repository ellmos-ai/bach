import hashlib
from pathlib import Path

import pytest

from hub._services import skill_source_service as source
from hub._services.chat import slots_config


def make_skill(root, name="example", text="Erstelle einen ausführlichen Überblick.\n"):
    target = root / "dev" / name / "SKILL.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("---\nname: Example\nversion: v2.3.1\ndescription: Aktuelle Anleitung\n---\n" + text, encoding="utf-8")
    return target


def test_catalog_uses_real_version_and_excludes_archive(tmp_path):
    make_skill(tmp_path)
    make_skill(tmp_path / "_archive", "stale")
    catalog = source.source_catalog([tmp_path])
    assert set(catalog) == {"example"}
    assert catalog["example"]["version"] == "v2.3.1"
    assert len(catalog["example"]["source_version"]) == 64


def test_catalog_excludes_synced_cache_and_sanitizes_uuid_folder_category(tmp_path):
    root = tmp_path / "skills"
    make_skill(root, "clean-skill")
    synced = root / "synced" / "a1b2c3d4-1111-2222-3333-444455556666" / "bach-vanilla" / "SKILL.md"
    synced.parent.mkdir(parents=True, exist_ok=True)
    synced.write_text("---\nname: bach-vanilla\ndescription: Remote sync copy\n---\nBody\n", encoding="utf-8")
    uuid_parent = root / "019e0954-7a2b-7000-8000-112233445566" / "uuid-skill" / "SKILL.md"
    uuid_parent.parent.mkdir(parents=True, exist_ok=True)
    uuid_parent.write_text("---\nname: UUID Hosted Skill\ndescription: Local skill\n---\nBody\n", encoding="utf-8")

    catalog = source.source_catalog([root])
    assert "bach-vanilla" not in catalog
    assert catalog["clean-skill"]["category"] == "dev"
    assert catalog["uuid-skill"]["category"] == "general"


def test_catalog_reads_version_category_and_language_from_metadata_block(tmp_path):
    target = tmp_path / "dev" / "meta-skill" / "SKILL.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "---\n"
        "name: meta-skill\n"
        "version: 0.9.0\n"
        'description: "Metadaten-Skill"\n'
        "metadata:\n"
        "  version: 2.5.0\n"
        "  category: custom-cat\n"
        "  language: de\n"
        "---\n# Meta Skill\n",
        encoding="utf-8",
    )
    catalog = source.source_catalog([tmp_path], requested_locale="de")
    assert catalog["meta-skill"]["version"] == "2.5.0"
    assert catalog["meta-skill"]["category"] == "custom-cat"
    assert catalog["meta-skill"]["resolved_locale"] == "de"


def test_locale_resolver_prefers_requested_base_then_english_without_other_locale(tmp_path):
    root = tmp_path / "skills"
    variants = {
        "example-de": ("de", "Deutsche Anleitung"),
        "example-en": ("en", "English guide"),
        "example-fr": ("fr", "Guide français"),
    }
    for directory, (locale, body) in variants.items():
        path = root / "guides" / directory / "SKILL.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            f"---\nid: example\nname: Example\nlanguage: {locale}\nversion: 1.0\n---\n{body}\n",
            encoding="utf-8",
        )

    german = source.source_catalog([root], requested_locale="de-DE")["example"]
    assert german["resolved_locale"] == "de"
    assert german["requested_locale"] == "de-de"
    assert german["fallback_used"] is True
    assert source.read_skill("example", roots=[root], requested_locale="de-DE")["content"].splitlines()[-1] == "Deutsche Anleitung"

    english = source.source_catalog([root], requested_locale="en")['example']
    assert english["resolved_locale"] == "en" and english["fallback_used"] is False

    french = source.source_catalog([root], requested_locale="fr-FR")['example']
    assert french["resolved_locale"] == "fr"

    unresolved = source.source_catalog([root], requested_locale="es", include_unresolved=True)['example']
    assert unresolved["missing_locale"] is False
    assert unresolved["resolved_locale"] == "en"  # English is the only permitted fallback.

    only_french = tmp_path / "only-french"
    path = only_french / "guides" / "only-fr" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text("---\nid: only\nlanguage: fr\n---\nBonjour\n", encoding="utf-8")
    assert source.source_catalog([only_french], requested_locale="de") == {}
    missing = source.source_catalog([only_french], requested_locale="de", include_unresolved=True)["only"]
    assert missing["missing_locale"] is True
    assert missing["available_locales"] == ["fr"]


def test_declared_language_subfolders_fold_only_to_verified_parent_skill(tmp_path):
    root = tmp_path / "workspace" / "skills"
    parent = root / "docs-analysis"
    parent.mkdir(parents=True)
    (parent / "SKILL.md").write_text(
        "---\nname: docs-analysis\nlanguage: de\nversion: 1.0\n---\nDeutsche Basis\n",
        encoding="utf-8",
    )
    en_path = parent / "EN" / "SKILL.md"
    en_path.parent.mkdir()
    en_path.write_text(
        "---\nname: docs-analysis\nlanguage: en\nversion: 2.0\n---\nEnglish variant\n",
        encoding="utf-8",
    )
    es_path = parent / "ES" / "SKILL.md"
    es_path.parent.mkdir()
    es_path.write_text(
        "---\nname: docs-analysis\nlanguage: es\nversion: 2.1\n---\nSpanish variant\n",
        encoding="utf-8",
    )

    standalone = root / "en" / "SKILL.md"
    standalone.parent.mkdir()
    standalone.write_text("---\nname: en\nversion: 1.0\n---\nStandalone skill\n", encoding="utf-8")

    explicit_path = parent / "JA" / "SKILL.md"
    explicit_path.parent.mkdir()
    explicit_path.write_text(
        "---\nname: docs-analysis\ncanonical_skill_id: docs-ja-special\nlanguage: ja\n---\nExplicit ID\n",
        encoding="utf-8",
    )

    mismatch_path = parent / "FR" / "SKILL.md"
    mismatch_path.parent.mkdir()
    mismatch_path.write_text(
        "---\nname: translation\nlanguage: fr\n---\nWrong identity\n", encoding="utf-8"
    )

    catalog = source.source_catalog([root], requested_locale="en")
    assert set(catalog) == {"docs-analysis", "en"}
    skill = catalog["docs-analysis"]
    assert skill["resolved_locale"] == "en"
    assert skill["available_locales"] == ["de", "en", "es"]
    assert Path(skill["path"]).relative_to(skill["root"]).as_posix() == "docs-analysis/EN/SKILL.md"
    assert skill["source_version"] == hashlib.sha256(en_path.read_bytes()).hexdigest()
    assert Path(catalog["en"]["path"]).relative_to(catalog["en"]["root"]).as_posix() == "en/SKILL.md"
    japanese = source.source_catalog([root], requested_locale="ja")["docs-ja-special"]
    assert Path(japanese["path"]).relative_to(japanese["root"]).as_posix() == "docs-analysis/JA/SKILL.md"
    french = source.source_catalog([root], requested_locale="fr")["FR"]
    assert Path(french["path"]).relative_to(french["root"]).as_posix() == "docs-analysis/FR/SKILL.md"


def test_language_folder_requires_declared_matching_language_and_parent_file(tmp_path):
    root = tmp_path / "skills"
    skill = root / "docs-analysis"
    en = skill / "EN" / "SKILL.md"
    en.parent.mkdir(parents=True)
    en.write_text("---\nname: docs-analysis\nlanguage: es\n---\nMismatch\n", encoding="utf-8")
    assert set(source.source_catalog([root], requested_locale="es")) == {"EN"}

    en.write_text("---\nname: docs-analysis\nlanguage: en\n---\nNo parent source\n", encoding="utf-8")
    assert set(source.source_catalog([root])) == {"EN"}


def test_language_variant_fallback_reads_unquoted_colon_descriptions(tmp_path):
    root = tmp_path / "workspace" / "skills"
    parent = root / "docs-analysis"
    parent.mkdir(parents=True)
    parent_text = (
        "---\n"
        "name: docs-analysis\n"
        "canonical_skill_id: docs-analysis-canonical\n"
        "description: Document requirements analysis: Parent source.\n"
        "language: de\n"
        "---\nDeutsche Basis\n"
    )
    child_text = (
        "---\n"
        "name: docs-analysis\n"
        "description: Document requirements analysis: Analyzes policies.\n"
        "language: en\n"
        "---\nEnglish variant\n"
    )
    (parent / "SKILL.md").write_text(parent_text, encoding="utf-8")
    child = parent / "EN" / "SKILL.md"
    child.parent.mkdir()
    child.write_text(child_text, encoding="utf-8")

    parent_meta = source._metadata(parent_text)
    child_meta = source._metadata(child_text)
    assert parent_meta["canonical_skill_id"] == "docs-analysis-canonical"
    assert parent_meta["description"] == "Document requirements analysis: Parent source."
    assert child_meta["name"] == "docs-analysis" and child_meta["language"] == "en"
    assert child_meta["description"] == "Document requirements analysis: Analyzes policies."

    catalog = source.source_catalog([root], requested_locale="en")
    assert set(catalog) == {"docs-analysis-canonical"}
    skill = catalog["docs-analysis-canonical"]
    assert skill["resolved_locale"] == "en"
    assert skill["available_locales"] == ["de", "en"]
    assert Path(skill["path"]).relative_to(skill["root"]).as_posix() == "docs-analysis/EN/SKILL.md"
    assert skill["source_version"] == hashlib.sha256(child.read_bytes()).hexdigest()


def test_skill_symbol_is_current_source_metadata_and_part_of_historical_version(tmp_path, monkeypatch):
    own = tmp_path / 'own'
    monkeypatch.setenv('BACH_USER_SKILLS_ROOT', str(own))
    first = '---\nname: Grüße\nsymbol: wissen\n---\n# Inhalt\n'
    saved = source.save_skill('example', first, '0', roots=[], write_root=own, guard=lambda p: None)
    assert saved['symbol'] == 'wissen'
    source.save_skill('example', first.replace('wissen', 'scripts'), saved['source_version'],
                      roots=[own], write_root=own, guard=lambda p: None)
    assert source.read_skill_history('example', saved['source_version'])['symbol'] == 'wissen'


def test_pinned_skill_content_is_in_actual_worker_prompt(tmp_path, monkeypatch):
    root = tmp_path / "skills"
    make_skill(root, text="Nutze echte Umlaute: ä ö ü ß.\n")
    monkeypatch.setattr(source, "skill_roots", lambda: [root])
    pins = source.pin_skills(["example"])
    prompt = slots_config.compose_worker_prompt({"include_system_prompt": False, "skill_refs": pins})
    assert "Nutze echte Umlaute: ä ö ü ß." in prompt
    assert pins[0]["source_version"] in prompt
    assert "ändern keine Werkzeugfreigaben" in prompt


def test_changed_source_revokes_pin(tmp_path):
    path = make_skill(tmp_path)
    pins = source.pin_skills(["example"], roots=[tmp_path])
    path.write_text("Neue Anleitung", encoding="utf-8")
    with pytest.raises(RuntimeError, match="neu einrichten"):
        source.load_skill_instructions(pins, roots=[tmp_path])


@pytest.mark.parametrize("pins", [None, {}, False, ["example"], [{"id": "example"}]])
def test_malformed_bindings_are_rejected(pins):
    with pytest.raises(ValueError):
        source.load_skill_instructions(pins, roots=[])


def test_declared_skill_has_no_fake_instructions(tmp_path):
    with pytest.raises(ValueError, match="keine ausführbare"):
        source.pin_skills(["git-hygiene"], roots=[tmp_path])


def test_editor_reads_factory_and_saves_versioned_local_override(tmp_path):
    factory = tmp_path / "factory"
    own = tmp_path / "own"
    original = make_skill(factory)
    old_bytes = original.read_bytes()
    current = source.read_skill("example", roots=[factory])
    guards = []
    saved = source.save_skill("example", current["content"] + "\nNeue Prüfung.\n", current["source_version"],
                             roots=[factory], write_root=own, guard=lambda p: guards.append(p))
    assert original.read_bytes() == old_bytes
    assert saved["content"].endswith("Neue Prüfung.\n")
    assert saved["source_path"] == str(own / "example/SKILL.md")
    assert saved["receipt"] == {"source_saved": True, "tools_granted": False, "agent_started": False}
    assert (own / ".history/example" / (current["source_version"] + ".md")).read_bytes() == old_bytes
    assert len(guards) >= 4
    with pytest.raises(RuntimeError, match="conflict"):
        source.save_skill("example", "Veraltet", current["source_version"], roots=[factory], write_root=own, guard=lambda p: None)


def test_create_is_cas_and_never_overwrites_existing_skill(tmp_path):
    saved = source.save_skill("new-skill", "# Ablauf\n1. Lesen.\n", "0", roots=[], write_root=tmp_path, guard=lambda p: None)
    assert saved["previous_version"] == "0"
    with pytest.raises(RuntimeError, match="conflict"):
        source.save_skill("new-skill", "Andere Anleitung", "0", roots=[], write_root=tmp_path, guard=lambda p: None)


def test_unknown_lock_state_prevents_all_writes(tmp_path):
    target = tmp_path / "own"
    def blocked(path):
        raise PermissionError("Ungeprüft")
    with pytest.raises(PermissionError):
        source.save_skill("new-skill", "Ablauf", "0", roots=[], write_root=target, guard=blocked)
    assert not target.exists()


def test_symlink_escape_is_not_catalogued(tmp_path):
    outside = tmp_path / "outside.md"
    outside.write_text("Private Anleitung", encoding="utf-8")
    root = tmp_path / "skills"
    skill = root / "example"
    skill.mkdir(parents=True)
    try:
        (skill / "SKILL.md").symlink_to(outside)
    except OSError:
        pytest.skip("Symlinks auf diesem Host nicht verfügbar")
    assert source.source_catalog([root]) == {}


def test_prompt_budget_fails_instead_of_truncating_instructions(tmp_path):
    make_skill(tmp_path, text="x" * (source.MAX_PROMPT_CHARS + 1))
    with pytest.raises(ValueError, match="Promptbudget"):
        source.pin_skills(["example"], roots=[tmp_path])


def test_duplicate_pins_and_relative_write_roots_are_rejected(tmp_path, monkeypatch):
    make_skill(tmp_path)
    pin = source.pin_skills(["example"], roots=[tmp_path])[0]
    with pytest.raises(ValueError): source.load_skill_instructions([pin, pin], roots=[tmp_path])
    monkeypatch.setenv("BACH_USER_SKILLS_ROOT", "relative/path")
    with pytest.raises(ValueError, match="absolut"): source.user_skills_root()


def test_symlink_below_write_root_blocks_writes(tmp_path):
    """The configured root may be reached through a symlink, nothing below it may be one."""
    actual = tmp_path / "actual"
    actual.mkdir()
    own = tmp_path / "own"
    own.mkdir()
    try: (own / "new-skill").symlink_to(actual, target_is_directory=True)
    except OSError: pytest.skip("Symlinks auf diesem Host nicht verfügbar")
    with pytest.raises(PermissionError):
        source.save_skill("new-skill", "Ablauf", "0", roots=[], write_root=own, guard=lambda p: None)
    assert list(actual.iterdir()) == []


def test_history_symlink_cannot_modify_foreign_content(tmp_path):
    original = make_skill(tmp_path / "factory")
    own = tmp_path / "own"
    own.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    try: (own / ".history").symlink_to(outside, target_is_directory=True)
    except OSError: pytest.skip("Symlinks auf diesem Host nicht verfügbar")
    current = source.read_skill("example", roots=[tmp_path / "factory"])
    with pytest.raises(PermissionError):
        source.save_skill("example", "Andere Anleitung", current["source_version"],
            roots=[tmp_path / "factory"], write_root=own, guard=lambda p: None)
    assert list(outside.iterdir()) == [] and original.read_text(encoding="utf-8") == current["content"]


def test_two_editors_have_only_one_successful_cas_write(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    own = tmp_path / "own"
    first = source.save_skill("example", "Erste Anleitung", "0", roots=[], write_root=own, guard=lambda p: None)
    def save(text):
        try:
            return source.save_skill("example", text, first["source_version"], roots=[], write_root=own, guard=lambda p: None)
        except RuntimeError as exc:
            return str(exc)
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(save, ["Zweite Anleitung", "Dritte Anleitung"]))
    assert sum(isinstance(outcome, dict) for outcome in outcomes) == 1
    assert outcomes.count("skill_source_version_conflict") == 1
    assert source.read_skill("example", roots=[own])["content"] in {"Zweite Anleitung", "Dritte Anleitung"}


def test_skill_change_revokes_foreground_slot_tools(tmp_path, monkeypatch):
    from hub._services.chat.chat_runtime import ChatSession, ChatRuntime, FailedAnswer
    root = tmp_path / "skills"
    skill = make_skill(root)
    monkeypatch.setattr(source, "skill_roots", lambda: [root])
    slot = {"id": "owned-slot", "enabled": True, "skill_refs": source.pin_skills(["example"])}
    session = ChatSession()
    session.system_slot_id = "owned-slot"
    session.system_slot_reader = lambda: slot
    session.system_slot_configuration = {"enabled": True}
    assert ChatRuntime._refresh_worker_tools(session) is None
    skill.write_text("Geänderte Anleitung", encoding="utf-8")
    assert isinstance(ChatRuntime._refresh_worker_tools(session), FailedAnswer)
    assert session.allow_tools is False


def test_dynamic_worker_keeps_skill_and_tool_bindings_in_configuration(tmp_path, monkeypatch):
    root = tmp_path / "skills"
    make_skill(root)
    monkeypatch.setattr(source, "skill_roots", lambda: [root])
    path = str(tmp_path / "slots.json")
    slots_config.initialize_slots_config(path)
    refs = source.pin_skills(["example"])
    worker = slots_config.add_worker({"name": "Eigener Worker", "task_prompt": "Prüfe den Auftrag.", "skill_refs": refs,
        "allowed_tools": ["read_file"]}, path)
    assert worker["skill_refs"] == refs and worker["allowed_tools"] == ["read_file"]
    assert "Erstelle einen ausführlichen Überblick." in worker["system_prompt"]
    before = slots_config.worker_configuration_snapshot(worker["id"], path=path)
    slots_config.change_worker_configuration(worker["id"], before["configuration_version"],
        {"allowed_tools": ["task_manage"]}, path=path)
    assert slots_config.worker_configuration_snapshot(worker["id"], path=path)["configuration_version"] != before["configuration_version"]
