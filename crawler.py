# -*- coding: utf-8 -*-
"""东方财富股吧核心采集模块：发帖列表（按页）、评论采集（按日期/_id）、完整帖子数据（按日期区间）。"""
from datetime import datetime
import logging
from logging.handlers import RotatingFileHandler
import os
import random
import re
import threading
import time
from typing import Dict, List, Optional, Tuple

from selenium.common.exceptions import (
    TimeoutException,
    UnexpectedAlertPresentException,
    WebDriverException,
)
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from driver_factory import create_driver
from guba_parser import (
    CommentParser,
    PostParser,
    extract_article_list,
    extract_post_article,
    html_to_text,
)
from mongodb import MongoAPI, shift_date

# 多线程下串行化终端人工介入提示，防止多个线程同时调用 input() 争抢标准输入
_SUPERVISE_LOCK = threading.Lock()
_LOGGING_INITIALIZED = False
_LOGGING_LOCK = threading.Lock()


def setup_logging() -> logging.Logger:
    """初始化控制台 + 滚动文件日志（UTF-8 编码，保存在项目 logs/crawler.log）。"""
    global _LOGGING_INITIALIZED
    root_logger = logging.getLogger('eastmoney_crawler')
    with _LOGGING_LOCK:
        if _LOGGING_INITIALIZED:
            return root_logger
        root_logger.setLevel(logging.INFO)
        root_logger.propagate = False

        console_fmt = logging.Formatter('[%(asctime)s] %(message)s', datefmt='%H:%M:%S')
        console_handler = logging.StreamHandler()
        console_handler.setLevel(logging.INFO)
        console_handler.setFormatter(console_fmt)
        root_logger.addHandler(console_handler)

        log_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'logs')
        try:
            os.makedirs(log_dir, exist_ok=True)
            file_fmt = logging.Formatter(
                '%(asctime)s [%(levelname)s] [%(threadName)s] %(message)s',
                datefmt='%Y-%m-%d %H:%M:%S',
            )
            file_handler = RotatingFileHandler(
                os.path.join(log_dir, 'crawler.log'),
                maxBytes=5 * 1024 * 1024,
                backupCount=5,
                encoding='utf-8',
            )
            file_handler.setLevel(logging.INFO)
            file_handler.setFormatter(file_fmt)
            root_logger.addHandler(file_handler)
        except OSError as exc:
            root_logger.warning('无法创建日志目录 %s，仅输出到控制台: %s', log_dir, exc)

        _LOGGING_INITIALIZED = True
    return root_logger


logger = setup_logging()


def _safe_create_driver(symbol: str, page_load_timeout: int = 45):
    """创建浏览器：若持久化 profile 目录被其他线程/窗口占用，自动回退到临时配置。"""
    try:
        driver = create_driver(persist_profile=True)
    except Exception as exc:
        logger.warning('%s: 登录配置目录被占用或无法启动（%s），改用临时浏览器配置', symbol, exc)
        driver = create_driver(persist_profile=False)
    driver.set_page_load_timeout(page_load_timeout)
    return driver


def _safe_quit_driver(driver) -> None:
    if driver is not None:
        try:
            driver.quit()
        except Exception:
            pass


