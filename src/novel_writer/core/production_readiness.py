"""制作环境检查：默认仅做离线配置检查；实际连接探测需显式调用，且只读。"""
from dataclasses import dataclass, asdict
import json
import math
from pathlib import Path
import shutil
from urllib.parse import urlparse


@dataclass(frozen=True)
class ReadinessCheck:
    key: str
    label: str
    ready: bool
    detail: str


DEFAULT_LLM_BASE_URL = "https://api.openai.com/v1"
DEFAULT_PROBE_TIMEOUT = 5.0
PROBE_MAX_TIMEOUT = 30.0

# 仅对默认提供商中的这些官方远程主机，在缺少 api_key 时判为未就绪。
# localhost / 127.0.0.1、局域网地址与自定义网关可能免鉴权，不能只凭主机名武断判失败。
_REMOTE_KEY_HOSTS = frozenset({
    "api.openai.com",
    "api.deepseek.com",
    "api.moonshot.cn",
    "open.bigmodel.cn",
    "dashscope.aliyuncs.com",
    "dashscope-intl.aliyuncs.com",
    "api.milai.com",
})


class _ProbeError(Exception):
    """探测失败的固定文案；不携带原始异常、请求头或响应正文。"""


def _valid_url(value) -> bool:
    try:
        url = urlparse(str(value or ""))
        port = url.port  # 访问属性以验证非法端口。
        return url.scheme in ("http", "https") and bool(url.hostname) and (port is None or port > 0)
    except ValueError:
        return False


def _url_host(value) -> str:
    try:
        return (urlparse(str(value or "")).hostname or "").lower()
    except ValueError:
        return ""


def _host_is_local(host: str) -> bool:
    return host in ("localhost", "::1") or host.endswith(".localhost") or host.startswith("127.")


def _llm_base_url(provider) -> str:
    if not isinstance(provider, dict):
        return ""
    return str(provider.get("base_url") or "").strip() or DEFAULT_LLM_BASE_URL


def _llm_config_error(provider) -> str:
    """校验与 llm_mixin._create_llm 一致的创建前提，并补上地址/已知远程主机密钥检查。"""
    if not isinstance(provider, dict):
        return "本地模型配置无效，请在「模型与智能体」重新保存模型设置。"
    model = provider.get("model")
    if not isinstance(model, str) or not model.strip():
        return "本地模型配置未通过：请在「模型与智能体」配置并启用模型。"
    base_url = _llm_base_url(provider)
    if not _valid_url(base_url):
        return "本地模型配置未通过：模型服务地址无效，请填写 HTTP / HTTPS 地址。"
    host = _url_host(base_url)
    requires_key = host in _REMOTE_KEY_HOSTS or host.endswith(".openai.azure.com")
    if requires_key and not str(provider.get("api_key") or "").strip():
        return "本地模型配置未通过：当前远程模型服务缺少 API Key，请在「模型与智能体」填写。"
    return ""


def _workflow_error(value, required=()) -> str:
    if not value:
        return "未选择工作流，请在服务设置中选择 API 格式 JSON。"
    try:
        data = json.loads(Path(value).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, TypeError):
        return "工作流不存在、不可读或不是有效 JSON，请重新选择。"
    if not isinstance(data, dict) or not data or "nodes" in data:
        return "工作流必须从 ComfyUI 导出为 API 格式。"
    if not all(isinstance(node, dict) and node.get("class_type")
               and isinstance(node.get("inputs"), dict) for node in data.values()):
        return "工作流节点缺少 class_type 或 inputs，请重新导出 API 格式。"
    text = json.dumps(data)
    if any("{{" + name + "}}" not in text for name in required):
        return "工作流缺少必要占位符：" + "、".join("{{" + name + "}}" for name in required)
    return ""


def _media_check(config, kind) -> ReadinessCheck:
    from . import image_generation, video_generation
    module = image_generation if kind == "image" else video_generation
    label = "图片生成" if kind == "image" else "视频生成"
    try:
        cfg = module.config_from_app(config)
        provider = cfg.get("provider")
        allowed = ("comfyui", "api", "codex") if kind == "image" else ("comfyui", "seedance")
        error = ""
        if provider not in allowed:
            error = "服务类型无效，请重新选择。"
        elif provider == "codex":
            from .codex_cli import codex_binary
            binary = cfg.get("codex_bin") or codex_binary()
            if not binary or not (Path(binary).is_file() or shutil.which(str(binary))):
                error = "未找到 Codex CLI，请填写有效可执行文件或加入 PATH。"
        else:
            if not _valid_url(cfg.get("base_url")):
                error = "服务地址无效，请填写 HTTP / HTTPS 地址。"
            elif provider == "comfyui":
                required = ("positive", "first_frame", "last_frame") if kind == "video" else ("positive",)
                error = _workflow_error(cfg.get("workflow"), required)
                if not error and kind == "image" and cfg.get("reference_workflow"):
                    error = _workflow_error(cfg["reference_workflow"], ("positive", "reference_image"))
            else:
                error = module.configuration_error(cfg)
        return ReadinessCheck(kind, label, not bool(error), error or "本地配置检查通过；服务连接与模型权限需实际调用验证。")
    except (ValueError, TypeError, OSError, OverflowError):
        return ReadinessCheck(kind, label, False, "配置格式无效，请重新保存服务设置。")


