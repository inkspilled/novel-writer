"""依赖约束基线守护：constraints.txt 必须精确固定 pyproject 声明的全部直接依赖。

只做静态 TOML / requirements 解析：不联网、不安装，也不读取当前环境已安装版本，
避免把本机基线误用于 CI 各 Python 版本的下限兼容矩阵。
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

try:  # Python 3.11+
    import tomllib
except ModuleNotFoundError:  # Python 3.10：dev 环境的 coverage[toml] 会带入 tomli
    import tomli as tomllib

ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = ROOT / "pyproject.toml"
CONSTRAINTS = ROOT / "constraints.txt"

# 非 pyproject 直接声明、但作为覆盖率门禁的关键工具额外固定的包。
KEY_TOOLS = frozenset({"coverage"})


def _load_pyproject() -> dict:
    with PYPROJECT.open("rb") as fh:
        return tomllib.load(fh)


def _canonical_requirements(items: list[str]) -> set[str]:
    """从 PEP 508 依赖串提取规范化包名，忽略 extras 与环境 marker。"""
    return {canonicalize_name(Requirement(raw).name) for raw in items}


def _direct_packages() -> set[str]:
    """project.dependencies 与 optional-dependencies.dev 中的全部直接包名。"""
    project = _load_pyproject()["project"]
    dev = project.get("optional-dependencies", {}).get("dev", [])
    assert project.get("dependencies"), "pyproject.toml 未声明运行时依赖"
    assert dev, "pyproject.toml 未声明 dev 可选依赖"
    return _canonical_requirements([*project["dependencies"], *dev])


def _constraint_lines() -> list[str]:
    """展开续行、去掉注释与空行，得到 pip requirements 形式的逻辑行。"""
    lines: list[str] = []
    pending = ""
    for raw in CONSTRAINTS.read_text(encoding="utf-8").splitlines():
        line = raw.rstrip()
        if line.lstrip().startswith("#"):
            continue
        if line.endswith("\\"):
            pending += line[:-1] + " "
            continue
        line = (pending + line).strip()
        pending = ""
        line = re.sub(r"(^|\s+)#.*$", "", line).strip()
        if line:
            lines.append(line)
    if pending.strip():
        lines.append(re.sub(r"(^|\s+)#.*$", "", pending).strip())
    return [line for line in lines if line]


def _pins() -> dict[str, str]:
    """解析为 {规范化包名: 版本}；只接受单条 == 精确 pin，不允许重复。"""
    pins: dict[str, str] = {}
    for line in _constraint_lines():
        assert not line.startswith("-"), f"constraints.txt 不应包含 pip 选项: {line!r}"
        try:
            req = Requirement(line)
        except InvalidRequirement as exc:
            pytest.fail(f"constraints.txt 存在无法解析的约束: {line!r} ({exc})")
        assert req.url is None, f"constraints.txt 不应使用 URL 约束: {line!r}"
        specs = list(req.specifier)
        assert len(specs) == 1 and specs[0].operator == "==", (
            f"约束必须且只能使用 == 精确版本: {line!r}"
        )
        version = specs[0].version
        assert not version.endswith(".*"), f"约束不允许通配版本: {line!r}"
        try:
            Version(version)
        except InvalidVersion:
            pytest.fail(f"约束版本号不符合 PEP 440: {line!r}")
        name = canonicalize_name(req.name)
        assert name not in pins, f"重复约束: {name}"
        pins[name] = version
    assert pins, "constraints.txt 没有任何依赖 pin"
    return pins


def test_every_direct_dependency_has_an_exact_constraint():
    direct = _direct_packages()
    pins = _pins()
    missing = sorted(direct - pins.keys())
    assert not missing, f"constraints.txt 缺少直接依赖的 == pin: {missing}"
    # 包名按 PEP 503 规范化后匹配（如 PySide6 / pillow / pytest-cov）。
    assert {"pyside6", "pillow", "pytest-cov"} <= direct & pins.keys()


def test_constraints_only_lock_direct_packages_and_key_tools():
    allowed = _direct_packages() | KEY_TOOLS
    unexpected = sorted(_pins().keys() - allowed)
    assert not unexpected, f"constraints.txt 不应固定传递依赖或未登记包: {unexpected}"


def test_constraint_versions_are_exact_pep440_pins():
    for name, version in _pins().items():
        specs = list(Requirement(f"{name}=={version}").specifier)
        assert len(specs) == 1 and specs[0].operator == "==", name
        assert specs[0].version == version and not version.endswith(".*"), name
        assert Version(version).release, name


def test_direct_dependency_names_ignore_extras_and_markers():
    names = _canonical_requirements(
        [
            'PySide6>=6.7; python_version >= "3.10"',
            'pytest[testing]>=8.0; sys_platform == "win32"',
            "pillow>=10.0",
        ]
    )
    assert names == {"pyside6", "pytest", "pillow"}
