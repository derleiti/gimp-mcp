import pytest

from gimp_mcp.prompt_runner import ALLOWED_TOOLS
from gimp_mcp.wrapper import (
    WrapperError,
    WrapperStore,
    build_wrapper_plan,
    is_loopback_host,
    quick_tools,
    require_token,
    validate_bind,
    validate_prompt_request,
)


def test_quick_tools_map_to_semantic_tools_only():
    tools = quick_tools()
    assert len(tools) >= 10
    for tool in tools:
        # Every quick-bar action is an existing semantic tool the prompt
        # runner already allowlists; no raw python/shell/pdb in the bar.
        assert tool["tool"] in ALLOWED_TOOLS, tool
        assert tool["tool"] not in {"pdb_call", "raw_python"}
    assert {t["id"] for t in quick_tools("color")} == {"brightness-contrast"}


def test_localhost_rule():
    assert is_loopback_host("127.0.0.1")
    assert validate_bind("127.0.0.1") == "127.0.0.1"
    with pytest.raises(WrapperError):
        validate_bind("0.0.0.0")
    with pytest.raises(WrapperError):
        validate_bind("192.168.1.10", allow_remote=True)  # token missing
    assert validate_bind("192.168.1.10", allow_remote=True, token="x") == "192.168.1.10"
    assert require_token(None, None) is True
    assert require_token("secret", "secret") is True
    assert require_token("secret", "wrong") is False
    assert require_token("secret", None) is False


def test_prompt_request_validation():
    req = validate_prompt_request({"prompt": "a bear with honey", "platform": "horizon",
                                   "quick_tools": ["crop", "crop", "preview"]})
    assert req["mode"] == "create"
    assert req["quick_tools"] == ["crop", "preview"]
    with pytest.raises(WrapperError):
        validate_prompt_request({"prompt": "  "})
    with pytest.raises(WrapperError):
        validate_prompt_request({"prompt": "x", "mode": "edit"})  # needs artwork_id
    with pytest.raises(WrapperError):
        validate_prompt_request({"prompt": "x", "platform": "ios"})
    with pytest.raises(WrapperError):
        validate_prompt_request({"prompt": "x", "quick_tools": ["rm-rf"]})
    with pytest.raises(WrapperError):
        validate_prompt_request({"prompt": "x", "shell": "id"})


def test_plan_create_and_edit_loop():
    create = build_wrapper_plan({"prompt": "poster", "platform": "android"})
    steps = [s["step"] for s in create["steps"]]
    assert steps[0] == "connect_localhost_mcp"
    assert "ai_job" in steps and "poll_job" in steps and "record_version" in steps
    edit = build_wrapper_plan({"prompt": "darker", "mode": "edit", "artwork_id": "brumo-1",
                               "quick_tools": ["brightness-contrast"]})
    edit_steps = [s["step"] for s in edit["steps"]]
    assert edit_steps.index("manual_reimport") < edit_steps.index("ai_job")
    assert "quick_tool" in edit_steps


def test_version_history_and_manual_reimport(tmp_path):
    store = WrapperStore(tmp_path / "wrapper")
    store.create("brumo-1", "Brumo")
    xcf = tmp_path / "brumo.xcf"
    png = tmp_path / "brumo.png"
    xcf.write_bytes(b"xcf-v1")
    png.write_bytes(b"png-v1")
    v1 = store.record_version("brumo-1", origin="ai", editable_path=xcf,
                              preview_path=png, prompt="a bear")
    assert v1.version == 1 and v1.parent_version is None and len(v1.sha256) == 64

    # No manual change yet: honest no-op, no fake version.
    assert store.manual_reimport("brumo-1")["changed"] is False
    assert store.get("brumo-1").current.version == 1

    # User edits in GIMP and saves: hash change becomes a manual version.
    xcf.write_bytes(b"xcf-v2-manual")
    result = store.manual_reimport("brumo-1")
    assert result["changed"] is True
    assert result["version"]["origin"] == "manual"
    assert result["version"]["version"] == 2
    assert result["version"]["parent_version"] == 1

    # AI continues from the manual save.
    xcf.write_bytes(b"xcf-v3-ai")
    v3 = store.record_version("brumo-1", origin="ai", editable_path=xcf, prompt="more honey")
    assert v3.version == 3 and v3.parent_version == 2
    assert store.list()[0]["current_version"] == 3


def test_store_rejects_unsafe_input(tmp_path):
    store = WrapperStore(tmp_path / "wrapper")
    with pytest.raises(WrapperError):
        store.create("../escape", "x")
    store.create("ok-1", "Ok")
    with pytest.raises(WrapperError):
        store.create("ok-1", "again")
    exe = tmp_path / "evil.sh"
    exe.write_bytes(b"id")
    with pytest.raises(WrapperError):
        store.record_version("ok-1", origin="ai", editable_path=exe)
    with pytest.raises(WrapperError):
        store.record_version("ok-1", origin="shell", editable_path=tmp_path / "a.xcf")
    with pytest.raises(WrapperError):
        store.record_version("ok-1", origin="ai")  # no file at all
    with pytest.raises(WrapperError):
        store.manual_reimport("ok-1")  # nothing to reimport yet
