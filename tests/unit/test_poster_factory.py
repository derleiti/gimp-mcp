import pytest

from gimp_mcp.poster_factory import (
    ALLOWED_STEPS,
    PosterRecipeError,
    build_poster_plan,
    contrast_ratio,
    run_poster_factory,
    slugify,
    validate_recipe,
)

RECIPE = {
    "title": "Stay ahead, stay ailinux",
    "subtitle": "Brumo Poster Factory fuer Mensch und KI",
    "output_dir": "/tmp/gimp-mcp/posters",
}


def test_plan_covers_three_formats_and_exports():
    plan = build_poster_plan(RECIPE)
    assert [(f["name"], f["width"], f["height"]) for f in plan["formats"]] == [
        ("feed", 1080, 1080), ("story", 1080, 1920), ("link", 1200, 630),
    ]
    for fmt in plan["formats"]:
        assert [path.rsplit(".", 1)[-1] for path in fmt["exports"]] == ["xcf", "png", "jpg"]
        assert all(step["tool"] in ALLOWED_STEPS for step in fmt["steps"])
        tools = [step["tool"] for step in fmt["steps"]]
        assert tools.index("preview_render") < tools.index("export_artwork")
        assert tools.index("vision_capture") < tools.index("export_artwork")
        assert fmt["qa"]["safe_margin_px"] == 64
        assert fmt["qa"]["text_contrast"] >= 4.5


def test_cooler_adds_deterministic_echo_and_subset_works():
    plan = build_poster_plan({**RECIPE, "formats": ["feed"], "cooler": True})
    assert len(plan["formats"]) == 1
    names = [s["arguments"].get("name") for s in plan["formats"][0]["steps"]]
    assert "Honey echo" in names


@pytest.mark.parametrize("recipe", [
    {**RECIPE, "python": "print(1)"},
    {**RECIPE, "shell": "rm -rf /"},
    {**RECIPE, "slug": "../escape"},
    {**RECIPE, "slug": "Bad Slug"},
    {**RECIPE, "background_color": "darkblue"},
    {**RECIPE, "text_color": "#101820"},  # no contrast on default background
    {**RECIPE, "formats": ["feed", "feed"]},
    {**RECIPE, "formats": ["billboard"]},
    {**RECIPE, "formats": []},
    {**RECIPE, "overwrite": "yes"},
    {"title": ""},
    {"title": "x" * 81},
])
def test_invalid_recipes_are_rejected(recipe):
    with pytest.raises(PosterRecipeError):
        validate_recipe(recipe)


def test_slugify_and_contrast():
    assert slugify("Brumo & Honig!") == "brumo-honig"
    assert contrast_ratio("#ffffff", "#000000") == pytest.approx(21.0)


def test_executor_resolves_session_and_collects_exports():
    calls = []

    def fake(tool, args):
        calls.append((tool, dict(args)))
        if tool == "session_create":
            return {"ok": True, "data": {"session_id": f"s-{len(calls)}"}}
        if tool == "export_artwork":
            assert args["session_id"].startswith("s-")
            return {"ok": True, "data": {"output": args["output_path"], "format": args["format"]}}
        assert args["session_id"].startswith("s-")
        return {"ok": True, "data": {}}

    result = run_poster_factory({**RECIPE, "formats": ["feed", "link"]}, fake)
    assert result["ok"] is True
    assert [item["format"] for item in result["completed"]] == ["feed", "link"]
    assert all(len(item["exports"]) == 3 for item in result["completed"])


def test_executor_stops_at_first_failure_without_retry():
    calls = []

    def fake(tool, args):
        calls.append(tool)
        if tool == "session_create":
            return {"ok": True, "data": {"session_id": "s-1"}}
        return {"ok": False, "error": {"code": "BOOM", "message": "nope"}}

    result = run_poster_factory(RECIPE, fake)
    assert result["ok"] is False
    assert result["completed"] == []
    assert result["failed"]["format"] == "feed"
    assert calls == ["session_create", "shape_create"]
