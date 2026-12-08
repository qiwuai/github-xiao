from selenium import webdriver
from selenium.webdriver.common.by import By
import gzip
import threading
import time
import random
import urllib.request
import pandas as pd
import os
from datetime import datetime
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException, UnexpectedAlertPresentException

from mongodb import MongoAPI
from guba_parser import PostParser
from guba_parser import CommentParser
from guba_parser import extract_post_article
from guba_parser import extract_article_list
from guba_parser import html_to_text
from driver_factory import create_driver


class PostCrawler(object):

    def __init__(self, stock_symbol: str):
        self.browser = None
        self.symbol = stock_symbol
        self.start = time.time()  # calculate the time cost

    def create_webdriver(self):
        self.browser = create_driver()  # Chrome / chromedriver 路径见 driver_factory.py

        current_dir = os.path.dirname(os.path.abspath(__file__))  # hide the features of crawler/selenium
        js_file_path = os.path.join(current_dir, 'stealth.min.js')
        with open(js_file_path) as f:
            js = f.read()
        self.browser.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {
            "source": js
        })

    def get_page_num(self):
        self.browser.get(f'http://guba.eastmoney.com/list,{self.symbol},f_1.html')
        page_element = self.browser.find_element(By.CSS_SELECTOR, 'ul.paging > li:nth-child(7) > a > span')
        return int(page_element.text)

    def crawl_post_info(self, page1: int, page2: int):
        self.create_webdriver()
        max_page = self.get_page_num()  # confirm the maximum page number to crawl
        current_page = page1  # start page
        stop_page = min(page2, max_page)  # avoid out of the index

        parser = PostParser()  # must be created out of the 'while', as it contains the function about date
        postdb = MongoAPI('post_info', f'post_{self.symbol}')  # connect the collection

        while current_page <= stop_page:  # use 'while' instead of 'for' is crucial for exception handling
            time.sleep(abs(random.normalvariate(0, 0.01)))  # random sleep time
            url = f'http://guba.eastmoney.com/list,{self.symbol},f_{current_page}.html'

            try:
                self.browser.get(url)  # many times our crawler is restricted access (especially after 664 pages)
                dic_list = []
                list_item = self.browser.find_elements(By.CSS_SELECTOR, '.listitem')  # includes all posts on one page
                if current_page == 1:
                    list_item = list_item[1:]  # 剔除首页的置顶帖（开户广告hhh）
                for li in list_item:  # get each post respectively
                    dic = parser.parse_post_info(li)
                    if 'guba.eastmoney.com/news' in dic['post_url']:  # other website is different!
                        dic_list.append(dic)
                postdb.insert_many(dic_list)
                print(f'{self.symbol}: 已经成功爬取第 {current_page} 页帖子基本信息，'
                      f'进度 {(current_page - page1 + 1)*100/(stop_page - page1 + 1):.2f}%')
                current_page += 1

            except Exception as e:
                print(f'{self.symbol}: 第 {current_page} 页出现了错误 {e}')
                time.sleep(0.01)
                self.browser.refresh()
                self.browser.delete_all_cookies()
                self.browser.quit()  # if we don't restart the webdriver, our crawler will be restricted access speed
                self.create_webdriver()  # restart it again!

        end = time.time()
        time_cost = end - self.start  # calculate the time cost
        start_date = postdb.find_last()['post_date']
        end_date = postdb.find_first()['post_date']  # get the post time range
        # end_date = mongodb.find_one({}, {'_id': 0, 'post_date': 1})['post_date']  # first post is hottest not newest
        row_count = postdb.count_documents()
        self.browser.quit()

        print(f'成功爬取 {self.symbol}股吧共 {stop_page - page1 + 1} 页帖子，总计 {row_count} 条，花费 {time_cost/60:.2f} 分钟')
        print(f'帖子的时间范围从 {start_date} 到 {end_date}')


