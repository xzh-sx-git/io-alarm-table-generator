# -*- coding: utf-8 -*-
"""打包为单文件 exe：python build_exe.py"""
import os
import sys

import PyInstaller.__main__

HERE = os.path.dirname(os.path.abspath(__file__))
APP_ICON = os.path.join(HERE, "assets", "icon.ico")


def main():
    os.chdir(HERE)
    PyInstaller.__main__.run([
        "main.py",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--collect-all", "tkinterdnd2",
        "--hidden-import", "tkinterdnd2",
        "--name", "IO报警表生成器",
        "--icon", APP_ICON,
        "--distpath", os.path.join(HERE, "dist"),
        "--workpath", os.path.join(HERE, "build"),
        "--specpath", os.path.join(HERE, "build"),
    ])


if __name__ == "__main__":
    sys.exit(main())
