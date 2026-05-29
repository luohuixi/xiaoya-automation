# -*- coding: utf-8 -*-
"""
小雅·师说自动化脚本 (xiaoya-automation)
Step 3: 抓取课程作业详情

本脚本自动化完成以下流程：
1. 复用已保存的登录态 (xiaoya_auth.json)
2. 进入指定课程的作业任务页面 (/task)
3. 提取作业列表，默认处理所有"未提交"的作业
4. 逐个进入作业详情页，抓取：题目、提交格式、提交次数、截止时间等信息
5. 以作业名为文件名保存详情到输出目录

使用方式:
    # 抓取指定课程的所有未完成作业（默认）
    python scripts/step3_get_tasks.py --course "数据库原理"
    
    # 抓取指定课程的特定作业
    python scripts/step3_get_tasks.py --course "数据库原理" --task "第5次 触发器实验"
    
    # 指定登录态文件和输出目录
    python scripts/step3_get_tasks.py --course "数据库原理" --auth ./xiaoya_auth.json --output ./tasks

依赖: playwright (`pip install playwright` && `playwright install`)
"""

import sys
import os
import json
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
DEFAULT_COURSE_MAP = "course_map.json"
DEFAULT_OUTPUT_DIR = "tasks"
TASK_BASE_URL = "https://ccnu.ai-augmented.com/app/jx-web/mycourse/{course_id}/task"


def get_namespace_dir(namespace: str) -> str:
    """获取命名空间目录路径"""
    return os.path.join("namespaces", namespace)


def ensure_namespace_dir(namespace: str) -> str:
    """确保命名空间目录存在，返回路径"""
    ns_dir = get_namespace_dir(namespace)
    os.makedirs(ns_dir, exist_ok=True)
    return ns_dir


def sanitize_filename(name: str) -> str:
    """清理文件名中的非法字符"""
    # 替换Windows非法字符: < > : " / \ | ? *
    sanitized = re.sub(r'[<>:"/\\|?*]', '_', name)
    # 去除首尾空格和点
    sanitized = sanitized.strip('. ')
    # 限制长度
    if len(sanitized) > 100:
        sanitized = sanitized[:100]
    return sanitized


def load_course_map(course_map_file: str) -> dict:
    """加载课程映射文件，返回 courseId -> course_info 的字典"""
    if not os.path.exists(course_map_file):
        raise FileNotFoundError(f"课程映射文件不存在: {course_map_file}。请先执行 Step 2 脚本生成该文件。")
    
    with open(course_map_file, "r", encoding="utf-8") as f:
        data = json.load(f)
    
    courses = data.get("courses", [])
    # 建立名称和ID的映射
    mapping = {}
    for c in courses:
        mapping[c["courseId"]] = c
        mapping[c["name"]] = c
        # 也存储小写版本用于模糊匹配
        mapping[c["name"].lower()] = c
    
    return mapping


def resolve_course_id(course_identifier: str, course_map: dict) -> str:
    """根据课程名或ID解析出 courseId"""
    # 直接是ID
    if course_identifier in course_map:
        return course_map[course_identifier]["courseId"]
    
    # 尝试小写匹配
    lower_id = course_identifier.lower()
    if lower_id in course_map:
        return course_map[lower_id]["courseId"]
    
    # 尝试部分匹配（课程名包含关键词）
    matches = []
    for key, info in course_map.items():
        if isinstance(key, str) and len(key) > 2:  # 排除ID本身
            if course_identifier.lower() in key.lower() or key.lower() in course_identifier.lower():
                matches.append(info)
    
    # 去重
    seen = set()
    unique_matches = []
    for m in matches:
        cid = m["courseId"]
        if cid not in seen:
            seen.add(cid)
            unique_matches.append(m)
    
    if len(unique_matches) == 1:
        return unique_matches[0]["courseId"]
    elif len(unique_matches) > 1:
        print(f"  [警告] 找到多个匹配课程:")
        for i, m in enumerate(unique_matches, 1):
            print(f"    {i}. {m['name']} ({m['courseId']})")
        print(f"  请使用更精确的课程名，或直接提供 courseId")
        raise ValueError(f"课程名'{course_identifier}'匹配到多个课程")
    else:
        raise ValueError(f"找不到课程: {course_identifier}。请先执行 Step 2 生成课程映射。")