class CommentCrawler(object):

    def __init__(self, stock_symbol: str):
        self.browser = None
        self.symbol = stock_symbol
        self.start = time.time()
        self.post_df = None  # dataframe about the post_url and post_id
        self.current_num = 0

    def create_webdriver(self):
        self.browser = create_driver()  # Chrome / chromedriver 路径见 driver_factory.py
        # self.browser.set_page_load_timeout(2)  # set the timeout restrict

        current_dir = os.path.dirname(os.path.abspath(__file__))  # hide the features of crawler/selenium
        js_file_path = os.path.join(current_dir, 'stealth.min.js')
        with open(js_file_path) as f:
            js = f.read()
        self.browser.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {
            "source": js
        })

    def find_by_date(self, start_date, end_date):
        # get comment urls through date (used for the first crawl)
        """
        :param start_date: '2003-07-21' 字符串格式 ≥
        :param end_date: '2024-07-21' 字符串格式 ≤
        """
        postdb = MongoAPI('post_info', f'post_{self.symbol}')
        time_query = {
            'post_date': {'$gte': start_date, '$lte': end_date},
            'comment_num': {'$ne': 0}  # avoid fetching urls with no comment
        }
        post_info = postdb.find(time_query, {'_id': 1, 'post_url': 1})  # , 'post_date': 1
        self.post_df = pd.DataFrame(post_info)

    def find_by_id(self, start_id: int, end_id: int):
        # get comment urls through post_id (used when crawler is paused accidentally) crawl in batches
        """
        :param start_id: 721 整数 ≥
        :param end_id: 2003 整数 ≤
        """
        postdb = MongoAPI('post_info', f'post_{self.symbol}')
        id_query = {
            '_id': {'$gte': start_id, '$lte': end_id},
            'comment_num': {'$ne': 0}  # avoid fetching urls with no comment
        }
        post_info = postdb.find(id_query, {'_id': 1, 'post_url': 1})  # , 'post_date': 1
        self.post_df = pd.DataFrame(post_info)

    def crawl_comment_info(self):
        url_df = self.post_df['post_url']
        id_df = self.post_df['_id']
        total_num = self.post_df.shape[0]

        self.create_webdriver()
        parser = CommentParser()
        commentdb = MongoAPI('comment_info', f'comment_{self.symbol}')

        for url in url_df:
            try:
                time.sleep(abs(random.normalvariate(0.03, 0.01)))  # random sleep time

                try:  # sometimes the website needs to be refreshed (situation comment is loaded unsuccessfully)
                    self.browser.get(url)  # this function may also get timeout exception
                    WebDriverWait(self.browser, 0.2, poll_frequency=0.1).until(
                        EC.presence_of_element_located((By.CSS_SELECTOR, 'div.reply_item.cl')))
                except TimeoutException:  # timeout situation
                    self.browser.refresh()
                    print('------------ refresh ------------')
                finally:
                    reply_items = self.browser.find_elements(By.CSS_SELECTOR, 'div.allReplyList > div.replylist_content > div.reply_item.cl')  # some have hot reply list avoid fetching twice

                dic_list = []  # as batch insert is more efficient than insert one
                for item in reply_items:
                    dic = parser.parse_comment_info(item, id_df.iloc[self.current_num].item())
                    # save the related post_id
                    dic_list.append(dic)

                    if parser.judge_sub_comment(item):  # means it has sub-comments
                        sub_reply_items = item.find_elements(By.CSS_SELECTOR, 'li.reply_item_l2')

                        for subitem in sub_reply_items:
                            dic = parser.parse_comment_info(subitem, id_df.iloc[self.current_num].item(), True)
                            # as it has sub-comments
                            dic_list.append(dic)

                commentdb.insert_many(dic_list)
                self.current_num += 1
                print(f'{self.symbol}: 已成功爬取 {self.current_num} 页评论信息，进度 {self.current_num*100/total_num:.3f}%')

            except TypeError as e:  # some comment is not allowed to display, just skip it
                self.current_num += 1
                print(f'{self.symbol}: 第 {self.current_num} 页出现了错误 {e} （{url}）')  # maybe the invisible comments
                print(f'应爬取的id范围是 {id_df.iloc[0]} 到 {id_df.iloc[-1]}, id {id_df.iloc[self.current_num - 1]} 出现了错误')
                self.browser.delete_all_cookies()
                self.browser.refresh()
                self.browser.quit()  # restart webdriver if crawler is restricted
                self.create_webdriver()

        end = time.time()
        time_cost = end - self.start
        row_count = commentdb.count_documents()
        self.browser.quit()
        print(f'成功爬取 {self.symbol}股吧 {self.current_num} 页评论，共 {row_count} 条，花费 {time_cost/60:.2f}分钟')


