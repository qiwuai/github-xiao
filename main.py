# -*- coding: utf-8 -*-
"""东方财富股吧爬虫 —— 交互式启动入口（支持上次设置自动记忆与中断一键续跑）。

用法：
    python main.py            # 交互式菜单（若上次中途中断，直接按回车即可一键续跑）
    python main.py --resume   # 零交互，直接按上次保存的设置一键启动（简写 -r）

采集类型：
    1. 发帖信息（按页码）
    2. 评论信息（按日期范围）
    3. 评论续爬（按 _id 范围）
    4. 帖子完整数据（按日期范围：标题 / 正文 / 发帖时间 / 阅读数 / 评论数）
    5. 登录（保存会话，可减少滑块验证）
    6. 一键继续 / 重跑上次任务

下面的采集函数也可被外部 import 直接调用。
"""
from datetime import datetime
import json
import os
import re
import sys
import threading
from typing import Optional

from crawler import CommentCrawler, PostCrawler, PostDetailCrawler

LAST_TASK_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.last_task.json')


# ---------------------------------------------------------------------------
# 采集函数
# ---------------------------------------------------------------------------

def post_thread(stock_symbol, start_page, end_page):  # 按页码爬发帖信息
    post_crawler = PostCrawler(stock_symbol)
    post_crawler.crawl_post_info(start_page, end_page)
    return True


def comment_thread_date(stock_symbol, start_date, end_date):  # 按日期范围爬评论
    comment_crawler = CommentCrawler(stock_symbol)
    comment_crawler.find_by_date(start_date, end_date)
    comment_crawler.crawl_comment_info()
    return True


def comment_thread_id(stock_symbol, start_id, end_id):  # 按 _id 范围续爬评论
    comment_crawler = CommentCrawler(stock_symbol)
    comment_crawler.find_by_id(start_id, end_id)
    comment_crawler.crawl_comment_info()
    return True


def post_detail_thread(stock_symbol, start_date, end_date, with_content=True, min_interval=1.0):
    # 按日期区间爬帖子完整数据（标题、正文、发帖时间、阅读数、评论数）
    crawler = PostDetailCrawler(stock_symbol, min_interval=min_interval)
    return crawler.crawl_by_date(start_date, end_date, with_content=with_content)


# ---------------------------------------------------------------------------
# 上次任务设置持久化（.last_task.json）
# ---------------------------------------------------------------------------

