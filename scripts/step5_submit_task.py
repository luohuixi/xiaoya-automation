# -*- coding: utf-8 -*-
"""
小雅·师说自动化脚本 (xiaoya-automation)
Step 5: 提交作业

本脚本自动化完成以下流程：
1. 读取 Step 3 生成的作业详情文件（题目.md），提取作业URL和允许提交次数
2. 安全检查：如果只剩1次提交机会，停止并提醒用户
3. 读取 Step 4 生成的答案文件（答案.md），提取：上传文件路径、答题说明内容
4. 用 Playwright 打开作业提交页面
5. 填写答题说明（如有）
6. 上传附件（如有）
7. 点击右下角提交按钮

使用方式:
    # 提交指定课程的特定作业（默认需要用户确认）
    python scripts/step5_submit_task.py --course "Java语言程序设计" --task "Access密码破解"
    
    # 跳过确认直接提交（危险！仅用于测试）
    python scripts/step5_submit_task.py --course "Java语言程序设计" --task "Access密码破解" --yes

依赖: playwright (`pip install playwright` && `playwright install`)
"""

import sys
import os
import re
import argparse
from pathlib import Path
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
DEFAULT_OUTPUT_DIR = "tasks"


def get_namespace_dir(namespace=None):
    """获取命名空间目录路径"""
    ns = namespace or DEFAULT_NAMESPACE
    skill_base = Path(__file__).parent.parent.resolve()
    return skill_base / "namespaces" / ns


def parse_task_md(task_md_path):
    """
    解析 Step 3 生成的题目.md 文件
    返回: {
        'title': str,
        'url': str,
        'status': str,
        'submit_count': int or None,  # 允许提交次数
        'deadline': str,
        'questions': list,
        'attachments': list  # 需要下载的附件（非上传）
    }
    """
    content = task_md_path.read_text(encoding='utf-8')
    result = {}
    
    # 提取标题
    title_match = re.search(r'^# (.+)$', content, re.MULTILINE)
    result['title'] = title_match.group(1).strip() if title_match else ''
    
    # 提取URL
    url_match = re.search(r'\*\*作业页面URL\*\*:\s*(\S+)', content)
    result['url'] = url_match.group(1).strip() if url_match else ''
    
    # 提取提交状态
    status_match = re.search(r'\*\*提交状态\*\*:\s*(.+?)(?:\n|$)', content)
    result['status'] = status_match.group(1).strip() if status_match else ''
    
    # 提取允许提交次数（如 "允许提交：10次"）
    count_match = re.search(r'允许提交[：:]\s*(\d+)\s*次', content)
    result['submit_count'] = int(count_match.group(1)) if count_match else None
    
    # 提取截止时间
    deadline_match = re.search(r'\*\*截止时间\*\*:\s*(.+?)(?:\n|$)', content)
    result['deadline'] = deadline_match.group(1).strip() if deadline_match else ''
    
    return result


