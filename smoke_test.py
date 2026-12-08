# -*- coding: utf-8 -*-
"""最小冒烟测试：只抓 000333 股吧第 1 页帖子，用来验证环境是否可用。

用法：
    python smoke_test.py

预期：弹出一个 Chrome 窗口，加载股吧列表页，打印进度 100% 和抓取条数，
      数据写入 MongoDB 的 post_info.post_000333 集合。

注意：这一步只验证"帖子列表"，不会抓评论。
"""
from crawler import PostCrawler

if __name__ == '__main__':
    print('=' * 60)
    print('冒烟测试：000333 股吧，第 1 页（约 80 条帖子）')
    print('=' * 60)
    post_crawler = PostCrawler('000333')
    post_crawler.crawl_post_info(1, 1)
    print('=' * 60)
    print('冒烟测试结束。若上方打印了"成功爬取 ... 共 N 页"，说明环境可用。')