def load_last_task() -> Optional[dict]:
    if not os.path.exists(LAST_TASK_FILE):
        return None
    try:
        with open(LAST_TASK_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
        if isinstance(data, dict) and data.get('task_type') and data.get('codes'):
            return data
    except Exception:
        pass
    return None


def save_last_task(record: dict) -> None:
    payload = dict(record)
    payload['updated_at'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    try:
        with open(LAST_TASK_FILE, 'w', encoding='utf-8') as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
    except OSError as exc:
        print(f'  警告：保存上次任务配置失败：{exc}')


def update_last_task_status(status: str) -> None:
    record = load_last_task()
    if record:
        record['status'] = status
        save_last_task(record)


def format_last_task_brief(record: dict) -> str:
    task_type = record.get('task_type')
    codes = ', '.join(record.get('codes') or [])
    params = record.get('params') or {}
    status = record.get('status') or 'interrupted'
    status_label = '已完成' if status == 'completed' else '未完成/已中断'

    if task_type == 'post_pages':
        detail = f"发帖按页 | 第 {params.get('start_page')}~{params.get('end_page')} 页"
    elif task_type == 'comment_dates':
        detail = f"评论按日期 | {params.get('start_date')} ~ {params.get('end_date')}"
    elif task_type == 'comment_ids':
        detail = f"评论按_id | {params.get('start_id')} ~ {params.get('end_id')}"
    elif task_type == 'post_details':
        mode_str = '列表+正文' if params.get('with_content') else '仅列表'
        detail = (
            f"帖子({mode_str}) | {params.get('start_date')} ~ {params.get('end_date')} "
            f"| 间隔 {params.get('interval')}s"
        )
    else:
        detail = str(task_type)

    return f'{detail} | 股票: {codes} [{status_label}]'


def build_tasks_from_record(record: dict):
    """把保存的任务记录还原为 (summary, tasks, multithread)。"""
    task_type = record['task_type']
    codes = record['codes']
    params = record.get('params') or {}
    multithread = bool(record.get('multithread', False))
    summary = list(record.get('summary') or [])

    if task_type == 'post_pages':
        sp, ep = int(params['start_page']), int(params['end_page'])
        tasks = [(post_thread, (c, sp, ep)) for c in codes]
    elif task_type == 'comment_dates':
        sd, ed = params['start_date'], params['end_date']
        tasks = [(comment_thread_date, (c, sd, ed)) for c in codes]
    elif task_type == 'comment_ids':
        sid, eid = int(params['start_id']), int(params['end_id'])
        tasks = [(comment_thread_id, (c, sid, eid)) for c in codes]
    elif task_type == 'post_details':
        sd, ed = params['start_date'], params['end_date']
        wc = bool(params.get('with_content', False))
        iv = float(params.get('interval', 1.0))
        tasks = [(post_detail_thread, (c, sd, ed, wc, iv)) for c in codes]
    else:
        raise ValueError(f'未知的任务类型: {task_type}')

    return summary, tasks, multithread


# ---------------------------------------------------------------------------
# 输入辅助
# ---------------------------------------------------------------------------

STOCK_CODE_PATTERN = re.compile(r'^(\d{6}|[a-zA-Z]{2,6}\d{6})$')


def _input(prompt):
    try:
        return input(prompt)
    except EOFError:
        raise KeyboardInterrupt


def ask(prompt, default=None):
    suffix = ' [默认 {}]'.format(default) if default is not None else ''
    while True:
        raw = _input('{}{}: '.format(prompt, suffix)).strip()
        if raw:
            return raw
        if default is not None:
            return default
        print('  不能为空，请重新输入')


def ask_int(prompt, default=None, minimum=None):
    while True:
        raw = ask(prompt, default)
        try:
            value = int(raw)
        except ValueError:
            print('  请输入整数')
            continue
        if minimum is not None and value < minimum:
            print('  不能小于 {}'.format(minimum))
            continue
        return value


def ask_float(prompt, default=None, minimum=None):
    while True:
        raw = ask(prompt, default)
        try:
            value = float(raw)
        except ValueError:
            print('  请输入数字（例如 1.0）')
            continue
        if minimum is not None and value < minimum:
            print('  不能小于 {}'.format(minimum))
            continue
        return value


def ask_date(prompt):
    while True:
        raw = _input('{}（格式 2020-01-01）: '.format(prompt)).strip()
        try:
            return datetime.strptime(raw, '%Y-%m-%d').strftime('%Y-%m-%d')
        except ValueError:
            print('  日期格式不对，应为 YYYY-MM-DD，例如 2020-01-01')


def ask_yes_no(prompt, default_yes=True):
    hint = '[Y/n]' if default_yes else '[y/N]'
    raw = _input('{} {}: '.format(prompt, hint)).strip().lower()
    if not raw:
        return default_yes
    return raw in ('y', 'yes', '是')


def ask_choice(prompt, options, default_key):
    """options 是 [(key, label), ...]。"""
    for key, label in options:
        print('    {}. {}'.format(key, label))
    keys = [key for key, _ in options]
    while True:
        raw = _input('{} [默认 {}]: '.format(prompt, default_key)).strip()
        if not raw:
            return default_key
        if raw in keys:
            return raw
        print('  只能输入 {}'.format('/'.join(keys)))


def ask_stock_codes():
    print('  提示：普通股票填 6 位代码（如 000333）；指数吧需带前缀，')
    print('        上证指数吧 = zssh000001，深证成指吧 = zssz399001')
    while True:
        raw = _input('股票/吧代码（多个用逗号分隔，如 zssh000001,000333）: ').strip()
        codes = [c.strip() for c in raw.replace('，', ',').split(',') if c.strip()]
        if codes and all(STOCK_CODE_PATTERN.match(c) for c in codes):
            return codes
        print('  代码格式不对：应为 6 位数字，或字母前缀 + 6 位数字')


def ask_menu(last_task: Optional[dict] = None) -> int:
    has_last = last_task is not None
    unfinished = has_last and last_task.get('status') != 'completed'

    print()
    print('=' * 68)
    print('                      东方财富股吧爬虫')
    print('=' * 68)
    if has_last:
        print('  上次记录: {}'.format(format_last_task_brief(last_task)))
        print('-' * 68)
    print('  1. 爬发帖信息（按页码）')
    print('  2. 爬评论信息（按日期范围）')
    print('  3. 续爬评论（按 _id 范围）')
    print('  4. 爬帖子完整数据（按日期范围：标题/正文/发帖时间/阅读数/评论数）')
    print('  5. 登录（保存会话，可减少滑块验证）')
    if has_last:
        print('  6. 一键继续 / 重跑上次任务（免填参数，输入 6 或 r）')
    print('  0. 退出')
    print('=' * 68)

    valid_nums = ('0', '1', '2', '3', '4', '5', '6') if has_last else ('0', '1', '2', '3', '4', '5')
    prompt = (
        '请选择 [0-6，直接按回车一键继续上次任务]: '
        if unfinished
        else ('请选择 [0-6]: ' if has_last else '请选择 [0-5]: ')
    )

    while True:
        raw = _input(prompt).strip().lower()
        if not raw and unfinished:
            return 6
        if has_last and raw == 'r':
            return 6
        if raw in valid_nums:
            return int(raw)
        print('  只能输入 {}'.format('0-6（或 r）' if has_last else '0-5'))


# ---------------------------------------------------------------------------
# 任务执行
# ---------------------------------------------------------------------------

def run_tasks(tasks, multithread) -> bool:
    """tasks 是 [(函数, 参数元组), ...]，全部完整结束返回 True，有中途暂停返回 False。"""
    results = [True] * len(tasks)

    def _worker(idx, func, args):
        res = func(*args)
        if res is False:
            results[idx] = False

    if multithread and len(tasks) > 1:
        threads = [
            threading.Thread(target=_worker, args=(i, func, args))
            for i, (func, args) in enumerate(tasks)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    else:
        for i, (func, args) in enumerate(tasks):
            _worker(i, func, args)

    return all(results)


def execute_with_tracking(record: dict, tasks, multithread: bool) -> None:
    """保存本次任务配置并执行，自动根据退出路径标记 completed / interrupted。"""
    record = dict(record)
    record['status'] = 'running'
    save_last_task(record)

    print()
    try:
        all_done = run_tasks(tasks, multithread)
    except KeyboardInterrupt:
        update_last_task_status('interrupted')
        raise
    except Exception:
        update_last_task_status('interrupted')
        raise

    update_last_task_status('completed' if all_done else 'interrupted')
    print()
    if all_done:
        print('全部任务已结束。')
    else:
        print('任务已暂停并保存进度（下次运行直接按回车或选 6 即可一键继续）。')


def confirm_and_run(summary, tasks, multithread, task_record: dict):
    print()
    print('-' * 60)
    for line in summary:
        print('  ' + line)
    print('  线程：{}'.format('多线程（每个任务一个线程）' if multithread and len(tasks) > 1 else '单线程顺序执行'))
    print('-' * 60)
    if not ask_yes_no('确认开始'):
        print('已取消。')
        return
    execute_with_tracking(task_record, tasks, multithread)


def resume_last_task(last_task: Optional[dict] = None) -> None:
    record = last_task or load_last_task()
    if not record:
        print('没有找到上次任务记录（.last_task.json），请先通过菜单选择一次任务。')
        return
    summary, tasks, multithread = build_tasks_from_record(record)
    print()
    print('-' * 60)
    print('  >>> 一键加载上次爬取设置 <<<')
    for line in summary:
        print('  ' + line)
    print('  线程：{}'.format('多线程（每个任务一个线程）' if multithread and len(tasks) > 1 else '单线程顺序执行'))
    print('-' * 60)
    execute_with_tracking(record, tasks, multithread)


# ---------------------------------------------------------------------------
# 各类任务参数收集
# ---------------------------------------------------------------------------

def build_post_pages(codes):
    start_page = ask_int('起始页', default=1, minimum=1)
    while True:
        end_page = ask_int('结束页', default=10, minimum=1)
        if end_page >= start_page:
            break
        print('  结束页不能小于起始页（{}）'.format(start_page))
    multithread = ask_yes_no('多线程（每只股票一个线程）')
    summary = [
        '模式：发帖信息（按页码）',
        '股票：{}'.format(', '.join(codes)),
        '页码：第 {} 页 ~ 第 {} 页'.format(start_page, end_page),
    ]
    tasks = [(post_thread, (code, start_page, end_page)) for code in codes]
    record = {
        'task_type': 'post_pages',
        'codes': codes,
        'params': {'start_page': start_page, 'end_page': end_page},
        'multithread': multithread,
        'summary': summary,
    }
    confirm_and_run(summary, tasks, multithread, record)


def build_comment_dates(codes):
    start_date = ask_date('起始日期')
    while True:
        end_date = ask_date('结束日期')
        if end_date >= start_date:
            break
        print('  结束日期不能早于起始日期')
    multithread = ask_yes_no('多线程（每只股票一个线程）')
    summary = [
        '模式：评论信息（按日期范围）',
        '股票：{}'.format(', '.join(codes)),
        '日期：{} ~ {}'.format(start_date, end_date),
        '注意：请确保该日期范围内的帖子列表已采集入库（未找到匹配帖子会自动提示并跳过）',
    ]
    tasks = [(comment_thread_date, (code, start_date, end_date)) for code in codes]
    record = {
        'task_type': 'comment_dates',
        'codes': codes,
        'params': {'start_date': start_date, 'end_date': end_date},
        'multithread': multithread,
        'summary': summary,
    }
    confirm_and_run(summary, tasks, multithread, record)


def build_comment_ids(codes):
    start_id = ask_int('起始 _id', minimum=1)
    while True:
        end_id = ask_int('结束 _id', minimum=1)
        if end_id >= start_id:
            break
        print('  结束 _id 不能小于起始 _id')
    multithread = ask_yes_no('多线程（每只股票一个线程）')
    summary = [
        '模式：评论续爬（按 _id 范围）',
        '股票：{}'.format(', '.join(codes)),
        '_id 范围：{} ~ {}'.format(start_id, end_id),
    ]
    tasks = [(comment_thread_id, (code, start_id, end_id)) for code in codes]
    record = {
        'task_type': 'comment_ids',
        'codes': codes,
        'params': {'start_id': start_id, 'end_id': end_id},
        'multithread': multithread,
        'summary': summary,
    }
    confirm_and_run(summary, tasks, multithread, record)


def build_post_details(codes):
    start_date = ask_date('起始日期')
    while True:
        end_date = ask_date('结束日期')
        if end_date >= start_date:
            break
        print('  结束日期不能早于起始日期')
    print('  抓取模式：')
    mode = ask_choice('请选择', [('1', '仅列表（标题/发帖时间/阅读数/评论数/作者，约 60 倍速）'),
                                 ('2', '列表 + 正文（逐帖打开详情页，慢）')], '1')
    with_content = (mode == '2')
    interval = ask_float('请求基准间隔秒数（自动带随机抖动，建议 1.0~2.0）', default='1.0', minimum=0.1)
    multithread = ask_yes_no('多线程（每只股票一个浏览器，比较吃内存，默认否）', default_yes=False)
    summary = [
        '模式：{}'.format('列表 + 正文' if with_content else '仅列表（不含正文）'),
        '股票：{}'.format(', '.join(codes)),
        '日期：{} ~ {}'.format(start_date, end_date),
        '方式：浏览器，基准间隔 {} 秒（含随机抖动），起始页二分自动定位'.format(interval),
        '说明：按已覆盖区间 + 数据库二分核验自动续采（漏爬空洞会自动检出补齐）',
    ]
    if with_content:
        summary.append('注意：每帖约 1.5~3 秒，跨多年大量帖子建议按年分批运行')
    summary.append('登录：自动复用配置目录里的登录状态（菜单 5 可更新）')
    if multithread and len(codes) > 1:
        summary.append('警告：同一登录配置目录只能给一个浏览器用，其余线程会退回无登录临时配置')
    tasks = [(post_detail_thread, (code, start_date, end_date, with_content,
                                   interval)) for code in codes]
    record = {
        'task_type': 'post_details',
        'codes': codes,
        'params': {
            'start_date': start_date,
            'end_date': end_date,
            'with_content': with_content,
            'interval': interval,
        },
        'multithread': multithread,
        'summary': summary,
    }
    confirm_and_run(summary, tasks, multithread, record)


def login_flow():
    """打开浏览器让你手动登录，登录状态保存在浏览器配置目录，之后采集自动复用。"""
    from driver_factory import create_driver, profile_dir

    path = profile_dir()
    print()
    print('即将打开浏览器，请按下面步骤操作：')
    print('  1. 在浏览器里点右上角「登录」，用手机号 + 短信验证码 + 滑块完成登录')
    print('  2. 看到自己的昵称或头像后，回到本窗口按回车')
    print('登录状态会保存到：{}'.format(path))
    print('提示：同目录不能同时被两个 Chrome 使用，登录时请先关掉其他采集窗口。')
    print()

    driver = None
    try:
        driver = create_driver()
        driver.get('https://guba.eastmoney.com/')
        _input('完成登录后按回车保存... ')
        cookies = driver.get_cookies()
        print('已保存 {} 个 cookie'.format(len(cookies)))
    except KeyboardInterrupt:
        print('\n已取消登录。')
    except Exception as e:
        print('登录窗口打开或保存失败：{}'.format(e))
    finally:
        if driver is not None:
            try:
                driver.quit()
            except Exception:
                pass
    print('之后的采集会自动复用这个登录状态；如果仍频繁出现滑块，请把请求间隔调大。')


def main():
    if len(sys.argv) > 1 and sys.argv[1] in ('-r', '--resume'):
        resume_last_task()
        return

    last_task = load_last_task()
    choice = ask_menu(last_task)
    if choice == 0:
        print('已退出。')
        return
    if choice == 5:
        login_flow()
        return
    if choice == 6:
        resume_last_task(last_task)
        return
    codes = ask_stock_codes()
    if choice == 1:
        build_post_pages(codes)
    elif choice == 2:
        build_comment_dates(codes)
    elif choice == 3:
        build_comment_ids(codes)
    else:
        build_post_details(codes)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        print('\n已中断（任务设置已记录，下次运行直接按回车或 `python main.py -r` 即可一键继续）。')
        sys.exit(130)
