"""开工自检的纯本地测试：不联网、不调用真实 ffmpeg，也不走生成任务。"""
from __future__ import annotations

from collections import namedtuple
from types import SimpleNamespace

from src.novel_writer.core import drama_preflight, image_generation, video_generation


def _stub_ready_tools(monkeypatch):
    """固定外部环境：工具都找得到、模块都可用。"""
    monkeypatch.setattr(drama_preflight, "shutil", SimpleNamespace(which=lambda name: rf"C:\tools\{name}.exe"))
    monkeypatch.setattr(drama_preflight, "_module_available", lambda name: name == "PIL")


def _stub_services(monkeypatch, image_problem="", video_problem=""):
    monkeypatch.setattr(image_generation, "config_from_app", lambda cfg: {"provider": "api"})
    monkeypatch.setattr(image_generation, "configuration_error", lambda cfg: image_problem)
    monkeypatch.setattr(video_generation, "config_from_app", lambda cfg: {"provider": "seedance"})
    monkeypatch.setattr(video_generation, "configuration_error", lambda cfg: video_problem)


def _by_id(checks):
    return {item["id"]: item for item in checks}


def test_intake_questions_lists_only_unanswered_fields():
    everything = [question for _key, question in drama_preflight.INTAKE_FIELDS]
    assert drama_preflight.intake_questions(None) == everything
    assert drama_preflight.intake_questions({"episode_seconds": 0, "aspect": "  ", "intake": {}}) == everything
    # 片长为负、intake 不是字典，同样算没答完
    assert drama_preflight.intake_questions({"episode_seconds": -5, "aspect": "9:16", "intake": "x"}) == [
        everything[0], everything[2],
    ]
    answered = {"episode_seconds": 90, "aspect": "9:16", "intake": {"music_answered": True}}
    assert drama_preflight.intake_questions(answered) == []


def test_check_environment_reports_ready_tools_and_series(monkeypatch):
    _stub_ready_tools(monkeypatch)
    _stub_services(monkeypatch)
    monkeypatch.setenv("ARK_API_KEY", "test-key")

    checks = drama_preflight.check_environment(
        {"video_generation": {"api_key": "config-key"}},
        series={"palette": "青灰", "style": "写实"},
        ffmpeg=r"C:\tools\ffmpeg.exe",
    )

    assert [item["id"] for item in checks] == [
        "Python", "ffmpeg", "ffprobe", "Pillow", "ARK_API_KEY",
        "Codex CLI", "图片服务", "视频服务", "配色", "画风",
    ]
    assert all(item["status"] == "ok" for item in checks), checks
    by_id = _by_id(checks)
    assert by_id["ffmpeg"]["detail"] == r"C:\tools\ffmpeg.exe"
    assert by_id["ffprobe"]["detail"] == r"C:\tools\ffprobe.exe"
    assert by_id["Codex CLI"]["detail"] == r"C:\tools\codex.exe"
    assert by_id["图片服务"]["detail"] == "api"
    assert by_id["视频服务"]["detail"] == "seedance"
    assert by_id["配色"]["detail"] == "青灰"
    assert by_id["画风"]["detail"] == "写实"
    assert by_id["Python"]["detail"].endswith("（≥3.10）")


def test_check_environment_flags_missing_and_warn_items(monkeypatch):
    monkeypatch.delenv("ARK_API_KEY", raising=False)
    monkeypatch.setattr(drama_preflight, "shutil", SimpleNamespace(which=lambda name: None))
    monkeypatch.setattr(drama_preflight, "_module_available", lambda name: False)
    _stub_services(monkeypatch, image_problem="请配置 ComfyUI 工作流模板。", video_problem="请配置 ComfyUI 视频工作流。")

    checks = drama_preflight.check_environment({}, series={})
    by_id = _by_id(checks)

    for name in ("ffmpeg", "Pillow", "图片服务", "视频服务"):
        assert by_id[name]["status"] == "missing", name
    for name in ("ffprobe", "ARK_API_KEY", "Codex CLI", "配色", "画风"):
        assert by_id[name]["status"] == "warn", name
    assert by_id["ffmpeg"]["detail"].startswith("没装 ffmpeg")
    assert by_id["图片服务"]["detail"] == "请配置 ComfyUI 工作流模板。"
    assert by_id["视频服务"]["detail"] == "请配置 ComfyUI 视频工作流。"
    assert by_id["配色"]["detail"].startswith("还没定")
    assert by_id["画风"]["detail"].startswith("还没定")


