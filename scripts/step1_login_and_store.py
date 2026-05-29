# -*- coding: utf-8 -*-
"""
小雅·师说自动化脚本 (xiaoya-automation)
Step 1: 保存登录状态

本脚本自动化完成以下流程：
1. 导航至小雅首页
2. 点击右上角"登录"按钮
3. 处理分辨率提示弹窗（如存在）
4. 输入账号和密码
5. 点击登录表单提交
6. 等待课程页面加载并保存登录态 (xiaoya_auth.json)

保存的登录态文件供后续 Playwright MCP / Agent 直接加载，
无需再次输入账号密码即可访问已登录页面。

依赖: playwright (`pip install playwright` && `playwright install`)
"""

import sys
import os
import json
import argparse
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout

# Fix Windows console encoding
if sys.platform == "win32":
    import io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8')


# =============================================================================
# 加载外部配置文件 (账号密码)
# =============================================================================
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
SKILL_ROOT = os.path.dirname(SCRIPT_DIR)
CONFIG_PATH = os.path.join(SKILL_ROOT, "config.json")

_config = {}
if os.path.exists(CONFIG_PATH):
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            _config = json.load(f)
    except Exception:
        pass

# 从配置文件读取默认账号密码
DEFAULT_USERNAME = _config.get("username", "")
DEFAULT_PASSWORD = _config.get("password", "")

# =============================================================================
# 脚本内置默认配置
# =============================================================================
DEFAULT_NAMESPACE = os.getenv("XIAOYA_NAMESPACE", DEFAULT_USERNAME or "default")
BASE_URL = "https://ccnu.ai-augmented.com"
LOGIN_URL = f"{BASE_URL}/home"
COURSE_URL = f"{BASE_URL}/app/jx-web/mycourse"


def get_namespace_dir(namespace: str) -> str:
    """获取命名空间目录路径"""
    return os.path.join("namespaces", namespace)


def ensure_namespace_dir(namespace: str) -> str:
    """确保命名空间目录存在，返回路径"""
    ns_dir = get_namespace_dir(namespace)
    os.makedirs(ns_dir, exist_ok=True)
    return ns_dir


def resolve_credentials(args) -> tuple[str, str]:
    """从环境变量或命令行参数获取账号密码，回退到默认值。"""
    username = args.username or DEFAULT_USERNAME
    password = args.password or DEFAULT_PASSWORD
    return username, password


def generate_mcp_inject_js(auth_data: dict, output_path: str = "mcp_auth_inject.js"):
    """
    根据 storage_state 数据生成可在 MCP browser_evaluate 中直接执行的 JS 代码。
    
    生成的代码会自动设置 cookies（排除 HttpOnly）和 localStorage/sessionStorage，
    执行后刷新页面即可恢复登录态。
    """
    js_lines = [
        "// 小雅登录态注入代码 (MCP browser_evaluate 可直接执行)",
        "// 用法：在 MCP 中调用 browser_evaluate，将以下内容作为 function 参数执行",
        "(function() {",
        "  // ===== 1. 设置 Cookies (排除 HttpOnly，无法通过 JS 设置) =====",
    ]
    
    for cookie in auth_data.get("cookies", []):
        if cookie.get("httpOnly"):
            js_lines.append(f"  // 跳过 HttpOnly cookie: {cookie['name']} (需通过 Playwright context.addCookies 设置)")
            continue
        
        parts = [f"{cookie['name']}={cookie['value']}", f"path={cookie.get('path', '/')}"]
        if cookie.get("domain"):
            parts.append(f"domain={cookie['domain']}")
        if cookie.get("secure"):
            parts.append("secure")
        if cookie.get("sameSite"):
            parts.append(f"samesite={cookie['sameSite']}")
        
        cookie_str = "; ".join(parts)
        safe_str = cookie_str.replace("\\", "\\\\").replace("'", "\\'")
        js_lines.append(f"  document.cookie = '{safe_str}';")
    
    js_lines.extend([
        "",
        "  // ===== 2. 设置 localStorage / sessionStorage =====",
    ])
    
    for origin in auth_data.get("origins", []):
        origin_url = origin.get("origin", "")
        js_lines.append(f"  // Origin: {origin_url}")
        
        for item in origin.get("localStorage", []):
            js_lines.append(
                f"  localStorage.setItem({json.dumps(item['name'])}, {json.dumps(item['value'])});"
            )
        
        for item in origin.get("sessionStorage", []):
            js_lines.append(
                f"  sessionStorage.setItem({json.dumps(item['name'])}, {json.dumps(item['value'])});"
            )
    
    js_lines.extend([
        "})();",
        "",
        "// 执行后建议刷新页面以应用登录态：",
        "// await page.reload();",
    ])
    
    with open(output_path, "w", encoding="utf-8") as f:
        f.write("\n".join(js_lines))
    
    return output_path


