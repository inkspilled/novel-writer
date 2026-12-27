import copy
import json
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import threading
import time

from src.novel_writer.core.production_readiness import (
    ReadinessCheck, check_readiness, probe_readiness,
)


LOCAL_PROVIDER = {
    "name": "Ollama (本地)",
    "model": "local-test",
    "base_url": "http://localhost:11434/v1",
    "api_key": "",
}


def checks(config, **kwargs):
    return {item.key: item for item in check_readiness(config, **kwargs)}


def workflow(tmp_path, text="{{positive}} {{first_frame}} {{last_frame}}"):
    path = tmp_path / "workflow.json"
    path.write_text(json.dumps({"1": {"class_type": "Test", "inputs": {"text": text}}}), encoding="utf-8")
    return str(path)


def test_empty_config_and_missing_tools_return_actionable_results(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda _: None)
    result = checks({}, llm_ready=False)
    assert set(result) == {"model", "image", "video", "ffmpeg", "ffprobe"}
    assert not any(item.ready for item in result.values())
    assert all(item.detail for item in result.values())
    assert "本地" in result["model"].detail


def test_api_and_seedance_configuration_with_env_key(monkeypatch):
    monkeypatch.setenv("ARK_API_KEY", "secret-do-not-display")
    monkeypatch.setattr("shutil.which", lambda name: name)
    result = checks({"current_provider": dict(LOCAL_PROVIDER),
                     "image_generation": {"provider": "api", "base_url": "https://example.test/v1", "model": "image"},
                     "video_generation": {"provider": "seedance"}}, llm_ready=True)
    assert all(item.ready for item in result.values())
    assert "secret-do-not-display" not in repr(result)
    assert "实际调用" in result["video"].detail


def test_comfy_workflows_are_checked_before_generation(tmp_path):
    path = workflow(tmp_path)
    config = {"comfyui": {"workflow": path}, "video_generation": {"workflow": path}}
    result = checks(config)
    assert result["image"].ready and result["video"].ready
    workflow(tmp_path, "{{positive}}")
    assert checks(config)["image"].ready
    assert not checks(config)["video"].ready
    assert "占位符" in checks(config)["video"].detail
    workflow(tmp_path, "{{positive}}")
    config["comfyui"]["reference_workflow"] = path
    assert not checks(config)["image"].ready


