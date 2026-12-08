"""Managed Ocean module-role discovery uses the installed workspace root."""

import sys
from types import ModuleType

import pytest

from hub._services import ocean_stack_bridge


class _CatalogBuilder:
    def __init__(self):
        self.roots = []

    def build_full_agent_library_catalog(self, *, repos_root=None):
        self.roots.append(repos_root)
        return {"templates": []}


def test_managed_default_uses_workspace_modules(monkeypatch, tmp_path):
    workspace = tmp_path / "workspace"
    builder = _CatalogBuilder()
    monkeypatch.setenv("BACH_OCEAN_INSTALL_WORKSPACE", str(workspace))
    monkeypatch.setattr(ocean_stack_bridge, "load_agent_library_module", lambda: builder)

    catalog = ocean_stack_bridge.discover_ocean_agent_library_templates()

    assert catalog == {"templates": []}
    assert builder.roots == [workspace / "modules"]


def test_explicit_module_root_overrides_managed_default(monkeypatch, tmp_path):
    workspace = tmp_path / "workspace"
    explicit = tmp_path / "explicit-modules"
    builder = _CatalogBuilder()
    monkeypatch.setenv("BACH_OCEAN_INSTALL_WORKSPACE", str(workspace))
    monkeypatch.setattr(ocean_stack_bridge, "load_agent_library_module", lambda: builder)

    ocean_stack_bridge.discover_ocean_agent_library_templates(explicit)

    assert builder.roots == [explicit]


def test_standalone_without_workspace_keeps_legacy_default(monkeypatch):
    builder = _CatalogBuilder()
    monkeypatch.delenv("BACH_OCEAN_INSTALL_WORKSPACE", raising=False)
    monkeypatch.setattr(ocean_stack_bridge, "load_agent_library_module", lambda: builder)

    ocean_stack_bridge.discover_ocean_agent_library_templates()

    assert builder.roots == [None]


def test_isolated_runtime_loads_pinned_ocean_code_and_workspace_roles(monkeypatch, tmp_path):
    code_root = tmp_path / "resources" / "ocean"
    tools = code_root / "tools"
    tools.mkdir(parents=True)
    (tools / "install_binding.py").write_text("BINDING = 'pinned-install-binding'\n", encoding="utf-8")
    (tools / "catalog_projection.py").write_text(
        "from tools.install_binding import BINDING\n"
        "def _is_link(): return BINDING\n",
        encoding="utf-8",
    )
    (tools / "persona_routing.py").write_text("PIN = 'verified-package-source'\n", encoding="utf-8")
    (tools / "agent_library.py").write_text(
        "from tools.persona_routing import PIN\n"
        "from tools.catalog_projection import _is_link\n"
        "def build_full_agent_library_catalog(*, repos_root=None):\n"
        "    return {'code_pin': PIN, 'projection_pin': _is_link(), 'repos_root': str(repos_root)}\n",
        encoding="utf-8",
    )
    bach_tools = tmp_path / "bach" / "tools"
    bach_tools.mkdir(parents=True)
    shadow = ModuleType("tools")
    shadow.__path__ = [str(bach_tools)]
    workspace = tmp_path / "workspace"
    expected_modules = workspace / "modules"
    expected_modules.mkdir(parents=True)
    monkeypatch.setenv("BACH_OCEAN_CODE_ROOT", str(code_root))
    monkeypatch.setenv("BACH_OCEAN_INSTALL_WORKSPACE", str(workspace))
    monkeypatch.setattr(ocean_stack_bridge, "_MODULE_CACHE", {})

    previous_path = list(sys.path)
    module_names = ("tools", "tools.persona_routing", "tools.install_binding",
                    "tools.catalog_projection", "tools.agent_library",
                    "ocean_persona_routing", "ocean_agent_library")
    missing = object()
    previous_modules = {name: sys.modules.get(name, missing) for name in module_names}
    for name in module_names:
        sys.modules.pop(name, None)
    sys.modules["tools"] = shadow
    try:
        catalog = ocean_stack_bridge.discover_ocean_agent_library_templates()
        assert catalog == {"code_pin": "verified-package-source",
                           "projection_pin": "pinned-install-binding",
                           "repos_root": str(expected_modules)}
        assert ocean_stack_bridge._candidate_repo_roots() == [expected_modules]
    finally:
        sys.path[:] = previous_path
        for name, old_module in previous_modules.items():
            if old_module is missing:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old_module