def extract_task_list(page) -> list[dict]:
    """
    从课程任务列表页提取所有作业任务。
    
    返回列表，每项包含：
    - title: 作业标题
    - position: 课程位置
    - task_type: 任务类型（实验、作业等）
    - status: 状态（未提交、已提交等）
    - deadline: 截止时间
    - enter_btn: 是否可进入（有"进入任务"按钮）
    """
    print("  [3.3] 提取作业列表...")
    
    # 等待表格加载
    page.wait_for_timeout(2000)
    
    tasks = page.evaluate(r"""() => {
        const results = [];
        
        // 1. 先找到表格，通过表头确定列索引
        const tables = document.querySelectorAll('table');
        let targetTable = null;
        let colIndex = {};
        
                for (const table of tables) {
            const headerCells = table.querySelectorAll('thead th, tr:first-child th, tr:first-child td');
            if (headerCells.length > 0) {
                const headers = Array.from(headerCells).map(h => h.textContent.trim());
                // 检查是否包含关键列（支持多种表头变体）
                const hasTaskName = headers.some(h => h.includes('任务名称') || h.includes('内容名称') || h.includes('标题'));
                const hasStatus = headers.some(h => h.includes('状态'));
                if (hasTaskName && hasStatus) {
                    targetTable = table;
                    // 建立列名到索引的映射
                    headers.forEach((h, i) => {
                        if (h.includes('任务名称') || h.includes('内容名称') || h.includes('标题')) colIndex['taskName'] = i;
                        else if (h.includes('状态')) colIndex['status'] = i;
                        else if (h.includes('截止时间')) colIndex['deadline'] = i;
                        else if (h.includes('位置') || h.includes('课程位置')) colIndex['position'] = i;
                        else if (h.includes('任务类型')) colIndex['category'] = i;
                        else if (h.includes('操作')) colIndex['action'] = i;
                        else if (h.includes('开始时间')) colIndex['startTime'] = i;
                    });
                    break;
                }
            }
        }
        
        // 如果没找到带表头的表格，尝试直接用 tbody tr
        if (!targetTable) {
            const rows = document.querySelectorAll('table tbody tr, .ant-table-tbody tr');
            for (const row of rows) {
                const cells = row.querySelectorAll('td');
                if (cells.length >= 7) {
                    targetTable = row.closest('table');
                    break;
                }
            }
            // 使用默认索引（小雅平台实际列顺序）
            // 0:任务名称, 1:位置, 2:任务类型, 3:状态, 4:提交方式, 5:提交次数, 6:创建时间, 7:开始时间, 8:截止时间, 9:操作
            if (colIndex['taskName'] === undefined) colIndex = {taskName: 0, position: 1, category: 2, status: 3, deadline: 8, action: 9};
        }
        
        if (!targetTable) return results;
        
        const dataRows = targetTable.querySelectorAll('tbody tr');
        
        for (const row of dataRows) {
            const cells = row.querySelectorAll('td');
            if (cells.length < 5) continue;
            
            const getCell = (key) => {
                const idx = colIndex[key];
                return (idx !== undefined && cells[idx]) ? cells[idx].textContent.trim() : '';
            };
            
            const taskName = getCell('taskName') || getCell('contentName');
            const status = getCell('status');
            const deadline = getCell('deadline');
            const position = getCell('position');
            const category = getCell('category');
            
            // 检查是否有"进入任务"按钮
            const enterBtn = row.querySelector('button, [class*="enter"]');
            const hasEnterBtn = enterBtn && enterBtn.textContent.includes('进入任务');
            
            if (taskName) {
                results.push({
                    title: taskName,
                    position: position,
                    taskType: category,
                    category: category,
                    status: status,
                    deadline: deadline,
                    hasEnterBtn: hasEnterBtn
                });
            }
        }
        
        return results;
    }""")
    
    # 尝试翻页，获取所有作业
    all_tasks = list(tasks)  # 复制第一页结果
    # 用 (title, position, deadline) 组合去重，避免不同章节作业标题相同被误删
    seen_keys = { (t.get('title',''), t.get('position',''), t.get('deadline','')) for t in all_tasks }
    max_pages = 20  # 安全上限，防止死循环
    page_num = 1
    
    while page_num < max_pages:
        # 查找分页组件中的"下一页"按钮
        next_btn = page.query_selector('.ant-pagination-next, .ant-pagination-item-next, [class*="pagination"] [title="下一页"], [class*="pagination"] button:has-text("下一页")')
        
        # 也尝试通过 JS 查找
        has_next = page.evaluate(r"""() => {
            // antd 分页
            const next = document.querySelector('.ant-pagination-next');
            if (next) return !next.classList.contains('ant-pagination-disabled') && !next.getAttribute('disabled');
            // 通用下一页
            const btns = document.querySelectorAll('button, a, li');
            for (const b of btns) {
                const text = b.textContent.trim();
                if ((text === '下一页' || text === '>' || text === '›') && !b.disabled && !b.classList.contains('disabled')) {
                    return true;
                }
            }
            return false;
        }""")
        
        if not has_next:
            break
        
        # 点击下一页
        print(f"    检测到第 {page_num + 1} 页，正在翻页...")
        clicked = page.evaluate(r"""() => {
            const next = document.querySelector('.ant-pagination-next');
            if (next && !next.classList.contains('ant-pagination-disabled')) {
                next.click();
                return true;
            }
            const btns = document.querySelectorAll('button, a, li');
            for (const b of btns) {
                const text = b.textContent.trim();
                if (text === '下一页' || text === '>' || text === '›') {
                    b.click();
                    return true;
                }
            }
            return false;
        }""")
        
        if not clicked:
            break
        
        page.wait_for_timeout(2500)  # 等待页面加载
        page_num += 1
        
        # 提取当前页
        more_tasks = page.evaluate(r"""() => {
            const results = [];
            const tables = document.querySelectorAll('table');
            let targetTable = null;
            let colIndex = {};
            
            for (const table of tables) {
                const headerCells = table.querySelectorAll('thead th, tr:first-child th, tr:first-child td');
                if (headerCells.length > 0) {
                    const headers = Array.from(headerCells).map(h => h.textContent.trim());
                    const hasTaskName = headers.some(h => h.includes('任务名称') || h.includes('内容名称') || h.includes('标题'));
                    const hasStatus = headers.some(h => h.includes('状态'));
                    if (hasTaskName && hasStatus) {
                        targetTable = table;
                        headers.forEach((h, i) => {
                            if (h.includes('任务名称') || h.includes('内容名称') || h.includes('标题')) colIndex['taskName'] = i;
                            else if (h.includes('状态')) colIndex['status'] = i;
                            else if (h.includes('截止时间')) colIndex['deadline'] = i;
                            else if (h.includes('位置') || h.includes('课程位置')) colIndex['position'] = i;
                            else if (h.includes('任务类型')) colIndex['category'] = i;
                            else if (h.includes('操作')) colIndex['action'] = i;
                            else if (h.includes('开始时间')) colIndex['startTime'] = i;
                        });
                        break;
                    }
                }
            }
            
            if (!targetTable) return results;
            if (colIndex['taskName'] === undefined) colIndex = {taskName: 0, position: 1, category: 2, status: 3, deadline: 8, action: 9};
            
            const dataRows = targetTable.querySelectorAll('tbody tr');
            for (const row of dataRows) {
                const cells = row.querySelectorAll('td');
                if (cells.length < 5) continue;
                const getCell = (key) => {
                    const idx = colIndex[key];
                    return (idx !== undefined && cells[idx]) ? cells[idx].textContent.trim() : '';
                };
                const taskName = getCell('taskName') || getCell('contentName');
                const status = getCell('status');
                const deadline = getCell('deadline');
                const position = getCell('position');
                const category = getCell('category');
                
                const enterBtn = row.querySelector('button, [class*="enter"]');
                const hasEnterBtn = enterBtn && enterBtn.textContent.includes('进入任务');
                if (taskName) {
                    results.push({
                        title: taskName,
                        position: position,
                        taskType: category,
                        category: category,
                        status: status,
                        deadline: deadline,
                        hasEnterBtn: hasEnterBtn
                    });
                }
            }
            return results;
        }""")
        
        new_count = 0
        for t in more_tasks:
            key = (t.get('title',''), t.get('position',''), t.get('deadline',''))
            if key not in seen_keys:
                all_tasks.append(t)
                seen_keys.add(key)
                new_count += 1
        
        print(f"    第 {page_num} 页发现 {len(more_tasks)} 个作业（新增 {new_count} 个）")
    
    print(f"    共 {len(all_tasks)} 个作业任务（{page_num} 页）")
    for t in all_tasks:
        status_icon = "✗" if ("未提交" in t.get('status', '') or '未完成' in t.get('status', '')) else "✓"
        pos = t.get('position', '')
        pos_str = f" — 位置: {pos}" if pos and pos != t['title'] else ''
        print(f"    [{status_icon}] {t['title']}{pos_str} (状态: '{t.get('status', '')}', 截止: {t['deadline']})")
    
    return all_tasks


