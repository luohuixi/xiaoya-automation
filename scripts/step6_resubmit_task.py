# -*- coding: utf-8 -*-
"""
小雅·师说自动化脚本 (xiaoya-automation)
Step 6: 取消提交 / 重新提交

本脚本自动化完成以下流程：
1. 读取 Step 3 生成的题目.md，提取作业URL
2. 用 Playwright 打开作业页面
3. 判断右下角按钮状态：
   - "重新答题" → 已提交，执行取消提交
   - "提交" / "第N次提交" → 未提交，提示无需取消
4. 点击"重新答题" → 等待弹窗 → 等待倒计时结束 → 点击"确定"
5. 取消成功后，如果用户指定 --resubmit，自动执行 Step 5 重新提交

使用方式:
    # 默认：仅取消已提交的作业（撤销提交状态）
    python scripts/step6_resubmit_task.py --course "Java语言程序设计" --task "Access密码破解"
    
    # 取消后紧接着重新提交（完整重新提交流程）
    python scripts/step6_resubmit_task.py --course "Java语言程序设计" --task "Access密码破解" --resubmit

依赖: playwright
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
    """解析 Step 3 生成的题目.md"""
    content = task_md_path.read_text(encoding='utf-8')
    result = {}
    title_match = re.search(r'^# (.+)$', content, re.MULTILINE)
    result['title'] = title_match.group(1).strip() if title_match else ''
    url_match = re.search(r'\*\*作业页面URL\*\*:\s*(\S+)', content)
    result['url'] = url_match.group(1).strip() if url_match else ''
    status_match = re.search(r'\*\*提交状态\*\*:\s*(.+?)(?:\n|$)', content)
    result['status'] = status_match.group(1).strip() if status_match else ''
    count_match = re.search(r'允许提交[：:]\s*(\d+)\s*次', content)
    result['submit_count'] = int(count_match.group(1)) if count_match else None
    deadline_match = re.search(r'\*\*截止时间\*\*:\s*(.+?)(?:\n|$)', content)
    result['deadline'] = deadline_match.group(1).strip() if deadline_match else ''
    return result


def parse_answer_md(answer_md_path):
    """解析 Step 4 生成的答案.md（复用 step5 逻辑）"""
    content = answer_md_path.read_text(encoding='utf-8')
    result = {'upload_files': [], 'answer_text': '', 'raw_sections': {}}
    sections = re.split(r'\n##\s+', content)
    for section in sections:
        section = section.strip()
        if not section:
            continue
        lines = section.split('\n', 1)
        title = lines[0].strip().strip('#').strip()
        body = lines[1].strip() if len(lines) > 1 else ''
        result['raw_sections'][title] = body
        if any(kw in title for kw in ['上传文件', '附件', '提交文件', '需要上传']):
            for line in body.split('\n'):
                line = line.strip().strip('-').strip('*').strip()
                if not line or line.startswith('#'):
                    continue
                matched = False
                p = Path(line)
                if p.exists():
                    result['upload_files'].append(str(p.resolve()))
                    matched = True
                else:
                    rel_p = answer_md_path.parent / line
                    if rel_p.exists():
                        result['upload_files'].append(str(rel_p.resolve()))
                        matched = True
                if not matched:
                    m = re.search(r'(?:当前目录|同目录|目录下|文件夹|目录).*?(\S+\.\w+)\s*$', line)
                    if m:
                        fname = m.group(1).strip()
                        rel_p = answer_md_path.parent / fname
                        if rel_p.exists():
                            result['upload_files'].append(str(rel_p.resolve()))
                            matched = True
                if not matched:
                    if re.match(r'^[\w\-. ]+\.\w+$', line) and len(line) < 100:
                        rel_p = answer_md_path.parent / line
                        if rel_p.exists():
                            result['upload_files'].append(str(rel_p.resolve()))
        if any(kw in title for kw in ['答题说明', '答案', '填写内容', '提交内容', '解答']):
            if body.strip():
                result['answer_text'] = body.strip()
    if not result['upload_files']:
        for line in content.split('\n'):
            line = line.strip().strip('-').strip('*').strip()
            if not line or line.startswith('#'):
                continue
            matched = False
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
            if not matched:
                m = re.search(r'(?:当前目录|同目录|目录下|文件夹|目录).*?(\S+\.\w+)\s*$', line)
                if m:
                    fname = m.group(1).strip()
                    rel_p = answer_md_path.parent / fname
                    if rel_p.exists():
                        result['upload_files'].append(str(rel_p.resolve()))
                        matched = True
            if not matched:
                if re.match(r'^[\w\-. ]+\.\w+$', line) and len(line) < 100:
                    rel_p = answer_md_path.parent / line
                    if rel_p.exists():
                        result['upload_files'].append(str(rel_p.resolve()))
    if not result['answer_text']:
        text_parts = []
        for title, body in result['raw_sections'].items():
            if not any(kw in title for kw in ['上传文件', '附件', '提交文件', '当前目录']):
                text_parts.append(body)
        if text_parts:
            result['answer_text'] = '\n\n'.join(text_parts).strip()
    return result


def perform_submit_on_page(page, answer_info):
    """
    在已打开的页面上执行 Step 5 提交操作（填写、上传、提交）
    返回: True/False
    """
    # 1. 填写答题说明
    if answer_info['answer_text']:
        print(f"[6.5] 填写答题说明...")
        try:
            textarea = page.locator('textarea[placeholder*="答题说明"], textarea[placeholder*="备注"]').first
            if textarea.count() == 0:
                textarea = page.locator('textarea').first
            if textarea.count() > 0 and textarea.is_visible():
                textarea.fill(answer_info['answer_text'])
                print(f"  ✓ 已填写答题说明（{len(answer_info['answer_text'])} 字符）")
            else:
                print("  ⚠ 未找到文本输入框，跳过填写")
        except Exception as e:
            print(f"  ⚠ 填写答题说明失败: {e}")
        page.wait_for_timeout(1500)

    # 2. 上传附件
    if answer_info['upload_files']:
        print(f"[6.6] 上传附件...")
        for file_path in answer_info['upload_files']:
            if not os.path.exists(file_path):
                print(f"  ⚠ 文件不存在，跳过: {file_path}")
                continue
            try:
                file_input = page.locator('input[type="file"]').first
                if file_input.count() > 0:
                    file_input.set_input_files(file_path)
                    print(f"  ✓ 已上传: {os.path.basename(file_path)}")
                    page.wait_for_timeout(2000)
                else:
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
                            print(f"  ⚠ 未找到文件输入框: {os.path.basename(file_path)}")
                    else:
                        print(f"  ⚠ 未找到上传控件: {os.path.basename(file_path)}")
            except Exception as e:
                print(f"  ⚠ 上传失败 ({os.path.basename(file_path)}): {e}")
        page.wait_for_timeout(1500)

    # 3. 点击提交按钮
    print(f"[6.7] 点击提交按钮...")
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

            # 处理确认弹窗
            try:
                confirm_btn = page.locator('.ant-modal-wrap .ant-btn-primary, .ant-modal-body button:has-text("提交"), [role="dialog"] button:has-text("提交"), button:has-text("确认"), button:has-text("确定")').first
                if confirm_btn.count() == 0:
                    confirm_btn = page.locator('button:has-text("提交"):visible').first
                if confirm_btn.count() > 0 and confirm_btn.is_visible():
                    confirm_btn.click()
                    print(f"  ✓ 已确认弹窗提交")
                    page.wait_for_timeout(2000)
            except:
                pass

            page_content = page.content()
            if '提交成功' in page_content or '已提交' in page_content:
                print(f"\n{'='*60}")
                print("✅ 作业重新提交成功！")
                print(f"{'='*60}")
                return True
            else:
                after_path = Path(__file__).parent.parent / "xiaoya_step6_resubmit_after.png"
                page.screenshot(path=str(after_path))
                print(f"  ⚠ 无法确认提交是否成功，请检查截图: {after_path}")
                return True
        else:
            print(f"  ⚠ 未找到可见的提交按钮")
            return False
    except Exception as e:
        print(f"  ⚠ 点击提交按钮失败: {e}")
        return False


def clear_page_content(page):
    """清空页面上的答题说明和附件"""
    print(f"\n[清空] 正在清空页面内容...")
    
    # 1. 清空 textarea
    try:
        textarea = page.locator('textarea[placeholder*="答题说明"], textarea[placeholder*="备注"]').first
        if textarea.count() == 0:
            textarea = page.locator('textarea').first
        if textarea.count() > 0 and textarea.is_visible():
            textarea.fill('')
            print(f"  ✓ 已清空答题说明")
        else:
            print(f"  ⚠ 未找到文本输入框")
    except Exception as e:
        print(f"  ⚠ 清空答题说明失败: {e}")
    
    # 2. 循环删除已上传的附件，直到全部清空
    total_deleted = 0
    max_rounds = 10  # 防止死循环
    try:
        for round_num in range(max_rounds):
            # 每次重新查询第一个删除链接（DOM会刷新）
            link = page.locator('.upload_table a[title="删除"]').first
            if link.count() == 0:
                link = page.locator('a[title*="删除"]').first
            
            if link.count() == 0 or not link.is_visible():
                break  # 没有更多附件需要删除
            
            try:
                link.click(timeout=5000)  # 短超时，避免阻塞
                page.wait_for_timeout(1200)  # 等待删除动画/请求完成
                total_deleted += 1
            except Exception as e:
                print(f"    ⚠ 点击删除失败: {e}")
                page.wait_for_timeout(500)
        
        if total_deleted > 0:
            print(f"  ✓ 共删除 {total_deleted} 个附件")
        else:
            print(f"  ℹ 未检测到可删除的附件")
    except Exception as e:
        print(f"  ⚠ 删除附件时出错: {e}")
    
    page.wait_for_timeout(1000)
    print(f"[清空] 完成")


def run_step6(auth_file, task_md_path, answer_md_path, task_info, answer_info, resubmit=False, clear=False, headed=False):
    """执行 Step 6: 取消提交（并可选清空和重新提交）"""
    url = task_info.get('url', '')
    if not url:
        print("[错误] 题目.md 中未找到作业页面URL")
        return False

    submit_count = task_info.get('submit_count')

    print(f"\n{'='*60}")
    print("开始执行 Step 6: 取消提交 / 重新提交")
    print(f"{'='*60}")
    print(f"作业: {task_info.get('title', '')}")
    print(f"URL: {url}")
    if submit_count is not None:
        print(f"允许提交次数: {submit_count}次")
    print(f"模式: {'重新提交' if resubmit else '仅取消提交'}")
    print(f"清空内容: {'是' if clear else '否（保留原内容）'}")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not headed)
        try:
            print(f"\n[6.1] 加载登录态: {auth_file}")
            context = browser.new_context(
                storage_state=str(auth_file),
                viewport={'width': 1920, 'height': 1080}
            )
            page = context.new_page()

            print(f"[6.2] 导航到作业页面: {url}")
            page.goto(url, wait_until='networkidle', timeout=30000)
            page.wait_for_timeout(3000)

            if 'login' in page.url or 'auth' in page.url:
                print("[错误] 登录态已过期，请先执行 Step 1 重新登录")
                return False

            print(f"  ✓ 成功进入作业页面: {page.url}")
            page.wait_for_timeout(2000)

            # === 6.3 检测右下角按钮 ===
            print(f"[6.3] 检测页面状态...")

            # 策略1: 查找"重新答题"按钮
            retry_btn = page.locator('button:has-text("重新答题")').first
            if retry_btn.count() > 0 and retry_btn.is_visible():
                print(f"  检测到'重新答题'按钮 → 作业已提交，将执行取消提交")
            else:
                # 策略2: 查找"提交"或"第N次提交"按钮
                submit_btn = page.locator('button:has-text("提交")').first
                if submit_btn.count() == 0:
                    submit_btn = page.locator('button:has-text("次提交")').first
                if submit_btn.count() > 0 and submit_btn.is_visible():
                    print(f"  检测到'提交'按钮 → 作业未提交，无需取消")
                    if clear:
                        print(f"\n[6.4] --clear 已指定，执行清空...")
                        clear_page_content(page)
                    if resubmit:
                        print(f"\n[6.5] 作业未提交，直接执行提交...")
                        return perform_submit_on_page(page, answer_info)
                    else:
                        print("  如需提交，请执行 Step 5 或添加 --resubmit 参数")
                        return True
                else:
                    print(f"  ⚠ 未检测到'重新答题'或'提交'按钮，可能页面结构有变化")
                    return False

            # === 6.4 点击"重新答题" ===
            print(f"\n[6.4] 点击'重新答题'按钮...")
            retry_btn.click()
            print(f"  ✓ 已点击'重新答题'")
            page.wait_for_timeout(2000)

            # === 6.5 等待弹窗倒计时 ===
            print(f"[6.5] 等待弹窗倒计时...")
            confirm_btn = page.locator('.ant-modal-wrap button:has-text("确定"), [role="dialog"] button:has-text("确定"), .ant-modal-confirm-btns button.ant-btn-primary').first

            max_wait = 10  # 最多等10秒
            waited = 0
            while waited < max_wait:
                if confirm_btn.count() > 0:
                    try:
                        enabled = confirm_btn.is_enabled()
                        text = confirm_btn.text_content().strip() if confirm_btn.text_content() else ''
                        print(f"    等待中... 按钮='{text}' | enabled={enabled} ({waited}s)")
                        if enabled and '(' not in text:
                            print(f"  ✓ 倒计时结束，按钮已可用")
                            break
                    except:
                        pass
                page.wait_for_timeout(1000)
                waited += 1
                # 重新定位按钮（DOM可能刷新）
                confirm_btn = page.locator('.ant-modal-wrap button:has-text("确定"), [role="dialog"] button:has-text("确定"), .ant-modal-confirm-btns button.ant-btn-primary').first
            else:
                print(f"  ⚠ 倒计时等待超时，尝试直接点击...")

            # 点击"确定"
            if confirm_btn.count() > 0 and confirm_btn.is_visible():
                confirm_btn.click()
                print(f"  ✓ 已点击弹窗'确定'")
            else:
                print(f"  ⚠ 未找到弹窗确认按钮")
                return False

            # 等待页面刷新
            page.wait_for_timeout(4000)
            print(f"\n{'='*60}")
            print("✅ 作业已取消提交！页面回到可编辑状态")
            print(f"{'='*60}")

            # === 6.6 如果指定 --clear，清空页面内容 ===
            if clear:
                clear_page_content(page)

            # === 6.7 如果指定 --resubmit，紧接着重新提交 ===
            if resubmit:
                print(f"\n[6.7] --resubmit 已指定，开始重新提交...")
                return perform_submit_on_page(page, answer_info)
            else:
                if clear:
                    print(f"\n提示: 内容已清空。如需重新提交，请添加 --resubmit 参数")
                else:
                    print(f"\n提示: 如需重新提交，请添加 --resubmit 参数，或单独执行 Step 5")
                return True

        except Exception as e:
            print(f"[错误] 脚本执行失败: {e}")
            try:
                error_path = Path(__file__).parent.parent / "xiaoya_step6_error.png"
                page.screenshot(path=str(error_path))
                print(f"  调试截图已保存: {error_path}")
            except:
                pass
            return False
        finally:
            browser.close()


def main():
    parser = argparse.ArgumentParser(description='小雅·师说 Step 6: 取消提交 / 重新提交')
    parser.add_argument('--course', required=True, help='课程名称')
    parser.add_argument('--task', required=True, help='作业名称')
    parser.add_argument('--namespace', default=DEFAULT_NAMESPACE, help=f'命名空间（默认: {DEFAULT_NAMESPACE}）')
    parser.add_argument('--auth', help='登录态文件路径')
    parser.add_argument('--output', help='任务输出目录')
    parser.add_argument('--resubmit', action='store_true', help='取消后紧接着重新提交（执行 Step 5）')
    parser.add_argument('--clear', action='store_true', help='取消提交后清空答题说明和附件（默认保留）')
    parser.add_argument('--headed', action='store_true', help='显示浏览器窗口（调试用）')
    parser.add_argument('--no-wait', action='store_true', help='完成后立即关闭浏览器')

    args = parser.parse_args()

    ns_dir = get_namespace_dir(args.namespace)
    auth_file = Path(args.auth) if args.auth else ns_dir / DEFAULT_AUTH_FILE
    output_dir = Path(args.output) if args.output else ns_dir / DEFAULT_OUTPUT_DIR

    print(f"命名空间: {args.namespace}")
    print(f"课程: {args.course}")
    print(f"作业: {args.task}")
    mode_str = '取消+重新提交' if args.resubmit else '仅取消提交'
    if args.clear:
        mode_str += '（并清空内容）'
    print(f"模式: {mode_str}")
    print(f"登录态文件: {auth_file}")

    if not auth_file.exists():
        print(f"[错误] 登录态文件不存在: {auth_file}")
        sys.exit(1)

    # 查找题目.md
    course_dir = output_dir / args.course
    task_md_path = None
    if course_dir.exists():
        for md_file in course_dir.glob('*.md'):
            fname = md_file.stem
            if fname.endswith('_答案') or fname.endswith('_无法完成说明'):
                continue
            if args.task in fname or fname in args.task:
                task_md_path = md_file
                break

    if not task_md_path or not task_md_path.exists():
        print(f"[错误] 未找到作业详情文件: {course_dir / f'{args.task}.md'}")
        sys.exit(1)

    print(f"题目文件: {task_md_path}")
    task_info = parse_task_md(task_md_path)

    # 如果 --resubmit，需要答案文件
    answer_info = {'upload_files': [], 'answer_text': ''}
    if args.resubmit:
        answer_md_path = task_md_path.with_stem(task_md_path.stem + '_答案')
        if not answer_md_path.exists():
            alt_path = task_md_path.parent / f"{task_md_path.stem}_答案.md"
            if alt_path.exists():
                answer_md_path = alt_path
        if not answer_md_path.exists():
            print(f"[错误] --resubmit 需要答案文件，但未找到: {answer_md_path}")
            sys.exit(1)
        print(f"答案文件: {answer_md_path}")
        answer_info = parse_answer_md(answer_md_path)

    success = run_step6(
        auth_file=auth_file,
        task_md_path=task_md_path,
        answer_md_path=answer_md_path if args.resubmit else None,
        task_info=task_info,
        answer_info=answer_info,
        resubmit=args.resubmit,
        clear=args.clear,
        headed=args.headed
    )

    print(f"\n{'='*60}")
    if success:
        print("Step 6 执行完毕")
    else:
        print("Step 6 执行失败")
    print(f"{'='*60}")
    sys.exit(0 if success else 1)


if __name__ == '__main__':
    main()
