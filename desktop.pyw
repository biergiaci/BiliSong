"""B站听歌收藏助手 —— 桌面窗口启动器。

用 pythonw.exe 运行本文件：后台启动本地服务，并用系统 WebView2 打开一个
独立应用窗口，不显示黑色控制台，也不跳转浏览器。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes
import json
import os
import socket
import sys
import threading
import time
import traceback
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
LOG_FILE = DATA_DIR / "desktop.log"
ICON_FILE = ROOT / "static" / "app.ico"
APP_NAME = "B站听歌收藏助手"
MUTEX_NAME = "Local\\BiliSong_Desktop_SingleInstance"
INSTANCE_FILE = DATA_DIR / "instance.json"

DATA_DIR.mkdir(parents=True, exist_ok=True)

# pythonw 下没有控制台，stdout/stderr 可能为 None；统一写到日志文件。
_log_handle = open(LOG_FILE, "a", encoding="utf-8", buffering=1)
sys.stdout = _log_handle
sys.stderr = _log_handle


def _log(message: str) -> None:
    try:
        _log_handle.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {message}\n")
    except Exception:
        pass


def _show_error(message: str) -> None:
    """pythonw 下没有控制台，用系统弹窗提示启动失败。"""
    try:
        ctypes.windll.user32.MessageBoxW(0, message, APP_NAME, 0x10)
    except Exception:
        pass


def _find_app_window() -> int:
    """只匹配真正可见的应用主窗口，避免找到同名的隐藏辅助窗口。"""
    user32 = ctypes.windll.user32
    findings: list[int] = []

    class RECT(ctypes.Structure):
        _fields_ = [
            ("left", ctypes.c_long),
            ("top", ctypes.c_long),
            ("right", ctypes.c_long),
            ("bottom", ctypes.c_long),
        ]

    callback_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)

    def callback(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length:
            buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buffer, length + 1)
            if buffer.value == APP_NAME:
                rect = RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(rect))
                # 最小化时窗口矩形会变成 -32000 附近，必须仍能识别并恢复
                if user32.IsIconic(hwnd) or (rect.right - rect.left > 400 and rect.bottom - rect.top > 300):
                    findings.append(int(hwnd))
                    return False
        return True

    user32.EnumWindows(callback_type(callback), 0)
    return findings[0] if findings else 0


def _kernel32():
    """带正确 64 位原型的 kernel32，避免 ctypes 默认把 HANDLE 截断成 32 位。"""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    k32.CreateMutexW.restype = ctypes.c_void_p
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    k32.CloseHandle.restype = ctypes.c_bool
    k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_uint32]
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    k32.TerminateProcess.restype = ctypes.c_bool
    k32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    k32.GetExitCodeProcess.restype = ctypes.c_bool
    return k32


def _focus_window_now() -> bool:
    """如果当前已有可见的应用窗口，就把它调到前台并返回 True。"""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    hwnd = _find_app_window()
    if not hwnd:
        return False
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    else:
        user32.ShowWindow(hwnd, 5)  # SW_SHOW
    foreground = user32.GetForegroundWindow()
    foreground_thread = user32.GetWindowThreadProcessId(foreground, None) if foreground else 0
    current_thread = kernel32.GetCurrentThreadId()
    attached = False
    if foreground_thread and foreground_thread != current_thread:
        attached = bool(user32.AttachThreadInput(current_thread, foreground_thread, True))
    try:
        # 先做一次 TOPMOST/NOTOPMOST 切换确保窗口浮到最前，再争取键盘焦点
        flags = 0x0001 | 0x0002 | 0x0040  # SWP_NOSIZE | SWP_NOMOVE | SWP_SHOWWINDOW
        user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, flags)  # HWND_TOPMOST
        user32.SetWindowPos(hwnd, -2, 0, 0, 0, 0, flags)  # HWND_NOTOPMOST
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(current_thread, foreground_thread, False)
    return True


def _focus_existing_window(wait_seconds: float = 5.0) -> bool:
    """等待并聚焦已存在的窗口；超过 wait_seconds 仍没有窗口则返回 False。"""
    deadline = time.monotonic() + wait_seconds
    while True:
        if _focus_window_now():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.15)


def _write_instance_file() -> None:
    """记录当前实例的进程号，供后续点击时判断旧实例是"正在启动"还是"真卡死"。"""
    try:
        INSTANCE_FILE.write_text(
            json.dumps({"pid": os.getpid(), "started": time.time()}), encoding="utf-8"
        )
    except Exception:
        pass


def _read_instance_pid() -> int | None:
    try:
        data = json.loads(INSTANCE_FILE.read_text(encoding="utf-8"))
        pid = int(data.get("pid", 0))
        return pid if pid > 0 else None
    except Exception:
        return None


def _pid_alive(pid: int) -> bool:
    k32 = _kernel32()
    handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        code = ctypes.c_uint32()
        if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True
        return code.value == 259  # STILL_ACTIVE
    finally:
        k32.CloseHandle(handle)


def _clear_instance_file() -> None:
    try:
        if _read_instance_pid() == os.getpid():
            INSTANCE_FILE.unlink(missing_ok=True)
    except Exception:
        pass


def _window_geometry() -> tuple[int, int, int | None, int | None]:
    """让默认窗口完整落在系统工作区（扣除任务栏）内，并适配 100%/125%/150% 缩放。"""
    user32 = ctypes.windll.user32

    class RECT(ctypes.Structure):
        _fields_ = [
            ("left", ctypes.c_long),
            ("top", ctypes.c_long),
            ("right", ctypes.c_long),
            ("bottom", ctypes.c_long),
        ]

    rect = RECT()
    # SPI_GETWORKAREA = 0x0030，返回的是物理像素
    if not user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):
        return 1320, 880, None, None
    try:
        scale = user32.GetDpiForSystem() / 96.0
    except Exception:
        scale = 1.0
    if scale <= 0:
        scale = 1.0
    work_w = (rect.right - rect.left) / scale
    work_h = (rect.bottom - rect.top) / scale
    width = max(900, min(1320, int(work_w) - 24))
    height = max(620, min(880, int(work_h) - 16))
    x = int(rect.left / scale) + max(0, (int(work_w) - width) // 2)
    y = int(rect.top / scale) + max(0, (int(work_h) - height) // 2)
    return width, height, x, y


def _port_is_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("0.0.0.0", port))
            return True
        except OSError:
            return False


def _pick_port() -> int:
    preferred = int(os.environ.get("BILISONG_PORT", "8765"))
    if _port_is_free(preferred):
        return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("0.0.0.0", 0))
        return int(s.getsockname()[1])


def _health_ok(port: int, timeout: float = 0.5) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return bool(data.get("ok")) and data.get("app") == APP_NAME
    except Exception:
        return False


def _wait_for_server(port: int, server, timeout: float = 30.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _health_ok(port):
            return
        if getattr(server, "should_exit", False):
            break
        time.sleep(0.15)
    raise RuntimeError(f"本地服务没有在端口 {port} 启动成功，请查看 data/desktop.log")


_CLR_CONFIG = """<?xml version="1.0" encoding="utf-8"?>
<configuration>
  <runtime>
    <loadFromRemoteSources enabled="true"/>
  </runtime>
