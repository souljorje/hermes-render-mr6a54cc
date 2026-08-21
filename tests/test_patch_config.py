from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path


def load_patch_config():
    module_path = Path(__file__).resolve().parents[1] / "scripts" / "patch-config.py"
    spec = importlib.util.spec_from_file_location("patch_config", module_path)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules.setdefault("yaml", types.SimpleNamespace())
    spec.loader.exec_module(module)
    return module


class PatchConfigTests(unittest.TestCase):
    def test_default_render_mcp_entry_does_not_filter_tools(self):
        patch_config = load_patch_config()

        render_entry = patch_config._render_entry()

        self.assertNotIn("tools", render_entry)

    def test_ox_alpha_is_selected_for_fresh_config(self):
        patch_config = load_patch_config()
        config = {}

        changed = patch_config.ensure_ox_alpha_model(config)

        self.assertTrue(changed)
        self.assertEqual(
            config["model"],
            {
                "default": "stealth/ox-alpha",
                "provider": "openrouter",
                "base_url": "https://openrouter.ai/api/v1",
                "context_length": 1_048_576,
            },
        )

    def test_existing_model_config_is_preserved(self):
        patch_config = load_patch_config()
        existing = {"default": "anthropic/claude-sonnet-4.6"}
        config = {"model": existing.copy()}

        changed = patch_config.ensure_ox_alpha_model(config)

        self.assertFalse(changed)
        self.assertEqual(config["model"], existing)

    def test_ox_alpha_timeout_is_inserted_without_replacing_existing_values(self):
        patch_config = load_patch_config()
        config = {}

        changed = patch_config.ensure_ox_alpha_timeout(config)

        self.assertTrue(changed)
        self.assertEqual(
            config["providers"]["openrouter"]["models"]["stealth/ox-alpha"],
            {"stale_timeout_seconds": 300},
        )

        config["providers"]["openrouter"]["models"]["stealth/ox-alpha"][
            "stale_timeout_seconds"
        ] = 600
        changed_again = patch_config.ensure_ox_alpha_timeout(config)

        self.assertFalse(changed_again)
        self.assertEqual(
            config["providers"]["openrouter"]["models"]["stealth/ox-alpha"][
                "stale_timeout_seconds"
            ],
            600,
        )
