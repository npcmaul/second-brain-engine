from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType


def _load_connector() -> ModuleType:
    script_path = Path(__file__).resolve().parents[2] / "scripts" / "connect_local_mcp.py"
    spec = importlib.util.spec_from_file_location("connect_local_mcp", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["connect_local_mcp"] = module
    spec.loader.exec_module(module)
    return module


def test_connect_local_mcp_updates_agy_and_codex_idempotently(tmp_path: Path) -> None:
    agy_cfg = tmp_path / "mcp_config.json"
    agy_cfg.write_text(
        json.dumps({"mcpServers": {"graphify": {"command": "/bin/graphify-mcp"}}}),
        encoding="utf-8",
    )
    codex_cfg = tmp_path / "config.toml"
    codex_cfg.write_text(
        '[mcp_servers.graphify]\ncommand = "/bin/graphify-mcp"\n',
        encoding="utf-8",
    )

    connector = _load_connector()
    binary = tmp_path / "mcp-memory"
    registry = tmp_path / "memory-mcp-server.yaml"

    connector.main(
        [
            "--binary",
            str(binary),
            "--registry",
            str(registry),
            "--agy-config",
            str(agy_cfg),
            "--codex-config",
            str(codex_cfg),
        ]
    )
    agy_data = json.loads(agy_cfg.read_text(encoding="utf-8"))
    assert "graphify" in agy_data["mcpServers"]
    assert agy_data["mcpServers"]["second-brain"]["command"] == str(binary)
    assert agy_data["mcpServers"]["second-brain"]["args"] == [
        "serve",
        "--registry-path",
        str(registry),
    ]
    assert "[mcp_servers.second-brain]" not in codex_cfg.read_text(encoding="utf-8")

    connector.register_codex_readonly(codex_cfg, binary=binary, registry=registry)
    connector.register_codex_readonly(codex_cfg, binary=binary, registry=registry)
    toml_text = codex_cfg.read_text(encoding="utf-8")
    assert toml_text.count("[mcp_servers.second-brain]") == 1
    assert "enabled_tools = [" in toml_text
    assert '"write_memory"' not in toml_text
    assert '"read_note"' in toml_text
