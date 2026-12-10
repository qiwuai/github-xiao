# -*- coding: utf-8 -*-
"""把 MongoDB 集合流式导出为 CSV，用 Excel 直接打开（UTF-8 BOM，中文不乱码）。

用法：
    python export_csv.py                       # 默认导出 post_000333
    python export_csv.py post_000333 out.csv   # 指定集合与输出文件名
    python export_csv.py comment_000333        # 导出评论

说明：采用游标分批流式写入，百万级文档也不会撑爆内存。
"""
import csv
import sys
from typing import List

from mongodb import MongoAPI

DEFAULT_COLLECTION = 'post_000333'

PREFERRED_POST_FIELDS = [
    '_id', 'post_date', 'post_time', 'post_publish_time', 'post_title',
    'post_content', 'post_view', 'comment_num', 'post_author',
    'bar_name', 'origin_bar', 'content_status', 'post_url', 'crawled_at',
]

PREFERRED_COMMENT_FIELDS = [
    '_id', 'comment_key', 'post_id', 'sub_comment', 'comment_date',
    'comment_time', 'comment_like', 'comment_content', 'crawled_at',
]


def _discover_fields(col, is_comment: bool, sample_limit: int = 1000) -> List[str]:
    """结合标准字段顺序与前 N 条样本动态发现表头，避免全表载入内存。"""
    preferred = PREFERRED_COMMENT_FIELDS if is_comment else PREFERRED_POST_FIELDS
    present_keys = set()
    extra_keys: List[str] = []

    for doc in col.find({}, limit=sample_limit):
        for key in doc.keys():
            present_keys.add(key)
            if key not in preferred and key not in extra_keys:
                extra_keys.append(key)

    fields = [k for k in preferred if k in present_keys] + extra_keys
    return fields


def export(collection_name: str, out_path: str) -> None:
    is_comment = collection_name.startswith('comment_')
    db_name = 'comment_info' if is_comment else 'post_info'
    db = MongoAPI(db_name, collection_name)
    col = db.collection

    fields = _discover_fields(col, is_comment=is_comment)
    if not fields:
        print(f'{db_name}.{collection_name} 里没有数据')
        return

    count = 0
    # utf-8-sig 会写入 BOM，Excel 双击打开时按 UTF-8 解码，中文不会乱码
    with open(out_path, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction='ignore')
        writer.writeheader()
        cursor = col.find().batch_size(2000)
        for doc in cursor:
            writer.writerow(doc)
            count += 1

    print(f'已流式导出 {count} 条 -> {out_path}')
    print(f'字段: {", ".join(fields)}')


if __name__ == '__main__':
    collection = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_COLLECTION
    output = sys.argv[2] if len(sys.argv) > 2 else f'{collection}.csv'
    export(collection, output)