def test_check_environment_reads_ark_key_from_config_without_leaking_it(monkeypatch):
    _stub_ready_tools(monkeypatch)
    _stub_services(monkeypatch)
    monkeypatch.setenv("ARK_API_KEY", "   ")
    secret = "config-secret-value"

    checks = drama_preflight.check_environment({"video_generation": {"api_key": secret}}, series={})
    ark = _by_id(checks)["ARK_API_KEY"]
    assert ark["status"] == "ok"
    assert secret not in str(checks)


def test_check_environment_loads_config_when_not_given(monkeypatch):
    from src.novel_writer.core import app_config

    _stub_ready_tools(monkeypatch)
    _stub_services(monkeypatch)
    monkeypatch.delenv("ARK_API_KEY", raising=False)
    loaded = {"video_generation": {"api_key": "cfg-key"}}
    seen = []
    monkeypatch.setattr(app_config, "load_config", lambda: loaded)
    monkeypatch.setattr(image_generation, "config_from_app", lambda cfg: seen.append(cfg) or {"provider": "api"})

    checks = drama_preflight.check_environment()

    assert seen == [loaded]
    assert _by_id(checks)["ARK_API_KEY"]["status"] == "ok"


def test_check_environment_reports_python_too_old(monkeypatch):
    _stub_ready_tools(monkeypatch)
    _stub_services(monkeypatch)
    monkeypatch.setenv("ARK_API_KEY", "test-key")
    version_info = namedtuple("version_info", "major minor micro")(3, 9, 0)
    monkeypatch.setattr(drama_preflight, "sys", SimpleNamespace(version_info=version_info))

    checks = drama_preflight.check_environment({}, series={"palette": "p", "style": "s"})

    python = _by_id(checks)["Python"]
    assert python["status"] == "missing"
    assert "3.9.0" in python["detail"] and "≥3.10" in python["detail"]


def test_module_available_checks_real_imports():
    assert drama_preflight._module_available("json") is True
    assert drama_preflight._module_available("definitely_not_installed_module_xyz") is False


def test_missing_checks_and_check_lines_marks_each_status():
    checks = [
        {"id": "Python", "label": "Python", "status": "ok", "detail": "3.14"},
        {"id": "ffprobe", "label": "ffprobe", "status": "warn", "detail": "没装"},
        {"id": "视频服务", "label": "视频服务", "status": "missing", "detail": "请配置"},
        {"id": "未知", "label": "未知", "status": "weird", "detail": "?"},
    ]

    assert drama_preflight.missing_checks(checks) == [checks[2]]
    assert drama_preflight.missing_checks([]) == []
    assert drama_preflight.check_lines(checks) == "\n".join([
        "✅ Python：3.14",
        "⚠️ ffprobe：没装",
        "❌ 视频服务：请配置",
        "· 未知：?",
    ])


def test_build_director_prompt_without_checks_or_project_dir(monkeypatch):
    calls = []
    monkeypatch.setattr(drama_preflight, "check_environment", lambda **kwargs: calls.append(kwargs) or [])

    text = drama_preflight.build_director_prompt()

    assert calls == [{"series": {}}]
    assert text.startswith("# 总导演开工提示词 · 这部短片\n")
    assert drama_preflight.DIRECTOR_PROMPT in text
    assert "- 片长：待定 秒/集" in text
    assert "- 画幅：待定" in text
    assert "- 配乐：不配乐；字幕：不要" in text
    assert "- 项目目录：待定" in text
    assert "drama/retro" not in text
    assert text.endswith("\n")


def test_build_director_prompt_renders_series_and_paths(tmp_path):
    checks = [{"id": "ffmpeg", "label": "ffmpeg", "status": "missing", "detail": "没装"}]
    series = {
        "title": "雾港", "episode_seconds": 75, "aspect": "9:16",
        "music": "片尾钢琴", "subtitles": True,
    }
    root = tmp_path / "雾港"

    text = drama_preflight.build_director_prompt(series, checks, project_name="雾港·第一季", project_dir=root)

    assert text.startswith("# 总导演开工提示词 · 雾港·第一季\n")
    assert "❌ ffmpeg：没装" in text
    assert "- 片长：75 秒/集" in text
    assert "- 画幅：9:16" in text
    assert "- 配乐：片尾钢琴；字幕：要" in text
    assert f"- 项目目录：{root}" in text
    for part in ("episodes", "storyboard", "keyframes", "videos", "review", "exports"):
        assert str(root / "drama" / part) in text
    assert "drama/retro" in text
    # 没传 project_name 时退回剧名
    assert drama_preflight.build_director_prompt(series, checks, project_dir=root).startswith(
        "# 总导演开工提示词 · 雾港\n"
    )


