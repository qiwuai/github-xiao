# -*- coding: utf-8 -*-
"""东方财富股吧爬虫 —— 交互式启动入口。

直接运行 `python main.py`，按提示选择采集类型并填写参数即可，不需要再改代码。

采集类型：
    1. 发帖信息（按页码）
    2. 评论信息（按日期范围）
    3. 评论续爬（按 _id 范围）
    4. 帖子完整数据（按日期范围：标题 / 正文 / 发帖时间 / 阅读数 / 评论数）

下面的采集函数也可被外部 import 直接调用。
"""
import re
import sys
import threading
from datetime import datetime

from crawler import PostCrawler
from crawler import CommentCrawler
from crawler import PostDetailCrawler


# ---------------------------------------------------------------------------
# 采集函数
# ---------------------------------------------------------------------------

def post_thread(stock_symbol, start_page, end_page):  # 按页码爬发帖信息
    post_crawler = PostCrawler(stock_symbol)
    post_crawler.crawl_post_info(start_page, end_page)


def comment_thread_date(stock_symbol, start_date, end_date):  # 按日期范围爬评论
    comment_crawler = CommentCrawler(stock_symbol)
    comment_crawler.find_by_date(start_date, end_date)
    comment_crawler.crawl_comment_info()


def comment_thread_id(stock_symbol, start_id, end_id):  # 按 _id 范围续爬评论
    comment_crawler = CommentCrawler(stock_symbol)
    comment_crawler.find_by_id(start_id, end_id)
    comment_crawler.crawl_comment_info()


def post_detail_thread(stock_symbol, start_date, end_date, with_content=True, min_interval=1.0):
    # 按日期区间爬帖子完整数据（标题、正文、发帖时间、阅读数、评论数）
    crawler = PostDetailCrawler(stock_symbol, min_interval=min_interval)
    crawler.crawl_by_date(start_date, end_date, with_content=with_content)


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


def ask_date(prompt):
    while True:
        raw = _input('{}（格式 2020-01-01）: '.format(prompt)).strip()
        try:
            # 必须规范化成 YYYY-MM-DD：库里的日期是零填充的，
            # 若把 2023-1-1 这种写法原样拿去比较，字符串顺序会错乱。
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


def ask_menu():
    print()
    print('=' * 60)
    print('                  东方财富股吧爬虫')
    print('=' * 60)
    print('  1. 爬发帖信息（按页码）')
    print('  2. 爬评论信息（按日期范围）')
    print('  3. 续爬评论（按 _id 范围）')
    print('  4. 爬帖子完整数据（按日期范围：标题/正文/发帖时间/阅读数/评论数）')
    print('  5. 登录（保存会话，可减少滑块验证）')
    print('  0. 退出')
    print('=' * 60)
    while True:
        raw = _input('请选择 [0-5]: ').strip()
        if raw in ('0', '1', '2', '3', '4', '5'):
            return int(raw)
        print('  只能输入 0-5')


# ---------------------------------------------------------------------------
# 任务执行
# ---------------------------------------------------------------------------

def run_tasks(tasks, multithread):
    """tasks 是 [(函数, 参数元组), ...]，只执行实际存在的任务。"""
    if multithread and len(tasks) > 1:
        threads = [threading.Thread(target=func, args=args) for func, args in tasks]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    else:
        for func, args in tasks:
            func(*args)


def confirm_and_run(summary, tasks, multithread):
    print()
    print('-' * 60)
    for line in summary:
        print('  ' + line)
    print('  线程：{}'.format('多线程（每个任务一个线程）' if multithread and len(tasks) > 1 else '单线程顺序执行'))
    print('-' * 60)
    if not ask_yes_no('确认开始'):
        print('已取消。')
        return
    print()
    run_tasks(tasks, multithread)
    print()
    print('全部任务已结束。')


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
    confirm_and_run(summary, tasks, multithread)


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
        '注意：该日期范围内的帖子必须已经采集过，否则会报 KeyError: post_url',
    ]
    tasks = [(comment_thread_date, (code, start_date, end_date)) for code in codes]
    confirm_and_run(summary, tasks, multithread)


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
    confirm_and_run(summary, tasks, multithread)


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
    interval = ask('请求间隔秒数（全局下限，建议 1.0~2.0）', default='1.0')
    multithread = ask_yes_no('多线程（每只股票一个浏览器，比较吃内存，默认否）', default_yes=False)
    summary = [
        '模式：{}'.format('列表 + 正文' if with_content else '仅列表（不含正文）'),
        '股票：{}'.format(', '.join(codes)),
        '日期：{} ~ {}'.format(start_date, end_date),
        '方式：浏览器，间隔 {} 秒，起始页二分自动定位'.format(interval),
        '说明：1 次请求取 80 条；中断后按时间覆盖续采，不重复也不漏',
    ]
    if with_content:
        summary.append('注意：每帖约 1.5~3 秒，四年上百万帖不现实，建议按年分批')
    summary.append('登录：自动复用配置目录里的登录状态（菜单 5 可更新）')
    if multithread and len(codes) > 1:
        summary.append('警告：多线程会争用同一个浏览器配置目录，登录态可能失效')
    tasks = [(post_detail_thread, (code, start_date, end_date, with_content,
                                   float(interval))) for code in codes]
    confirm_and_run(summary, tasks, multithread)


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
    choice = ask_menu()
    if choice == 0:
        print('已退出。')
        return
    if choice == 5:
        login_flow()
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
        print('\n已中断。')
        sys.exit(130)
