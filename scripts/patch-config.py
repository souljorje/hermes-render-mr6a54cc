#!/opt/hermes/.venv/bin/python
"""Idempotent patcher for Hermes' ~/.hermes/config.yaml on Render.

Adds four things the first time it runs against a given config.yaml:
  1. mcp_servers.render -- HTTP MCP server pointed at mcp.render.com,
     authenticated via the RENDER_MCP_API_KEY env var. Hermes supports
     ${VAR} substitution in headers, so the key is resolved lazily at
     gateway startup. Users can rotate the key in Render's Environment
     tab without rebuilding the image.

     The Render MCP server is registered without a `tools.include`
     filter, so Hermes can see every MCP tool the provided API key is
     allowed to use. Operators should treat this as full Render account
     access and secure the dashboard/API key accordingly.

  2. skills.external_dirs -- exposes two pre-baked skill bundles to
     skills_list() and the / slash command surface, without colliding
     with the upstream skills_sync flow on /opt/data/skills:
       - /opt/render-tools/skills-local    (Hermes-on-Render overlay)
       - /opt/render-tools/skills-upstream (pinned render-oss/skills)
     The local overlay is listed first so its skill names win on collision.

  3. model -- selects OpenRouter's free Ox Alpha model on a fresh install,
     including its 1M-token context window. Existing model configuration is
     always preserved.

  4. providers.openrouter.models.stealth/ox-alpha -- gives long-running Ox
     Alpha requests a 300-second stale timeout. Existing timeout values are
     always preserved.

The patcher is INSERT-only by design. If either key already exists
(even pointing somewhere different), it leaves it alone. This means:
  - Re-running the patcher on every boot is safe.
  - Users who edit config.yaml from the dashboard own those edits.
  - The skill bundle in the image always loads at /opt/render-tools/skills,
    regardless of whether external_dirs has other entries.

Uses PyYAML, which ships with Hermes' .venv.
"""
from __future__ import annotations

import sys
from pathlib import Path

import yaml

# Listed in precedence order: skills-local wins on name collision with
# skills-upstream, which lets our overlay shadow a same-named upstream skill.
RENDER_SKILL_DIRS = (
    "/opt/render-tools/skills-local",
    "/opt/render-tools/skills-upstream",
)
RENDER_MCP_URL = "https://mcp.render.com/mcp"
RENDER_MCP_AUTH = "Bearer ${RENDER_MCP_API_KEY}"
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
OX_ALPHA_MODEL = "stealth/ox-alpha"
OX_ALPHA_CONTEXT_LENGTH = 1_048_576
OX_ALPHA_STALE_TIMEOUT_SECONDS = 300


def load_config(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"[render-tools] cannot read {path}: {exc}", file=sys.stderr)
        return {}
    if not raw.strip():
        return {}
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        print(
            f"[render-tools] {path} is not valid YAML ({exc}); refusing to patch",
            file=sys.stderr,
        )
        sys.exit(0)
    return data if isinstance(data, dict) else {}


def _render_entry() -> dict:
    return {
        "url": RENDER_MCP_URL,
        "headers": {"Authorization": RENDER_MCP_AUTH},
    }


def ensure_render_mcp(config: dict) -> bool:
    """Insert mcp_servers.render if missing. Returns True if changed."""
    mcp_servers = config.get("mcp_servers")
    if mcp_servers is None:
        config["mcp_servers"] = {"render": _render_entry()}
        return True
    if not isinstance(mcp_servers, dict):
        print(
            "[render-tools] mcp_servers is not a mapping; skipping render entry",
            file=sys.stderr,
        )
        return False
    if "render" in mcp_servers:
        return False
    mcp_servers["render"] = _render_entry()
    return True


