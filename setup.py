"""
打包构建钩子：在缺少前端静态产物且本机存在 npm 时自动构建 web/static，不影响可编辑安装。
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from setuptools import setup
from setuptools.command.build_py import build_py as _build_py


class _BuildPy(_build_py):
    def run(self) -> None:
        if not self.editable_mode:
            root = Path(__file__).resolve().parent
            index_html = root / "web" / "static" / "index.html"
            npm = shutil.which("npm")
            if not index_html.exists() and npm is not None and (root / "web" / "package.json").exists():
                subprocess.run([npm, "--prefix", str(root / "web"), "run", "build"], check=True)
        super().run()


setup(cmdclass={"build_py": _BuildPy})