def _model_check(config, llm_ready) -> ReadinessCheck:
    provider = config.get("current_provider")
    error = _llm_config_error(provider)
    if error:
        return ReadinessCheck("model", "创作与审核模型", False, error)
    base_url = _llm_base_url(provider)
    missing_key_note = ""
    if not _host_is_local(_url_host(base_url)) and not str(provider.get("api_key") or "").strip():
        missing_key_note = "未检测到 API Key，若该服务要求鉴权将无法调用；"
    if llm_ready is not None and not llm_ready:
        return ReadinessCheck(
            "model", "创作与审核模型", False,
            "本地配置检查通过，但当前未创建模型客户端；请重新保存模型设置或重启应用后再检查。",
        )
    return ReadinessCheck(
        "model", "创作与审核模型", True,
        "本地模型配置检查通过（未验证服务连接）；" + missing_key_note + "视觉审核还需模型支持图片输入。",
    )


def check_readiness(config: dict, *, llm_ready: bool | None = None) -> list[ReadinessCheck]:
    """默认的离线检查：只读本地配置与工具路径，绝不发起网络请求。

    ``llm_ready`` 只作额外门槛：即使宿主已创建 LLM 客户端，也仍先校验
    ``current_provider`` 的模型、地址与已知远程主机的 API Key；``False`` 表示当前
    没有可用模型客户端，``None`` 表示只做配置检查（CLI 默认）。
    """
    if not isinstance(config, dict):
        config = {}
    return [
        _model_check(config, llm_ready),
        _media_check(config, "image"),
        _media_check(config, "video"),
        ReadinessCheck("ffmpeg", "视频后期工具", bool(shutil.which("ffmpeg")),
                       "已找到 FFmpeg。" if shutil.which("ffmpeg") else "未找到 FFmpeg，请安装并加入 PATH 后重启应用。"),
        ReadinessCheck("ffprobe", "视频检测工具", bool(shutil.which("ffprobe")),
                       "已找到 FFprobe。" if shutil.which("ffprobe") else "未找到 FFprobe，请安装并加入 PATH 后重启应用。"),
    ]


def _probe_http_json(url: str, *, headers: dict, timeout: float):
    """只读 GET 并解析 JSON；失败文案固定，绝不拼入原始异常、URL 或请求头。"""
    import httpx

    try:
        with httpx.Client(timeout=timeout, follow_redirects=False) as client:
            response = client.get(url, headers=headers)
    except httpx.TimeoutException:
        raise _ProbeError(f"连接超时（{timeout:g} 秒），请检查服务是否启动、地址和网络。") from None
    except httpx.HTTPError:
        raise _ProbeError("连接失败，请检查服务是否启动、地址和网络。") from None

    status = response.status_code
    if 300 <= status < 400:
        raise _ProbeError(f"服务返回 HTTP {status} 重定向，探测未跟随重定向；请直接填写最终 API 地址。")
    if not 200 <= status < 300:
        raise _ProbeError(f"服务返回 HTTP {status}；请检查服务地址、API Key、权限或服务状态。")
    try:
        return response.json()
    except ValueError:
        raise _ProbeError("服务已响应但不是有效 JSON；请确认地址指向兼容 API。") from None


def _model_entry_count(data):
    if isinstance(data, dict):
        items = data.get("data")
        return len(items) if isinstance(items, list) else None
    return len(data) if isinstance(data, list) else None


def _models_probe_result(base_url, api_key, timeout: float) -> tuple[bool, str]:
    headers = {"Accept": "application/json"}
    key = str(api_key or "").strip()
    if key:
        headers["Authorization"] = "Bearer " + key
    url = str(base_url or "").rstrip("/") + "/models"
    try:
        data = _probe_http_json(url, headers=headers, timeout=timeout)
    except _ProbeError as exc:
        return False, str(exc)
    except Exception:
        return False, "连接探测失败，请检查服务配置、网络或响应格式。"
    if isinstance(data, dict) and data.get("error") and "data" not in data:
        return False, "服务以 JSON 错误响应；请检查服务地址、API Key 与权限。"
    count = _model_entry_count(data)
    if count is None:
        return True, "实际 GET /models 成功（HTTP 2xx，返回有效 JSON）；仅验证服务连通性，未验证模型能力或提交生成任务。"
    return True, f"实际 GET /models 成功（HTTP 2xx，返回 {count} 个模型条目）；仅验证服务连通性，未验证模型能力或提交生成任务。"


