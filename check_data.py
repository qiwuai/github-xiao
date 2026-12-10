# -*- coding: utf-8 -*-
"""查看 MongoDB 存储概况与二分日期断档体检（用于排查漏爬空洞或进度不一致问题）。

用法：
    python check_data.py                                      # 体检所有数据库与集合
    python check_data.py post_zssh000001 2023-01-01 2023-12-31 # 指定集合与日期范围做二分空洞检测
"""
import os
import sys

from pymongo import ASCENDING, DESCENDING, MongoClient

from mongodb import MongoAPI

HOST = os.environ.get('MONGO_HOST') or 'localhost'
PORT = int(os.environ.get('MONGO_PORT') or 27017)

SKIP_DBS = {'admin', 'local', 'config'}


def inspect_post_collection(db_name: str, col_name: str,
                            req_start: str = '', req_end: str = '') -> None:
    api = MongoAPI(db_name, col_name, host=HOST, port=PORT)
    api.ensure_post_indexes()
    col = api.collection

    oldest_doc = col.find_one({'post_date': {'$ne': None}}, {'post_date': 1}, sort=[('post_date', ASCENDING)])
    newest_doc = col.find_one({'post_date': {'$ne': None}}, {'post_date': 1}, sort=[('post_date', DESCENDING)])
    if not oldest_doc or not newest_doc:
        return

    min_date = oldest_doc.get('post_date') or ''
    max_date = newest_doc.get('post_date') or ''
    content_cnt = col.count_documents({'content_status': 'ok'})
    print(f'      日期跨度: {min_date} ~ {max_date}  (已含正文: {content_cnt} 条)')

    if col_name.startswith('post_'):
        symbol = col_name[len('post_'):]
        prog = api.get_progress(f'post_detail_{symbol}')
        if prog:
            list_ranges = prog.get('list_ranges') or []
            content_ranges = prog.get('content_ranges') or []
            if list_ranges:
                print(f'      进度记录(列表): {list_ranges}')
            if content_ranges:
                print(f'      进度记录(正文): {content_ranges}')

    scan_start = req_start or min_date
    scan_end = req_end or max_date
    if len(scan_start) == 10 and len(scan_end) == 10 and scan_start <= scan_end:
        holes = api.find_db_date_holes(scan_start, scan_end, with_content=False, min_hole_days=3)
        if holes:
            print(f'      !! [二分检测告警] {scan_start} ~ {scan_end} 存在连续 >=3 天无数据空洞: {holes}')
        else:
            print(f'      [二分检测通过] {scan_start} ~ {scan_end} 内无连续 >=3 天的断档空洞')


def main():
    target_col = sys.argv[1] if len(sys.argv) > 1 else ''
    req_start = sys.argv[2] if len(sys.argv) > 2 else ''
    req_end = sys.argv[3] if len(sys.argv) > 3 else ''

    client = MongoClient(HOST, PORT, serverSelectionTimeoutMS=3000)
    info = client.admin.command('serverStatus')
    print(f'MongoDB {info["version"]}  host={info["host"]}  pid={info["pid"]}')
    print()

    any_data = False
    for db_name in sorted(client.list_database_names()):
        if db_name in SKIP_DBS:
            continue
        db = client[db_name]
        collections = db.list_collection_names()
        if not collections:
            continue
        if target_col and target_col not in collections:
            continue
        print(f'[{db_name}]')
        for name in sorted(collections):
            if target_col and name != target_col:
                continue
            col = db[name]
            count = col.estimated_document_count()
            any_data = any_data or count > 0
            print(f'  {name:24} {count:>8} 条')
            if count and name != '_crawl_progress':
                sample = col.find_one({}, {'post_title': 1, 'comment_content': 1}) or {}
                text = sample.get('post_title') or sample.get('comment_content') or ''
                if text:
                    print(f'      示例: {text[:40]}')
                if db_name == 'post_info' and name.startswith('post_'):
                    inspect_post_collection(db_name, name, req_start=req_start, req_end=req_end)
        print()

    if not any_data:
        print('!! 未找到任何数据。')


if __name__ == '__main__':
    main()
