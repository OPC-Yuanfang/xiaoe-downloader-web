#!/usr/bin/env python3
"""Restart this workspace's service, preserving tasks and browser sessions."""

import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / ".webapp-data"
BASE = "http://127.0.0.1:8765"
HTTP = build_opener(ProxyHandler({}))


def healthy():
    try:
        with HTTP.open(BASE + "/healthz", timeout=.5) as response:
            return response.status == 200
    except OSError:
        return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--resume-shop", help="继续此任务所属店铺的待处理课程")
    args = parser.parse_args()
    RUNTIME.mkdir(exist_ok=True)
    pid_file = RUNTIME / "server.pid"
    if healthy():
        if not pid_file.exists():
            raise RuntimeError("8765 端口已有服务，未记录本项目 PID；请先确认进程")
        pid = int(pid_file.read_text().strip())
        command = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, check=True).stdout
        proc_cwd = Path(f"/proc/{pid}/cwd")
        if proc_cwd.exists():
            owned = proc_cwd.resolve() == ROOT
        else:
            cwd_fields = subprocess.run(["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"], capture_output=True, text=True, check=True).stdout.splitlines()
            owned = any(field.startswith("n") and Path(field[1:]).resolve() == ROOT for field in cwd_fields)
        if "-m webapp.server" not in command or not owned:
            raise RuntimeError("记录的进程不属于本项目，未停止它")
        os.kill(pid, signal.SIGINT)
        for _ in range(100):
            if not healthy():
                break
            time.sleep(.1)
        else:
            raise RuntimeError("旧服务尚未退出，请稍后重试")
    python = ROOT / ".venv/bin/python"
    with (RUNTIME / "server.log").open("ab") as log:
        os.chmod(RUNTIME / "server.log", 0o600)
        process = subprocess.Popen([str(python) if python.exists() else sys.executable, "-m", "webapp.server", "--host", "127.0.0.1", "--port", "8765"], cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True, close_fds=True)
    pid_file.write_text(str(process.pid) + "\n")
    for _ in range(100):
        if process.poll() is not None:
            raise RuntimeError("启动失败，详情见 .webapp-data/server.log")
        if healthy():
            result = {"ready": True, "pid": process.pid, "url": BASE}
            if args.resume_shop:
                headers = {"Content-Type": "application/json"}
                if os.environ.get("XET_API_TOKEN"):
                    headers["X-API-Token"] = os.environ["XET_API_TOKEN"]
                request = Request(BASE + "/api/auth/continue", json.dumps({"task_id": args.resume_shop}).encode(), headers, method="POST")
                with HTTP.open(request, timeout=10) as response:
                    result["resumed"] = len(json.load(response)["resumed"])
            print(json.dumps(result, ensure_ascii=False))
            return
        time.sleep(.1)
    raise RuntimeError("启动超时，详情见 .webapp-data/server.log")


if __name__ == "__main__":
    main()