def _comfy_probe_result(base_url, timeout: float) -> tuple[bool, str]:
    url = str(base_url or "").rstrip("/") + "/system_stats"
    try:
        data = _probe_http_json(url, headers={"Accept": "application/json"}, timeout=timeout)
    except _ProbeError as exc:
        return False, str(exc)
    except Exception:
        return False, "连接探测失败，请检查服务配置、网络或响应格式。"
    if not isinstance(data, dict) or not ("system" in data or "devices" in data):
        return False, "GET /system_stats 已响应，但内容不符合 ComfyUI 结构；请确认地址指向 ComfyUI。"
    devices = data.get("devices")
    suffix = "仅验证服务连通性，未检查工作流节点、模型文件或提交生成任务。"
    if isinstance(devices, list):
        return True, f"实际 GET /system_stats 成功（HTTP 2xx，返回 {len(devices)} 个设备）；" + suffix
    return True, "实际 GET /system_stats 成功（HTTP 2xx，返回有效 JSON）；" + suffix


def _probe_timeout(timeout) -> float:
    try:
        seconds = float(timeout)
    except (TypeError, ValueError):
        return DEFAULT_PROBE_TIMEOUT
    if not math.isfinite(seconds) or seconds <= 0:
        return DEFAULT_PROBE_TIMEOUT
    return min(seconds, PROBE_MAX_TIMEOUT)


def probe_readiness(config: dict, *, timeout: float = DEFAULT_PROBE_TIMEOUT) -> list[ReadinessCheck]:
    """显式实际连接探测（可选，不属于默认离线检查）。

    仅对已通过本地配置检查的服务发起只读 GET：
      * ``current_provider`` 与 OpenAI 兼容图片 API：GET ``{base_url}/models``，
        有 api_key 时带 ``Authorization: Bearer <key>``；
      * provider 为 comfyui 的图片/视频服务：GET ``{base_url}/system_stats``。
    不提交生成/图像/视频任务，不跟随重定向，不打印或回显密钥。返回带 ``probe_``
    前缀、与 ReadinessCheck 同结构的条目；Seedance、Codex 暂无免任务 HTTP 探针。
    """
    if not isinstance(config, dict):
        return []
    seconds = _probe_timeout(timeout)
    results: list[ReadinessCheck] = []

    provider = config.get("current_provider")
    if isinstance(provider, dict) and not _llm_config_error(provider):
        ready, detail = _models_probe_result(_llm_base_url(provider), provider.get("api_key"), seconds)
        results.append(ReadinessCheck("probe_model", "模型服务连接（实际探测）", ready, detail))

    from . import image_generation, video_generation

    comfy_cache: dict[str, tuple[bool, str]] = {}

    def comfy_result(base_url: str) -> tuple[bool, str]:
        if base_url not in comfy_cache:
            comfy_cache[base_url] = _comfy_probe_result(base_url, seconds)
        return comfy_cache[base_url]

    try:
        image_cfg = image_generation.config_from_app(config)
        image_local = _media_check(config, "image")
    except Exception:
        image_cfg, image_local = {}, None
    if image_local is not None and image_local.ready:
        if image_cfg.get("provider") == "api":
            ready, detail = _models_probe_result(image_cfg.get("base_url"), image_cfg.get("api_key"), seconds)
            results.append(ReadinessCheck("probe_image", "图片服务连接（实际探测）", ready, detail))
        elif image_cfg.get("provider") == "comfyui":
            ready, detail = comfy_result(str(image_cfg.get("base_url") or ""))
            results.append(ReadinessCheck("probe_image", "图片服务连接（ComfyUI 实际探测）", ready, detail))

    try:
        video_cfg = video_generation.config_from_app(config)
        video_local = _media_check(config, "video")
    except Exception:
        video_cfg, video_local = {}, None
    if video_local is not None and video_local.ready and video_cfg.get("provider") == "comfyui":
        ready, detail = comfy_result(str(video_cfg.get("base_url") or ""))
        results.append(ReadinessCheck("probe_video", "视频服务连接（ComfyUI 实际探测）", ready, detail))

    return results


def main() -> int:
    import argparse
    import sys
    from .app_config import load_config
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="检查短剧制作环境（默认离线，不提交生成任务；--probe 仅做只读连接探测）")
    parser.add_argument("--json", action="store_true", help="输出可供交付检查使用的 JSON")
    parser.add_argument("--probe", action="store_true", help="显式探测已配置服务：GET /models 或 /system_stats，短超时，不提交生成任务")
    args = parser.parse_args()
    config = load_config()
    checks = check_readiness(config)
    if args.probe:
        checks = [*checks, *probe_readiness(config)]
    if args.json:
        print(json.dumps([asdict(item) for item in checks], ensure_ascii=False, indent=2))
    else:
        if args.probe:
            print("制作环境检查（本地配置检查 + 实际连接探测：仅 GET 元数据端点，不提交生成任务）")
        else:
            print("制作环境检查（仅验证本地配置，未连接外部服务）")
        for item in checks:
            if item.ready:
                status = "[通过]"
            elif item.key.startswith("probe_"):
                status = "[失败]"
            else:
                status = "[待配置]"
            print(f"{status} {item.label}：{item.detail}")
        if args.probe:
            print("说明：实际连接探测覆盖已通过本地配置检查的模型、OpenAI 兼容图片 API 与 ComfyUI；Seedance、Codex 与模型生成能力未探测。")
    return 0 if all(item.ready for item in checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
