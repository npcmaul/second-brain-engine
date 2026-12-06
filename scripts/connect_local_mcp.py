#!/usr/bin/env python3
"""Register the local second-brain MCP server in Antigravity (agy) configs."""

from __future__ import annotations

import argparse
import json
import shlex
from pathlib import Path
from typing import Any, Final

_SERVER_NAME: Final[str] = "second-brain"
_HOOK_NAME: Final[str] = "second-brain-refresh"


def register_agy(
    config_path: Path,
    *,
    binary: Path,
    registry: Path,
) -> None:
    """Upsert the second-brain MCP entry in Antigravity mcp_config.json."""
    config_path.parent.mkdir(parents=True, exist_ok=True)
    if config_path.exists():
        raw = config_path.read_text(encoding="utf-8").strip()
        data: dict[str, Any] = json.loads(raw) if raw else {}
    else:
        data = {}
    servers = data.setdefault("mcpServers", {})
    servers[_SERVER_NAME] = {
        "command": str(binary),
        "args": ["serve", "--registry-path", str(registry)],
        "disabled": False,
    }
    config_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def register_agy_session_start_hook(
    hooks_path: Path,
    *,
    python_bin: Path,
    refresh_script: Path,
    vault_path: Path,
    timeout: int = 20,
    plugin_manifest: bool = False,
) -> None:
    """Upsert a non-blocking SessionStart refresh hook in Antigravity hooks.json."""
    hooks_path.parent.mkdir(parents=True, exist_ok=True)
    if plugin_manifest:
        manifest_path = hooks_path.parent / "plugin.json"
        if not manifest_path.exists():
            manifest_path.write_text(
                json.dumps({"name": _HOOK_NAME}, indent=2) + "\n",
                encoding="utf-8",
            )
    if hooks_path.exists():
        data: dict[str, Any] = json.loads(hooks_path.read_text(encoding="utf-8"))
    else:
        data = {}
    cmd = " ".join(
        [
            shlex.quote(str(python_bin)),
            shlex.quote(str(refresh_script)),
            "--vault",
            shlex.quote(str(vault_path)),
            "--hook-json",
        ]
    )
    data[_HOOK_NAME] = {
        "enabled": True,
        "SessionStart": [
            {
                "type": "command",
                "command": cmd,
                "timeout": timeout,
            }
        ],
    }
    hooks_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    repo_root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(
        description="Register second-brain MCP locally for Antigravity (agy) and OpenBot sandbox."
    )
    parser.add_argument(
        "--binary",
        type=Path,
        default=repo_root / ".venv" / "bin" / "mcp-memory",
    )
    parser.add_argument(
        "--registry",
        type=Path,
        default=repo_root / "memory-mcp-server.yaml",
    )
    parser.add_argument(
        "--agy-config",
        type=Path,
        default=Path.home() / ".gemini" / "config" / "mcp_config.json",
    )
    parser.add_argument(
        "--openbot-agy-config",
        type=Path,
        default=Path.home()
        / "Work"
        / "openbot-sandbox"
        / "home"
        / ".gemini"
        / "config"
        / "mcp_config.json",
    )
    parser.add_argument(
        "--with-openbot",
        action="store_true",
        help="Also register second-brain MCP in OpenBot sandbox agy mcp_config.json.",
    )
    parser.add_argument(
        "--install-session-hook",
        action="store_true",
        help="Register a SessionStart refresh hook in Antigravity hooks.json.",
    )
    parser.add_argument(
        "--vault",
        type=Path,
        default=None,
        help="Vault path used by --install-session-hook.",
    )
    parser.add_argument(
        "--agy-hooks-config",
        type=Path,
        default=Path.home()
        / ".gemini"
        / "config"
        / "plugins"
        / _HOOK_NAME
        / "hooks.json",
    )
    args = parser.parse_args(argv)

    register_agy(args.agy_config, binary=args.binary, registry=args.registry)
    if args.install_session_hook:
        if args.vault is None:
            parser.error("--vault is required when using --install-session-hook")
        register_agy_session_start_hook(
            args.agy_hooks_config,
            python_bin=repo_root / ".venv" / "bin" / "python",
            refresh_script=repo_root / "scripts" / "refresh_vault.py",
            vault_path=args.vault.resolve(),
            plugin_manifest="plugins" in args.agy_hooks_config.parts,
        )
        print(f"Registered '{_HOOK_NAME}' SessionStart hook in {args.agy_hooks_config}")
    if args.with_openbot:
        register_agy(args.openbot_agy_config, binary=args.binary, registry=args.registry)
        print(
            f"Registered '{_SERVER_NAME}' in {args.agy_config} and {args.openbot_agy_config}"
        )
    else:
        print(f"Registered '{_SERVER_NAME}' in {args.agy_config}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