def filter_tasks(tasks: list[dict], target_task_name: str = None) -> list[dict]:
    """
    筛选需要处理的作业。
    
    - 如果指定了 target_task_name，只处理匹配的作业
    - 否则处理所有状态为"进行中"的作业（用户定义的"未完成"）
    """
    if target_task_name:
        # 精确或部分匹配（匹配标题、位置、任何字段）
        filtered = []
        target_lower = target_task_name.lower()
        for t in tasks:
            # 检查所有字符串字段
            matched = False
            for key, val in t.items():
                if isinstance(val, str) and val.strip():
                    val_lower = val.lower()
                    if target_lower in val_lower or val_lower in target_lower:
                        matched = True
                        break
            if matched:
                filtered.append(t)
        
        if not filtered:
            print(f"  [警告] 未找到匹配'{target_task_name}'的作业，尝试抓取所有进行中作业")
        else:
            print(f"  用户指定作业，匹配到 {len(filtered)} 个")
            return filtered
    
    # 默认：只处理状态为"进行中"或"正在答题"的作业
    target_statuses = ['进行中', '正在答题']
    filtered = [t for t in tasks if any(s in t.get('status', '') for s in target_statuses)]
    print(f"  筛选进行中作业: {len(filtered)} 个")
    return filtered


def extract_task_detail(page) -> dict:
    """
    从作业详情页提取详细信息。
    
    返回字典包含：
    - title: 作业标题
    - description: 作业描述/副标题
    - status: 当前状态（已截止/进行中）
    - max_submissions: 允许提交次数
    - submission_status: 提交状态（已提交/未提交）
    - start_time: 开始时间
    - deadline: 截止时间
    - result_publish: 结果公布方式
    - questions: 题目列表
    - paper_summary: 卷面情况
    - instructions: 答题说明
    """
    print("    [3.5.2] 提取作业详情...")
    
    detail = page.evaluate(r"""() => {
        const result = {
            title: '',
            url: window.location.href,
            description: '',
            status: '',
            max_submissions: '',
            submission_status: '',
            start_time: '',
            deadline: '',
            result_publish: '',
            questions: [],
            paper_summary: {},
            instructions: '',
            attachments: []  // 附件列表
        };
        
        // 辅助函数：安全获取元素的直接文本（不递归子元素）
        function getDirectText(element) {
            if (!element) return '';
            const tag = element.tagName?.toLowerCase();
            if (tag === 'script' || tag === 'style' || tag === 'iframe' || tag === 'noscript') return '';
            // 只获取当前元素的直接文本节点内容
            let text = '';
            for (const child of element.childNodes) {
                if (child.nodeType === Node.TEXT_NODE) {
                    text += child.textContent;
                }
            }
            return text.trim();
        }
        
        // 辅助函数：获取元素的完整文本（但排除script/style）
        function getCleanText(element) {
            if (!element) return '';
            const tag = element.tagName?.toLowerCase();
            if (tag === 'script' || tag === 'style' || tag === 'iframe' || tag === 'noscript') return '';
            return element.textContent?.trim() || '';
        }
        
        // 辅助函数：获取元素及其子元素的完整文本（保留换行格式）
        function getFullText(element) {
            if (!element) return '';
            const tag = element.tagName?.toLowerCase();
            if (tag === 'script' || tag === 'style' || tag === 'iframe' || tag === 'noscript') return '';
            // 递归获取文本，对块级元素添加换行
            let text = '';
            for (const child of element.childNodes) {
                if (child.nodeType === Node.TEXT_NODE) {
                    text += child.textContent;
                } else if (child.nodeType === Node.ELEMENT_NODE) {
                    const childTag = child.tagName?.toLowerCase();
                    if (childTag === 'br') {
                        text += '\n';
                    } else if (['div', 'p', 'li', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6'].includes(childTag)) {
                        const childText = getFullText(child);
                        if (childText) {
                            text += (text.endsWith('\n') ? '' : '\n') + childText + '\n';
                        }
                    } else {
                        text += getFullText(child);
                    }
                }
            }
            return text.trim();
        }
        
        // 1. 提取标题：优先从 <title> 标签获取
        const pageTitle = document.title;
        if (pageTitle && pageTitle.includes('|')) {
            result.title = pageTitle.split('|')[0].trim();
        } else {
            const mainHeading = document.querySelector('main h3, [role="main"] h3');
            if (mainHeading) {
                const text = getCleanText(mainHeading);
                if (text && text.length > 2) result.title = text;
            }
        }
        
        // 2. 提取描述/副标题
        const subtitle = document.querySelector('main h3 + div > div:first-child, [role="main"] h3 + div > div:first-child');
        if (subtitle) {
            const subText = getDirectText(subtitle);
            if (subText && subText !== result.title && subText.length < 100) {
                result.description = subText;
            }
        }
        
        // 3. 提取状态信息 - 使用精确选择器
        // 状态信息通常在标题附近的小标签/span中
        const mainArea = document.querySelector('main, [role="main"]');
        if (mainArea) {
            // 查找所有叶子span/div，其文本很短（<20字符）且包含状态关键词
            const leafEls = mainArea.querySelectorAll('span, div, p');
            for (const el of leafEls) {
                const text = getDirectText(el);
                if (!text || text.length > 30) continue;
                
                if ((text.includes('已截止') || text.includes('进行中')) && text.length < 20) {
                    result.status = text;
                }
                if (text.includes('允许提交') && text.length < 20) {
                    result.max_submissions = text;
                }
                if (text.includes('状态：') && text.length < 20) {
                    result.submission_status = text;
                }
            }
        }
        
        // 4. 从左侧时间线提取时间信息
        const aside = document.querySelector('aside, [role="complementary"]');
        if (aside) {
            const timeEls = aside.querySelectorAll('p, div, span');
            for (const item of timeEls) {
                const text = getDirectText(item);
                if (text.startsWith('开始时间：')) {
                    result.start_time = text.replace('开始时间：', '').trim();
                }
                if (text.startsWith('截止时间：')) {
                    result.deadline = text.replace('截止时间：', '').trim();
                }
                if ((text.includes('公布结果') || text.includes('批阅后公布')) && text.length < 30) {
                    result.result_publish = text;
                }
            }
        }
        
        // 5. 提取题目列表
        const mainContent = document.querySelector('main, [role="main"]');
        const searchRoot = mainContent || document.body;
        
        // 方法1: 查找题号元素，然后获取父容器完整文本
        // 题号通常是类似 "1." 的文本，在一个独立的 span/div 中
        const allEls = searchRoot.querySelectorAll('div, span, p');
        const foundQuestions = new Set();
        
        for (const el of allEls) {
            const directText = getDirectText(el);
            if (!directText) continue;
            
            // 匹配 "1." "2." 等纯题号
            const numMatch = directText.match(/^(\d+)\.$/);
            if (numMatch) {
                const qNum = numMatch[1];
                if (foundQuestions.has(qNum)) continue;
                
                // 向上查找包含完整题目的容器（通常题号和内容在同一个父元素或祖父元素中）
                let container = el.parentElement;
                let qTitle = '';
                let qType = '';
                let attempts = 0;
                
                while (container && attempts < 3) {
                    const fullText = getFullText(container);
                    const cleanText = getCleanText(container);
                    
                    // 尝试提取题型分数标签
                    const typeMatch = cleanText.match(/\[[^\]]+题\s*\d+分\]/);
                    if (typeMatch && !qType) {
                        qType = typeMatch[0];
                    }
                    
                    // 剔除题号和题型标签后的内容作为题目文本
                    let candidate = fullText
                        .replace(new RegExp('^\\s*' + qNum + '\\.\\s*'), '')
                        .replace(/\[[^\]]+题\s*\d+分\]/g, '')
                        .trim();
                    
                    // 如果内容足够长，认为是完整的题目
                    if (candidate.length > 10) {
                        qTitle = candidate;
                        break;
                    }
                    
                    // 如果内容太短，尝试向上查找更大的容器
                    container = container.parentElement;
                    attempts++;
                }
                
                if (qTitle) {
                    foundQuestions.add(qNum);
                    result.questions.push({
                        number: qNum,
                        title: qTitle,
                        type_score: qType
                    });
                }
            }
        }
        
        // 方法2: 如果没找到，尝试查找包含题目描述的长文本段落
        if (result.questions.length === 0) {
            const paragraphs = searchRoot.querySelectorAll('p, div');
            for (const p of paragraphs) {
                const text = getFullText(p);
                if (!text || text.length < 20 || text.length > 2000) continue;
                
                if (text.includes('实验目的') || text.includes('实验内容') || 
                    (text.includes('实现') && text.length > 30)) {
                    const isDup = result.questions.some(q => text.includes(q.title) || q.title.includes(text));
                    if (!isDup) {
                        result.questions.push({
                            number: String(result.questions.length + 1),
                            title: text,
                            type_score: ''
                        });
                    }
                }
            }
        }
        
        // 8. 提取附件信息
        const fileExtPattern = /\.(pdf|doc|docx|xls|xlsx|ppt|pptx|zip|rar|7z|txt|jpg|jpeg|png|gif|mdb|sql|java|py|cpp|c|h)$/i;
        
        // 方法A: 从 <a> 链接提取
        const allLinks = searchRoot.querySelectorAll('a[href]');
        for (const link of allLinks) {
            const href = link.href;
            if (!href || href.startsWith('javascript:') || href === '#') continue;
            const isDownloadUrl = href.includes('/download') || href.includes('/api/') || 
                               href.includes('/file/') || href.includes('/resource/') ||
                               href.includes('/static/') || href.includes('/upload/') ||
                               link.hasAttribute('download');
            const hasFileExtInUrl = fileExtPattern.test(href);
            const linkText = link.textContent?.trim() || '';
            const hasFileExtInText = fileExtPattern.test(linkText);
            if (isDownloadUrl || hasFileExtInUrl || hasFileExtInText) {
                const filename = link.getAttribute('download') || 
                                 (hasFileExtInText ? linkText : null) ||
                                 href.split('/').pop().split('?')[0] || 
                                 'unknown';
                if (filename && filename !== 'unknown' && filename.length > 1) {
                    result.attachments.push({
                        url: href,
                        filename: filename,
                        selector: ''
                    });
                }
            }
        }
        
        // 方法B: 从文件列表组件提取（常见的 antd/desgin 文件列表）
        const fileListItems = searchRoot.querySelectorAll('[class*="file"], [class*="attachment"], [class*="download"], [class*="resource"]');
        for (const item of fileListItems) {
            const itemText = item.textContent?.trim() || '';
            if (fileExtPattern.test(itemText)) {
                // 尝试在组件内找到实际的下载链接或按钮
                const innerLink = item.querySelector('a[href]');
                const innerBtn = item.querySelector('button');
                let url = '';
                let selector = '';
                if (innerLink && innerLink.href && !innerLink.href.startsWith('javascript:')) {
                    url = innerLink.href;
                }
                // 生成一个可用于 Playwright locator 的文本选择器
                selector = `text=${itemText}`;
                
                // 避免重复
                const isDup = result.attachments.some(a => a.filename === itemText || a.url === url);
                if (!isDup) {
                    result.attachments.push({
                        url: url,
                        filename: itemText,
                        selector: selector
                    });
                }
            }
        }
        
        // 方法C: 扫描所有文本节点，查找包含文件扩展名的独立文本块
        const allElements = searchRoot.querySelectorAll('span, div, p, button, li');
        for (const el of allElements) {
            const text = el.textContent?.trim() || '';
            // 只处理短文本（文件名通常较短），且包含文件扩展名
            if (text.length > 3 && text.length < 100 && fileExtPattern.test(text)) {
                // 检查是否已经是子元素的一部分（避免重复）
                const parentText = el.parentElement?.textContent?.trim() || '';
                if (parentText !== text) continue; // 如果父元素文本不同，说明这是列表项的一部分
                
                const isDup = result.attachments.some(a => a.filename === text);
                if (!isDup) {
                    // 尝试向上查找可点击的父元素
                    let clickable = el.closest('a[href], button, [class*="download"], [class*="file"]');
                    let url = '';
                    if (clickable && clickable.tagName?.toLowerCase() === 'a') {
                        url = clickable.href || '';
                    }
                    result.attachments.push({
                        url: url,
                        filename: text,
                        selector: `text=${text}`
                    });
                }
            }
        }
        
        // 去重
        const seenUrls = new Set();
        result.attachments = result.attachments.filter(a => {
            if (a.url && seenUrls.has(a.url)) return false;
            if (a.url) seenUrls.add(a.url);
            return true;
        });
        
        // 6. 提取卷面情况 - 只找短文本叶子节点
        const summaryEls = searchRoot.querySelectorAll('span, div, p');
        for (const el of summaryEls) {
            const text = getDirectText(el);
            if (!text || text.length > 50) continue;
            
            if (text.match(/^共\d+题[（(]\d+分[）)]$/) && !result.paper_summary.total) {
                result.paper_summary.total = text;
            }
            if (text.match(/^(附件题|选择题|填空题|简答题)[（(]\d+题[）)]\d+分$/) || 
                text.match(/^(附件题|选择题|填空题|简答题)[（(]\d+题[）)]$/)) {
                if (!result.paper_summary.types) result.paper_summary.types = [];
                if (!result.paper_summary.types.includes(text)) {
                    result.paper_summary.types.push(text);
                }
            }
        }
        
        // 7. 提取答题说明
        const instructionEls = searchRoot.querySelectorAll('textarea, [class*="instruction"], [class*="notice"]');
        for (const inst of instructionEls) {
            const text = inst.getAttribute('placeholder') || getDirectText(inst);
            if (text && text.length > 0 && text.length < 500) {
                result.instructions = text;
                break;
            }
        }
        
        return result;
    }""")
    
    return detail


