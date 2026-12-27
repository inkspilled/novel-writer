import json

from src.novel_writer.core import app_config
from src.novel_writer.core.media_config import clean_media_config
from src.novel_writer.core.image_generation import config_from_app as image_config
from src.novel_writer.core.seedance import build_payload, config_from_app as video_config


def test_cleanup_is_scoped_non_mutating_and_preserves_generation():
    section = {"price_per_second": 1, "estimatedCost": 20, "currency": "CNY",
               "预算": 30, "每秒单价": 2, "model": "image-model", "api_key": "test-secret",
               "prompt_suffix": "道具上的价格标签", "costume": "blue",
               "extra_parameters": {"pricing": {"amount": 10}, "seed": 42,
                                    "token_budget": 1000, "thinking_budget": 200}}
    original = {"image_generation": section, "video_generation": section,
                "comfyui": {"workflow": "cost/workflow.json", "unit_price": 1},
                "context_budget": 48000, "current_provider": {"token_budget": 200}}
    cleaned = clean_media_config(original)
    for name in ("image_generation", "video_generation"):
        assert cleaned[name] == {"model": "image-model", "api_key": "test-secret",
                                  "prompt_suffix": "道具上的价格标签", "costume": "blue",
                                  "extra_parameters": {"seed": 42, "token_budget": 1000, "thinking_budget": 200}}
    assert cleaned["comfyui"] == {"workflow": "cost/workflow.json"}
    assert cleaned["context_budget"] == 48000
    assert cleaned["current_provider"] == original["current_provider"]
    assert original["image_generation"]["price_per_second"] == 1


def test_config_disk_migration_on_load_and_save(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    monkeypatch.setattr(app_config, "CONFIG_PATH", path)
    old = {"video_generation": {"price_per_second": .5, "length": 4},
           "image_generation": {"unit_price": 1, "model": "image-model"}}
    path.write_text(json.dumps(old), encoding="utf-8-sig")
    loaded = app_config.load_config()
    assert loaded["video_generation"] == {"length": 4}
    app_config.save_config(old)
    saved = json.loads(path.read_text(encoding="utf-8-sig"))
    assert saved == loaded
    assert old["image_generation"]["unit_price"] == 1


def test_provider_configs_and_video_payload_exclude_legacy_money(monkeypatch):
    monkeypatch.delenv("ARK_API_KEY", raising=False)
    assert image_config({"image_generation": {"provider": "api", "price": 1, "model": "image"}}) == {"provider": "api", "model": "image"}
    cfg = video_config({"video_generation": {"extra_parameters": {"cost": 9, "seed": 2}}})
    assert cfg["extra_parameters"] == {"seed": 2}
    payload = build_payload("test", duration=4, extra_parameters={"price_per_second": .5, "seed": 2})
    assert "price_per_second" not in payload
    assert payload["seed"] == 2 and payload["duration"] == 4
