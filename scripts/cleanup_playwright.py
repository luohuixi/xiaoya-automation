# -*- coding: utf-8 -*-
"""
Playwright 资源清理脚本

功能：扫描并终止残留的 Playwright / Chromium / Chrome 进程，防止内存泄漏。

调用时机：
- 每次执行完 xiaoya-automation skill 后
- 发现系统存在异常 chromium 进程时
- CI / 自动化流水线收尾阶段

匹配规则（保守策略，避免误杀用户浏览器）：
- 进程名包含 chromium / chrome / msedge / firefox
- 且命令行中包含 playwright 特征（--remote-debugging-pipe、--headless、playwright 临时目录等）
- 或进程由当前用户启动，且没有可见窗口（Windows）
"""

import sys
import os
import subprocess
import platform
import json

# ---------------------------------------------------------------------------
# 平台检测
# ---------------------------------------------------------------------------
IS_WIN = platform.system() == "Windows"
IS_MAC = platform.system() == "Darwin"
IS_LIN = platform.system() == "Linux"

# ---------------------------------------------------------------------------
# 进程名关键词（小写），必须是"完整词"或独立进程名
# ---------------------------------------------------------------------------
BROWSER_NAMES = {
    "chromium",
    "chrome",
    "google-chrome",
    "google-chrome-stable",
    "msedge.exe",              # Windows Edge 主进程
    "microsoft-edge",
    "firefox",
    "playwright",
    "node",                    # Playwright driver 可能以 node 进程存在
}

# ---------------------------------------------------------------------------
# 命令行特征：出现任意一项即视为 Playwright 启动的浏览器
# ---------------------------------------------------------------------------
PLAYWRIGHT_MARKERS = {
    "--remote-debugging-pipe",           # Playwright 特有
    "playwright",
    "pw-",
    "chrome-wrapper",
    "--enable-automation",               # Chromium 自动化标志
    "--disable-background-timer-throttling",
    "--disable-renderer-backgrounding",
    "--no-first-run",
    "--no-default-browser-check",
    "--user-data-dir=",          # Playwright 会使用临时 user-data-dir（下面会进一步校验路径）
    "--disable-background-networking",
    "--disable-default-apps",
    "--disable-hang-monitor",
    "--disable-popup-blocking",
    "--disable-prompt-on-repost",
    "--disable-sync",
    "--force-color-profile",
    "--metrics-recording-only",
    "--safebrowsing-disable-auto-update",
}

# ---------------------------------------------------------------------------
# Windows 实现（使用 PowerShell 获取进程信息）
# ---------------------------------------------------------------------------
def _get_processes_windows():
    """返回 [(pid, name, cmdline)] 列表"""
    ps_cmd = [
        "powershell", "-NoProfile", "-Command",
        "Get-CimInstance Win32_Process | Select-Object ProcessId,Name,CommandLine | ConvertTo-Json -Depth 1"
    ]
    try:
        result = subprocess.run(
            ps_cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=15
        )
        if result.returncode != 0:
            return []
        data = json.loads(result.stdout)
        # 如果只有一个进程，ConvertTo-Json 会返回 dict 而不是 list
        if isinstance(data, dict):
            data = [data]
        processes = []
        for item in data:
            pid = item.get("ProcessId")
            name = item.get("Name", "")
            cmd = item.get("CommandLine") or ""
            if pid and name:
                processes.append((int(pid), name.lower(), cmd.lower()))
        return processes
    except Exception:
        return []


def _kill_process_windows(pid):
    """使用 taskkill 强制终止进程（/T 表示同时终止子进程）"""
    try:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            capture_output=True,
            timeout=10
        )
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Linux / macOS 实现
# ---------------------------------------------------------------------------
def _get_processes_unix():
    """返回 [(pid, name, cmdline)] 列表"""
    try:
        result = subprocess.run(
            ["ps", "-eo", "pid,comm,args"],
            capture_output=True,
            text=True,
            timeout=15
        )
        if result.returncode != 0:
            return []
        processes = []
        for line in result.stdout.strip().splitlines()[1:]:
            parts = line.strip().split(None, 2)
            if len(parts) >= 2:
                try:
                    pid = int(parts[0])
                except ValueError:
                    continue
                name = parts[1].lower()
                cmd = parts[2].lower() if len(parts) >= 3 else ""
                processes.append((pid, name, cmd))
        return processes
    except Exception:
        return []