def save_task_detail(task_info: dict, detail: dict, output_dir: str):
    """将作业详情保存为 Markdown 文件"""
    title = detail.get('title') or task_info.get('title', '未知作业')
    filename = sanitize_filename(title) + ".md"
    filepath = os.path.join(output_dir, filename)
    
    # 确保输出目录存在
    os.makedirs(output_dir, exist_ok=True)
    
    # 构建 Markdown 内容
    lines = []
    lines.append(f"# {title}")
    lines.append("")
    
    if detail.get('description'):
        lines.append(f"**描述**: {detail['description']}")
        lines.append("")
    
    # 基本信息
    lines.append("## 基本信息")
    lines.append("")
    
    if detail.get('url'):
        lines.append(f"- **作业页面URL**: {detail['url']}")
    if detail.get('status'):
        lines.append(f"- **状态**: {detail['status']}")
    if detail.get('submission_status'):
        lines.append(f"- **提交状态**: {detail['submission_status']}")
    if detail.get('max_submissions'):
        lines.append(f"- **{detail['max_submissions']}**")
    if detail.get('start_time'):
        lines.append(f"- **开始时间**: {detail['start_time']}")
    if detail.get('deadline'):
        lines.append(f"- **截止时间**: {detail['deadline']}")
    if detail.get('result_publish'):
        lines.append(f"- **结果公布**: {detail['result_publish']}")
    
    lines.append("")
    
    # 卷面情况
    if detail.get('paper_summary'):
        lines.append("## 卷面情况")
        lines.append("")
        summary = detail['paper_summary']
        if summary.get('total'):
            lines.append(f"- {summary['total']}")
        if summary.get('types'):
            for t in summary['types']:
                lines.append(f"- {t}")
        lines.append("")
    
    # 题目
    if detail.get('questions') and len(detail['questions']) > 0:
        lines.append("## 题目")
        lines.append("")
        
        for q in detail['questions']:
            lines.append(f"### 第 {q['number']} 题")
            if q.get('type_score'):
                lines.append(f"**{q['type_score']}**")
            lines.append("")
            lines.append(q['title'])
            lines.append("")
    
    # 附件列表
    if detail.get('attachments') and len(detail['attachments']) > 0:
        lines.append("## 附件")
        lines.append("")
        for i, att in enumerate(detail['attachments'], 1):
            filename = att.get('filename', 'unknown')
            url = att.get('url', '')
            local_path = att.get('local_path', '')
            if local_path:
                lines.append(f"{i}. **{filename}** — 已下载到: `{local_path}`")
            else:
                lines.append(f"{i}. **{filename}** — URL: {url}")
        lines.append("")
    
    # 答题说明
    if detail.get('instructions'):
        lines.append("## 答题说明")
        lines.append("")
        lines.append(detail['instructions'])
        lines.append("")
    
    # 原始任务信息
    lines.append("---")
    lines.append("")
    lines.append("*本文件由 xiaoya-automation 自动生成*")
    lines.append("")
    
    content = "\n".join(lines)
    
    with open(filepath, "w", encoding="utf-8") as f:
        f.write(content)
    
    print(f"    ✓ 已保存: {filepath}")
    return filepath


