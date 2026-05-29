# -*- coding: utf-8 -*-
"""
小雅·师说自动化脚本 (xiaoya-automation)
Step 2: 获取课程编号与课程名映射

本脚本自动化完成以下流程：
1. 复用已保存的登录态 (xiaoya_auth.json)
2. 进入"我学的课"页面
3. 遍历所有分页，提取每门课程的名称与编号 (courseId)
4. 保存映射关系到 JSON 文件

使用方式:
    python scripts/step2_get_course_map.py
    python scripts/step2_get_course_map.py --auth ./xiaoya_auth.json --output course_map.json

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

# =============================================================================
# 脚本内置默认配置
# =============================================================================
DEFAULT_NAMESPACE = os.getenv("XIAOYA_NAMESPACE", DEFAULT_USERNAME or "default")
DEFAULT_AUTH_FILE = "xiaoya_auth.json"
DEFAULT_OUTPUT = "course_map.json"
COURSE_URL = "https://ccnu.ai-augmented.com/app/jx-web/mycourse"


def get_namespace_dir(namespace: str) -> str:
    """获取命名空间目录路径"""
    return os.path.join("namespaces", namespace)


def ensure_namespace_dir(namespace: str) -> str:
    """确保命名空间目录存在，返回路径"""
    ns_dir = get_namespace_dir(namespace)
    os.makedirs(ns_dir, exist_ok=True)
    return ns_dir


def extract_courses_from_page(page) -> list[dict]:
    """
    在当前页面中提取所有课程卡片的名称和编号。
    
    小雅前端使用 React，课程编号存储在 React Fiber 内部 props 中，
    DOM 上无直接的 data-id 属性。通过 page.evaluate() 在浏览器上下文中
    遍历 Fiber 树提取 courseId。
    
    返回列表，每项为 {"name": str, "courseId": str}。
    """
    # 在浏览器上下文中执行 JS，直接操作 DOM + React Fiber
    courses = page.evaluate(r"""() => {
        const cards = document.querySelectorAll('.aia_course_card');
        const results = [];
        
        for (const card of cards) {
            // 提取课程名称
            const titleEl = card.querySelector('.ta_mainInfo');
            if (!titleEl) continue;
            
            const fullText = titleEl.textContent.trim();
            const courseName = fullText.split('学院：')[0].trim();
            
            // 从 React Fiber 提取课程编号
            const reactKey = Object.keys(card).find(k => k.startsWith('__react'));
            let courseId = null;
            
            if (reactKey) {
                try {
                    const fiber = card[reactKey];
                    let node = fiber;
                    for (let i = 0; i < 10 && node; i++) {
                        if (node.memoizedProps) {
                            const props = node.memoizedProps;
                            const id = props.courseId || props.id 
                                || (props.course || {}).id 
                                || (props.data || {}).courseId 
                                || (props.data || {}).id;
                            if (id) {
                                courseId = String(id);
                                break;
                            }
                        }
                        node = node.return;
                    }
                } catch(e) {}
            }
            
            if (courseName && courseId) {
                results.push({
                    name: courseName,
                    courseId: courseId,
                    url: `https://ccnu.ai-augmented.com/app/jx-web/mycourse/${courseId}/task`
                });
            }
        }
        
        return results;
    }""")
    
    print(f"  发现 {len(courses)} 个课程卡片")
    for c in courses:
        print(f"    ✓ {c['name']} -> {c['courseId']}")
    
    return courses


def get_all_courses(page) -> list[dict]:
    """
    遍历所有分页，获取完整的课程列表。
    
    小雅课程列表有分页控件，需要逐页点击提取。
    """
    all_courses = []
    visited_pages = set()
    
    # 等待页面加载
    page.wait_for_load_state('networkidle')
    page.wait_for_timeout(2000)
    
    # 确认在正确的页签（"我学的课"）
    # 如果当前显示的不是"我学的课"，尝试点击切换
    try:
        my_course_tab = page.locator('[role="tab"]:has-text("我学的课")')
        if my_course_tab.count() > 0:
            my_course_tab.first.click()
            page.wait_for_timeout(1500)
    except Exception:
        pass
    
    while True:
        # 提取当前页课程
        current_courses = extract_courses_from_page(page)
        all_courses.extend(current_courses)
        
        # 查找分页控件，判断是否有下一页
        pagination_items = page.query_selector_all('li[title], [class*="pagination"] li, .ant-pagination-item')
        
        # 获取当前页码和总页数
        current_page = None
        total_pages = 1
        
        for item in pagination_items:
            text = item.inner_text().strip()
            # 检查是否有 active/current 样式
            class_attr = item.get_attribute('class') or ''
            is_active = 'active' in class_attr or 'current' in class_attr or 'selected' in class_attr
            
            if text.isdigit():
                if is_active:
                    current_page = int(text)
                total_pages = max(total_pages, int(text))
        
        # 如果无法确定页码，尝试通过页码列表判断
        if current_page is None:
            # 查找所有数字页码
            page_numbers = []
            for item in pagination_items:
                text = item.inner_text().strip()
                if text.isdigit():
                    page_numbers.append(int(text))
            
            if page_numbers:
                total_pages = max(page_numbers)
                # 假设当前页是第一个没访问过的
                current_page = next((p for p in page_numbers if p not in visited_pages), total_pages)
        
        if current_page is not None:
            visited_pages.add(current_page)
        
        print(f"  当前第 {current_page or '?'} 页，共 {total_pages} 页，已访问: {sorted(visited_pages)}")
        
        # 如果所有页都已访问，结束
        if current_page is not None and len(visited_pages) >= total_pages:
            print("  所有页面已遍历完毕")
            break
        
        # 点击下一页
        next_page_num = current_page + 1 if current_page else 2
        
        # 查找下一页按钮或页码
        next_clicked = False
        
        # 方法1：点击页码数字
        for item in pagination_items:
            text = item.inner_text().strip()
            if text == str(next_page_num):
                try:
                    item.click()
                    page.wait_for_timeout(2500)  # 等待页面刷新
                    next_clicked = True
                    print(f"  -> 已点击第 {next_page_num} 页")
                    break
                except Exception:
                    pass
        
        # 方法2：点击"下一页"按钮
        if not next_clicked:
            next_btn = page.query_selector('[title="下一页"], .ant-pagination-next, [class*="next"]')
            if next_btn:
                try:
                    # 检查是否禁用
                    class_attr = next_btn.get_attribute('class') or ''
                    if 'disabled' not in class_attr:
                        next_btn.click()
                        page.wait_for_timeout(2500)
                        next_clicked = True
                        print("  -> 已点击下一页按钮")
                except Exception:
                    pass
        
        if not next_clicked:
            print("  无法找到下一页，结束遍历")
            break
        
        # 安全检查：避免无限循环
        if len(visited_pages) > 20:
            print("  超过最大页数限制，结束遍历")
            break
    
    return all_courses


def run_step2(page, auth_file: str, output_file: str):
    """执行完整的 Step 2 工作流"""
    print("=" * 60)
    print("开始执行 Step 2: 获取课程编号与课程名映射")
    print("=" * 60)
    print(f"[2.1] 加载登录态: {auth_file}")
    
    # 验证 auth 文件存在
    if not os.path.exists(auth_file):
        raise FileNotFoundError(f"登录态文件不存在: {auth_file}。请先执行 Step 1 脚本生成该文件。")
    
    # 导航到课程页面（登录态已加载，应直接进入）
    print(f"[2.2] 导航到课程页面: {COURSE_URL}")
    page.goto(COURSE_URL, wait_until="networkidle")
    page.wait_for_timeout(3000)
    
    # 检查是否被重定向到登录页
    if "login" in page.url or "auth" in page.url:
        raise RuntimeError(
            f"登录态已过期或无效，页面被重定向到: {page.url}\n"
            f"请重新执行 Step 1 脚本 (step1_login_and_store.py) 更新登录态。"
        )
    
    print(f"  ✓ 成功进入课程页面: {page.url}")
    
    # 提取所有课程
    print("[2.3] 开始提取课程列表...")
    courses = get_all_courses(page)
    
    # 去重（防止分页重叠导致重复）
    seen_ids = set()
    unique_courses = []
    for c in courses:
        if c["courseId"] not in seen_ids:
            seen_ids.add(c["courseId"])
            unique_courses.append(c)
    
    print(f"\n  共提取 {len(unique_courses)} 门课程（去重后）")
    
    # 保存结果
    result = {
        "source": "xiaoya-automation",
        "step": "course_map",
        "total": len(unique_courses),
        "courses": unique_courses
    }
    
    with open(output_file, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    
    print(f"  ✓ 课程映射已保存: {output_file}")
    print("=" * 60)
    print("Step 2 执行完毕")
    print("=" * 60)
    
    # 打印课程列表摘要
    print("\n课程列表:")
    for i, c in enumerate(unique_courses, 1):
        print(f"  {i}. {c['name']} ({c['courseId']})")


def main():
    parser = argparse.ArgumentParser(description="小雅·师说 Step 2: 获取课程编号与课程名映射")
    parser.add_argument("--namespace", "-n", default=None,
                        help=f"命名空间（默认使用学号: {DEFAULT_NAMESPACE}）")
    parser.add_argument("--auth", "-a", default=None,
                        help=f"登录态文件路径（默认: namespaces/<namespace>/xiaoya_auth.json）")
    parser.add_argument("--output", "-o", default=None,
                        help=f"输出文件路径（默认: namespaces/<namespace>/course_map.json）")
    parser.add_argument("--headed", action="store_true",
                        help="有头模式（显示浏览器窗口，调试用）")
    parser.add_argument("--screenshot", "-s", default=None,
                        help="完成后截图保存路径")
    parser.add_argument("--no-wait", "-nw", action="store_true",
                        help="非交互模式：执行完毕后直接关闭浏览器并退出")
    args = parser.parse_args()

    # 确定命名空间
    namespace = args.namespace or DEFAULT_NAMESPACE
    ns_dir = get_namespace_dir(namespace)
    
    # 确定文件路径
    auth_file = args.auth or os.path.join(ns_dir, DEFAULT_AUTH_FILE)
    output_file = args.output or os.path.join(ns_dir, DEFAULT_OUTPUT)
    
    print(f"命名空间: {namespace}")
    print(f"登录态文件: {auth_file}")
    print(f"输出文件: {output_file}")
    print(f"模式: {'有头' if args.headed else '无头'}")
    print()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headed)
        
        # 加载已保存的登录态
        context = browser.new_context(
            storage_state=auth_file,
            viewport={"width": 1920, "height": 1080},
            locale="zh-CN"
        )
        page = context.new_page()

        try:
            run_step2(page, auth_file, output_file)

            # 可选：完成后截图
            if args.screenshot:
                page.screenshot(path=args.screenshot, full_page=True)
                print(f"\n截图已保存: {args.screenshot}")

            if not args.no_wait:
                print("\n按 Enter 键关闭浏览器并退出脚本...")
                input()
            else:
                print("\n[no-wait 模式] 直接关闭浏览器并退出")

        except Exception as e:
            print(f"\n[错误] 脚本执行失败: {e}")
            debug_path = "xiaoya_step2_error.png"
            try:
                page.screenshot(path=debug_path, full_page=True)
                print(f"调试截图已保存: {debug_path}")
            except Exception:
                pass
            raise

        finally:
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
