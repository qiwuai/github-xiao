# -*- coding: utf-8 -*-
"""核心纯逻辑与边界用例单元测试（无需启动真实 Chrome 或连接线上站点）。"""
import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from crawler import PostDetailCrawler
from guba_parser import (
    CommentParser,
    extract_article_list,
    extract_post_article,
    html_to_text,
    parse_count_number,
)
import main as main_entry
from mongodb import (
    MongoAPI,
    binary_detect_holes,
    merge_ranges,
    subtract_range,
    uncovered_subranges,
)


class TestParserHelpers(unittest.TestCase):

    def test_parse_count_number(self):
        self.assertEqual(parse_count_number('0'), 0)
        self.assertEqual(parse_count_number('点赞'), 0)
        self.assertEqual(parse_count_number(''), 0)
        self.assertEqual(parse_count_number(None), 0)
        self.assertEqual(parse_count_number('128'), 128)
        self.assertEqual(parse_count_number('1.25万'), 12500)
        self.assertEqual(parse_count_number('2亿'), 200000000)
        self.assertEqual(parse_count_number(356), 356)

    def test_html_to_text(self):
        raw = '<div class="x"><p>第一段&nbsp;内容</p><br/><script>alert(1)</script><p>第二段 &amp; 结束</p></div>'
        self.assertEqual(html_to_text(raw), '第一段 内容\n\n第二段 & 结束')

    def test_extract_post_article_with_nested_braces(self):
        html = (
            '<html><script>'
            'var post_article = {"post_id": 1806081944, "post_title": "测试{标题}", '
            '"post_content": "<p>正文\\"{引号}\\"}</p>", "post_publish_time": "2026-12-05 00:37:36"};'
            'var other = 1;'
            '</script></html>'
        )
        article = extract_post_article(html)
        self.assertIsNotNone(article)
        self.assertEqual(article['post_id'], 1806081944)
        self.assertEqual(article['post_title'], '测试{标题}')
        self.assertEqual(html_to_text(article['post_content']), '正文"{引号}"}')

    def test_extract_article_list(self):
        html = (
            '<script>var article_list = {"rc": 1, "count": 160, "bar_code": "000333", '
            '"bar_name": "美的集团", "re": [{"post_id": 1001, "post_title": "好股", '
            '"post_publish_time": "2026-12-05 10:20:30", "post_click_count": 50, '
            '"post_comment_count": 3, "user_nickname": "股友A", "stockbar_code": "000333", '
            '"post_top_status": 0}]};</script>'
        )
        payload = extract_article_list(html)
        self.assertIsNotNone(payload)
        self.assertEqual(payload['count'], 160)
        self.assertEqual(len(payload['re']), 1)

    def test_pinned_2010_post_does_not_pollute_page_oldest(self):
        """回归测试：第 1 页含有 2010 年置顶老帖时，oldest 绝不能被污染成 2010 年。"""
        payload = {
            'rc': 1,
            'count': 9600000,
            'bar_code': 'zssh000001',
            'bar_name': '上证指数',
            're': [
                {
                    'post_id': 999,
                    'post_title': '2010年置顶公告',
                    'post_publish_time': '2010-05-06 17:45:21',
                    'post_click_count': 999999,
                    'post_comment_count': 888,
                    'user_nickname': '官方',
                    'stockbar_code': 'zssh000001',
                    'post_top_status': 1,
                },
                {
                    'post_id': 2002,
                    'post_title': '今日新帖1',
                    'post_publish_time': '2026-12-09 15:40:00',
                    'post_click_count': 10,
                    'post_comment_count': 1,
                    'user_nickname': '股友1',
                    'stockbar_code': 'zssh000001',
                    'post_top_status': 0,
                },
                {
                    'post_id': 2001,
                    'post_title': '今日新帖2',
                    'post_publish_time': '2026-12-09 15:30:00',
                    'post_click_count': 5,
                    'post_comment_count': 0,
                    'user_nickname': '股友2',
                    'stockbar_code': 'zssh000001',
                    'post_top_status': 0,
                },
            ],
        }
        html = '<script>var article_list = ' + json.dumps(payload) + ';</script>'
        crawler = PostDetailCrawler('zssh000001')
        listing = crawler.parse_list_page(html, 1)
        self.assertEqual(len(listing['posts']), 2)
        self.assertEqual(listing['oldest'], '2026-12-09 15:30:00')
        self.assertEqual(listing['newest'], '2026-12-09 15:40:00')

    def test_comment_idempotent_key(self):
        k1 = CommentParser.build_comment_key(100, False, '998877', '2026-12-01', '12:00', '支持', 1)
        k2 = CommentParser.build_comment_key(100, False, '998877', '2026-12-01', '12:00', '支持', 2)
        self.assertEqual(k1, '100_998877')
        self.assertEqual(k1, k2)

        f1 = CommentParser.build_comment_key(100, False, '', '2026-12-01', '12:00', '支持', 1)
        f1_again = CommentParser.build_comment_key(100, False, '', '2026-12-01', '12:00', '支持', 1)
        f2 = CommentParser.build_comment_key(100, False, '', '2026-12-01', '12:00', '支持', 2)
        self.assertEqual(f1, f1_again)
        self.assertNotEqual(f1, f2)