def process_single_task(page, task_info: dict, output_dir: str):
    """处理单个作业：点击进入 -> 提取详情 -> 保存文件"""
    task_title = task_info['title']
    print(f"\n  [3.5] 处理作业: {task_title}")
    
    # 使用 Playwright locator 找到对应行并点击"进入任务"
    # 先找到包含任务标题的行（支持分页自动翻页查找）
    detail_page = None
    try:
        max_search_pages = 10
        current_search_page = 1
        row_locator = None
        
        while current_search_page <= max_search_pages:
            # 策略1: 通过行内文本定位
            row_locator = page.locator(f'table tbody tr:has-text("{task_title}")')
            if row_locator.count() == 0:
                # 策略2: 尝试更宽松的选择器
                row_locator = page.locator(f'tr:has-text("{task_title}")')
            
            if row_locator.count() > 0:
                break  # 找到了
            
            # 当前页没找到，尝试翻页
            has_next = page.evaluate(r"""() => {
                const next = document.querySelector('.ant-pagination-next');
                if (next) return !next.classList.contains('ant-pagination-disabled') && !next.getAttribute('disabled');
                const btns = document.querySelectorAll('button, a, li');
                for (const b of btns) {
                    const text = b.textContent.trim();
                    if ((text === '下一页' || text === '>' || text === '›') && !b.disabled && !b.classList.contains('disabled')) {
                        return true;
                    }
                }
                return false;
            }""")
            
            if not has_next:
                break
            
            # 点击下一页
            page.evaluate(r"""() => {
                const next = document.querySelector('.ant-pagination-next');
                if (next && !next.classList.contains('ant-pagination-disabled')) { next.click(); return true; }
                const btns = document.querySelectorAll('button, a, li');
                for (const b of btns) {
                    const text = b.textContent.trim();
                    if (text === '下一页' || text === '>' || text === '›') { b.click(); return true; }
                }
                return false;
            }""")
            page.wait_for_timeout(2500)
            current_search_page += 1
        
        if not row_locator or row_locator.count() == 0:
            print(f"    ✗ 无法找到包含'{task_title}'的行，跳过")
            return False
        
        # 在该行内找到"进入任务"按钮
        enter_btn = row_locator.locator('text=进入任务')
        if enter_btn.count() == 0:
            print(f"    ✗ 无法找到'{task_title}'的进入任务按钮，跳过")
            return False
        
        # 监听新页面打开（在点击前开始监听）
        context = page.context
        with context.expect_page(timeout=5000) as new_page_info:
            enter_btn.first.click()
        
        detail_page = new_page_info.value
        print(f"    ✓ 新标签页已打开: {detail_page.url}")
        
    except PlaywrightTimeout:
        # 没有新页面打开，检查是否当前页跳转
        page.wait_for_timeout(2000)
        if "course_paper" in page.url:
            detail_page = page
            print(f"    ✓ 页面已跳转到详情页: {page.url}")
        else:
            print(f"    ✗ 未检测到详情页跳转")
            return False
    except Exception as e:
        print(f"    ✗ 点击失败: {e}")
        return False
    
    # 等待详情页加载
    detail_page.wait_for_timeout(3000)
    
    try:
        # 提取详情
        detail = extract_task_detail(detail_page)
        
        # 如果详情页有标题，用它覆盖列表页的标题（详情页更准确）
        if detail.get('title') and detail['title'] != task_title:
            print(f"    [标题修正] 列表页: '{task_title}' → 详情页: '{detail['title']}'")
            task_info['title'] = detail['title']
            task_title = detail['title']
        elif not detail.get('title'):
            # 如果详情页标题为空，回退到列表页标题
            detail['title'] = task_title
        
        # 下载附件
        attachments = detail.get('attachments', [])
        if attachments:
            att_dir = os.path.join(output_dir, sanitize_filename(detail['title']) + "_附件")
            os.makedirs(att_dir, exist_ok=True)
            print(f"    检测到 {len(attachments)} 个附件")
            for att in attachments:
                url = att.get('url', '')
                filename = att.get('filename', 'unknown')
                if url:
                    try:
                        response = detail_page.request.get(url)
                        if response.status == 200:
                            safe_name = re.sub(r'[<>:"/\\|?*]', '_', filename)
                            if not safe_name or safe_name == 'unknown':
                                safe_name = f"attachment_{attachments.index(att) + 1}"
                            att_path = os.path.join(att_dir, safe_name)
                            with open(att_path, "wb") as f:
                                f.write(response.body())
                            att['local_path'] = os.path.relpath(att_path, output_dir).replace("\\", "/")
                            print(f"      ✓ 已下载: {safe_name}")
                        else:
                            print(f"      ⚠ 下载失败 ({response.status}): {filename} — 请手动下载")
                    except Exception as e:
                        print(f"      ⚠ 下载异常 ({filename}): {e} — 请手动下载")
                else:
                    print(f"      ⚠ 无法自动下载附件: {filename} — 请手动点击作业页面下载")
        
        # 保存
        save_task_detail(task_info, detail, output_dir)
        return True
        
    except Exception as e:
        print(f"    ✗ 提取详情失败: {e}")
        return False
    
    finally:
        # 关闭详情页标签（如果是新开的），回到任务列表
        if detail_page != page:
            try:
                detail_page.close()
                print("    已关闭详情页标签")
            except Exception:
                pass
        
        # 确保回到任务列表页
        if page != detail_page:
            try:
                page.bring_to_front()
                page.wait_for_timeout(1000)
            except Exception:
                pass


