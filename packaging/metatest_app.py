"""PyInstaller 入口：桌面窗口版 MetaTest（无控制台窗口）。

构建：python scripts/build_exe.py
运行：双击 MetaTest.exe，或 MetaTest.exe --project <目录>
"""

from __future__ import annotations

import multiprocessing
import sys

from metatest.web.desktop import main

if __name__ == "__main__":
    # 打包后子进程需要 freeze_support，避免无限重入
    multiprocessing.freeze_support()
    sys.exit(main())
