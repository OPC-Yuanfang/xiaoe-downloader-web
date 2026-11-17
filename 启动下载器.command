#!/bin/zsh
# 本文件可以复制到桌面或其他目录。项目移动后，只需修改下面这一行。
PROJECT_DIR='/Users/lishengjie/Develop/OPC/小鹅通'

# Finder 启动时不一定加载终端配置，补上 Homebrew 和系统工具路径。
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:${PATH:-}"

if [[ -x "$PROJECT_DIR/.venv/bin/python" ]]; then
  launcher_python="$PROJECT_DIR/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  launcher_python="$(command -v python3)"
else
  print '未找到 Python 3，请先安装 Python 3.10 或更新版本。'
  if [[ -t 0 ]]; then read -r 'reply?按回车关闭…'; fi
  exit 1
fi

exec "$launcher_python" - "$PROJECT_DIR" "$@" <<'PY'
import fcntl
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
from urllib.request import ProxyHandler, build_opener

stop_requested = False

def request_stop(*_):
    global stop_requested
    stop_requested = True

for terminal_signal in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT):
    signal.signal(terminal_signal, request_stop)

def alive(pid):
    result = subprocess.run(['ps', '-p', str(pid), '-o', 'stat='],
                            capture_output=True, text=True)
    state = result.stdout.strip()
    return bool(state) and not state.startswith('Z')

def owned_process(pid, root):
    command = subprocess.run(['ps', '-p', str(pid), '-o', 'command='],
                             capture_output=True, text=True).stdout
    fields = subprocess.run(['lsof', '-a', '-p', str(pid), '-d', 'cwd', '-Fn'],
                            capture_output=True, text=True).stdout.splitlines()
    return ('-m webapp.server' in command and any(
        value.startswith('n') and Path(value[1:]).resolve() == root for value in fields))

def main():
    root = Path(sys.argv[1]).resolve()
    if not (root / 'webapp/server.py').is_file():
        raise RuntimeError('找不到下载器项目，请修改脚本顶部的 PROJECT_DIR 路径。')
    if sys.version_info < (3, 10):
        raise RuntimeError('需要 Python 3.10 或更新版本。')
    runtime = root / '.webapp-data'
    runtime.mkdir(exist_ok=True, mode=0o700)
    url = 'http://127.0.0.1:8765/'
    http = build_opener(ProxyHandler({}))
    pid_path = runtime / 'server.pid'
    service = None
    pid = None

    def ready():
        try:
            with http.open(url + 'healthz', timeout=1) as response:
                return (response.headers.get('Server', '').startswith('ReplayDesk/')
                        and json.load(response).get('ok') is True)
        except (OSError, ValueError):
            return False

    def open_page():
        if '--no-open' not in sys.argv[2:]:
            subprocess.run(['/usr/bin/open', url], check=True)

    def running():
        return service.poll() is None if service is not None else alive(pid)

    # Keep one terminal responsible for the service throughout its lifetime.
    with (runtime / 'startup.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            for _ in range(100):
                if stop_requested:
                    return
                if ready():
                    open_page()
                    print('下载器已在另一个终端运行。关闭原来的终端窗口即可停止服务。', flush=True)
                    return
                time.sleep(.1)
            raise RuntimeError('另一个终端正在启动服务，请查看那个终端的提示。')
        try:
            if ready():
                existing_pid = int(pid_path.read_text().strip()) if pid_path.exists() else None
                if not existing_pid or not owned_process(existing_pid, root):
                    raise RuntimeError('端口已有服务，但无法确认属于本项目，请先停止原服务。')
                pid = existing_pid
                print('已接管正在运行的下载器。', flush=True)
            else:
                try:
                    with socket.create_connection(('127.0.0.1', 8765), timeout=1):
                        raise RuntimeError('8765 端口被其他程序占用，未启动重复服务。')
                except OSError:
                    pass
                if stop_requested:
                    return
                print('正在启动下载器…', flush=True)
                log_path = runtime / 'server.log'
                with log_path.open('ab') as log:
                    log_path.chmod(0o600)
                    service = subprocess.Popen(
                        [sys.executable, '-m', 'webapp.server', '--host', '127.0.0.1', '--port', '8765'],
                        cwd=root, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                        start_new_session=True, close_fds=True,
                    )
                    pid = service.pid
                for _ in range(100):
                    if stop_requested:
                        return
                    if service.poll() is not None:
                        raise RuntimeError(f'启动失败，请查看日志：{log_path}')
                    if ready():
                        pid_path.write_text(str(pid) + '\n')
                        break
                    time.sleep(.1)
                else:
                    raise RuntimeError(f'启动超时，请查看日志：{log_path}')
            if stop_requested:
                return
            open_page()
            print(f'下载器地址：{url}\n关闭此终端窗口或按 Control+C 即可停止服务。', flush=True)
            while not stop_requested and running():
                time.sleep(.2)
        finally:
            for terminal_signal in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT):
                signal.signal(terminal_signal, signal.SIG_IGN)
            if pid is not None:
                print('\n正在停止下载器…', flush=True)
                # Let the server save progress and close its browser first.
                for shutdown_signal, timeout in ((signal.SIGINT, 15), (signal.SIGTERM, 5), (signal.SIGKILL, 5)):
                    if not running():
                        break
                    try:
                        os.kill(pid, shutdown_signal)
                    except ProcessLookupError:
                        break
                    deadline = time.monotonic() + timeout
                    while running() and time.monotonic() < deadline:
                        time.sleep(.1)
                if running():
                    raise RuntimeError('服务尚未退出，请检查日志。')
                if service is not None:
                    service.wait()
                try:
                    if pid_path.read_text().strip() == str(pid):
                        pid_path.unlink()
                except FileNotFoundError:
                    pass
                print('下载器已停止，下载记录和进度已保留。', flush=True)

try:
    main()
except Exception as exc:
    print(f'启动失败：{exc}', file=sys.stderr)
    sys.exit(1)
PY
