"""Docs must match code: docs/mcp-tools.json is regenerated in memory and compared."""

import json
from pathlib import Path

from scripts.generate_mcp_spec import ENV_VARS, build_spec
from server.app import build_server
from server.config import Config

SPEC = Path(__file__).resolve().parent.parent / "docs" / "mcp-tools.json"


async def test_committed_spec_matches_registered_tools():
    committed = json.loads(SPEC.read_text(encoding="utf-8"))
    live = {t.name: t for t in await build_server().list_tools()}
    docs = {t["name"]: t for t in committed["tools"]}
    assert set(live) == set(docs), "tool exists without docs, or docs without tool"
    for name, tool in live.items():
        assert docs[name]["input_schema"] == tool.inputSchema, f"{name}: parameter schema drifted"
        assert docs[name]["description"] == tool.description, f"{name}: description drifted"
        for field in ("output_shape", "error_codes", "example_request", "example_response"):
            assert docs[name][field], f"{name}: missing {field}"


async def test_committed_spec_is_up_to_date_with_generator():
    fresh = await build_spec()
    committed = json.loads(SPEC.read_text(encoding="utf-8"))
    assert fresh == committed, "run `python -m scripts.generate_mcp_spec`"


def test_every_config_setting_is_documented_and_in_env_example():
    documented = {name for name, _, _ in ENV_VARS}
    fields = {f.upper() for f in Config.model_fields}
    assert fields == documented
    example = (SPEC.parent.parent / ".env.example").read_text()
    assert all(f"{name}=" in example for name in documented)


def test_env_example_has_only_placeholders():
    text = (SPEC.parent.parent / ".env.example").read_text()
    assert "ck_replace_me" in text and "cs_replace_me" in text