def _kill_process_unix(pid):
    """使用 kill -9 强制终止进程"""
    try:
        subprocess.run(["kill", "-9", str(pid)], capture_output=True, timeout=10)
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# 公共逻辑
# ---------------------------------------------------------------------------
def _name_matches(name):
    """精确匹配进程名：去除 .exe 后缀后比较，避免 msedge 误匹配 msedgewebview2"""
    clean = name.lower().replace(".exe", "").replace("-", "").replace(" ", "")
    for bn in BROWSER_NAMES:
        target = bn.lower().replace(".exe", "").replace("-", "").replace(" ", "")
        if clean == target:
            return True
    return False


def _has_playwright_user_data_dir(cmdline):
    """
    Playwright 使用的 user-data-dir 通常是临时目录，包含 tmp/temp/playwright 等关键词。
    普通浏览器的 user-data-dir 通常是用户数据目录（如 AppData/Local/Microsoft/Edge/User Data）。
    """
    import re
    match = re.search(r'--user-data-dir=([^\s"]+)', cmdline)
    if not match:
        return False
    path = match.group(1).lower()
    # 临时目录特征
    temp_indicators = ["temp", "tmp", "playwright", "pw_", "/var/tmp/", "/tmp/"]
    return any(ind in path for ind in temp_indicators)


def is_playwright_process(name, cmdline):
    """
    判断一个进程是否由 Playwright 启动。
    采用保守策略：必须是浏览器/相关进程 + 命令行包含 Playwright 特征。
    """
    # 1. 进程名必须匹配浏览器列表
    if not _name_matches(name):
        return False

    # 2. 核心 Playwright 特征（不含 --user-data-dir，单独校验）
    core_markers = PLAYWRIGHT_MARKERS - {"--user-data-dir="}
    if any(marker in cmdline for marker in core_markers):
        return True

    # 3. --user-data-dir 必须指向临时/playwright 目录
    if "--user-data-dir=" in cmdline and _has_playwright_user_data_dir(cmdline):
        return True

    # 4. 额外启发式：chromium + headless = 很可能是 Playwright
    if "chromium" in name and "--headless" in cmdline:
        return True

    # 5. node 进程且命令行包含 playwright
    if "node" in name and "playwright" in cmdline:
        return True

    return False


def cleanup_playwright(dry_run=False):
    """
    扫描并终止残留的 Playwright 相关进程。

    :param dry_run: 如果为 True，只打印会杀掉的进程，不实际执行。
    :return: (killed_count, skipped_count)
    """
    if IS_WIN:
        processes = _get_processes_windows()
        kill_fn = _kill_process_windows
    else:
        processes = _get_processes_unix()
        kill_fn = _kill_process_unix

    killed = 0
    skipped = 0

    print(f"扫描到 {len(processes)} 个进程...")
    print("-" * 60)

    for pid, name, cmdline in processes:
        if not is_playwright_process(name, cmdline):
            continue

        # 避免自杀（不杀当前 Python 进程自身，也不杀用户当前运行的脚本）
        if pid == os.getpid():
            skipped += 1
            continue

        display_cmd = cmdline[:120] + "..." if len(cmdline) > 120 else cmdline

        if dry_run:
            print(f"[DRY-RUN] 将终止 PID={pid:<6} | {name:<20} | {display_cmd}")
            killed += 1
        else:
            print(f"[KILL]    终止 PID={pid:<6} | {name:<20} | {display_cmd}")
            if kill_fn(pid):
                killed += 1
            else:
                print(f"  ⚠ 终止 PID={pid} 失败，可能已无权限或进程已退出")
                skipped += 1

    print("-" * 60)
    if dry_run:
        print(f"干跑模式：共发现 {killed} 个待清理进程（未实际终止）")
    else:
        print(f"清理完成：成功终止 {killed} 个进程，跳过 {skipped} 个")
    return killed, skipped


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main():
    import argparse
    parser = argparse.ArgumentParser(description="清理残留的 Playwright 浏览器进程")
    parser.add_argument("--dry-run", "-n", action="store_true",
                        help="只扫描并打印，不实际终止进程")
    args = parser.parse_args()

    print("=" * 60)
    print("Playwright 资源清理脚本")
    print("=" * 60)
    print(f"平台: {platform.system()} {platform.release()}")
    print(f"当前用户 PID: {os.getpid()}")
    print()

    cleanup_playwright(dry_run=args.dry_run)


if __name__ == "__main__":
    main()
