"""Open known download locations on the machine running this service."""
from pathlib import Path
import os
import subprocess
import sys


def open_location(path, *, reveal=False):
    path = Path(path).resolve()
    if not path.exists():
        raise ValueError("文件或目录已移动，请检查保存位置")
    directory = path.parent if reveal else path
    if sys.platform == "darwin":
        command = ["open", "-R", str(path)] if reveal else ["open", str(directory)]
    elif sys.platform == "win32":
        command = ["explorer.exe", "/select,", str(path)] if reveal else ["explorer.exe", str(directory)]
    else:
        if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            raise ValueError("下载设备没有桌面环境，请复制保存路径打开")
        command = ["xdg-open", str(directory)]
    try:
        subprocess.run(command, check=True, timeout=10, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    except (OSError, subprocess.SubprocessError):
        raise ValueError("无法打开文件夹，请复制保存路径手动打开") from None
    return {"opened": True, "path": str(directory)}