def _parse_articles_from_payload(payload: dict, symbol: str) -> Tuple[List[dict], int, str]:
    """将 var article_list JSON 载荷转换为标准帖子文档列表、(total_pages, bar_name)。"""
    count = int(payload.get('count') or 0)
    total_pages = max(1, (count + 79) // 80) if count > 0 else 0
    bar_name = payload.get('bar_name') or ''
    posts: List[dict] = []

    for item in payload.get('re') or []:
        if item.get('post_top_status'):
            continue  # 剔除置顶帖（广告/公告）
        if not item.get('stockbar_code'):
            continue  # 剔除财富号等非本吧常规帖
        stamp = (item.get('post_publish_time') or '').strip()
        if len(stamp) < 19:
            continue
        try:
            post_id = int(item.get('post_id'))
        except (TypeError, ValueError):
            continue
        posts.append({
            '_id': post_id,
            'post_title': (item.get('post_title') or '').strip(),
            'post_date': stamp[:10],
            'post_time': stamp[11:19],
            'post_publish_time': stamp,
            'post_view': int(item.get('post_click_count') or 0),
            'comment_num': int(item.get('post_comment_count') or 0),
            'post_author': item.get('user_nickname') or '',
            'origin_bar': item.get('stockbar_code') or '',
            'post_url': f'https://guba.eastmoney.com/news,{symbol},{post_id}.html',
            'bar_name': bar_name,
        })
    return posts, total_pages, bar_name


class PostCrawler(object):
    """按页码区间采集帖子列表基本信息。

    优先解析页面内嵌的 `var article_list` JSON（一次提取 80 条，包含精确年份与数值型阅读量），
    若站点未内嵌则回退至 DOM 解析。具备单页最大重试上限与异常安全退出保护。
    """

    MAX_PAGE_RETRY = 3

    def __init__(self, stock_symbol: str, min_interval: float = 0.8):
        self.browser = None
        self.symbol = str(stock_symbol).strip().lower()
        self.min_interval = max(0.2, float(min_interval))
        self.start = 0.0

    def create_webdriver(self):
        self.browser = _safe_create_driver(self.symbol)

    def restart_webdriver(self):
        _safe_quit_driver(self.browser)
        self.browser = None
        time.sleep(1.0)
        self.create_webdriver()

    def _sleep_jitter(self):
        time.sleep(self.min_interval * random.uniform(0.85, 1.35))

    def get_page_num(self) -> int:
        url = f'https://guba.eastmoney.com/list,{self.symbol},f_1.html'
        self.browser.get(url)
        WebDriverWait(self.browser, 10, poll_frequency=0.5).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, '.listitem, ul.paging'))
        )
        payload = extract_article_list(self.browser.page_source or '')
        if payload and int(payload.get('count') or 0) > 0:
            return (int(payload['count']) + 79) // 80

        # DOM 兜底：从分页栏所有数字页码中取最大值，避免页数 < 7 时 li:nth-child(7) 报错
        spans = self.browser.find_elements(By.CSS_SELECTOR, 'ul.paging li a span, ul.paging li span')
        nums = [int(el.text.strip()) for el in spans if (el.text or '').strip().isdigit()]
        if nums:
            return max(nums)
        return 1

    def _parse_current_list_page(self, current_page: int, dom_parser: PostParser) -> List[dict]:
        html = self.browser.page_source or ''
        payload = extract_article_list(html)
        if payload and payload.get('rc') == 1:
            posts, _, _ = _parse_articles_from_payload(payload, self.symbol)
            now = datetime.now()
            for doc in posts:
                doc['content_status'] = 'skipped'
                doc['crawled_at'] = now
            return posts

        # DOM 兜底
        list_items = self.browser.find_elements(By.CSS_SELECTOR, '.listitem')
        if not list_items:
            raise RuntimeError('页面未找到帖子列表元素（可能被验证拦截或加载超时）')
        if current_page == 1 and len(list_items) > 1:
            list_items = list_items[1:]
        docs = []
        for li in list_items:
            dic = dom_parser.parse_post_info(li)
            if 'guba.eastmoney.com/news' in (dic.get('post_url') or ''):
                dic['content_status'] = 'skipped'
                docs.append(dic)
        return docs

    def crawl_post_info(self, page1: int, page2: int):
        if page1 < 1 or page2 < page1:
            raise ValueError(f'无效的页码范围: {page1} ~ {page2}')

        self.start = time.time()
        postdb = MongoAPI('post_info', f'post_{self.symbol}')
        postdb.ensure_post_indexes()
        dom_parser = PostParser()

        total_inserted = 0
        failed_pages: List[int] = []

        self.create_webdriver()
        try:
            try:
                max_page = self.get_page_num()
            except Exception as exc:
                logger.error('%s: 获取总页数失败（%s），任务终止', self.symbol, exc)
                return

            current_page = page1
            stop_page = min(page2, max_page)
            total_pages = stop_page - page1 + 1
            retry_count = 0

            while current_page <= stop_page:
                if current_page > page1 or retry_count > 0:
                    self._sleep_jitter()
                url = f'https://guba.eastmoney.com/list,{self.symbol},f_{current_page}.html'

                try:
                    if not (current_page == 1 and retry_count == 0 and self.symbol in (self.browser.current_url or '')):
                        self.browser.get(url)
                        WebDriverWait(self.browser, 10, poll_frequency=0.5).until(
                            EC.presence_of_element_located((By.CSS_SELECTOR, '.listitem'))
                        )
                    dic_list = self._parse_current_list_page(current_page, dom_parser)
                    inserted = postdb.insert_many(dic_list)
                    total_inserted += inserted
                    progress = (current_page - page1 + 1) * 100.0 / total_pages
                    logger.info(
                        '%s: 第 %d/%d 页采集完成（解析 %d 条，新增入库 %d 条），进度 %.2f%%',
                        self.symbol, current_page, stop_page, len(dic_list), inserted, progress,
                    )
                    current_page += 1
                    retry_count = 0

                except Exception as exc:
                    retry_count += 1
                    backoff = min(15.0, 2.0 ** retry_count)
                    logger.warning(
                        '%s: 第 %d 页抓取失败（第 %d/%d 次）: %s，等待 %.1fs 后重试',
                        self.symbol, current_page, retry_count, self.MAX_PAGE_RETRY, exc, backoff,
                    )
                    time.sleep(backoff)
                    if retry_count >= self.MAX_PAGE_RETRY:
                        logger.error('%s: 第 %d 页重试达上限，跳过该页', self.symbol, current_page)
                        failed_pages.append(current_page)
                        current_page += 1
                        retry_count = 0
                        if len(failed_pages) >= 5 and total_inserted == 0:
                            logger.error('%s: 连续多页失败且无任何数据入库，疑似被风控拦截，提前终止', self.symbol)
                            break
                    else:
                        self.restart_webdriver()
        finally:
            _safe_quit_driver(self.browser)
            self.browser = None

        time_cost = (time.time() - self.start) / 60.0
        row_count = postdb.count_documents()
        first_doc = postdb.find_first()
        last_doc = postdb.find_last()

        logger.info(
            '成功爬取 %s 股吧 %d 页（失败 %d 页），本次新增 %d 条，库内总计 %d 条，耗时 %.2f 分钟',
            self.symbol, (stop_page - page1 + 1) - len(failed_pages),
            len(failed_pages), total_inserted, row_count, time_cost,
        )
        if first_doc and last_doc:
            d1 = first_doc.get('post_date') or '-'
            d2 = last_doc.get('post_date') or '-'
            logger.info('库内帖子时间范围：%s ~ %s', min(d1, d2), max(d1, d2))
        if failed_pages:
            logger.warning('%s: 失败页清单: %s', self.symbol, failed_pages)