class TestRangeAndBinaryHoleDetection(unittest.TestCase):

    def test_crawl_old_year_then_new_year_not_skipped(self):
        covered = merge_ranges([], '2022-01-01 00:00:00', '2022-12-31 23:59:59')
        gaps = uncovered_subranges(covered, '2023-01-01 00:00:00', '2023-12-31 23:59:59')
        self.assertEqual(gaps, [('2023-01-01 00:00:00', '2023-12-31 23:59:59')])

    def test_partial_interrupted_range_resumes_only_remaining(self):
        covered = merge_ranges([], '2023-06-15 14:00:00', '2023-12-31 23:59:59')
        gaps = uncovered_subranges(covered, '2023-01-01 00:00:00', '2023-12-31 23:59:59')
        self.assertEqual(gaps, [('2023-01-01 00:00:00', '2023-06-15 14:00:00')])

    def test_spanning_across_already_covered_middle_year(self):
        covered = merge_ranges([], '2022-01-01 00:00:00', '2022-12-31 23:59:59')
        gaps = uncovered_subranges(covered, '2021-01-01 00:00:00', '2023-12-31 23:59:59')
        self.assertEqual(gaps, [
            ('2021-01-01 00:00:00', '2022-01-01 00:00:00'),
            ('2022-12-31 23:59:59', '2023-12-31 23:59:59'),
        ])

    def test_subtract_range_carves_out_false_coverage(self):
        ranges = [['2022-11-24 14:26:21', '2023-08-31 23:59:59']]
        carved = subtract_range(ranges, '2023-01-01 00:00:00', '2023-04-27 23:59:59')
        self.assertEqual(carved, [
            ['2022-11-24 14:26:21', '2023-01-01 00:00:00'],
            ['2023-04-27 23:59:59', '2023-08-31 23:59:59'],
        ])

    def test_binary_detect_holes_finds_exact_jan_to_apr_gap(self):
        """模拟数据库只有 2023-01-01 和 2023-04-27~2023-12-31 数据，二分检测应精准找出 01-02~04-26 空洞。"""
        def fake_has_data(d1: str, d2: str) -> bool:
            # 区间与 '2023-01-01' 有交集，或与 ['2023-04-27', '2023-12-31'] 有交集时返回 True
            if d1 <= '2023-01-01' <= d2:
                return True
            if max(d1, '2023-04-27') <= min(d2, '2023-12-31'):
                return True
            return False

        holes = binary_detect_holes('2023-01-01', '2023-12-31', fake_has_data, min_hole_days=3)
        self.assertEqual(holes, [('2023-01-02', '2023-04-26')])

    def test_binary_detect_holes_when_entire_range_is_empty(self):
        holes = binary_detect_holes('2023-05-01', '2023-05-02', lambda d1, d2: False, min_hole_days=3)
        self.assertEqual(holes, [('2023-05-01', '2023-05-02')])