def parse_answer_md(answer_md_path):
    """
    解析 Step 4 生成的答案.md 文件
    返回: {
        'upload_files': list[str],  # 需要上传的文件路径
        'answer_text': str,  # 答题说明处要填写的内容
        'raw_sections': dict  # 按章节解析的原始内容
    }
    
    支持多种格式：
    - "上传文件" / "附件" 标题下的文件路径
    - "答题说明处填写" / "答案" 标题下的文本内容
    """
    content = answer_md_path.read_text(encoding='utf-8')
    result = {
        'upload_files': [],
        'answer_text': '',
        'raw_sections': {}
    }
    
    # 按二级标题分割
    sections = re.split(r'\n##\s+', content)
    for section in sections:
        section = section.strip()
        if not section:
            continue
        # 提取标题和正文
        lines = section.split('\n', 1)
        title = lines[0].strip().strip('#').strip()
        body = lines[1].strip() if len(lines) > 1 else ''
        result['raw_sections'][title] = body
        
        # 识别上传文件部分
        if any(kw in title for kw in ['上传文件', '附件', '提交文件', '需要上传']):
            # 提取文件路径（每行一个，支持相对路径和绝对路径）
            for line in body.split('\n'):
                line = line.strip().strip('-').strip('*').strip()
                if not line or line.startswith('#'):
                    continue
                matched = False
                # 策略A: 直接作为路径解析
                p = Path(line)
                if p.exists():
                    result['upload_files'].append(str(p.resolve()))
                    matched = True
                else:
                    rel_p = answer_md_path.parent / line
                    if rel_p.exists():
                        result['upload_files'].append(str(rel_p.resolve()))
                        matched = True
                # 策略B: 从行内提取文件名（如"当前目录下 Main.java"）
                if not matched:
                    m = re.search(r'(?:当前目录|同目录|目录下|文件夹|目录).*?(\S+\.\w+)\s*$', line)
                    if m:
                        fname = m.group(1).strip()
                        rel_p = answer_md_path.parent / fname
                        if rel_p.exists():
                            result['upload_files'].append(str(rel_p.resolve()))
                            matched = True
                # 策略C: 整行看起来像文件名且存在于答案目录
                if not matched:
                    # 取行中最后一个带点号的词（可能是文件名）
                    words = line.split()
                    for word in reversed(words):
                        word = word.strip('.,;:')
                        if '.' in word and 1 <= len(word.split('.')[-1]) <= 10:
                            rel_p = answer_md_path.parent / word
                            if rel_p.exists():
                                result['upload_files'].append(str(rel_p.resolve()))
                                matched = True
                                break
        
        # 识别答题说明/答案部分
        if any(kw in title for kw in ['答题说明', '答案', '填写内容', '提交内容', '解答']):
            # 如果 body 有内容，保存为 answer_text
            if body.strip():
                result['answer_text'] = body.strip()
    
    # 如果没找到明确的上传文件标题，扫描全文寻找文件
    if not result['upload_files']:
        for line in content.split('\n'):
            line = line.strip().strip('-').strip('*').strip()
            if not line or line.startswith('#'):
                continue
            matched = False
            # 策略1: 包含目录分隔符的路径
            if ('/' in line or '\\' in line) and '.' in line:
                p = Path(line)
                if p.exists():
                    result['upload_files'].append(str(p.resolve()))
                    matched = True
                else:
                    rel_p = answer_md_path.parent / line
                    if rel_p.exists():
                        result['upload_files'].append(str(rel_p.resolve()))
                        matched = True
            # 策略2: "当前目录下 XXX" 或 "同目录 XXX" 格式
            if not matched:
                m = re.search(r'(?:当前目录|同目录|目录下|文件夹|目录).*?([\w\-. ]+\.\w+)', line)
                if m:
                    fname = m.group(1)
                    rel_p = answer_md_path.parent / fname
                    if rel_p.exists():
                        result['upload_files'].append(str(rel_p.resolve()))
                        matched = True
            # 策略3: 看起来像文件名的行（有扩展名，且文件存在于答案目录）
            if not matched:
                if re.match(r'^[\w\-. ]+\.\w+$', line) and len(line) < 100:
                    rel_p = answer_md_path.parent / line
                    if rel_p.exists():
                        result['upload_files'].append(str(rel_p.resolve()))
    
    # 如果没找到明确的 answer_text，尝试用整个文件内容（排除上传文件部分）
    if not result['answer_text']:
        text_parts = []
        for title, body in result['raw_sections'].items():
            if not any(kw in title for kw in ['上传文件', '附件', '提交文件', '当前目录']):
                text_parts.append(body)
        if text_parts:
            result['answer_text'] = '\n\n'.join(text_parts).strip()
    
    return result