class CommentCrawler(object):
    """按日期范围或帖子 _id 范围采集一级与二级评论。"""

    MAX_POST_RETRY = 2
    RESTART_THRESHOLD = 5

    def __init__(self, stock_symbol: str, min_interval: float = 0.8):
        self.browser = None
        self.symbol = str(stock_symbol).strip().lower()
        self.min_interval = max(0.2, float(min_interval))
        self.start = 0.0
        self.posts: List[dict] = []
        self.current_num = 0

    def create_webdriver(self):
        self.browser = _safe_create_driver(self.symbol)

    def restart_webdriver(self):
        _safe_quit_driver(self.browser)
        self.browser = None
        time.sleep(1.0)
        self.create_webdriver()

    def _sleep_jitter(self):
        time.sleep(self.min_interval * random.uniform(0.85, 1.35))

    def find_by_date(self, start_date: str, end_date: str):
        """按发帖日期范围筛选 comment_num > 0 的待采帖子。"""
        postdb = MongoAPI('post_info', f'post_{self.symbol}')
        time_query = {
            'post_date': {'$gte': start_date, '$lte': end_date},
            'comment_num': {'$gt': 0},
        }
        cursor = postdb.find(time_query, {'_id': 1, 'post_url': 1}).sort('_id', 1)
        self.posts = [doc for doc in cursor if doc.get('post_url')]

    def find_by_id(self, start_id: int, end_id: int):
        """按帖子 _id 范围筛选 comment_num > 0 的待采帖子（用于断点续爬）。"""
        postdb = MongoAPI('post_info', f'post_{self.symbol}')
        id_query = {
            '_id': {'$gte': int(start_id), '$lte': int(end_id)},
            'comment_num': {'$gt': 0},
        }
        cursor = postdb.find(id_query, {'_id': 1, 'post_url': 1}).sort('_id', 1)
        self.posts = [doc for doc in cursor if doc.get('post_url')]

    def _fetch_post_comments(self, url: str, post_id: int, parser: CommentParser) -> List[dict]:
        """打开单个帖子详情页并解析全部评论；导航失败则直接抛异常，绝不读取旧页面 DOM。"""
        self.browser.get(url)
        try:
            WebDriverWait(self.browser, 4.0, poll_frequency=0.25).until(
                EC.presence_of_element_located((
                    By.CSS_SELECTOR,
                    'div.reply_item.cl, div.allReplyList, div.no_reply, div.reply_none'
                ))
            )
        except TimeoutException:
            # 首次未渲染出评论容器时刷新重试一次；若刷新本身失败则向上抛出，不读残留 DOM
            self.browser.refresh()
            try:
                WebDriverWait(self.browser, 4.0, poll_frequency=0.25).until(
                    EC.presence_of_element_located((
                        By.CSS_SELECTOR,
                        'div.reply_item.cl, div.allReplyList'
                    ))
                )
            except TimeoutException:
                return []

        reply_items = self.browser.find_elements(
            By.CSS_SELECTOR,
            'div.allReplyList > div.replylist_content > div.reply_item.cl'
        )
        dic_list: List[dict] = []
        seq_index = 0
        for item in reply_items:
            seq_index += 1
            dic = parser.parse_comment_info(item, post_id, sub_bool=False, seq_index=seq_index)
            if dic.get('comment_content'):
                dic_list.append(dic)

            if parser.judge_sub_comment(item):
                sub_reply_items = item.find_elements(By.CSS_SELECTOR, 'li.reply_item_l2')
                for subitem in sub_reply_items:
                    seq_index += 1
                    sub_dic = parser.parse_comment_info(
                        subitem, post_id, sub_bool=True, seq_index=seq_index
                    )
                    if sub_dic.get('comment_content'):
                        dic_list.append(sub_dic)
        return dic_list

    def crawl_comment_info(self):
        if not self.posts:
            logger.warning(
                '%s: 未在 post_%s 中找到符合条件且有评论的帖子，请确认已先采集对应范围的帖子列表',
                self.symbol, self.symbol,
            )
            return

        self.start = time.time()
        self.current_num = 0
        total_num = len(self.posts)
        first_id, last_id = self.posts[0]['_id'], self.posts[-1]['_id']

        parser = CommentParser()
        commentdb = MongoAPI('comment_info', f'comment_{self.symbol}')
        commentdb.ensure_comment_indexes()

        total_inserted = 0
        failed_posts: List[int] = []
        consecutive_failures = 0

        self.create_webdriver()
        try:
            for post in self.posts:
                post_id = post['_id']
                url = post['post_url']
                self._sleep_jitter()

                success = False
                for attempt in range(1, self.MAX_POST_RETRY + 1):
                    try:
                        dic_list = self._fetch_post_comments(url, post_id, parser)
                        inserted = commentdb.insert_many(dic_list)
                        total_inserted += inserted
                        consecutive_failures = 0
                        success = True
                        break
                    except (WebDriverException, Exception) as exc:
                        logger.warning(
                            '%s: 帖子 _id=%s 评论抓取异常（第 %d/%d 次）: %s (%s)',
                            self.symbol, post_id, attempt, self.MAX_POST_RETRY, exc, url,
                        )
                        if attempt < self.MAX_POST_RETRY:
                            time.sleep(1.5 * attempt)

                self.current_num += 1
                if success:
                    logger.info(
                        '%s: 已处理 %d/%d 帖评论（进度 %.2f%%，累计新增 %d 条）',
                        self.symbol, self.current_num, total_num,
                        self.current_num * 100.0 / total_num, total_inserted,
                    )
                else:
                    failed_posts.append(post_id)
                    consecutive_failures += 1
                    logger.error(
                        '%s: 跳过失败帖 _id=%s（本次应爬 _id 范围 %s ~ %s）',
                        self.symbol, post_id, first_id, last_id,
                    )
                    if consecutive_failures >= self.RESTART_THRESHOLD:
                        logger.warning('%s: 连续失败 %d 帖，正在重启浏览器会话…', self.symbol, consecutive_failures)
                        self.restart_webdriver()
                        consecutive_failures = 0
        finally:
            _safe_quit_driver(self.browser)
            self.browser = None

        time_cost = (time.time() - self.start) / 60.0
        row_count = commentdb.count_documents()
        logger.info(
            '成功处理 %s 股吧 %d/%d 帖评论（失败 %d 帖），本次新增 %d 条，库内总计 %d 条，耗时 %.2f 分钟',
            self.symbol, total_num - len(failed_posts), total_num,
            len(failed_posts), total_inserted, row_count, time_cost,
        )
        if failed_posts:
            logger.warning('%s: 失败帖子 _id 清单（共 %d 个）: %s', self.symbol, len(failed_posts), failed_posts[:30])