def wait_for_redirect(page, expect_url_keyword: str, timeout_ms: int = 15000):
    """辅助：等待页面URL包含特定关键词。"""
    try:
        page.wait_for_url(f"**/{expect_url_keyword}/**", timeout=timeout_ms)
    except PlaywrightTimeout:
        # 某些跳转是瞬间完成的，wait_for_url可能错过；此时直接返回
        pass


def step_1_1_navigate_home(page):
    """步骤1.1: 导航到小雅首页"""
    print("[1.1] 导航到首页...")
    page.goto(LOGIN_URL, wait_until="networkidle")
    # 预期页面结构：右上角有"登录"按钮
    login_btn = page.locator('button:has-text("登录")').first
    try:
        login_btn.wait_for(state="visible", timeout=15000)
    except PlaywrightTimeout:
        assert False, "首页加载失败：未找到登录按钮"
    assert login_btn.is_visible(), "首页加载失败：未找到登录按钮"
    print("  ✓ 首页加载完成，已定位登录按钮")


def step_1_2_click_login(page):
    """步骤1.2: 点击右上角"登录"按钮"""
    print("[1.2] 点击右上角登录按钮...")
    login_btn = page.locator('button:has-text("登录")').first
    login_btn.click()
    # 预期：跳转至统一认证登录页
    page.wait_for_url("**/app/auth/oauth2/login**", timeout=10000)
    assert "login" in page.url, f"未跳转到登录页，当前URL: {page.url}"
    print(f"  ✓ 已跳转至登录页: {page.url[:80]}...")


def step_1_3_dismiss_resolution_dialog(page):
    """步骤1.3: 处理分辨率提示弹窗（条件触发）"""
    print("[1.3] 检查分辨率提示弹窗...")
    # 弹窗包含"知道了"按钮，使用精确文本匹配
    dismiss_btn = page.locator('button:has-text("知道了")')
    if dismiss_btn.count() > 0 and dismiss_btn.is_visible():
        dismiss_btn.click()
        print("  ✓ 已关闭分辨率提示弹窗")
    else:
        print("  - 弹窗未出现，跳过")


def step_1_4_fill_credentials(page, username: str, password: str):
    """步骤1.4: 输入账号和密码"""
    print("[1.4] 输入账号和密码...")
    # 账号输入框：占位符"请输入手机号/账号"
    user_input = page.get_by_placeholder("请输入手机号/账号")
    user_input.wait_for(state="visible", timeout=10000)
    user_input.fill(username)
    print(f"  ✓ 账号已输入: {username}")

    # 密码输入框：占位符"请输入密码"
    pwd_input = page.get_by_placeholder("请输入密码")
    pwd_input.fill(password)
    print("  ✓ 密码已输入")


def step_1_5_submit_login(page):
    """步骤1.5: 点击登录表单提交按钮"""
    print("[1.5] 点击登录表单提交按钮...")
    # 登录页有两个"登录"文本：tab和button。这里选择表单内的button
    submit_btn = page.locator('button:has-text("登录")').filter(
        has=page.locator('..').locator('input, textbox')  # 确保在表单上下文中
    ).first
    # 备选策略：直接使用role定位
    submit_btn = page.get_by_role("button", name="登录").nth(-1)
    submit_btn.click()

    # 预期先跳转至 loginRedirect，再到 mycourse
    page.wait_for_url("**/auth/loginRedirect**", timeout=15000)
    print("  ✓ 登录提交成功，等待重定向...")