def test_build_preflight_md_lists_questions_missing_tools_and_project_dir(tmp_path):
    checks = [
        {"id": "ffmpeg", "label": "ffmpeg", "status": "missing", "detail": "没装"},
        {"id": "ARK_API_KEY", "label": "ARK_API_KEY", "status": "warn", "detail": "未设置"},
    ]

    text = drama_preflight.build_preflight_md({}, checks, project_dir=tmp_path)

    assert text.startswith("# 开工自检\n")
    for _key, question in drama_preflight.INTAKE_FIELDS:
        assert f"- [ ] {question}" in text
    assert "开工参数已确认" not in text
    assert "❌ ffmpeg：没装" in text
    assert "⚠️ ARK_API_KEY：未设置" in text
    assert "先补齐这些，再开画：" in text
    assert "- ❌ ffmpeg：没装" in text
    assert f"项目目录：`{tmp_path}`" in text
    assert text.endswith("\n")


def test_build_preflight_md_reports_ready_when_nothing_is_missing(monkeypatch):
    monkeypatch.setattr(drama_preflight, "check_environment", lambda **kwargs: [])
    series = {"episode_seconds": 60, "aspect": "16:9", "intake": {"music_answered": True}}

    text = drama_preflight.build_preflight_md(series)

    assert "开工参数已确认 ✅" in text
    assert "工具齐了，可以往下走" in text
    assert "先补齐这些" not in text
    assert "项目目录" not in text


def test_write_preflight_writes_both_documents(tmp_path, monkeypatch):
    series = {
        "title": "雾港", "episode_seconds": 60, "aspect": "16:9",
        "intake": {"music_answered": True}, "palette": "青灰", "style": "写实",
    }
    exports = tmp_path / "drama" / "exports"
    project_dir = tmp_path / "雾港"

    class Store:
        def __init__(self):
            self.exports_dir = exports
            self.project_dir = project_dir
            self.load_calls = 0

        def load_series(self):
            self.load_calls += 1
            return series

    store = Store()
    checks = [
        {"id": "ffmpeg", "label": "ffmpeg", "status": "missing", "detail": "没装"},
        {"id": "ARK_API_KEY", "label": "ARK_API_KEY", "status": "ok", "detail": "已设置"},
    ]
    seen = {}

    def fake_check(cfg, *, series=None):
        seen["cfg"] = cfg
        seen["series"] = series
        return checks

    monkeypatch.setattr(drama_preflight, "check_environment", fake_check)
    cfg = {"video_generation": {"provider": "seedance"}}

    result = drama_preflight.write_preflight(store, cfg=cfg)

    assert store.load_calls == 1
    assert seen == {"cfg": cfg, "series": series}
    report = exports / drama_preflight.PREFLIGHT_FILE
    prompt = exports / drama_preflight.DIRECTOR_PROMPT_FILE
    assert result["report"] == report and result["prompt"] == prompt
    assert result["checks"] is checks
    assert result["missing"] == [checks[0]]
    assert result["questions"] == []
    report_text = report.read_text(encoding="utf-8")
    prompt_text = prompt.read_text(encoding="utf-8")
    assert "- ❌ ffmpeg：没装" in report_text
    assert f"项目目录：`{project_dir}`" in report_text
    assert prompt_text.startswith("# 总导演开工提示词 · 雾港\n")
    assert f"- 项目目录：{project_dir}" in prompt_text
    assert result["summary"] == "自检完成：1 项缺失、0 个问题待答；已写 preflight.md 和 00_总导演开工提示词.md"


def test_write_preflight_prefers_given_series_and_creates_exports_dir(tmp_path, monkeypatch):
    exports = tmp_path / "uncreated" / "drama" / "exports"
    project_dir = tmp_path / "未命名项目"

    class Store:
        def __init__(self):
            self.exports_dir = exports
            self.project_dir = project_dir

        def load_series(self):
            raise AssertionError("传入 series 时不应再读项目文件")

    store = Store()
    calls = []
    monkeypatch.setattr(
        drama_preflight, "check_environment", lambda cfg, *, series=None: calls.append((cfg, series)) or [],
    )

    result = drama_preflight.write_preflight(store, {}, cfg={"image_generation": {}})

    assert calls == [({"image_generation": {}}, {})]
    assert exports.is_dir()
    prompt_text = (exports / drama_preflight.DIRECTOR_PROMPT_FILE).read_text(encoding="utf-8")
    assert prompt_text.startswith("# 总导演开工提示词 · 未命名项目\n")
    assert result["missing"] == []
    assert result["questions"] == [question for _key, question in drama_preflight.INTAKE_FIELDS]
    assert result["summary"].startswith("自检完成：0 项缺失、3 个问题待答；")