def run_step5(auth_file, task_md_path, answer_md_path, task_info, answer_info, confirm=True, dry_run=False, headed=False):
    """
    执行 Step 5: 提交作业
    
    参数:
        auth_file: xiaoya_auth.json 路径
        task_md_path: 题目.md 路径
        answer_md_path: 答案.md 路径
        task_info: parse_task_md 的结果
        answer_info: parse_answer_md 的结果
        confirm: 是否在提交前要求用户确认
        dry_run: True=只模拟操作，不实际点击提交
        headed: True=显示浏览器窗口
    """
    
    url = task_info.get('url', '')
    if not url:
        print("[错误] 题目.md 中未找到作业页面URL")
        return False
    
    submit_count = task_info.get('submit_count')
    
    print(f"\n{'='*60}")
    print("开始执行 Step 5: 提交作业")
    print(f"{'='*60}")
    print(f"作业: {task_info.get('title', '')}")
    print(f"URL: {url}")
    print(f"提交状态: {task_info.get('status', '')}")
    if submit_count is not None:
        print(f"允许提交次数: {submit_count}次")
    print(f"截止时间: {task_info.get('deadline', '')}")
    
    # 安全检查：只剩1次提交机会
    if submit_count is not None and submit_count <= 1:
        print(f"\n[安全拦截] ⚠️ 该作业只剩 {submit_count} 次提交机会！")
        print("为避免意外耗尽提交次数，本次操作已停止。")
        print("请手动检查作业内容后再决定是否提交。")
        return False
    
    # 检查答案文件内容
    print(f"\n答案文件: {answer_md_path}")
    print(f"  上传文件: {answer_info['upload_files'] or '无'}")
    print(f"  答题说明: {'有' if answer_info['answer_text'] else '无'} ({len(answer_info['answer_text'])} 字符)")
    
    # 用户确认
    if confirm and not dry_run:
        print(f"\n{'='*60}")
        print("⚠️ 即将自动提交作业！")
        print(f"{'='*60}")
        print("操作预览：")
        if answer_info['answer_text']:
            print(f"  1. 在答题说明区填写内容（{len(answer_info['answer_text'])} 字符）")
        if answer_info['upload_files']:
            print(f"  2. 上传附件: {', '.join(answer_info['upload_files'])}")
        print(f"  3. 点击右下角【提交】按钮")
        print(f"\n提交后剩余次数: {submit_count - 1 if submit_count else '未知'}次")
        
        # 非交互式环境（如CI/Agent），默认不提交
        if not sys.stdin.isatty():
            print("\n[提示] 当前为非交互环境，跳过确认。")
            print("如需自动提交，请添加 --yes 参数。")
            return False
        
        try:
            user_input = input("\n确认提交吗？输入 'yes' 继续，其他取消: ").strip().lower()
            if user_input not in ('yes', 'y', '确认', '是'):
                print("用户取消提交。")
                return False
        except (EOFError, KeyboardInterrupt):
            print("\n用户取消提交。")
            return False
    
    if dry_run:
        print("\n[干跑模式] 仅模拟操作，不实际提交")
        print("操作完成（模拟）")
        return True
    
    # === Playwright 自动化 ===
    print(f"\n[5.1] 启动浏览器...")
    
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not headed)
        
        try:
            # 加载登录态
            print(f"[5.2] 加载登录态: {auth_file}")
            context = browser.new_context(
                storage_state=str(auth_file),
                viewport={'width': 1920, 'height': 1080}
            )
            page = context.new_page()
            
            # 导航到作业提交页面
            print(f"[5.3] 导航到作业页面: {url}")
            page.goto(url, wait_until='networkidle', timeout=30000)
            page.wait_for_timeout(3000)
            
            # 检查是否需要登录
            if 'login' in page.url or 'auth' in page.url:
                print("[错误] 登录态已过期，请先执行 Step 1 重新登录")
                return False
            
            print(f"  ✓ 成功进入作业页面: {page.url}")
            
            # 等待页面主要内容加载
            try:
                page.wait_for_selector('main, .ant-layout-content, [class*="paper"]', timeout=10000)
            except PlaywrightTimeout:
                print("  ⚠ 未检测到主要内容区域，继续尝试...")
            
            page.wait_for_timeout(2000)
            
            # === 5.4 填写答题说明 ===
            if answer_info['answer_text']:
                print(f"[5.4] 填写答题说明...")
                try:
                    # 策略1: 通过 placeholder 定位 textarea
                    textarea = page.locator('textarea[placeholder*="答题说明"], textarea[placeholder*="备注"]').first
                    if textarea.count() == 0:
                        # 回退：找第一个可见的 textarea
                        textarea = page.locator('textarea').first
                    
                    if textarea.count() > 0 and textarea.is_visible():
                        textarea.fill(answer_info['answer_text'])
                        print(f"  ✓ 已填写答题说明（{len(answer_info['answer_text'])} 字符）")
                    else:
                        print("  ⚠ 未找到文本输入框，跳过填写")
                except Exception as e:
                    print(f"  ⚠ 填写答题说明失败: {e}")
            
            # 填写后等待页面状态更新（按钮可能从 disabled 变为 enabled）
            page.wait_for_timeout(1500)
            
            # === 5.5 上传附件 ===
            if answer_info['upload_files']:
                print(f"[5.5] 上传附件...")
                for file_path in answer_info['upload_files']:
                    if not os.path.exists(file_path):
                        print(f"  ⚠ 文件不存在，跳过: {file_path}")
                        continue
                    
                    try:
                        # 策略：直接设置隐藏的文件 input（最可靠）
                        file_input = page.locator('input[type="file"]').first
                        if file_input.count() > 0:
                            file_input.set_input_files(file_path)
                            print(f"  ✓ 已上传: {os.path.basename(file_path)}")
                            page.wait_for_timeout(2000)  # 等待上传完成、UI更新
                        else:
                            # 回退：点击上传按钮，再设置 input
                            upload_btn = page.locator('button:has-text("上传文件"), span:has-text("上传文件")').first
                            if upload_btn.count() > 0 and upload_btn.is_visible():
                                upload_btn.click()
                                page.wait_for_timeout(500)
                                file_input = page.locator('input[type="file"]').first
                                if file_input.count() > 0:
                                    file_input.set_input_files(file_path)
                                    print(f"  ✓ 已上传: {os.path.basename(file_path)}")
                                    page.wait_for_timeout(2000)
                                else:
                                    print(f"  ⚠ 点击上传后未找到文件输入框: {os.path.basename(file_path)}")
                            else:
                                print(f"  ⚠ 未找到上传控件，跳过: {os.path.basename(file_path)}")
                    except Exception as e:
                        print(f"  ⚠ 上传文件失败 ({os.path.basename(file_path)}): {e}")
            
            # 上传后等待页面状态更新
            page.wait_for_timeout(1500)
            
            # === 5.6 点击提交按钮 ===
            print(f"[5.6] 点击提交按钮...")
            try:
                # 策略1: button:has-text("提交") 或 button:has-text("次提交")（第2次提交等）
                submit_btn = page.locator('button:has-text("提交")').first
                # 策略2: 回退到 div/span 包含"提交"
                if submit_btn.count() == 0:
                    submit_btn = page.locator('div:has-text("提交"):not(:has(*)), span:has-text("提交")').first
                # 策略3: 匹配"第N次提交"
                if submit_btn.count() == 0:
                    submit_btn = page.locator('button:has-text("次提交")').first
                
                if submit_btn.count() > 0 and submit_btn.is_visible():
                    submit_btn.click()
                    print(f"  ✓ 已点击提交按钮")
                    page.wait_for_timeout(3000)
                    
                    # 检查是否有确认弹窗（modal/dialog）
                    try:
                        # 等待弹窗出现
                        page.wait_for_timeout(1500)
                        # 在弹窗/对话框中查找确认按钮
                        # 策略：找当前可见的、包含"提交""确认""确定"的按钮
                        confirm_btn = page.locator('.ant-modal-wrap .ant-btn-primary, .ant-modal-body button:has-text("提交"), [role="dialog"] button:has-text("提交"), button:has-text("确认"), button:has-text("确定")').first
                        if confirm_btn.count() == 0:
                            # 更宽回退：找页面上所有可见的"提交"按钮（排除已点击过的）
                            confirm_btn = page.locator('button:has-text("提交"):visible').first
                        
                        if confirm_btn.count() > 0 and confirm_btn.is_visible():
                            confirm_btn.click()
                            print(f"  ✓ 已确认弹窗提交")
                            page.wait_for_timeout(3000)
                        else:
                            print(f"  ⚠ 未检测到确认弹窗，可能已直接提交")
                    except Exception as e:
                        print(f"  ⚠ 确认弹窗处理: {e}")
                        pass
                    
                    # 验证是否提交成功（检查页面提示或URL变化）
                    page_content = page.content()
                    if '提交成功' in page_content or '已提交' in page_content:
                        print(f"\n{'='*60}")
                        print("✅ 作业提交成功！")
                        print(f"{'='*60}")
                        return True
                    else:
                        # 保存提交后截图供用户确认
                        after_path = Path(__file__).parent.parent / "xiaoya_step5_after_submit.png"
                        page.screenshot(path=str(after_path))
                        print(f"  ⚠ 无法确认提交是否成功，请检查截图: {after_path}")
                        return True  # 可能已提交但提示不同
                else:
                    print(f"  ⚠ 未找到可见的提交按钮")
                    return False
                    
            except Exception as e:
                print(f"  ⚠ 点击提交按钮失败: {e}")
                return False
            
        except Exception as e:
            print(f"[错误] 脚本执行失败: {e}")
            # 保存错误截图
            try:
                error_path = Path(__file__).parent.parent / "xiaoya_step5_error.png"
                page.screenshot(path=str(error_path))
                print(f"  调试截图已保存: {error_path}")
            except:
                pass
            return False
        finally:
            browser.close()