class NoData(Exception):
    """页面拿不到需要的数据（可能被拦截、没渲染完，或需要人工验证）。"""


class StopCrawl(Exception):
    """需要人工介入或用户选择停止，暂停本次采集（已入库的数据和覆盖进度都保留）。"""


class PostDetailCrawler(object):
    """按发帖日期区间采集帖子完整数据：标题、正文、发帖时间、阅读数、评论数、作者。

    工作方式：
      * 使用真实 Chrome 浏览器（自动复用持久化配置目录中的登录态）访问列表页与详情页；
      * 列表页直接解析内嵌 `var article_list` JSON，1 次请求提取 80 条完整元数据；
      * 起始页通过倍增 + 二分查找自动定位，无需手工测算页号；
      * 详情页直接解析内嵌 `var post_article` JSON 提取正文并转为纯文本；
      * 若遇到滑块或验证拦截，自动暂停并加锁提示人工在浏览器窗口完成验证后继续；
      * 采集进度以"已覆盖时间闭区间列表"持久化在 `_crawl_progress` 集合中：
        - 先爬旧年份再爬新年份不会误跳过；
        - 先跑"仅列表"后跑"列表 + 正文"会自动补抓并回填缺失的正文。
    """

    def __init__(self, stock_code: str, min_interval: float = 1.0):
        self.symbol = str(stock_code).strip().lower()
        self.browser = None
        self.start = 0.0
        self.min_interval = max(0.05, float(min_interval))
        self._lock = threading.Lock()
        self._next_at = 0.0
        self.cooldown_until = 0.0
        self.cooldown_seconds = 0
        self.stats = {'inserted': 0, 'backfilled': 0, 'detail_ok': 0}

    # ------------------------------------------------------------------
    # 浏览器管理
    # ------------------------------------------------------------------
    def create_webdriver(self):
        self.browser = _safe_create_driver(self.symbol, page_load_timeout=60)

    def restart_webdriver(self):
        _safe_quit_driver(self.browser)
        self.browser = None
        time.sleep(1.0)
        self.create_webdriver()

    def ensure_browser(self):
        if self.browser is None:
            self.create_webdriver()
        return self.browser

    def browser_get(self, url: str, wait_css: Optional[str] = None) -> str:
        """打开页面并返回源码；打不开或读不到内容时抛 NoData。"""
        self._throttle()
        browser = self.ensure_browser()
        try:
            browser.get(url)
            if wait_css:
                WebDriverWait(browser, 10, poll_frequency=0.5).until(
                    EC.presence_of_element_located((By.CSS_SELECTOR, wait_css))
                )
            return browser.page_source or ''
        except UnexpectedAlertPresentException:
            raise NoData('页面有弹窗，读不到内容')
        except Exception as exc:
            detail = getattr(exc, 'msg', None) or str(exc) or repr(exc)
            raise NoData('页面打开失败：{}'.format(str(detail).splitlines()[0]))

    def read_current_page(self) -> str:
        """只读当前页面，不重新导航，避免把正在处理的验证状态冲掉。"""
        try:
            return self.ensure_browser().page_source or ''
        except Exception:
            raise NoData('读不到当前页面（可能仍有弹窗）')

    # ------------------------------------------------------------------
    # 人工介入监督与页面抓取
    # ------------------------------------------------------------------
    @staticmethod
    def _ask_supervise_choice() -> str:
        print('  [1] 继续等（处理完回到这里再按回车）')
        print('  [2] 重启浏览器并重新打开这一页')
        print('  [3] 结束本次运行（进度已保存，下次可续）')
        while True:
            try:
                raw = input('请选择 [1-3]: ').strip()
            except EOFError:
                return '3'
            if raw in ('1', '2', '3'):
                return raw
            print('  只能输入 1 / 2 / 3')

    @staticmethod
    def _wait_enter() -> None:
        try:
            input('  处理完成后按回车继续… ')
        except EOFError:
            raise StopCrawl('stdin 不可用，无法人工介入')

    def fetch_with_supervision(self, url: str, parse, wait_css: Optional[str] = None):
        """取数据；没有数据就暂停等待人工处理验证，支持多线程下安全串行交互。"""
        while True:
            try:
                return parse(self.browser_get(url, wait_css))
            except StopCrawl:
                raise
            except Exception as exc:
                reason = str(exc).splitlines()[0] if str(exc) else type(exc).__name__

            # 先等 3 秒再读一次，排除页面尚未渲染完导致的误判
            time.sleep(3)
            try:
                return parse(self.read_current_page())
            except StopCrawl:
                raise
            except Exception:
                pass

            # 仍然无数据：加全局交互锁，串行交由人工处理
            restart_needed = False
            with _SUPERVISE_LOCK:
                while True:
                    print()
                    print('=' * 62)
                    print('{}: 没有取到数据（{}）'.format(self.symbol, reason))
                    print('  可能被验证拦截或页面没加载出来，请在浏览器窗口处理')
                    print('  处理完回到这里按回车；仍无效会问你是否重启浏览器')
                    print('  目标页面: {}'.format(url))
                    print('=' * 62)
                    self._wait_enter()

                    try:
                        return parse(self.read_current_page())
                    except StopCrawl:
                        raise
                    except Exception as exc:
                        reason = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
                        print('  仍然没有数据（{}）'.format(reason))

                    choice = self._ask_supervise_choice()
                    if choice == '3':
                        return None
                    if choice == '2':
                        restart_needed = True
                        break

            if restart_needed:
                logger.info('%s: 正在重启浏览器…', self.symbol)
                try:
                    self.restart_webdriver()
                except Exception as exc:
                    logger.error('%s: 重启浏览器失败：%s', self.symbol, exc)

    # ------------------------------------------------------------------
    # 列表页与二分定位
    # ------------------------------------------------------------------
    def load_list_page(self, page: int) -> dict:
        list_url = f'https://guba.eastmoney.com/list,{self.symbol},f_{page}.html'
        listing = self.fetch_with_supervision(
            list_url, lambda html: self.parse_list_page(html, page), '.listitem'
        )
        if listing is None:
            raise StopCrawl(f'第 {page} 页按你的选择结束')
        return listing

    def parse_list_page(self, page_html: str, page: int) -> dict:
        payload = extract_article_list(page_html)
        if not payload:
            if '页面不存在' in page_html or '找不到' in page_html:
                raise StopCrawl(f'页面不存在，请检查吧代码：{self.symbol}')
            raise RuntimeError('页面里没有 article_list（可能被风控或页面改版）')
        if payload.get('rc') != 1 or payload.get('error_code'):
            raise RuntimeError('站点返回错误：{}'.format(
                payload.get('me') or payload.get('error_code')
            ))
        bar_code = str(payload.get('bar_code') or '').lower()
        if bar_code and bar_code != self.symbol:
            raise StopCrawl(
                f'吧代码不符：页面返回 {bar_code}，你填的是 {self.symbol}。请检查拼写'
                '（上证指数吧 = zssh000001，深证成指吧 = zssz399001，普通股票为 6 位数字）'
            )
        count = int(payload.get('count') or 0)
        if count <= 0:
            raise RuntimeError(f'站点总帖数异常：{count}')

        posts, total_pages, bar_name = _parse_articles_from_payload(payload, self.symbol)
        listing = {
            'posts': [],
            'total_pages': total_pages,
            'bar_name': bar_name,
            'count': count,
            'oldest': None,
            'newest': None,
        }
        if page > total_pages:
            return listing

        # 关键修复：oldest / newest 必须仅从剔除置顶帖与非本吧帖后的有效 posts 中计算！
        # 否则第 1 页常年挂着的 2010 年置顶老帖会把第 1 页的 oldest 污染成 2010 年，导致整段漏爬。
        stamps = [p['post_publish_time'] for p in posts]
        if stamps != sorted(stamps, reverse=True):
            raise RuntimeError('本页帖子未按发帖时间倒序，页面可能异常')
        listing['posts'] = posts
        listing['oldest'] = stamps[-1] if stamps else None
        listing['newest'] = stamps[0] if stamps else None
        return listing

    def probe_page(self, page: int, tries: int = 2) -> Optional[dict]:
        for attempt in range(tries):
            listing = self.load_list_page(page)
            if listing and listing.get('oldest'):
                return listing
            if attempt + 1 < tries:
                time.sleep(2)
        return None

    def find_start_page(self, end_date: str) -> Optional[Tuple[int, dict]]:
        """倍增 + 二分查找起始页：返回第一个"最早帖日期 <= end_date"的页号及内容（含双页核验）。"""
        listing = self.probe_page(1)
        if not listing:
            return None
        total_pages = listing['total_pages']
        if listing['oldest'][:10] <= end_date:
            # 双重核验：若第 1 页就声称早于 end_date，且总页数 > 1，额外核验第 2 页防止首页异常老帖误导
            if total_pages > 1 and listing['newest'][:10] > end_date:
                second = self.probe_page(2)
                if second and second['oldest'][:10] > end_date:
                    logger.warning(
                        '%s: 第 1 页出现异常旧时间戳 (%s)，但第 2 页最早为 %s，忽略第 1 页异常继续二分定位',
                        self.symbol, listing['oldest'], second['oldest'],
                    )
                    low, page, listing = 1, 2, second
                else:
                    return 1, listing
            else:
                return 1, listing
        else:
            low, page = 0, 1

        while listing['oldest'][:10] > end_date and page < total_pages:
            low, page = page, min(page * 2, total_pages)
            listing = self.probe_page(page)
            if not listing:
                return None

        high = page
        while high - low > 1:
            mid = (low + high) // 2
            probe = self.probe_page(mid)
            if not probe:
                return None
            if probe['oldest'][:10] > end_date:
                low = mid
            else:
                high, listing = mid, probe
        return high, listing

    # ------------------------------------------------------------------
    # 速率控制与详情页正文获取
    # ------------------------------------------------------------------
    def _throttle(self) -> None:
        """全局限速：带随机抖动避免机械固定频率，并遵守冷却时间。"""
        with self._lock:
            now = time.time()
            wait = max(self.cooldown_until, self._next_at) - now
            if wait > 0:
                time.sleep(wait)
                now = time.time()
            jittered = self.min_interval * random.uniform(0.85, 1.35)
            self._next_at = now + jittered

    def _enter_cooldown(self) -> None:
        with self._lock:
            if time.time() < self.cooldown_until:
                return
            self.cooldown_seconds = min(self.cooldown_seconds * 2 if self.cooldown_seconds else 60, 600)
            self.cooldown_until = time.time() + self.cooldown_seconds
        logger.warning('%s: 连续失败触发限流保护，冷却暂停 %d 秒', self.symbol, self.cooldown_seconds)

    def fetch_content(self, post_id: int) -> dict:
        url = f'https://guba.eastmoney.com/news,{self.symbol},{post_id}.html'
        article = self.fetch_with_supervision(url, extract_post_article)
        if article is None:
            raise StopCrawl(f'第 {post_id} 帖按你的选择结束')
        self.stats['detail_ok'] += 1
        return article

    @staticmethod
    def normalize_date(value: str) -> str:
        try:
            return datetime.strptime(str(value).strip(), '%Y-%m-%d').strftime('%Y-%m-%d')
        except (TypeError, ValueError):
            raise ValueError(f'日期必须是 YYYY-MM-DD 格式：{value!r}')

    # ------------------------------------------------------------------
    # 按子区间执行采集
    # ------------------------------------------------------------------
    def _crawl_subrange(self, postdb: MongoAPI, progress_key: str,
                        start_date: str, end_date: str,
                        with_content: bool, max_pages: int,
                        pages_crawled_so_far: int) -> int:
        """采集单个未覆盖日期子区间 [start_date, end_date]，返回本子区间抓取的页数。"""
        located = self.find_start_page(end_date)
        if not located:
            logger.error('%s: 未能定位 %s 的起始页，跳过该子区间', self.symbol, end_date)
            return 0

        page, listing = located
        sub_pages = 0
        page_retry = 0
        range_high_ts = f'{end_date} 23:59:59'
        prev_page_oldest: Optional[str] = None

        logger.info(
            '%s: 子区间 [%s ~ %s] 起始页第 %d 页（本页时间 %s ~ %s），站点共 %d 页',
            self.symbol, start_date, end_date, page,
            (listing.get('oldest') or '-')[:19], (listing.get('newest') or '-')[:19],
            listing['total_pages'],
        )

        while True:
            page_start = time.time()
            if listing is None:
                page_retry += 1
                if page_retry <= 3:
                    self._enter_cooldown()
                    wait = max(30.0, self.cooldown_until - time.time())
                    logger.warning(
                        '%s: 第 %d 页获取失败，等待 %.0f 秒后重试（%d/3）',
                        self.symbol, page, wait, page_retry,
                    )
                    time.sleep(wait)
                    listing = self.load_list_page(page)
                    continue
                logger.error('%s: 第 %d 页反复失败，本次终止，已覆盖进度已保存', self.symbol, page)
                break
            page_retry = 0

            posts = listing['posts']
            in_range = [p for p in posts if start_date <= p['post_date'] <= end_date]

            if with_content:
                status_map: Dict[int, str] = postdb.existing_status_map([p['_id'] for p in in_range])
                # 既处理全新帖子，也对之前"仅列表"入库但缺正文（content_status != 'ok'）的帖子补抓正文
                pending = [p for p in in_range if status_map.get(p['_id']) != 'ok']
            else:
                existing = postdb.existing_ids([p['_id'] for p in in_range])
                status_map = {pid: 'skipped' for pid in existing}
                pending = [p for p in in_range if p['_id'] not in existing]

            new_docs: List[dict] = []
            backfill_updates: List[Tuple[int, dict]] = []
            paused: Optional[StopCrawl] = None

            for post in pending:
                pid = post['_id']
                now = datetime.now()
                if with_content:
                    try:
                        article = self.fetch_content(pid)
                    except StopCrawl as exc:
                        paused = exc
                        break
                    content = html_to_text(article.get('post_content') or '')
                    if pid in status_map:
                        backfill_updates.append((pid, {
                            'post_content': content,
                            'content_status': 'ok',
                            'crawled_at': now,
                        }))
                    else:
                        doc = dict(post)
                        doc['post_content'] = content
                        doc['content_status'] = 'ok'
                        doc['crawled_at'] = now
                        new_docs.append(doc)
                else:
                    doc = dict(post)
                    doc['content_status'] = 'skipped'
                    doc['crawled_at'] = now
                    new_docs.append(doc)

            if new_docs:
                inserted = postdb.insert_many(new_docs)
                self.stats['inserted'] += inserted
            for pid, fields in backfill_updates:
                postdb.update_one({'_id': pid}, fields, upsert=False)
                self.stats['backfilled'] += 1

            if paused is not None:
                logger.info(
                    '%s: %s，本次终止。累计新增 %d 条、回填正文 %d 条，之前页进度已保存。',
                    self.symbol, paused, self.stats['inserted'], self.stats['backfilled'],
                )
                raise paused

            # 若相邻两页之间存在 >= 3 天的站点天然无帖空档，记录下来避免下次误判为漏爬空洞
            if prev_page_oldest and listing.get('newest'):
                gap_s = shift_date(listing['newest'][:10], 1)
                gap_e = shift_date(prev_page_oldest[:10], -1)
                if gap_s <= gap_e:
                    d1 = datetime.strptime(gap_s, '%Y-%m-%d').toordinal()
                    d2 = datetime.strptime(gap_e, '%Y-%m-%d').toordinal()
                    if d2 - d1 + 1 >= 3:
                        postdb.record_verified_empty_range(progress_key, gap_s, gap_e)

            # 本页全部完成且确实包含有效时间戳 -> 更新已覆盖区间（空列表页绝不推进覆盖进度）
            if listing['oldest']:
                covered_low = max(listing['oldest'], f'{start_date} 00:00:00')
                if covered_low <= range_high_ts:
                    postdb.record_covered_range(
                        progress_key,
                        start_ts=covered_low,
                        end_ts=range_high_ts,
                        with_content=with_content,
                        total_pages=listing['total_pages'],
                        updated_at=time.time(),
                    )
                prev_page_oldest = listing['oldest']

            sub_pages += 1
            already_done = len(in_range) - len(pending)
            logger.info(
                '%s: 第 %d 页 | 列表 %d 条（区间内 %d，已齐 %d，新增 %d，补正文 %d）| %.1fs | 本页最早 %s',
                self.symbol, page, len(posts), len(in_range), already_done,
                len(new_docs), len(backfill_updates),
                time.time() - page_start, (listing['oldest'] or '-')[:16],
            )

            # 结束边界双重核验：仅当本页有有效 oldest 且早于 start_date，并经下一页二次确认后才判定完成
            if listing['oldest'] and listing['oldest'][:10] < start_date:
                confirmed_done = True
                if page < listing['total_pages']:
                    verify_next = self.probe_page(page + 1)
                    if verify_next and verify_next.get('newest') and verify_next['newest'][:10] >= start_date:
                        logger.warning(
                            '%s: 第 %d 页最早为 %s，但第 %d 页最新为 %s（仍 >= %s），继续向下翻页防漏',
                            self.symbol, page, listing['oldest'], page + 1, verify_next['newest'], start_date,
                        )
                        confirmed_done = False
                        page += 1
                        listing = verify_next
                        continue
                if confirmed_done:
                    postdb.record_covered_range(
                        progress_key,
                        start_ts=f'{start_date} 00:00:00',
                        end_ts=range_high_ts,
                        with_content=with_content,
                        total_pages=listing['total_pages'],
                        updated_at=time.time(),
                    )
                    logger.info('%s: 子区间 [%s ~ %s] 经双页核验已完整覆盖', self.symbol, start_date, end_date)
                    break

            if page >= listing['total_pages']:
                logger.info('%s: 已到站点末页（第 %d 页）', self.symbol, page)
                break

            if max_pages and (pages_crawled_so_far + sub_pages) >= max_pages:
                logger.info('%s: 已达单次页数上限 %d，进度已保存', self.symbol, max_pages)
                break

            page += 1
            listing = self.load_list_page(page)

        return sub_pages

    def crawl_by_date(self, start_date: str, end_date: str, with_content: bool = True,
                      max_pages: int = 0) -> bool:
        """按发帖日期区间采集；自动识别未覆盖子区间与待回填正文的记录。完整跑完返回 True，中途暂停返回 False。"""
        start_date = self.normalize_date(start_date)
        end_date = self.normalize_date(end_date)
        if start_date > end_date:
            raise ValueError(f'起始日期不能晚于结束日期：{start_date} > {end_date}')

        self.start = time.time()
        postdb = MongoAPI('post_info', f'post_{self.symbol}')
        postdb.ensure_post_indexes()
        progress_key = f'post_detail_{self.symbol}'

        gaps = postdb.get_uncovered_date_ranges(
            progress_key, start_date, end_date, with_content=with_content
        )
        if not gaps:
            mode_label = '列表 + 正文' if with_content else '列表'
            logger.info('%s: [%s ~ %s] 的「%s」已完整覆盖，无需重复采集', self.symbol, start_date, end_date, mode_label)
            return True

        logger.info(
            '%s: 目标 [%s ~ %s]，正文=%s，基准间隔=%.2fs，待采子区间=%s',
            self.symbol, start_date, end_date,
            '是' if with_content else '否', self.min_interval, gaps,
        )

        total_pages_crawled = 0
        completed = True
        self.create_webdriver()
        try:
            for sub_start, sub_end in gaps:
                crawled = self._crawl_subrange(
                    postdb=postdb,
                    progress_key=progress_key,
                    start_date=sub_start,
                    end_date=sub_end,
                    with_content=with_content,
                    max_pages=max_pages,
                    pages_crawled_so_far=total_pages_crawled,
                )
                total_pages_crawled += crawled
                if max_pages and total_pages_crawled >= max_pages:
                    completed = False
                    break
        except StopCrawl as exc:
            completed = False
            logger.info('%s: %s，本次终止。进度已按区间保存，稍后重跑可自动续采。', self.symbol, exc)
        except KeyboardInterrupt:
            logger.info('%s: 用户中断，已覆盖区间已保存，重跑会自动续采', self.symbol)
            raise
        finally:
            _safe_quit_driver(self.browser)
            self.browser = None

        time_cost = (time.time() - self.start) / 60.0
        logger.info(
            '%s: 运行结束 | 新增入库 %d 条，补齐正文 %d 条，详情请求 %d 次，耗时 %.2f 分钟',
            self.symbol, self.stats['inserted'], self.stats['backfilled'],
            self.stats['detail_ok'], time_cost,
        )
        return completed
