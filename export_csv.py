# -*- coding: utf-8 -*-
"""把 MongoDB 集合导出为 CSV，用 Excel 直接打开（UTF-8 BOM，中文不乱码）。

用法：
    python export_csv.py                       # 默认导出 post_000333
    python export_csv.py post_000333 out.csv   # 指定集合与输出文件名
    python export_csv.py comment_000333        # 导出评论

说明：这是 ComPass 显示异常时的兜底手段，也能用于交付数据。
"""
import csv
import sys

from pymongo import MongoClient

DB_NAME = 'post_info'
DEFAULT_COLLECTION = 'post_000333'


def export(collection_name: str, out_path: str) -> None:
    col = MongoClient('localhost', 27017)[DB_NAME][collection_name]
    docs = list(col.find())
    if not docs:
        print(f'{DB_NAME}.{collection_name} 里没有数据')
        return

    fields = []
    for doc in docs:
        for key in doc:
            if key not in fields:
                fields.append(key)

    # utf-8-sig 会写入 BOM，Excel 双击打开时按 UTF-8 解码，中文不会乱码
    with open(out_path, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(docs)

    print(f'已导出 {len(docs)} 条 -> {out_path}')
    print(f'字段: {", ".join(fields)}')


if __name__ == '__main__':
    collection = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_COLLECTION
    # 评论集合放在 comment_info 库里，这里按名字自动切换
    if collection.startswith('comment_'):
        DB_NAME = 'comment_info'
    output = sys.argv[2] if len(sys.argv) > 2 else f'{collection}.csv'
    export(collection, output)