# 详情页请求头：不带 Referer 会被风控
DETAIL_HEADERS = {
    'User-Agent': ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                   '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'),
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    'Accept-Language': 'zh-CN,zh;q=0.9',
    'Referer': 'https://guba.eastmoney.com/',
}


class NoData(Exception):
    """页面拿不到需要的数据（可能被拦截、没渲染完，或需要人工验证）。"""


class StopCrawl(Exception):
    """需要人工介入，暂停本次采集（已入库的数据和覆盖进度都保留）。"""


class PostDetailCrawler(object):
    """按页码区间 + 日期区间采集帖子完整数据：标题、正文、发帖时间、阅读数、评论数。

    工作方式：
      * 列表页优先用 HTTP 直接取（比浏览器快 10 倍），被风控时才回退到 Selenium；
      * 详情页用 HTTP 取，数据嵌在 var post_article= 的 JSON 里，不需要渲染；
      * 详情页用线程池并发抓取（workers 可配），显著缩短总耗时；
      * 每页处理完把页号写入 MongoDB 的 _crawl_progress 集合，中断后重跑自动续；
      * 已入库的 _id 自动跳过，重复运行不会产生重复数据。

    页码方向：第 1 页是最新帖，页码越大越旧。要抓 2019-01 ~ 2023-12，
    需要先确认区间对应的页码（例如第 42400 页约为 2024-01）。
    """

    MAX_PAGE_RETRY = 3
    # 连续失败这么多条就认为被限流，进入冷却
    FAILURE_THRESHOLD = 6

    def __init__(self, stock_code: str, workers: int = 4, min_interval: float = 1.0):
        self.symbol = str(stock_code).strip().lower()
        self.browser = None
        self.start = time.time()
        self.workers = max(1, int(workers))
        # 传输方式固定为浏览器：纯 HTTP 缺少 JS 指纹会被风控拦截，
        # 且不做任何 HTTP 降级，避免一失败就把 IP 打黑。
        self.transport = 'browser'
        # 全局限速：所有线程共用，保证整体不超过 1/min_interval 请求每秒
        self.min_interval = max(0.05, float(min_interval))
        self._lock = threading.Lock()
        self._next_at = 0.0
        self.cooldown_until = 0.0
        self.cooldown_seconds = 0
        self.consecutive_failures = 0
        self.stats = {'ok': 0, 'failed': 0}

    # ------------------------------------------------------------------
    # 浏览器
    # ------------------------------------------------------------------
    def create_webdriver(self):
        try:
            self.browser = create_driver()
        except Exception as e:
            # 配置目录被另一个 Chrome 占用（例如多线程）时退回临时配置
            print('{}: 登录配置无法启动（{}），改用临时配置'.format(self.symbol, e))
            self.browser = create_driver(persist_profile=False)
        self.browser.set_page_load_timeout(60)
        current_dir = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(current_dir, 'stealth.min.js')) as f:
            js = f.read()
        self.browser.execute_cdp_cmd('Page.addScriptToEvaluateOnNewDocument', {'source': js})

    def restart_webdriver(self):
        try:
            self.browser.quit()
        except Exception:
            pass
        self.browser = None
        time.sleep(1)
        self.create_webdriver()

    def ensure_browser(self):
        if self.browser is None:
            self.create_webdriver()
        return self.browser

    def browser_get(self, url: str, wait_css: str = None) -> str:
        """打开页面并返回源码；打不开或读不到内容时抛 NoData。

        不再猜测"这是不是验证页"：只要拿不到内容，就当作需要人工处理。
        """
        self._throttle()
        browser = self.ensure_browser()
        try:
            browser.get(url)
            if wait_css:
                WebDriverWait(browser, 10, poll_frequency=0.5).until(
                    EC.presence_of_element_located((By.CSS_SELECTOR, wait_css)))
            return browser.page_source or ''
        except UnexpectedAlertPresentException:
            raise NoData('页面有弹窗，读不到内容')
        except Exception as e:
            detail = getattr(e, 'msg', None) or str(e) or repr(e)
            raise NoData('页面打开失败：{}'.format(str(detail).splitlines()[0]))

    def read_current_page(self) -> str:
        """只读当前页面，不重新导航，避免把正在处理的验证状态冲掉。"""
        try:
            return self.ensure_browser().page_source or ''
        except Exception:
            raise NoData('读不到当前页面（可能仍有弹窗）')

    # ------------------------------------------------------------------
    # 列表页
    # ------------------------------------------------------------------
    def load_list_page(self, page: int):
        """取列表页并解析；拿不到数据就停下来等你处理。"""
        list_url = 'https://guba.eastmoney.com/list,{},f_{}.html'.format(self.symbol, page)
        listing = self.fetch_with_supervision(
            list_url, lambda html: self.parse_list_page(html, page), '.listitem')
        if listing is None:
            raise StopCrawl('第 {} 页按你的选择结束'.format(page))
        return listing

    def _ask_supervise_choice(self):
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

    def _wait_enter(self):
        try:
            input('  处理完成后按回车继续… ')
        except EOFError:
            raise StopCrawl('stdin 不可用，无法人工介入')

    def fetch_with_supervision(self, url: str, parse, wait_css: str = None):
        """取数据；没有数据就停下来等人工，仍拿不到再问你是否重启。

        parse 负责把页面源码转成结果；解析失败同样算"没有数据"。
        返回 parse 的结果；你选择结束时返回 None。
        """
        while True:
            try:
                return parse(self.browser_get(url, wait_css))
            except StopCrawl:
                raise
            except Exception as exc:
                reason = str(exc).splitlines()[0] if str(exc) else type(exc).__name__

            # 先等 3 秒再读一次，排除"页面还没渲染完"被误判成没数据
            time.sleep(3)
            try:
                return parse(self.read_current_page())
            except StopCrawl:
                raise
            except Exception:
                pass

            # 仍然没有数据：停下，交给人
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
                    print('{}: 正在重启浏览器…'.format(self.symbol))
                    try:
                        self.restart_webdriver()
                    except Exception as e:
                        print('  重启失败：{}'.format(e))
                    break          # 回到外层，重新打开 url
                # 选 1：继续在内层等你再按一次回车

    def parse_list_page(self, page_html: str, page: int):
        """把内嵌的 article_list 解析成 {posts, total_pages, bar_name, count}。

        posts 里每条已带好标题、发帖时间、阅读数、评论数、作者，
        这些字段不需要再逐帖开详情页，只有正文需要。
        """
        payload = extract_article_list(page_html)
        if not payload:
            if '页面不存在' in page_html or '找不到' in page_html:
                raise StopCrawl('页面不存在，请检查吧代码：{}'.format(self.symbol))
            raise RuntimeError('页面里没有 article_list（可能被风控或页面改版）')
        if payload.get('rc') != 1 or payload.get('error_code'):
            raise RuntimeError('站点返回错误：{}'.format(
                payload.get('me') or payload.get('error_code')))
        bar_code = str(payload.get('bar_code') or '')
        if bar_code and bar_code != self.symbol:
            raise StopCrawl(
                '吧代码不符：页面返回 {}，你填的是 {}。请检查拼写'
                '（上证指数吧 = zssh000001，深证成指吧 = zssz399001，普通股票为 6 位数字）'.format(
                    bar_code, self.symbol))
        count = int(payload.get('count') or 0)
        if count <= 0:
            raise RuntimeError('站点总帖数异常：{}'.format(count))
        total_pages = (count + 79) // 80
        stamps_all = [(item.get('post_publish_time') or '').strip()
                      for item in (payload.get('re') or [])]
        stamps_all = [s for s in stamps_all if len(s) >= 19]
        listing = {'posts': [], 'total_pages': total_pages,
                   'bar_name': payload.get('bar_name') or '', 'count': count,
                   'oldest': min(stamps_all) if stamps_all else None,
                   'newest': max(stamps_all) if stamps_all else None}
        if page > total_pages:
            return listing

        posts = []
        for item in payload.get('re') or []:
            if item.get('post_top_status'):
                continue  # 置顶帖
            if not item.get('stockbar_code'):
                continue  # 财富号等非本吧帖，没有常规详情页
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
            })

        stamps = [p['post_publish_time'] for p in posts]
        if stamps != sorted(stamps, reverse=True):
            raise RuntimeError('本页帖子未按发帖时间倒序，页面可能异常')
        listing['posts'] = posts
        return listing

    def probe_page(self, page: int, tries: int = 2):
        """二分探测时用：多试一次再放弃，避免单次抖动让整次定位失败。"""
        for attempt in range(tries):
            listing = self.load_list_page(page)
            if listing and listing.get('oldest'):
                return listing
            if attempt + 1 < tries:
                time.sleep(2)
        return None

    def find_start_page(self, end_date: str):
        """二分查找起始页：返回第一个"最早帖日期 <= end_date"的页及内容。

        帖子按发帖时间倒序分页（页号越大越旧），所以先倍增找到跨过 end_date 的
        页号区间，再二分收敛，全程约 log2(总页数) 次请求（12 万页约 17~20 次）。
        这样就不需要人工试出"2024-01 在第 42400 页"，也不会被页码漂移影响。
        """
        listing = self.probe_page(1)
        if not listing:
            return None
        total_pages = listing['total_pages']
        if listing['oldest'][:10] <= end_date:
            return 1, listing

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

    def _throttle(self):
        """全局限速：所有线程共享最小请求间隔，并遵守冷却时间。"""
        with self._lock:
            now = time.time()
            wait = max(self.cooldown_until, self._next_at) - now
            if wait > 0:
                time.sleep(wait)
                now = time.time()
            self._next_at = now + self.min_interval

    def _enter_cooldown(self):
        """检测到被限流：暂停一段时间，后续冷却时间翻倍（上限 10 分钟）。"""
        with self._lock:
            if time.time() < self.cooldown_until:
                return
            self.cooldown_seconds = min(self.cooldown_seconds * 2 if self.cooldown_seconds else 60, 600)
            self.cooldown_until = time.time() + self.cooldown_seconds
        print('{}: 连续失败 {} 条，判定被限流，暂停 {} 秒'.format(
            self.symbol, self.FAILURE_THRESHOLD, self.cooldown_seconds))

    def http_get(self, url: str) -> str:
        """【已停用】纯 HTTP 取页面，仅保留用于排查，不参与任何抓取。

        原因：股吧对无 JS 指纹的请求直接返回"身份核实"，降级到 HTTP 只会让 IP 更快被封。
        """
        self._throttle()
        request = urllib.request.Request(url, headers=DETAIL_HEADERS)
        response = urllib.request.urlopen(request, timeout=20)
        try:
            raw = response.read()
            if response.headers.get('Content-Encoding') == 'gzip':
                raw = gzip.decompress(raw)
        finally:
            response.close()
        page = raw.decode('utf-8', 'ignore')
        if '身份核实' in page:
            raise RuntimeError('被风控（身份核实）')
        return page

    # ------------------------------------------------------------------
    # 详情页（只取正文；标题/阅读数/评论数/时间已在列表页拿到）
    # ------------------------------------------------------------------
    def fetch_content(self, post_id: int):
        """取单个帖子的 post_article；拿不到数据就停下等你处理。"""
        url = 'https://guba.eastmoney.com/news,{},{}.html'.format(self.symbol, post_id)
        article = self.fetch_with_supervision(url, extract_post_article)
        if article is None:
            raise StopCrawl('第 {} 帖按你的选择结束'.format(post_id))
        self.stats['ok'] += 1
        self.consecutive_failures = 0
        return article

    @staticmethod
    def normalize_date(value: str) -> str:
        """把日期统一成零填充的 YYYY-MM-DD，避免 2023-1-1 破坏字符串比较。"""
        try:
            return datetime.strptime(str(value).strip(), '%Y-%m-%d').strftime('%Y-%m-%d')
        except (TypeError, ValueError):
            raise ValueError('日期必须是 YYYY-MM-DD 格式：{!r}'.format(value))

    def crawl_by_date(self, start_date: str, end_date: str, with_content: bool = True,
                      max_pages: int = 0):
        """按发帖日期区间采集；续采依据是"已覆盖到哪个时间"，与页码无关。"""
        start_date = self.normalize_date(start_date)
        end_date = self.normalize_date(end_date)
        if start_date > end_date:
            raise ValueError('起始日期不能晚于结束日期：{} > {}'.format(start_date, end_date))

        postdb = MongoAPI('post_info', 'post_{}'.format(self.symbol))
        progress_key = 'post_detail_{}'.format(self.symbol)

        covered_until = postdb.get_progress(progress_key).get('covered_until') or ''
        if covered_until:
            try:
                covered_date = self.normalize_date(str(covered_until)[:10])
            except ValueError:
                covered_date = ''
            if covered_date and covered_date <= start_date:
                print('{}: 已完整覆盖 {} 及其后的数据，无需采集'.format(self.symbol, start_date))
                return
            if covered_date and covered_date <= end_date:
                print('{}: 已覆盖到 {}，本次只补 {} 之前的部分'.format(
                    self.symbol, covered_until, covered_date))
                end_date = covered_date

        print('{}: 抓取 {} ~ {}，正文={}，间隔={}s'.format(
            self.symbol, start_date, end_date,
            '是' if with_content else '否', self.min_interval))

        total_new = 0
        page_retry = 0
        self.create_webdriver()
        try:
            located = self.find_start_page(end_date)
            if not located:
                print('{}: 未能定位起始页，本次终止'.format(self.symbol))
                return
            page, listing = located
            first_page = page
            print('{}: 起始页第 {} 页（本页最早 {}），站点共 {} 页'.format(
                self.symbol, page, listing['oldest'], listing['total_pages']))

            while True:
                page_start = time.time()
                if listing is None:
                    page_retry += 1
                    if page_retry <= 3:
                        self._enter_cooldown()
                        wait = max(30.0, self.cooldown_until - time.time())
                        print('{}: 第 {} 页连续失败，等待 {:.0f} 秒后重抓（{}/3）'.format(
                            self.symbol, page, wait, page_retry))
                        time.sleep(wait)
                        listing = self.load_list_page(page)
                        continue
                    print('{}: 第 {} 页反复失败，本次终止。进度已按时间保存。'.format(self.symbol, page))
                    break
                page_retry = 0

                posts = listing['posts']
                in_range = [p for p in posts if start_date <= p['post_date'] <= end_date]
                existing = postdb.existing_ids([p['_id'] for p in in_range])
                pending = [p for p in in_range if p['_id'] not in existing]

                failed_before = self.stats['failed']
                docs = []
                paused = None
                for post in pending:
                    content = ''
                    if with_content:
                        try:
                            article = self.fetch_content(post['_id'])
                        except StopCrawl as exc:
                            paused = exc
                            break
                        if article is None:
                            continue  # 正文没抓到先不入库，下次重跑会补
                        content = html_to_text(article.get('post_content') or '')
                    doc = dict(post)
                    # 仅列表模式不写正文，省空间也便于以后用标记补抓
                    if with_content:
                        doc['post_content'] = content
                    doc['content_status'] = 'ok' if with_content else 'skipped'
                    doc['post_url'] = 'https://guba.eastmoney.com/news,{},{}.html'.format(
                        self.symbol, post['_id'])
                    doc['bar_name'] = listing['bar_name']
                    doc['crawled_at'] = datetime.now()
                    docs.append(doc)
                page_failed = self.stats['failed'] - failed_before

                # 需要人工验证：把本页已抓到的先入库，然后优雅停下
                if paused is not None:
                    if docs:
                        postdb.insert_many(docs)
                        total_new += len(docs)
                    print('{}: {}，本次终止。已入库 {} 条，进度已保存。'.format(
                        self.symbol, paused, total_new))
                    break

                # 整页正文全部失败通常是被限流：不推进页码，冷却后重抓同一页
                if with_content and pending and not docs:
                    page_retry += 1
                    if page_retry <= 3:
                        wait = max(10.0, self.cooldown_until - time.time())
                        print('{}: 第 {} 页 {} 条正文全部失败，判定被限流，等待 {:.0f} 秒后重抓（{}/3）'.format(
                            self.symbol, page, len(pending), wait, page_retry))
                        time.sleep(wait)
                        continue
                    print('{}: 第 {} 页连续失败，本次终止。进度已按时间保存。'.format(self.symbol, page))
                    break
                page_retry = 0

                if docs:
                    postdb.insert_many(docs)
                    total_new += len(docs)

                # 本页处理完 → 该页最早时间之后都已覆盖（不越过本次的 end_date）
                if listing['oldest']:
                    covered = min(listing['oldest'], end_date + ' 23:59:59')
                    postdb.set_progress(progress_key, covered_until=covered,
                                        total_pages=listing['total_pages'],
                                        updated_at=time.time())

                print('{}: 第 {} 页 帖子 {} 条（区间内 {}，已入库 {}，入库 {}，正文失败 {}），'
                      '用时 {:.1f}s，累计 {}，本页最早 {}'.format(
                          self.symbol, page, len(posts), len(in_range),
                          len(in_range) - len(pending), len(docs), page_failed,
                          time.time() - page_start, total_new,
                          (listing['oldest'] or '-')[:16]))

                if not listing['oldest'] or listing['oldest'][:10] < start_date:
                    postdb.set_progress(progress_key,
                                        covered_until=start_date + ' 00:00:00',
                                        updated_at=time.time())
                    print('{}: 已覆盖到 {}，采集完成'.format(self.symbol, start_date))
                    break
                if page >= listing['total_pages']:
                    print('{}: 已到站点末页（第 {} 页）'.format(self.symbol, page))
                    break
                if max_pages and page - first_page + 1 >= max_pages:
                    print('{}: 已达单次页数上限 {}，进度已保存'.format(self.symbol, max_pages))
                    break

                page += 1
                listing = self.load_list_page(page)
        except StopCrawl as exc:
            print('{}: {}，本次终止。进度已保存，稍后重跑可续。'.format(self.symbol, exc))
        except KeyboardInterrupt:
            print('\n{}: 已中断，进度按时间覆盖保存，重跑会自动续'.format(self.symbol))
            raise
        finally:
            if self.browser is not None:
                try:
                    self.browser.quit()
                except Exception:
                    pass

        time_cost = (time.time() - self.start) / 60
        print('{}: 完成，本次新增 {} 条，详情成功 {} 条、失败 {} 条，用时 {:.2f} 分钟'.format(
            self.symbol, total_new, self.stats['ok'], self.stats['failed'], time_cost))