</configuration>
"""


def _ensure_clr_load_from_remote_sources() -> None:
    """保证 pythonnet 能在子 AppDomain 里加载 Python.Runtime.dll，否则窗口永远不会出现。

    pywebview 的 edgechromium 后端依赖 pythonnet，而 pythonnet 的 clr_loader 会在新建的
    子 AppDomain 里 Assembly.LoadFrom(Python.Runtime.dll)。当系统把本地 file:// 路径划入
    Internet 区域时，.NET Framework 会以 CAS 0x80131515 拒绝加载，clr_loader 的原生 shim
    又会吞掉异常，只剩 "Failed to resolve Python.Runtime.Loader.Initialize"。
    实测只有真实解释器（python.exe / pythonw.exe）旁边的 <exe>.config 里的
    loadFromRemoteSources 开关会被子 AppDomain 继承；注册表开关和 AppDomain 自己的配置都无效。
    """
    import ctypes

    buf = ctypes.create_unicode_buffer(1024)
    ctypes.windll.kernel32.GetModuleFileNameW(None, buf, 1024)
    base = Path(sys.base_prefix)
    for exe in (Path(buf.value), base / "python.exe", base / "pythonw.exe"):
        config = exe.with_name(exe.name + ".config")
        try:
            if config.exists():
                if "loadFromRemoteSources" not in config.read_text(encoding="utf-8", errors="replace"):
                    _log(f"{config} 已存在但不含 loadFromRemoteSources，不覆盖")
                continue
            config.write_text(_CLR_CONFIG, encoding="utf-8")
            _log(f"已写入 .NET 配置 {config}")
        except Exception as exc:
            _log(f"写入 {config} 失败：{exc!r}")


_T0 = time.perf_counter()


def main() -> None:
    _log(f"启动计时：解释器就绪 {time.perf_counter() - _T0:.2f}s")
    # 单实例：已经打开时不再起第二个窗口，直接聚焦原窗口。
    kernel32 = _kernel32()
    user32 = ctypes.windll.user32
    mutex = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        # 旧实例可能只是在启动中（冷启动/首次加载要几秒），先等它的窗口出现，
        # 不要一上来就杀掉它，否则会出现「点了没反应」甚至弹出错误提示框的怪声。
        old_pid = _read_instance_pid()
        wait_seconds = 10.0 if (old_pid and _pid_alive(old_pid)) else 3.0
        _log(f"已有实例在运行（pid={old_pid}），等待它的窗口最多 {wait_seconds:.0f}s")
        if _focus_existing_window(wait_seconds):
            kernel32.CloseHandle(mutex)
            return
        # 等了足够久仍没有可见窗口：说明是残留/卡死的进程，结束它再接管
        _log("等待旧实例超时且没有窗口，清理残留进程后重新启动")
        _kill_stale_instances()
        kernel32.CloseHandle(mutex)
        mutex = None
        # 旧进程退出后互斥体句柄释放需要一点时间，最多等 10 秒再重新申请
        for _ in range(50):
            time.sleep(0.2)
            mutex = kernel32.CreateMutexW(None, False, MUTEX_NAME)
            if ctypes.get_last_error() != 183:
                break
            kernel32.CloseHandle(mutex)
            mutex = None
        else:
            _log("旧实例迟迟没有退出，但窗口无法显示，本次启动放弃")
            return
        _write_instance_file()
    else:
        _write_instance_file()

    # 必须在 import webview（内部会加载 pythonnet）之前执行
    _ensure_clr_load_from_remote_sources()

    # WebView2 会使用系统代理/PAC。若系统里残留了一个不可达的 PAC 地址，页面发出的
    # fetch 会一直停在 pending，表现为登录二维码一直“正在生成二维码…”、点刷新也没反应。
    # 桌面端只访问本机 127.0.0.1 服务，直接禁用代理，避免网络服务卡在代理解析上。
    browser_args = os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "")
    if "--no-proxy-server" not in browser_args:
        os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
            f"{browser_args} --no-proxy-server".strip()
        )

    import uvicorn
    import webview

    from app import APP_VERSION, app as fastapi_app
    _log(f"启动计时：依赖导入完成 {time.perf_counter() - _T0:.2f}s")

    port = _pick_port()
    url = f"http://127.0.0.1:{port}"
    config = uvicorn.Config(
        fastapi_app,
        host="0.0.0.0",
        port=port,
        log_level="warning",
        access_log=False,
        timeout_graceful_shutdown=1,
    )
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # 服务运行在后台线程里
    thread = threading.Thread(target=server.run, name="bilisong-server", daemon=True)
    thread.start()

    try:
        _wait_for_server(port, server)
        _log(f"启动计时：本地服务就绪 {time.perf_counter() - _T0:.2f}s")
        width, height, x, y = _window_geometry()
        _log(f"启动计时：窗口创建前 {time.perf_counter() - _T0:.2f}s")
        window = webview.create_window(
            APP_NAME,
            url,
            width=width,
            height=height,
            x=x,
            y=y,
            min_size=(980, 660),
            resizable=True,
            background_color="#0b0d17",
            text_select=True,
            zoomable=True,
        )
        window.events.loaded += lambda: _log(f"启动计时：页面加载完成 {time.perf_counter() - _T0:.2f}s")
        webview.start(
            gui="edgechromium",
            debug=False,
            private_mode=False,
            storage_path=str(DATA_DIR / "webview"),
            icon=str(ICON_FILE) if ICON_FILE.exists() else None,
        )
    finally:
        server.should_exit = True
        thread.join(timeout=3)
        _log("桌面窗口已关闭")
        _clear_instance_file()
        try:
            user32.PostQuitMessage(0)
        except Exception:
            pass


def _kill_stale_instances() -> None:
    """结束没有可见窗口的残留 BiliSong 进程，避免端口被旧服务占住。"""
    try:
        import subprocess

        me = os.getpid()
        # 用 -like 通配而不是正则，避免多层转义出错
        script = (
            "Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe' OR Name='python.exe'\" | "
            "Where-Object { $_.CommandLine -like '*BiliSong*desktop.pyw*' -or "
            "$_.CommandLine -like '*BiliSong*app.py*' } | "
            "Select-Object -ExpandProperty ProcessId"
        )
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=0x08000000,  # CREATE_NO_WINDOW
        ).stdout
        for line in out.split():
            if not line.strip().isdigit():
                continue
            pid = int(line.strip())
            if pid == me:
                continue
            kernel32 = _kernel32()
            handle = kernel32.OpenProcess(0x0001, False, pid)  # PROCESS_TERMINATE
            if handle:
                kernel32.TerminateProcess(handle, 1)
                kernel32.CloseHandle(handle)
                _log(f"已结束残留进程 pid={pid}")
    except Exception as exc:  # 接管失败也不应阻止启动
        _log(f"清理残留进程失败：{exc!r}")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        tb = traceback.format_exc()
        _log("启动失败:\n" + tb)
        _show_error("程序启动失败，详细信息已写入 data/desktop.log\n\n" + tb[-600:])
        sys.exit(1)