def ensure_external_skill_dirs(config: dict) -> list[str]:
    """Append the render-tools skill dirs to skills.external_dirs if missing.

    Returns the list of paths that were actually added.
    """
    skills = config.setdefault("skills", {})
    if not isinstance(skills, dict):
        print(
            "[render-tools] skills is not a mapping; skipping external_dirs",
            file=sys.stderr,
        )
        return []
    existing = skills.get("external_dirs")
    if existing is None:
        skills["external_dirs"] = list(RENDER_SKILL_DIRS)
        return list(RENDER_SKILL_DIRS)
    if not isinstance(existing, list):
        print(
            "[render-tools] skills.external_dirs is not a list; skipping",
            file=sys.stderr,
        )
        return []
    added: list[str] = []
    for path in RENDER_SKILL_DIRS:
        if path not in existing:
            existing.append(path)
            added.append(path)
    return added


def _ox_alpha_model_entry() -> dict:
    return {
        "default": OX_ALPHA_MODEL,
        "provider": "openrouter",
        "base_url": OPENROUTER_BASE_URL,
        "context_length": OX_ALPHA_CONTEXT_LENGTH,
    }


def ensure_ox_alpha_model(config: dict) -> bool:
    """Select Ox Alpha only when no model configuration exists."""
    model = config.get("model")
    if model is None:
        config["model"] = _ox_alpha_model_entry()
        return True
    if not isinstance(model, dict):
        print(
            "[render-tools] model is not a mapping; preserving existing value",
            file=sys.stderr,
        )
        return False
    if model:
        return False
    model.update(_ox_alpha_model_entry())
    return True


def ensure_ox_alpha_timeout(config: dict) -> bool:
    """Insert Ox Alpha's stale timeout without replacing user configuration."""
    providers = config.setdefault("providers", {})
    if not isinstance(providers, dict):
        print(
            "[render-tools] providers is not a mapping; skipping Ox Alpha timeout",
            file=sys.stderr,
        )
        return False
    openrouter = providers.setdefault("openrouter", {})
    if not isinstance(openrouter, dict):
        print(
            "[render-tools] providers.openrouter is not a mapping; "
            "skipping Ox Alpha timeout",
            file=sys.stderr,
        )
        return False
    models = openrouter.setdefault("models", {})
    if not isinstance(models, dict):
        print(
            "[render-tools] providers.openrouter.models is not a mapping; "
            "skipping Ox Alpha timeout",
            file=sys.stderr,
        )
        return False
    ox_alpha = models.setdefault(OX_ALPHA_MODEL, {})
    if not isinstance(ox_alpha, dict):
        print(
            f"[render-tools] providers.openrouter.models.{OX_ALPHA_MODEL} is not "
            "a mapping; skipping timeout",
            file=sys.stderr,
        )
        return False
    if "stale_timeout_seconds" in ox_alpha:
        return False
    ox_alpha["stale_timeout_seconds"] = OX_ALPHA_STALE_TIMEOUT_SECONDS
    return True


def save_config(path: Path, config: dict) -> None:
    text = yaml.safe_dump(
        config,
        sort_keys=False,
        default_flow_style=False,
        allow_unicode=True,
    )
    tmp = path.with_suffix(path.suffix + ".render-tools.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: patch-config.py <path/to/config.yaml>", file=sys.stderr)
        return 2
    path = Path(sys.argv[1])
    path.parent.mkdir(parents=True, exist_ok=True)
    config = load_config(path)
    changed_mcp = ensure_render_mcp(config)
    added_dirs = ensure_external_skill_dirs(config)
    changed_model = ensure_ox_alpha_model(config)
    changed_timeout = ensure_ox_alpha_timeout(config)
    if changed_mcp or added_dirs or changed_model or changed_timeout:
        save_config(path, config)
        parts = []
        if changed_mcp:
            parts.append("mcp_servers.render")
        for dir_path in added_dirs:
            parts.append(f"skills.external_dirs += {dir_path}")
        if changed_model:
            parts.append(f"model.default = {OX_ALPHA_MODEL}")
        if changed_timeout:
            parts.append(
                f"providers.openrouter.models.{OX_ALPHA_MODEL}.stale_timeout_seconds"
            )
        print(f"[render-tools] patched {path}: {', '.join(parts)}")
    else:
        print(f"[render-tools] {path} already has Render + Ox Alpha defaults; nothing to do")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