def test_bad_config_reports_failure_without_exposing_secrets(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text('{"nodes": []}', encoding="utf-8")
    result = checks({"comfyui": {"workflow": str(path)},
                     "video_generation": {"provider": "seedance", "timeout": "secret-invalid"}})
    assert not result["image"].ready and not result["video"].ready
    assert "secret-invalid" not in repr(result)
    bad = checks({"image_generation": {"provider": "api", "base_url": "https://[secret-invalid", "model": "image"}})
    assert not bad["image"].ready


def test_existing_llm_does_not_bypass_model_config_validation():
    invalid = checks({"current_provider": {"model": "gpt-test", "base_url": "https://[secret-invalid",
                                                  "api_key": "placeholder"}}, llm_ready=True)
    assert not invalid["model"].ready
    assert "本地" in invalid["model"].detail
    assert "secret-invalid" not in repr(invalid)

    missing_model = checks({"current_provider": {"model": "", "base_url": LOCAL_PROVIDER["base_url"]}},
                           llm_ready=True)
    assert not missing_model["model"].ready

    valid = {"current_provider": dict(LOCAL_PROVIDER)}
    assert checks(valid, llm_ready=True)["model"].ready
    assert "本地" in checks(valid, llm_ready=True)["model"].detail
    # llm_ready 只作额外门槛：配置有效但宿主没有模型客户端时仍未就绪；None 表示只查配置。
    assert not checks(valid, llm_ready=False)["model"].ready
    assert checks(valid)["model"].ready


def test_model_key_required_only_for_known_remote_hosts():
    remote = {"name": "OpenAI", "model": "gpt-test", "base_url": "https://api.openai.com/v1", "api_key": ""}
    result = checks({"current_provider": remote})
    assert not result["model"].ready
    assert "API Key" in result["model"].detail

    with_key = checks({"current_provider": {**remote, "api_key": "sk-never-display"}})
    assert with_key["model"].ready
    assert "sk-never-display" not in repr(with_key)

    # 本地 Ollama / 局域网 / 自定义网关可能免鉴权，不能只凭“模型非空且远程”误报。
    assert checks({"current_provider": {"model": "local", "base_url": "http://127.0.0.1:11434/v1"}})["model"].ready
    assert checks({"current_provider": {"model": "gateway", "base_url": "https://llm.internal.example/v1"}})["model"].ready
    assert checks({"current_provider": {"name": "OpenAI", "model": "local",
                                         "base_url": "http://localhost:11434/v1"}})["model"].ready
    # base_url 留空时运行时会回落官方 OpenAI 地址，因此同样需要 Key。
    assert not checks({"current_provider": {"model": "gpt-test"}})["model"].ready


def test_offline_readiness_never_opens_network(monkeypatch, tmp_path):
    import httpx
    import src.novel_writer.core.production_readiness as production_readiness

    def forbidden(*args, **kwargs):
        raise AssertionError("offline readiness check must not open network")

    monkeypatch.setattr(httpx, "Client", forbidden)
    monkeypatch.setattr(production_readiness, "_probe_http_json", forbidden)
    monkeypatch.setattr("shutil.which", lambda name: name)
    config = {
        "current_provider": {"model": "gpt-test", "base_url": "https://api.openai.com/v1",
                             "api_key": "sk-test"},
        "image_generation": {"provider": "api", "base_url": "https://img.example.test/v1", "model": "img"},
        "video_generation": {"provider": "comfyui", "base_url": "http://127.0.0.1:8188",
                             "workflow": workflow(tmp_path)},
    }
    result = check_readiness(config)
    assert all(item.ready for item in result)
    assert all(not item.key.startswith("probe_") for item in result)


def test_probe_readiness_uses_readonly_metadata_endpoints_and_auth(monkeypatch, tmp_path):
    import src.novel_writer.core.production_readiness as production_readiness

    calls = []

    def fake_http(url, *, headers, timeout):
        calls.append((url, dict(headers), timeout))
        if url.endswith("/models"):
            return {"data": [{"id": "m"}]}
        return {"system": {"comfyui_version": "test"}, "devices": [{"name": "cpu"}]}

    monkeypatch.setattr(production_readiness, "_probe_http_json", fake_http)
    model_secret = "sk-model-never-display"
    image_secret = "sk-image-never-display"
    config = {
        "current_provider": {"model": "gpt-test", "base_url": "https://api.openai.com/v1/",
                             "api_key": model_secret},
        "image_generation": {"provider": "api", "base_url": "https://img.example.test/v1/",
                             "api_key": image_secret, "model": "img"},
        "video_generation": {"provider": "comfyui", "base_url": "http://127.0.0.1:8188",
                             "workflow": workflow(tmp_path)},
    }
    result = probe_readiness(config, timeout=1.5)
    assert [item.key for item in result] == ["probe_model", "probe_image", "probe_video"]
    assert all(item.ready for item in result)
    assert [call[0] for call in calls] == [
        "https://api.openai.com/v1/models",
        "https://img.example.test/v1/models",
        "http://127.0.0.1:8188/system_stats",
    ]
    assert calls[0][1]["Authorization"] == "Bearer " + model_secret
    assert calls[1][1]["Authorization"] == "Bearer " + image_secret
    assert "Authorization" not in calls[2][1]
    assert all(call[2] == 1.5 for call in calls)
    assert model_secret not in repr(result)
    assert image_secret not in repr(result)


def test_probe_failure_does_not_leak_key_or_exception_text(monkeypatch):
    import src.novel_writer.core.production_readiness as production_readiness

    secret = "sk-never-show-this-in-detail"

    def fake_http(url, *, headers, timeout):
        assert headers.get("Authorization") == "Bearer " + secret
        raise RuntimeError("request failed with Authorization: Bearer " + secret)

    monkeypatch.setattr(production_readiness, "_probe_http_json", fake_http)
    config = {"current_provider": {"model": "gpt-test", "base_url": "https://api.openai.com/v1",
                                   "api_key": secret}}
    result = probe_readiness(config, timeout=0.2)
    assert len(result) == 1
    assert result[0].key == "probe_model" and not result[0].ready
    assert "连接探测失败" in result[0].detail
    assert secret not in repr(result)


def test_probe_http_is_get_without_redirects_and_failure_text_is_fixed(monkeypatch):
    import httpx
    import src.novel_writer.core.production_readiness as production_readiness

    class FakeResponse:
        def __init__(self, status_code, payload=None):
            self.status_code = status_code
            self.payload = payload

        def json(self):
            if isinstance(self.payload, Exception):
                raise self.payload
            return self.payload

    clients = []

    class FakeClient:
        def __init__(self, response, **kwargs):
            self.response = response
            self.kwargs = kwargs
            self.get_calls = []
            clients.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get(self, url, headers=None):
            self.get_calls.append((url, headers))
            return self.response

    responses = [
        FakeResponse(302),
        FakeResponse(401),
        FakeResponse(200, ValueError("not json")),
        FakeResponse(200, {"data": []}),
    ]
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: FakeClient(responses.pop(0), **kwargs))
    secret = "sk-still-secret"
    url = "https://example.test/v1/models"
    headers = {"Authorization": "Bearer " + secret}

    for expected in ("重定向", "HTTP 401", "不是有效 JSON"):
        try:
            production_readiness._probe_http_json(url, headers=headers, timeout=2.0)
        except production_readiness._ProbeError as exc:
            message = str(exc)
            assert expected in message
            assert secret not in message
        else:
            raise AssertionError("probe should have failed")
        assert clients[-1].get_calls == [(url, headers)]
        assert clients[-1].kwargs["follow_redirects"] is False
        assert clients[-1].kwargs["timeout"] == 2.0
        assert not hasattr(clients[-1], "post")

    assert production_readiness._probe_http_json(url, headers=headers, timeout=2.0) == {"data": []}
    assert clients[-1].get_calls == [(url, headers)]