def test_isolated_open_ocean_source_missing_fails_without_import_fallback(monkeypatch, tmp_path):
    code_root = tmp_path / "missing-ocean-source"
    code_root.mkdir()
    monkeypatch.setenv("BACH_OCEAN_CODE_ROOT", str(code_root))
    monkeypatch.setenv("BACH_OCEAN_INSTALL_WORKSPACE", str(tmp_path / "workspace"))
    monkeypatch.setattr(ocean_stack_bridge, "_MODULE_CACHE", {})

    def forbidden_import(_name):
        raise AssertionError("managed open-ocean imports must not fall back")

    monkeypatch.setattr(ocean_stack_bridge.importlib, "import_module", forbidden_import)
    with pytest.raises(ImportError, match="managed_ocean_module_unavailable"):
        ocean_stack_bridge.load_agent_library_module()


def test_unmanaged_runtime_preloads_catalog_projection_when_bach_owns_tools(monkeypatch, tmp_path):
    """GUI server runs with PYTHONPATH=bach/system (`tools` shadowed) and no BACH_OCEAN_CODE_ROOT."""
    ocean_root = tmp_path / "open-ocean"
    tools = ocean_root / "tools"
    tools.mkdir(parents=True)
    (tools / "catalog_projection.py").write_text(
        "def _is_link(): return 'catalog-link-ok'\n",
        encoding="utf-8",
    )
    (tools / "persona_routing.py").write_text("PIN = 'unmanaged-persona'\n", encoding="utf-8")
    (tools / "agent_library.py").write_text(
        "from tools.persona_routing import PIN\n"
        "from tools.catalog_projection import _is_link\n"
        "def build_full_agent_library_catalog(*, repos_root=None):\n"
        "    return {'code_pin': PIN, 'projection_pin': _is_link(), 'repos_root': str(repos_root)}\n",
        encoding="utf-8",
    )
    bach_tools = tmp_path / "bach" / "tools"
    bach_tools.mkdir(parents=True)
    shadow = ModuleType("tools")
    shadow.__path__ = [str(bach_tools)]

    monkeypatch.delenv("BACH_OCEAN_CODE_ROOT", raising=False)
    monkeypatch.delenv("BACH_OCEAN_INSTALL_WORKSPACE", raising=False)
    monkeypatch.setattr(ocean_stack_bridge, "_MODULE_CACHE", {})
    monkeypatch.setattr(ocean_stack_bridge, "_candidate_repo_roots", lambda: [tmp_path])

    previous_path = list(sys.path)
    module_names = (
        "tools", "tools.persona_routing", "tools.install_binding",
        "tools.catalog_projection", "tools.agent_library",
        "ocean_persona_routing", "ocean_catalog_projection", "ocean_agent_library",
    )
    missing = object()
    previous_modules = {name: sys.modules.get(name, missing) for name in module_names}
    for name in module_names:
        sys.modules.pop(name, None)
    sys.modules["tools"] = shadow
    try:
        catalog = ocean_stack_bridge.discover_ocean_agent_library_templates(tmp_path / "modules")
        assert catalog == {
            "code_pin": "unmanaged-persona",
            "projection_pin": "catalog-link-ok",
            "repos_root": str(tmp_path / "modules"),
        }
    finally:
        sys.path[:] = previous_path
        for name, old_module in previous_modules.items():
            if old_module is missing:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old_module
