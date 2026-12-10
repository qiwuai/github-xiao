# -*- coding: utf-8 -*-
"""东方财富股吧页面解析器（纯解析逻辑，不创建或依赖任何浏览器实例）。"""
from datetime import datetime
import hashlib
import html as html_lib
import json
import logging
import re
from typing import Optional, Tuple

from selenium.webdriver.common.by import By

logger = logging.getLogger(__name__)


def parse_count_number(raw) -> int:
    """把阅读数 / 评论数 / 点赞数文本（含'万'、'亿'、'点赞'等）稳健转换为非负整数。"""
    if raw is None:
        return 0
    if isinstance(raw, (int, float)):
        return max(0, int(raw))
    text = str(raw).strip().replace(',', '')
    if not text or text in ('点赞', '--', '-'):
        return 0
    multiplier = 1
    if text.endswith('亿'):
        multiplier = 100_000_000
        text = text[:-1].strip()
    elif text.endswith('万') or text.lower().endswith('w'):
        multiplier = 10_000
        text = text[:-1].strip()
    try:
        return max(0, int(float(text) * multiplier))
    except ValueError:
        digits = re.search(r'\d+(?:\.\d+)?', text)
        return max(0, int(float(digits.group(0)) * multiplier)) if digits else 0


class PostParser(object):
    """DOM 兜底列表解析器（优先推荐使用 extract_article_list 解析内嵌 JSON）。"""

    def __init__(self, initial_year: Optional[int] = None):
        self.year = initial_year or datetime.now().year
        self.month = 13

    @staticmethod
    def parse_post_title(html) -> str:
        title_element = html.find_element(By.CSS_SELECTOR, 'td:nth-child(3) > div')
        return (title_element.text or '').strip()

    @staticmethod
    def parse_post_view(html) -> int:
        view_element = html.find_element(By.CSS_SELECTOR, 'td > div')
        return parse_count_number(view_element.text)

    @staticmethod
    def parse_comment_num(html) -> int:
        num_element = html.find_element(By.CSS_SELECTOR, 'td:nth-child(2) > div')
        return parse_count_number(num_element.text)

    @staticmethod
    def parse_post_url(html) -> str:
        url_element = html.find_element(By.CSS_SELECTOR, 'td:nth-child(3) > div > a')
        return (url_element.get_attribute('href') or '').strip()

    @staticmethod
    def remove_char(date_str: str) -> str:
        cleaned_str = re.sub(r'[^\d\s:-]', '', date_str or '')
        return cleaned_str.strip()

    @staticmethod
    def judge_post_date(html) -> bool:
        try:
            judge_element = html.find_element(By.CSS_SELECTOR, 'td:nth-child(3) > div > span')
            if judge_element.text == '问董秘':
                return False
        except Exception:
            pass
        return True

    def parse_post_date(self, html) -> Tuple[Optional[str], Optional[str]]:
        try:
            time_element = html.find_element(By.CSS_SELECTOR, 'div.update.pub_time')
            time_str = (time_element.text or '').strip()
            parts = time_str.split()
            if len(parts) < 2:
                return None, None
            date_part, clock_part = parts[0], parts[1]
            date_segments = date_part.split('-')
            if len(date_segments) == 3:
                year, month, day = map(int, date_segments)
                self.year = year
                self.month = month
                return f'{year:04d}-{month:02d}-{day:02d}', clock_part[:8]
            month, day = map(int, date_segments)
        except Exception as exc:
            logger.debug('解析帖子日期失败: %s', exc)
            return None, None

        if self.year is None:
            self.year = datetime.now().year

        if self.judge_post_date(html):
            # 倒序翻页时若月份从年初跳回年末（例如 1/2 月跳到 11/12 月），说明跨入上一年
            if self.month <= 3 and month >= 10:
                self.year -= 1
            elif self.month < month == 12:
                self.year -= 1
            self.month = month

        date = f'{self.year:04d}-{month:02d}-{day:02d}'
        return date, clock_part[:8]

    @staticmethod
    def parse_post_author(html) -> str:
        author_element = html.find_element(By.CSS_SELECTOR, 'td:nth-child(4) > div')
        return (author_element.text or '').strip()

    def parse_post_info(self, html) -> dict:
        title = self.parse_post_title(html)
        view = self.parse_post_view(html)
        num = self.parse_comment_num(html)
        url = self.parse_post_url(html)
        date, post_time = self.parse_post_date(html)
        author = self.parse_post_author(html)
        match = re.search(r'news,[^,]+,(\d+)\.html', url)
        _id = int(match.group(1)) if match else int(hashlib.md5(url.encode('utf-8')).hexdigest()[:15], 16)
        return {
            '_id': _id,
            'post_title': title,
            'post_view': view,
            'comment_num': num,
            'post_url': url,
            'post_date': date,
            'post_time': post_time,
            'post_author': author,
            'crawled_at': datetime.now(),
        }