def run_step1(page, username: str, password: str, namespace: str = None):
    """执行完整的 Step 1 工作流"""
    # 确定命名空间
    ns = namespace or DEFAULT_NAMESPACE
    ns_dir = ensure_namespace_dir(ns)
    
    print("=" * 60)
    print("开始执行 Step 1: 保存登录状态")
    print(f"命名空间: {ns}")
    print("=" * 60)
    
    step_1_1_navigate_home(page)
    step_1_2_click_login(page)
    step_1_3_dismiss_resolution_dialog(page)
    step_1_4_fill_credentials(page, username, password)
    step_1_5_submit_login(page)

    # 等待课程页面最终加载，确保登录态完整建立
    print("[1.6] 等待课程页面加载并保存登录态...")
    page.wait_for_url(COURSE_URL + "**", timeout=30000)

    # 额外等待页面框架渲染（进度条消失）
    try:
        page.wait_for_selector('text=正在加载应用', state="detached", timeout=20000)
    except PlaywrightTimeout:
        pass

    # 确认关键元素出现：用户信息区
    user_info = page.locator('text=华中师范大学').first
    user_info.wait_for(state="visible", timeout=10000)
    print("  ✓ 课程页面加载完成")

    # 保存 storage_state 到命名空间目录
    auth_path = os.path.join(ns_dir, "xiaoya_auth.json")
    context = page.context
    context.storage_state(path=auth_path)
    print(f"  ✓ 登录态已保存: {auth_path}")
    
    # 同时生成 MCP 可直接执行的注入代码
    with open(auth_path, "r", encoding="utf-8") as f:
        auth_data = json.load(f)
    inject_path = os.path.join(ns_dir, "mcp_auth_inject.js")
    generate_mcp_inject_js(auth_data, output_path=inject_path)
    print(f"  ✓ MCP 注入代码已保存: {inject_path}")

    print("=" * 60)
    print("Step 1 执行完毕")
    print("=" * 60)


def main():
    parser = argparse.ArgumentParser(description="小雅·师说 Step 1: 保存登录状态")
    parser.add_argument("--username", "-u", help="学号/账号（默认从环境变量XIAOYA_USERNAME或内置默认值）")
    parser.add_argument("--password", "-p", help="密码（默认从环境变量XIAOYA_PASSWORD或内置默认值）")
    parser.add_argument("--namespace", "-n", default=None,
                        help=f"命名空间（默认使用学号: {DEFAULT_NAMESPACE}）")
    parser.add_argument("--headed", action="store_true", help="有头模式（显示浏览器窗口，调试用）")
    parser.add_argument("--screenshot", "-s", default=None, help="完成后截图保存路径（默认不截图）")
    parser.add_argument("--wait", "-w", action="store_true",
                        help="交互模式：执行完毕后等待用户按 Enter 键再关闭浏览器（调试用）")
    args = parser.parse_args()

    username, password = resolve_credentials(args)
    namespace = args.namespace or username or DEFAULT_NAMESPACE
    print(f"使用账号: {username}")
    print(f"密码: {'*' * len(password)}")
    print(f"命名空间: {namespace}")
    print(f"模式: {'有头' if args.headed else '无头'}")
    print()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headed)
        context = browser.new_context(
            viewport={"width": 1920, "height": 1080},  # 满足平台推荐分辨率
            locale="zh-CN"
        )
        page = context.new_page()

        try:
            run_step1(page, username, password, namespace=namespace)

            # 可选：完成后截图
            if args.screenshot:
                page.screenshot(path=args.screenshot, full_page=True)
                print(f"\n截图已保存: {args.screenshot}")

            if args.wait:
                print("\n浏览器保持开启状态。按 Ctrl+C 或在终端确认后关闭...")
                input("按 Enter 键关闭浏览器并退出脚本...")
            else:
                print("\n[自动退出] 直接关闭浏览器并退出")

        except Exception as e:
            print(f"\n[错误] 脚本执行失败: {e}")
            # 失败时截图便于调试
            debug_path = "xiaoya_error.png"
            try:
                page.screenshot(path=debug_path, full_page=True)
                print(f"调试截图已保存: {debug_path}")
            except Exception:
                pass  # 页面可能已崩溃，截图失败不影响异常抛出
            raise

        finally:
            # 显式关闭 page → context → browser，确保资源彻底释放
            try:
                page.close()
            except Exception:
                pass
            try:
                context.close()
            except Exception:
                pass
            try:
                browser.close()
            except Exception:
                pass


if __name__ == "__main__":
    main()