def test_probe_skips_locally_invalid_and_non_http_services(monkeypatch):
    import src.novel_writer.core.production_readiness as production_readiness

    def forbidden(*args, **kwargs):
        raise AssertionError("should not probe invalid or non-HTTP services")

    monkeypatch.setattr(production_readiness, "_probe_http_json", forbidden)
    config = {
        "current_provider": {"model": "gpt-test", "base_url": "https://api.openai.com/v1", "api_key": ""},
        "video_generation": {"provider": "seedance", "api_key": "ark-test"},
    }
    assert probe_readiness(config, timeout=0.1) == []
    assert probe_readiness({"current_provider": {"model": "m", "base_url": "not-a-url"}}, timeout=0.1) == []
    assert probe_readiness(None, timeout=0.1) == []


def test_probe_dedupes_shared_comfyui_endpoint(monkeypatch, tmp_path):
    import src.novel_writer.core.production_readiness as production_readiness

    calls = []

    def fake_http(url, *, headers, timeout):
        calls.append(url)
        return {"system": {}, "devices": []}

    monkeypatch.setattr(production_readiness, "_probe_http_json", fake_http)
    path = workflow(tmp_path)
    config = {
        "comfyui": {"base_url": "http://127.0.0.1:8188", "workflow": path},
        "image_generation": {"provider": "comfyui"},
        "video_generation": {"provider": "comfyui", "base_url": "http://127.0.0.1:8188", "workflow": path},
    }
    result = probe_readiness(config)
    assert [item.key for item in result] == ["probe_image", "probe_video"]
    assert all(item.ready for item in result)
    assert calls == ["http://127.0.0.1:8188/system_stats"]


def test_cli_default_is_offline_and_probe_is_explicit(monkeypatch, capsys):
    import sys
    import src.novel_writer.core.production_readiness as production_readiness
    from src.novel_writer.core import app_config

    monkeypatch.setattr(production_readiness, "check_readiness",
                        lambda config: [ReadinessCheck("model", "创作与审核模型", True, "本地配置检查通过")])
    monkeypatch.setattr(app_config, "load_config", lambda: {})

    def forbidden(*args, **kwargs):
        raise AssertionError("probe must be opt-in")

    monkeypatch.setattr(production_readiness, "probe_readiness", forbidden)
    monkeypatch.setattr(sys, "argv", ["production_readiness"])
    assert production_readiness.main() == 0
    out = capsys.readouterr().out
    assert "仅验证本地配置，未连接外部服务" in out
    assert "实际连接探测" not in out

    def fake_probe(config):
        return [ReadinessCheck("probe_model", "模型服务连接（实际探测）", False,
                               "连接超时（5 秒），请检查服务是否启动、地址和网络。")]

    monkeypatch.setattr(production_readiness, "probe_readiness", fake_probe)
    monkeypatch.setattr(sys, "argv", ["production_readiness", "--probe"])
    assert production_readiness.main() == 1
    out = capsys.readouterr().out
    assert "实际连接探测" in out
    assert "[失败] 模型服务连接（实际探测）" in out

    monkeypatch.setattr(sys, "argv", ["production_readiness", "--probe", "--json"])
    assert production_readiness.main() == 1
    data = json.loads(capsys.readouterr().out)
    assert [item["key"] for item in data] == ["model", "probe_model"]
    assert data[-1]["ready"] is False


