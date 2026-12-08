"""把当前 Windows 构建所包含的第三方授权文本放到发布目录。"""

import argparse  # 标准库参数模块，接收已构建的应用目录。
from importlib.metadata import distribution  # 标准库元数据接口，读取实际安装的 wheel 及其授权文件。
from pathlib import Path  # 标准库路径类型，用于定位 Python 和 PyInstaller 的输出。
from shutil import copyfile  # 标准库文件模块，原样复制授权文本而不改动原文。
import sqlite3  # 标准库 SQLite 接口，读取发布包随带的 SQLite 版本。
import sys  # 标准库运行时接口，定位构建环境所使用的 CPython 安装。
import tkinter  # 标准库 Tcl/Tk 接口，确认上游授权文本对应当前 Tcl 版本。
import zstandard  # 第三方 zstandard 包，确认 wheel 内包含的原生 Zstandard 版本。


def _distribution_notice(package: str, filename: str) -> Path:
    """返回实际安装的指定包授权文件，文件不存在或有歧义时停止构建。"""
    installed = distribution(package)
    matches = [
        file
        for file in (installed.files or [])
        if file.name == filename and file.parts[0].endswith(".dist-info")
    ]
    if len(matches) != 1:
        raise RuntimeError(f"Expected one {filename} in the installed {package} wheel.")
    return Path(installed.locate_file(matches[0]))


def collect(bundle: Path) -> None:
    """使用已锁定的依赖与发行版授权文本，为 bundle 创建独立的声明目录。"""
    python_root = Path(sys.base_prefix)
    python_license = python_root / "LICENSE.txt"
    if not python_license.is_file():
        python_license = python_root / "Lib" / "LICENSE.txt"

    # Tcl 与 Zstandard 原生库的授权文本采用仓库中对应精确版本的副本。
    tcl_version = tkinter.Tcl().eval("info patchlevel")
    zstd_version = ".".join(map(str, zstandard.ZSTD_VERSION))
    upstream = Path(__file__).resolve().parent / "notices"
    bundle_notices = bundle / "third-party-notices"
    bundle_notices.mkdir(exist_ok=True)
    copies = {
        "CPython-LICENSE.txt": python_license,
        "PyInstaller-COPYING.txt": _distribution_notice("pyinstaller", "COPYING.txt"),
        "python-zstandard-LICENSE.txt": _distribution_notice("zstandard", "LICENSE"),
        f"Tcl-{tcl_version}-license.terms": upstream / f"Tcl-{tcl_version}-license.terms",
        "Tk-license.terms": bundle / "_internal" / "_tk_data" / "license.terms",
        f"zstd-{zstd_version}-LICENSE": upstream / f"zstd-{zstd_version}-LICENSE",
    }
    web_packages = ("pywebview", "pythonnet", "clr-loader", "cffi", "pycparser", "bottle", "typing-extensions")
    for package in web_packages:
        copies[f"{package}-LICENSE.txt"] = _distribution_notice(package, "LICENSE")
    for notice in (
        "proxy-tools-0.1.0-LICENSE.txt",
        "webview2-1.0.3856.49-LICENSE.txt",
        "webview2-1.0.3856.49-NOTICE.txt",
    ):
        copies[notice] = upstream / notice
    for name, origin in copies.items():
        copyfile(origin, bundle_notices / name)

    versions = sys.version_info
    cp_version = f"{versions.major}.{versions.minor}.{versions.micro}"
    # 清单提供名称、版本和出处，授权正文仍由以上单独的文件完整提供。
    summary = (
        "MemoryHub third-party notices\n\n"
        f"CPython {cp_version}: CPython-LICENSE.txt\n"
        "The CPython notice also identifies Microsoft Distributable Code.\n"
        f"PyInstaller {distribution('pyinstaller').version}: PyInstaller-COPYING.txt, "
        "including the Bootloader Exception.\n"
        f"python-zstandard {distribution('zstandard').version}: python-zstandard-LICENSE.txt\n"
        f"Tcl {tcl_version}: Tcl-{tcl_version}-license.terms\n"
        f"  https://github.com/tcltk/tcl/blob/core-{tcl_version.replace('.', '-')}/license.terms\n"
        "Tk: Tk-license.terms, copied from the bundled Tk data.\n"
        f"Zstandard {zstd_version}: zstd-{zstd_version}-LICENSE\n"
        f"  https://github.com/facebook/zstd/blob/v{zstd_version}/LICENSE\n"
        f"SQLite {sqlite3.sqlite_version}: public domain.\n"
        "  https://sqlite.org/copyright.html\n"
    )
    summary += "".join(f"{package} {distribution(package).version}: {package}-LICENSE.txt\n" for package in web_packages)
    summary += (
        "proxy-tools 0.1.0: proxy-tools-0.1.0-LICENSE.txt\n"
        "  https://github.com/jtushman/proxy_tools/blob/master/LICENSE.txt\n"
        "Microsoft Edge WebView2 SDK 1.0.3856.49: see the bundled LICENSE and NOTICE.\n"
        "  https://www.nuget.org/packages/Microsoft.Web.WebView2/1.0.3856.49\n"
    )
    (bundle_notices / "README.txt").write_text(summary, encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Collect third-party distribution notices.")
    parser.add_argument("bundle", type=Path)
    collect(parser.parse_args().bundle)