def run_step3(page, course_id: str, target_task_name: str = None, output_dir: str = DEFAULT_OUTPUT_DIR):
    """执行完整的 Step 3 工作流"""
    print("=" * 60)
    print("开始执行 Step 3: 抓取课程作业详情")
    print("=" * 60)
    
    task_url = TASK_BASE_URL.format(course_id=course_id)
    print(f"[3.1] 导航到课程任务页: {task_url}")
    
    # 导航到任务页面
    page.goto(task_url, wait_until="networkidle")
    page.wait_for_timeout(3000)
    
    # 检查是否被重定向到登录页
    if "login" in page.url or "auth" in page.url:
        raise RuntimeError(
            f"登录态已过期或无效，页面被重定向到: {page.url}\n"
            f"请重新执行 Step 1 脚本更新登录态。"
        )
    
    print(f"  ✓ 成功进入任务页面: {page.url}")
    
    # 确保"仅关注待完成任务"未勾选（根据用户要求不要勾选）
    # 实际上默认不勾选，如果需要可以在这里加逻辑确保
    print("  [3.2] 确认未勾选'仅关注待完成任务'（默认不勾选）")
    
    # 提取作业列表
    tasks = extract_task_list(page)
    
    if not tasks:
        print("  [警告] 未找到任何作业任务，可能页面尚未完全加载或结构变更")
        return []
    
    # 筛选需要处理的作业
    target_tasks = filter_tasks(tasks, target_task_name)
    
    if not target_tasks:
        print("  没有需要处理的作业")
        return []
    
    # 修复：分页提取后回到第1页，避免任务在当前页找不到
    # 如果任务在第2页，process_single_task 会自行翻页查找
    print("  [3.3b] 回到第1页准备处理作业...")
    page.evaluate("""() => {
        // 尝试多种方式找第1页按钮
        const firstPage1 = document.querySelector('.ant-pagination-item-1');
        if (firstPage1) { firstPage1.click(); return true; }
        const items = document.querySelectorAll('.ant-pagination-item');
        for (const item of items) {
            if (item.textContent.trim() === '1') { item.click(); return true; }
            if (item.getAttribute('data-page') === '1') { item.click(); return true; }
        }
        return false;
    }""")
    page.wait_for_timeout(2500)
    
    print(f"\n[3.4] 开始逐个处理 {len(target_tasks)} 个作业...")
    
    processed = []
    for task_info in target_tasks:
        success = process_single_task(page, task_info, output_dir)
        if success:
            processed.append(task_info)
            
    print("\n" + "=" * 60)
    print(f"Step 3 执行完毕，成功处理 {len(processed)}/{len(target_tasks)} 个作业")
    print(f"输出目录: {output_dir}")
    print("=" * 60)
    
    return processed