def wait_until(app, predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return predicate()


def test_readiness_dialog_refreshes_and_is_read_only():
    from PySide6.QtWidgets import QApplication, QWidget
    from src.novel_writer.ui.drama.readiness_dialog import ReadinessDialog
    QApplication.instance() or QApplication([])
    host = QWidget()
    host.config = {}
    host.llm = None
    dialog = ReadinessDialog(host)
    assert dialog.table.rowCount() == 5
    assert dialog.table.item(0, 1).text() == "待配置"

    # 宿主已有 LLM 也不能让非法或缺失配置显示通过。
    host.llm = object()
    dialog.refresh()
    assert dialog.table.item(0, 1).text() == "待配置"

    host.config = {"current_provider": dict(LOCAL_PROVIDER)}
    before = copy.deepcopy(host.config)
    dialog.refresh()
    assert dialog.table.item(0, 1).text() == "通过"
    assert host.config == before
    assert "本地" in dialog.table.item(0, 2).text()

    # 配置有效但宿主没有模型客户端时，额外门槛仍判为待配置。
    host.llm = None
    dialog.refresh()
    assert dialog.table.item(0, 1).text() == "待配置"
    dialog.close()
    host.close()


def test_readiness_dialog_probe_runs_in_background_and_renders(monkeypatch):
    from PySide6.QtWidgets import QApplication, QWidget
    from src.novel_writer.ui.drama.readiness_dialog import ReadinessDialog
    import src.novel_writer.core.production_readiness as production_readiness

    app = QApplication.instance() or QApplication([])
    host = QWidget()
    host.config = {
        "current_provider": dict(LOCAL_PROVIDER),
        "image_generation": {"provider": "api", "base_url": "http://127.0.0.1:9/v1", "model": "img"},
    }
    host.llm = object()
    main_thread = threading.get_ident()
    calls = []

    def fake_http(url, *, headers, timeout):
        calls.append({"url": url, "headers": dict(headers), "timeout": timeout,
                      "thread": threading.get_ident()})
        return {"data": [{"id": "img"}]}

    monkeypatch.setattr(production_readiness, "_probe_http_json", fake_http)
    dialog = ReadinessDialog(host)
    try:
        assert dialog.table.rowCount() == 5
        assert calls == []  # 打开对话框和重新检查都只做离线检查。

        dialog.probe_button.click()
        assert wait_until(app, lambda: dialog.table.rowCount() == 7, timeout=5.0)
        assert dialog.probe_button.isEnabled()
        assert len(calls) == 2
        assert all(call["thread"] != main_thread for call in calls)
        assert all(call["timeout"] == 5.0 for call in calls)
        assert "sk-" not in json.dumps(calls, default=str)
        assert dialog.table.item(5, 0).text() == "模型服务连接（实际探测）"
        assert dialog.table.item(5, 1).text() == "通过"
        assert dialog.table.item(6, 0).text() == "图片服务连接（实际探测）"
        assert dialog.table.item(6, 1).text() == "通过"
        assert "实际连接测试完成" in dialog.probe_status.text()
        assert "未提交生成任务" in dialog.probe_status.text()

        # 重新检查会清掉旧的探测行，避免把上一次结果当成当前配置的结果。
        dialog.refresh()
        assert dialog.table.rowCount() == 5
        assert "尚未进行实际连接测试" in dialog.probe_status.text()
    finally:
        if dialog._probe_worker is not None:
            dialog._probe_worker.wait(5000)
        for _ in range(50):
            app.processEvents()
        dialog.close()
        host.close()
