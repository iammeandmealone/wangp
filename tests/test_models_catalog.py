"""models_catalog hardening: helpers tolerate non-string input and return
copies, so chat/user-derived values can neither crash them nor mutate the
shared catalog entries."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app import models_catalog as mc  # noqa: E402


def test_find_template_whitespace_matches_nothing():
    assert mc.find_template("   ") is None  # used to substring-match template #1
    assert mc.find_template("") is None
    assert mc.find_template(None) is None
    hit = mc.find_template("video generator")
    assert hit is not None and hit["name"] == "Video Generator"


def test_template_helpers_return_copies():
    tpl = mc.template_for(mode="text_to_video")
    assert tpl is not None
    tpl["defaults"]["video_length"] = 99999
    tpl["aliases"].append("MUTATED")
    fresh = mc.template_for(mode="text_to_video")
    assert fresh["defaults"]["video_length"] != 99999
    assert "MUTATED" not in fresh["aliases"]

    by_alias = mc.template_by_alias("make a fast video please")
    assert by_alias is not None and by_alias["model_type"] == "ltx2_25_22B_distilled"
    by_alias["defaults"]["seed"] = 12345
    assert mc.template_by_alias("fast video")["defaults"]["seed"] != 12345


def test_find_model_returns_copy():
    hit = mc.find_model("t2v_2_2")
    assert hit is not None
    hit["name"] = "MUTATED"
    assert mc.find_model("t2v_2_2")["name"] != "MUTATED"
    assert mc.find_model("no-such-model") is None
    assert mc.find_model(None) is None


def test_models_for_mode_copies_and_tolerates_garbage():
    rows = mc.models_for_mode()
    rows[0]["name"] = "MUTATED"
    assert mc.models_for_mode()[0]["name"] != "MUTATED"
    assert mc.models_for_mode(mode=["x"]) == []
    assert mc.models_for_mode(query=123) == mc.models_for_mode(query="123")
    hits = mc.models_for_mode(mode="video_recreate", query="vace")
    assert hits and all(m["mode"] == "video_recreate" for m in hits)


def test_alias_detection_tolerates_non_strings():
    assert mc.detect_model_alias(None) is None
    assert mc.detect_model_alias(123) is None
    assert mc.detect_model_alias({"wan": 1}) is None
    assert mc.detect_model_alias("make a wan t2v clip") == "t2v_2_2"
    assert mc.template_by_alias({"x": 1}) is None
    assert mc.template_by_alias(None) is None
