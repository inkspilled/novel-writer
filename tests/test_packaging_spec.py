"""打包 spec 与脚本的完整性回归。

背景：UI 解耦重构（e8a8d60）把 ui/ 拆进子包后，novel-writer.spec 里有 17 条
hiddenimports 还指着重构前的旧路径——PyInstaller 对缺失的 hiddenimport 只告警
不报错，构建「成功」但被钉住的模块实际没进包，坏在运行时才暴露。

这里锁三件事：
1. hiddenimports 引用的 novel_writer.* 模块全部真实存在
2. datas 引用的仓库文件/目录全部存在
3. .bat 脚本保持 CRLF（打包约定红线，LF 会时好时坏）
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC_PATH = ROOT / "novel-writer.spec"


def test_hiddenimports_all_exist():
    spec = SPEC_PATH.read_text(encoding="utf-8")
    imports = re.findall(r"'(novel_writer\.[\w.]+)'", spec)
    assert imports, "spec 里应钉住内部模块"
    missing = []
    for mod in imports:
        rel = mod.replace(".", "/")
        if not ((ROOT / "src" / f"{rel}.py").exists()
                or (ROOT / "src" / rel / "__init__.py").exists()):
            missing.append(mod)
    assert not missing, f"hiddenimports 指向不存在的模块（重构后旧路径？）: {missing}"


def test_datas_all_exist():
    spec = SPEC_PATH.read_text(encoding="utf-8")
    # datas 元组的第一项是仓库内源路径
    datas = re.findall(r"\(\s*'([^']+)'\s*,\s*'[^']*'\s*\)", spec)
    assert datas, "spec 里应有 datas"
    missing = [d for d in datas if not (ROOT / d).exists()]
    assert not missing, f"datas 指向不存在的文件: {missing}"


def test_bat_scripts_are_crlf():
    """bat 必须 CRLF：LF 行尾在部分 Windows 命令解析下时好时坏（打包约定红线）。"""
    bats = list(ROOT.glob("*.bat"))
    assert bats, "仓库里应有构建 bat"
    for bat in bats:
        raw = bat.read_bytes()
        assert b"\r\n" in raw, f"{bat.name} 缺 CRLF"
        # 不允许裸 LF（\n 前没有 \r）
        assert b"\n" not in raw.replace(b"\r\n", b""), f"{bat.name} 混有裸 LF"
