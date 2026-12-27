"""媒体服务配置迁移：移除金额元数据，保留生成参数和原始创作内容。"""
from copy import deepcopy
import re


_MONEY_WORDS = {
    "price", "prices", "pricing", "cost", "costs", "fee", "fees",
    "billing", "currency", "amount", "balance", "budget",
    "金额", "费用", "单价", "预算", "成本", "计费", "余额", "币种",
}
_MEDIA_SECTIONS = ("image_generation", "video_generation", "comfyui")
_TOKEN_KEYS = {"token_budget", "thinking_budget", "reasoning_budget", "max_token_budget"}
_MONEY_CN = ("金额", "费用", "单价", "预算", "成本", "计费", "余额", "币种")


def clean_media_section(section: dict) -> dict:
    """只按配置键清理，不改提示词、工作流路径、模型名或 token 参数。"""
    def walk(value):
        if isinstance(value, dict):
            result = {}
            for key, item in value.items():
                words = re.sub(r"([a-z])([A-Z])", r"\1_\2", str(key)).lower()
                if words not in _TOKEN_KEYS and (
                    _MONEY_WORDS.intersection(re.split(r"[^\w]+|_", words))
                    or any(word in words for word in _MONEY_CN)
                ):
                    continue
                result[key] = walk(item)
            return result
        if isinstance(value, list):
            return [walk(item) for item in value]
        return deepcopy(value)
    return walk(section)


def clean_media_config(config: dict) -> dict:
    """返回独立副本；仅媒体服务段执行迁移，不影响小说上下文预算。"""
    result = deepcopy(config)
    for name in _MEDIA_SECTIONS:
        if isinstance(result.get(name), dict):
            result[name] = clean_media_section(result[name])
    return result
