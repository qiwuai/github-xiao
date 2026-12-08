# -*- coding: utf-8 -*-
"""评论采集冒烟测试：抓 000333 近期帖子下的评论。

前置条件：已经跑过 smoke_test.py（或抓过更多页），post_info.post_000333 里
有对应日期范围的帖子，且这些帖子 comment_num > 0。

用法：
    python comment_test.py

说明：日期范围必须是已抓取帖子日期的子集，否则会因选不到帖子而报 KeyError
（README 里记录的 issue #11，根因是空结果集未校验）。
"""
from crawler import CommentCrawler

START_DATE = '2026-11-30'
END_DATE = '2026-12-02'

if __name__ == '__main__':
    print('=' * 60)
    print(f'评论冒烟测试：000333，帖子日期 {START_DATE} ~ {END_DATE}')
    print('=' * 60)
    comment_crawler = CommentCrawler('000333')
    comment_crawler.find_by_date(START_DATE, END_DATE)
    comment_crawler.crawl_comment_info()
    print('=' * 60)
    print('评论冒烟测试结束，数据写入 comment_info.comment_000333')
