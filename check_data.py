# -*- coding: utf-8 -*-
"""查看 MongoDB 里实际存了什么，用于排查"Compass 里看不到数据"这类问题。

用法：
    python check_data.py
"""
from pymongo import MongoClient

HOST = 'localhost'
PORT = 27017

SKIP_DBS = {'admin', 'local', 'config'}


def main():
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
        print(f'[{db_name}]')
        for name in sorted(collections):
            col = db[name]
            count = col.estimated_document_count()
            any_data = any_data or count > 0
            print(f'  {name:20} {count:>6} 条')
            if count:
                sample = col.find_one({}, {'post_title': 1, 'comment_content': 1})
                text = sample.get('post_title') or sample.get('comment_content') or ''
                print(f'      示例: {text[:40]}')
        print()

    if not any_data:
        print('!! 所有集合都是空的，说明数据没有写进这个实例。')


if __name__ == '__main__':
    main()