class TestMongoAPISemantics(unittest.TestCase):

    def _make_mock_api(self) -> MongoAPI:
        api = MongoAPI.__new__(MongoAPI)
        api.db_name = 'test_db'
        api.collection_name = 'test_col'
        api.collection = MagicMock()
        api.database = MagicMock()
        return api

    def test_insert_many_empty_list_does_not_raise(self):
        api = self._make_mock_api()
        self.assertEqual(api.insert_many([]), 0)
        api.collection.insert_many.assert_not_called()

    def test_update_one_strips_immutable_id_from_set(self):
        api = self._make_mock_api()
        api.update_one({'_id': 123, 'post_content': 'abc', 'content_status': 'ok'})
        api.collection.update_one.assert_called_once_with(
            {'_id': 123},
            {'$set': {'post_content': 'abc', 'content_status': 'ok'}},
            upsert=True,
        )

    def test_list_only_does_not_block_later_content_crawl(self):
        api = self._make_mock_api()
        api.get_progress = MagicMock(return_value={
            'list_ranges': [['2023-01-01 00:00:00', '2023-12-31 23:59:59']],
            'content_ranges': [],
        })
        self.assertEqual(
            api.get_uncovered_date_ranges('k', '2023-01-01', '2023-12-31', with_content=False, verify_db=False),
            [],
        )
        self.assertEqual(
            api.get_uncovered_date_ranges('k', '2023-01-01', '2023-12-31', with_content=True, verify_db=False),
            [('2023-01-01', '2023-12-31')],
        )

    def test_audit_and_heal_progress_auto_recovers_missing_hole(self):
        api = self._make_mock_api()
        api.get_progress = MagicMock(return_value={
            'list_ranges': [['2022-11-24 14:26:21', '2023-08-31 23:59:59']],
            'content_ranges': [],
        })
        api.set_progress = MagicMock()

        def fake_has_posts(d1, d2, with_content=False):
            if d1 <= '2023-01-01' <= d2:
                return True
            if max(d1, '2023-04-27') <= min(d2, '2023-08-31'):
                return True
            if max(d1, '2022-11-24') <= min(d2, '2022-12-31'):
                return True
            return False

        api.has_posts_in_date_range = fake_has_posts
        gaps = api.get_uncovered_date_ranges('k', '2023-01-01', '2023-08-31', with_content=False, verify_db=True)
        # 应自动检出 01-02~04-26 空洞并外扩 1 天生成 2023-01-01 ~ 2023-04-27 待补采区间
        self.assertEqual(gaps, [('2023-01-01', '2023-04-27')])
        api.set_progress.assert_called_once()


class TestLastTaskPersistence(unittest.TestCase):

    def test_save_load_and_build_last_task(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            fake_path = os.path.join(tmpdir, '.last_task.json')
            with patch.object(main_entry, 'LAST_TASK_FILE', fake_path):
                record = {
                    'task_type': 'post_details',
                    'codes': ['zssh000001'],
                    'params': {
                        'start_date': '2023-01-01',
                        'end_date': '2023-12-31',
                        'with_content': False,
                        'interval': 0.2,
                    },
                    'multithread': False,
                    'summary': ['模式：仅列表'],
                    'status': 'interrupted',
                }
                main_entry.save_last_task(record)
                loaded = main_entry.load_last_task()
                self.assertIsNotNone(loaded)
                self.assertEqual(loaded['codes'], ['zssh000001'])
                self.assertIn('未完成/已中断', main_entry.format_last_task_brief(loaded))

                summary, tasks, mt = main_entry.build_tasks_from_record(loaded)
                self.assertFalse(mt)
                self.assertEqual(len(tasks), 1)
                func, args = tasks[0]
                self.assertEqual(func, main_entry.post_detail_thread)
                self.assertEqual(args, ('zssh000001', '2023-01-01', '2023-12-31', False, 0.2))


if __name__ == '__main__':
    unittest.main()