def main():
    parser = argparse.ArgumentParser(description="小雅·师说 Step 3: 抓取课程作业详情")
    parser.add_argument("--course", "-c", required=True,
                        help="课程名称或 courseId（必填）")
    parser.add_argument("--task", "-t", default=None,
                        help="指定作业名称（可选，默认处理所有未完成作业）")
    parser.add_argument("--namespace", "-n", default=None,
                        help=f"命名空间（默认使用学号: {DEFAULT_NAMESPACE}）")
    parser.add_argument("--auth", "-a", default=None,
                        help=f"登录态文件路径（默认: namespaces/<namespace>/xiaoya_auth.json）")
    parser.add_argument("--course-map", "-m", default=None,
                        help=f"课程映射文件路径（默认: namespaces/<namespace>/course_map.json）")
    parser.add_argument("--output", "-o", default=None,
                        help=f"输出目录（默认: namespaces/<namespace>/tasks）")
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
    course_map_file = args.course_map or os.path.join(ns_dir, DEFAULT_COURSE_MAP)
    output_dir = args.output or os.path.join(ns_dir, DEFAULT_OUTPUT_DIR)
    
    print(f"命名空间: {namespace}")
    print(f"课程标识: {args.course}")
    print(f"指定作业: {args.task or '（所有未完成作业）'}")
    print(f"登录态文件: {auth_file}")
    print(f"课程映射: {course_map_file}")
    print(f"输出目录: {output_dir}")
    print(f"模式: {'有头' if args.headed else '无头'}")
    print()

    # 验证文件存在
    if not os.path.exists(auth_file):
        raise FileNotFoundError(f"登录态文件不存在: {auth_file}。请先执行 Step 1 脚本。")
    
    if not os.path.exists(course_map_file):
        raise FileNotFoundError(f"课程映射文件不存在: {course_map_file}。请先执行 Step 2 脚本。")
    
    # 解析课程ID
    course_map = load_course_map(course_map_file)
    course_id = resolve_course_id(args.course, course_map)
    course_name = course_map.get(course_id, {}).get("name", args.course)
    print(f"解析课程: {course_name} (ID: {course_id})")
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
            # 创建以课程名命名的子目录
            course_output_dir = os.path.join(output_dir, sanitize_filename(course_name))
            run_step3(page, course_id, args.task, course_output_dir)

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
            debug_path = "xiaoya_step3_error.png"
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