def main():
    parser = argparse.ArgumentParser(description='小雅·师说 Step 5: 提交作业')
    parser.add_argument('--course', required=True, help='课程名称（如 "Java语言程序设计"）')
    parser.add_argument('--task', required=True, help='作业名称（如 "Access密码破解"）')
    parser.add_argument('--namespace', default=DEFAULT_NAMESPACE, help=f'命名空间（默认: {DEFAULT_NAMESPACE}）')
    parser.add_argument('--auth', help='登录态文件路径（默认: namespaces/{namespace}/xiaoya_auth.json）')
    parser.add_argument('--output', help='任务输出目录（默认: namespaces/{namespace}/tasks）')
    parser.add_argument('--yes', action='store_true', help='跳过确认直接提交（危险！）')
    parser.add_argument('--dry-run', action='store_true', help='干跑模式：模拟操作但不实际提交')
    parser.add_argument('--headed', action='store_true', help='显示浏览器窗口（调试用）')
    parser.add_argument('--no-wait', action='store_true', help='完成后立即关闭浏览器，不等待')
    
    args = parser.parse_args()
    
    # 解析路径
    ns_dir = get_namespace_dir(args.namespace)
    auth_file = Path(args.auth) if args.auth else ns_dir / DEFAULT_AUTH_FILE
    output_dir = Path(args.output) if args.output else ns_dir / DEFAULT_OUTPUT_DIR
    
    print(f"命名空间: {args.namespace}")
    print(f"课程: {args.course}")
    print(f"作业: {args.task}")
    print(f"登录态文件: {auth_file}")
    print(f"输出目录: {output_dir}")
    print(f"模式: {'有头' if args.headed else '无头'}")
    if args.dry_run:
        print("干跑模式: 是（仅模拟，不实际提交）")
    if args.yes:
        print("跳过确认: 是")
    
    # 检查文件存在性
    if not auth_file.exists():
        print(f"[错误] 登录态文件不存在: {auth_file}")
        print("请先执行 Step 1 登录脚本")
        sys.exit(1)
    
    # 查找题目.md
    course_dir = output_dir / args.course
    task_md_path = None
    
    # 精确匹配或模糊匹配
    if course_dir.exists():
        for md_file in course_dir.glob('*.md'):
            fname = md_file.stem
            # 排除答案和说明文件
            if fname.endswith('_答案') or fname.endswith('_无法完成说明'):
                continue
            if args.task in fname or fname in args.task:
                task_md_path = md_file
                break
    
    if not task_md_path or not task_md_path.exists():
        print(f"[错误] 未找到作业详情文件: {course_dir / f'{args.task}.md'}")
        print(f"  请确认已执行 Step 3 抓取作业详情")
        sys.exit(1)
    
    print(f"题目文件: {task_md_path}")
    
    # 解析题目.md
    task_info = parse_task_md(task_md_path)
    
    # 查找答案.md
    answer_md_path = task_md_path.with_stem(task_md_path.stem + '_答案')
    if not answer_md_path.exists():
        # 尝试其他命名
        alt_path = task_md_path.parent / f"{task_md_path.stem}_答案.md"
        if alt_path.exists():
            answer_md_path = alt_path
    
    if not answer_md_path.exists():
        print(f"[错误] 未找到答案文件: {answer_md_path}")
        print("  请确认已执行 Step 4 生成答案")
        sys.exit(1)
    
    print(f"答案文件: {answer_md_path}")
    
    # 解析答案.md
    answer_info = parse_answer_md(answer_md_path)
    
    # 执行提交
    success = run_step5(
        auth_file=auth_file,
        task_md_path=task_md_path,
        answer_md_path=answer_md_path,
        task_info=task_info,
        answer_info=answer_info,
        confirm=not args.yes,
        dry_run=args.dry_run,
        headed=args.headed
    )
    
    print(f"\n{'='*60}")
    if success:
        print("Step 5 执行完毕")
    else:
        print("Step 5 执行失败或被取消")
    print(f"{'='*60}")
    
    sys.exit(0 if success else 1)


if __name__ == '__main__':
    main()