class CommentParser(object):

    @staticmethod
    def judge_sub_comment(html) -> bool:
        sub = html.find_elements(By.CSS_SELECTOR, 'ul.replyListL2')
        return bool(sub)

    @staticmethod
    def parse_comment_content(html, sub_bool: bool) -> str:
        if sub_bool:
            content_element = html.find_element(By.CSS_SELECTOR, 'div.reply_title > span')
        else:
            content_element = html.find_element(By.CSS_SELECTOR, 'div.recont_right.fl > div.reply_title > span')
        return (content_element.text or '').strip()

    @staticmethod
    def parse_comment_like(html, sub_bool: bool) -> int:
        if sub_bool:
            like_element = html.find_element(By.CSS_SELECTOR, 'span.likemodule')
        else:
            like_element = html.find_element(By.CSS_SELECTOR, 'ul.bottomright > li:nth-child(4) > span')
        return parse_count_number(like_element.text)

    @staticmethod
    def parse_comment_date(html, sub_bool: bool) -> Tuple[Optional[str], Optional[str]]:
        if sub_bool:
            date_element = html.find_element(By.CSS_SELECTOR, 'span.pubtime')
        else:
            date_element = html.find_element(By.CSS_SELECTOR, 'div.publishtime > span.pubtime')
        date_str = (date_element.text or '').strip()
        parts = date_str.split()
        if not parts:
            return None, None
        date = parts[0]
        clock = parts[1][:5] if len(parts) > 1 else None
        return date, clock

    @staticmethod
    def extract_reply_id(html) -> str:
        for attr in ('data-reply_id', 'data-id', 'reply_id'):
            val = (html.get_attribute(attr) or '').strip()
            if val:
                return val
        return ''

    @staticmethod
    def build_comment_key(post_id: int, sub_bool: bool, reply_id: str,
                          date: Optional[str], clock: Optional[str],
                          content: str, seq_index: int = 0) -> str:
        """构建评论幂等唯一键：优先使用页面原生 reply_id，兜底使用内容+时间+帖内序号哈希。"""
        if reply_id:
            return f'{post_id}_{reply_id}'
        raw = f'{post_id}|{int(sub_bool)}|{date or ""}|{clock or ""}|{seq_index}|{content}'
        digest = hashlib.md5(raw.encode('utf-8')).hexdigest()[:16]
        return f'{post_id}_{int(sub_bool)}_{digest}'

    def parse_comment_info(self, html, post_id: int, sub_bool: bool = False,
                           seq_index: int = 0) -> dict:
        content = self.parse_comment_content(html, sub_bool)
        like = self.parse_comment_like(html, sub_bool)
        date, clock = self.parse_comment_date(html, sub_bool)
        reply_id = self.extract_reply_id(html)
        comment_key = self.build_comment_key(
            post_id=post_id,
            sub_bool=sub_bool,
            reply_id=reply_id,
            date=date,
            clock=clock,
            content=content,
            seq_index=seq_index,
        )
        return {
            '_id': comment_key,
            'comment_key': comment_key,
            'post_id': post_id,
            'comment_content': content,
            'comment_like': like,
            'comment_date': date,
            'comment_time': clock,
            'sub_comment': int(sub_bool),
            'crawled_at': datetime.now(),
        }


# ---------------------------------------------------------------------------
# 内嵌脚本 JSON 解析（列表页 var article_list / 详情页 var post_article）
# ---------------------------------------------------------------------------

ARTICLE_JSON_PATTERN = re.compile(r'var\s+post_article\s*=\s*')
ARTICLE_LIST_PATTERN = re.compile(r'var\s+article_list\s*=\s*')


def html_to_text(source: str) -> str:
    """把正文 HTML 转成可读纯文本（保留段落换行，去掉标签与转义）。"""
    if not source:
        return ''
    text = re.sub(r'<(script|style)[^>]*>.*?</\1>', ' ', source, flags=re.S | re.I)
    text = re.sub(r'<br\s*/?>', '\n', text, flags=re.I)
    text = re.sub(r'</(p|div|li|h\d|tr)>', '\n', text, flags=re.I)
    text = re.sub(r'<[^>]+>', '', text)
    text = html_lib.unescape(text)
    text = text.replace('\u00a0', ' ')
    text = re.sub(r'[ \t\r\f\v]+', ' ', text)
    text = re.sub(r' *\n *', '\n', text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


def extract_balanced_json(source: str, start: int) -> Optional[str]:
    """从 source[start] 处的 '{' 开始，返回括号配平后的 JSON 字符串。"""
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(source)):
        char = source[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                in_string = False
        else:
            if char == '"':
                in_string = True
            elif char == '{':
                depth += 1
            elif char == '}':
                depth -= 1
                if depth == 0:
                    return source[start:index + 1]
    return None


def extract_post_article(page_html: str) -> Optional[dict]:
    """从详情页 HTML 中取出 post_article 字典；取不到返回 None。"""
    if not page_html:
        return None
    match = ARTICLE_JSON_PATTERN.search(page_html)
    if not match:
        return None
    brace = page_html.find('{', match.end())
    if brace < 0:
        return None
    payload = extract_balanced_json(page_html, brace)
    if not payload:
        return None
    try:
        article = json.loads(payload)
    except ValueError:
        return None
    return article if isinstance(article, dict) else None


def extract_article_list(page_html: str) -> Optional[dict]:
    """从列表页 HTML 中取出 article_list 字典；取不到返回 None。"""
    if not page_html:
        return None
    match = ARTICLE_LIST_PATTERN.search(page_html)
    if not match:
        return None
    try:
        payload, _ = json.JSONDecoder().raw_decode(page_html[match.end():].lstrip())
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None
