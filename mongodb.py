# -*- coding: utf-8 -*-
"""MongoDB 访问封装：连接池复用、幂等批量写入、自动建索引、区间化进度与二分空洞核验。"""
from datetime import datetime, timedelta
import logging
import os
import threading
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

from pymongo import ASCENDING, DESCENDING, MongoClient
from pymongo.errors import BulkWriteError

logger = logging.getLogger(__name__)

_CLIENT_LOCK = threading.Lock()
_CLIENTS: Dict[Tuple[str, int, str], MongoClient] = {}
SequencePair = Tuple[str, str]


def _get_client(host: str, port: int) -> MongoClient:
    uri = (os.environ.get('MONGO_URI') or '').strip()
    key = (host, port, uri)
    with _CLIENT_LOCK:
        client = _CLIENTS.get(key)
        if client is None:
            if uri:
                client = MongoClient(uri)
            else:
                client = MongoClient(host=host, port=port)
            _CLIENTS[key] = client
        return client


def _date_to_ord(date_str: str) -> int:
    return datetime.strptime(date_str[:10], '%Y-%m-%d').toordinal()


def _ord_to_date(day_ord: int) -> str:
    return datetime.fromordinal(day_ord).strftime('%Y-%m-%d')


def shift_date(date_str: str, delta_days: int) -> str:
    dt = datetime.strptime(date_str[:10], '%Y-%m-%d') + timedelta(days=delta_days)
    return dt.strftime('%Y-%m-%d')


def merge_ranges(ranges: Iterable[SequencePair], new_start: str = '', new_end: str = '') -> List[List[str]]:
    """把新区间 [new_start, new_end] 合并进有序闭区间列表，返回合并后的 [[s, e], ...]。"""
    items: List[List[str]] = []
    for pair in (ranges or []):
        if isinstance(pair, (list, tuple)) and len(pair) == 2 and pair[0] and pair[1]:
            s, e = str(pair[0]), str(pair[1])
            if s <= e:
                items.append([s, e])
    if new_start and new_end and new_start <= new_end:
        items.append([str(new_start), str(new_end)])
    if not items:
        return []
    items.sort(key=lambda x: (x[0], x[1]))
    merged = [items[0]]
    for cur_s, cur_e in items[1:]:
        last = merged[-1]
        if cur_s <= last[1]:
            if cur_e > last[1]:
                last[1] = cur_e
        else:
            merged.append([cur_s, cur_e])
    return merged


def subtract_range(ranges: Iterable[SequencePair], cut_start: str, cut_end: str) -> List[List[str]]:
    """从有序闭区间列表中挖掉 [cut_start, cut_end]，用于剔除经数据库核验发现的虚假覆盖区间。"""
    normalized = merge_ranges(ranges)
    if not cut_start or not cut_end or cut_start >= cut_end:
        return normalized
    remained: List[List[str]] = []
    for cov_s, cov_e in normalized:
        if cov_e <= cut_start or cov_s >= cut_end:
            remained.append([cov_s, cov_e])
            continue
        if cov_s < cut_start:
            remained.append([cov_s, cut_start])
        if cov_e > cut_end:
            remained.append([cut_end, cov_e])
    return remained


def uncovered_subranges(ranges: Iterable[SequencePair], req_start: str, req_end: str) -> List[Tuple[str, str]]:
    """计算 [req_start, req_end] 中尚未被 ranges 覆盖的子区间。"""
    if req_start > req_end:
        return []
    normalized = merge_ranges(ranges)
    cursor = req_start
    gaps: List[Tuple[str, str]] = []
    for cov_s, cov_e in normalized:
        if cov_e <= cursor:
            continue
        if cov_s >= req_end:
            break
        if cov_s > cursor:
            gaps.append((cursor, min(cov_s, req_end)))
        if cov_e >= req_end:
            cursor = req_end
            break
        cursor = max(cursor, cov_e)
    if cursor < req_end:
        gaps.append((cursor, req_end))
    return [(s, e) for s, e in gaps if s < e]


def binary_detect_holes(start_date: str, end_date: str,
                        has_data_fn: Callable[[str, str], bool],
                        min_hole_days: int = 3) -> List[Tuple[str, str]]:
    """基于递归二分探测与二分边界搜索，快速找出 [start_date, end_date] 内连续无数据的空洞区间。

    has_data_fn(d1, d2) 返回闭区间 [d1, d2] 内是否存在至少 1 条数据（利用索引 find_one 仅需 <1ms）。
    - 若整段无数据，直接返回 [(start_date, end_date)]（即使长度 < min_hole_days 也能揪出整段假覆盖）；
    - 若局部存在 >= min_hole_days 的断档空洞，通过二分查找精确定位空洞起止日期。
    """
    o_start = _date_to_ord(start_date)
    o_end = _date_to_ord(end_date)
    if o_start > o_end:
        return []

    def _probe(o1: int, o2: int) -> bool:
        if o1 > o2:
            return False
        return bool(has_data_fn(_ord_to_date(o1), _ord_to_date(o2)))

    # 顶层整段二分双重校验：若整段完全无数据，不论天数长短直接报告整段缺失
    if not _probe(o_start, o_end):
        return [(start_date[:10], end_date[:10])]

    min_span = max(1, int(min_hole_days))

    def _search(o1: int, o2: int) -> List[Tuple[int, int]]:
        if o2 - o1 + 1 < min_span:
            return []
        if not _probe(o1, o2):
            return [(o1, o2)]

        mid = (o1 + o2) // 2
        half = (min_span - 1) // 2
        w1 = max(o1, mid - half)
        w2 = min(o2, w1 + min_span - 1)
        w1 = max(o1, w2 - min_span + 1)

        if not _probe(w1, w2):
            # 命中中心无数据窗口 -> 向左二分找空洞精确起点
            lo, hi = o1, w1
            while lo < hi:
                m = (lo + hi) // 2
                if not _probe(m, w1):
                    hi = m
                else:
                    lo = m + 1
            hole_s = lo

            # 向右二分找空洞精确终点
            lo, hi = w2, o2
            while lo < hi:
                m = (lo + hi + 1) // 2
                if not _probe(w2, m):
                    lo = m
                else:
                    hi = m - 1
            hole_e = lo

            found: List[Tuple[int, int]] = []
            found.extend(_search(o1, hole_s - 1))
            found.append((hole_s, hole_e))
            found.extend(_search(hole_e + 1, o2))
            return found

        found = []
        found.extend(_search(o1, mid - 1))
        found.extend(_search(mid + 1, o2))
        return found

    raw_holes = _search(o_start, o_end)
    if not raw_holes:
        return []

    # 合并相邻空洞
    raw_holes.sort()
    merged = [raw_holes[0]]
    for cur_s, cur_e in raw_holes[1:]:
        prev_s, prev_e = merged[-1]
        if cur_s <= prev_e + 1:
            merged[-1] = (prev_s, max(prev_e, cur_e))
        else:
            merged.append((cur_s, cur_e))
    return [(_ord_to_date(s), _ord_to_date(e)) for s, e in merged]


class MongoAPI(object):

    def __init__(self, db_name: str, collection_name: str,
                 host: Optional[str] = None, port: Optional[int] = None):
        self.host = host or os.environ.get('MONGO_HOST') or 'localhost'
        self.port = int(port or os.environ.get('MONGO_PORT') or 27017)
        self.db_name = db_name
        self.collection_name = collection_name
        self.client = _get_client(self.host, self.port)
        self.database = self.client[self.db_name]
        self.collection = self.database[self.collection_name]

    def ensure_post_indexes(self) -> None:
        """确保帖子集合常用查询索引存在。"""
        try:
            self.collection.create_index([('post_date', DESCENDING)])
            self.collection.create_index([('post_date', DESCENDING), ('comment_num', DESCENDING)])
            self.collection.create_index([('content_status', ASCENDING)])
        except Exception as exc:
            logger.warning('创建帖子集合索引失败 (%s): %s', self.collection_name, exc)

    def ensure_comment_indexes(self) -> None:
        """确保评论集合关联查询索引存在。"""
        try:
            self.collection.create_index([('post_id', ASCENDING)])
            self.collection.create_index([('post_id', ASCENDING), ('sub_comment', ASCENDING)])
        except Exception as exc:
            logger.warning('创建评论集合索引失败 (%s): %s', self.collection_name, exc)

    def insert_one(self, kv_dict: dict):
        if not kv_dict:
            return None
        return self.collection.insert_one(kv_dict)

    def insert_many(self, li_dict: list) -> int:
        """幂等批量写入：空列表安全返回 0；忽略重复主键（11000），其余错误记录告警。"""
        if not li_dict:
            return 0
        try:
            result = self.collection.insert_many(li_dict, ordered=False)
            return len(result.inserted_ids)
        except BulkWriteError as bwe:
            details = bwe.details or {}
            write_errors = details.get('writeErrors') or []
            non_dup = [err for err in write_errors if err.get('code') != 11000]
            if non_dup:
                logger.error(
                    '%s.%s 批量写入出现 %d 条非重复键错误，首条: %s',
                    self.db_name, self.collection_name, len(non_dup), non_dup[0]
                )
            return int(details.get('nInserted', 0))

    def find_one(self, query1=None, query2=None):
        return self.collection.find_one(query1 or {}, query2)

    def find(self, query1=None, query2=None):
        return self.collection.find(query1 or {}, query2)

    def find_first(self):
        return self.collection.find_one(sort=[('_id', ASCENDING)])

    def find_last(self):
        return self.collection.find_one(sort=[('_id', DESCENDING)])

    def count_documents(self, query: Optional[dict] = None) -> int:
        return self.collection.count_documents(query or {})

    def has_posts_in_date_range(self, start_date: str, end_date: str,
                                with_content: bool = False) -> bool:
        """利用 post_date 索引极速探测 [start_date, end_date] 内是否存在至少 1 条符合条件的帖子。"""
        query: dict = {'post_date': {'$gte': start_date[:10], '$lte': end_date[:10]}}
        if with_content:
            query['content_status'] = 'ok'
        return self.collection.find_one(query, {'_id': 1}) is not None

    def find_db_date_holes(self, start_date: str, end_date: str,
                           with_content: bool = False,
                           min_hole_days: int = 3) -> List[Tuple[str, str]]:
        """用二分法检测数据库在 [start_date, end_date] 内是否存在连续无数据的断档空洞。"""
        return binary_detect_holes(
            start_date=start_date[:10],
            end_date=end_date[:10],
            has_data_fn=lambda d1, d2: self.has_posts_in_date_range(d1, d2, with_content=with_content),
            min_hole_days=min_hole_days,
        )

    def existing_ids(self, ids: Iterable) -> Set:
        """返回给定 _id 中已经存在的部分，用于断点续爬时跳过已采集数据。"""
        id_list = list(ids)
        if not id_list:
            return set()
        cursor = self.collection.find({'_id': {'$in': id_list}}, {'_id': 1})
        return {doc['_id'] for doc in cursor}

    def existing_status_map(self, ids: Iterable) -> Dict[int, str]:
        """返回给定 _id 的 {id: content_status} 映射，便于识别仅抓了列表、尚缺正文的帖子。"""
        id_list = list(ids)
        if not id_list:
            return {}
        cursor = self.collection.find({'_id': {'$in': id_list}}, {'_id': 1, 'content_status': 1, 'post_content': 1})
        status_map: Dict[int, str] = {}
        for doc in cursor:
            status = doc.get('content_status')
            if not status:
                status = 'ok' if doc.get('post_content') else 'skipped'
            status_map[doc['_id']] = status
        return status_map

    def get_progress(self, key: str) -> dict:
        """读取采集进度（保存在同库的 _crawl_progress 集合里）。"""
        return self.database['_crawl_progress'].find_one({'_id': key}) or {}

    def set_progress(self, key: str, **fields) -> None:
        """写入采集进度。"""
        self.database['_crawl_progress'].update_one({'_id': key}, {'$set': fields}, upsert=True)

    def record_covered_range(self, key: str, start_ts: str, end_ts: str,
                             with_content: bool, **extra) -> None:
        """把已完整覆盖的时间闭区间 [start_ts, end_ts] 合并记录到进度集合。"""
        if not start_ts or not end_ts or start_ts > end_ts:
            return
        progress = self.get_progress(key)
        list_ranges = merge_ranges(progress.get('list_ranges') or [], start_ts, end_ts)
        updates = {'list_ranges': list_ranges}
        if with_content:
            content_ranges = merge_ranges(progress.get('content_ranges') or [], start_ts, end_ts)
            updates['content_ranges'] = content_ranges
        updates.update(extra)
        self.set_progress(key, **updates)

    def record_verified_empty_range(self, key: str, start_date: str, end_date: str) -> None:
        """记录经线上相邻页连续性验证确认为站点天然无帖的日期区间，避免下次误判为漏爬空洞。"""
        if not start_date or not end_date or start_date > end_date:
            return
        progress = self.get_progress(key)
        empty_ranges = merge_ranges(
            progress.get('verified_empty_ranges') or [],
            f'{start_date[:10]} 00:00:00',
            f'{end_date[:10]} 23:59:59',
        )
        self.set_progress(key, verified_empty_ranges=empty_ranges)

    def _audit_and_heal_progress(self, key: str, start_date: str, end_date: str,
                                 with_content: bool, min_hole_days: int = 3) -> dict:
        """用二分法对进度表声称已覆盖的区间做真实库数据核验；若发现断档空洞则自动修复进度表。"""
        progress = self.get_progress(key)
        list_ranges = merge_ranges(progress.get('list_ranges') or [])
        content_ranges = merge_ranges(progress.get('content_ranges') or [])
        verified_empty = merge_ranges(progress.get('verified_empty_ranges') or [])

        claimed = content_ranges if with_content else merge_ranges(list_ranges + content_ranges)
        if not claimed:
            return progress

        req_low_d, req_high_d = start_date[:10], end_date[:10]
        healed = False
        detected_holes: List[Tuple[str, str]] = []

        for cov_s, cov_e in claimed:
            inter_s = max(cov_s[:10], req_low_d)
            inter_e = min(cov_e[:10], req_high_d)
            if inter_s > inter_e:
                continue
            holes = self.find_db_date_holes(
                inter_s, inter_e, with_content=with_content, min_hole_days=min_hole_days
            )
            for h_s, h_e in holes:
                # 排除已在线上确认过站点天然无帖的区间
                unverified = uncovered_subranges(
                    verified_empty, f'{h_s} 00:00:00', f'{h_e} 23:59:59'
                )
                if not unverified:
                    continue
                # 左右各外扩 1 天，确保空洞边缘可能只爬了半天的残缺日期也被完整补齐
                pad_s = shift_date(h_s, -1)
                pad_e = shift_date(h_e, 1)
                cut_s = f'{pad_s} 00:00:00'
                cut_e = f'{pad_e} 23:59:59'
                list_ranges = subtract_range(list_ranges, cut_s, cut_e)
                content_ranges = subtract_range(content_ranges, cut_s, cut_e)
                detected_holes.append((h_s, h_e))
                healed = True

        if healed:
            logger.warning(
                '%s: 二分数据校验发现进度表记录的区间内存在数据库缺失空洞 %s，已自动修正进度并纳入补采！',
                self.collection_name, detected_holes,
            )
            self.set_progress(key, list_ranges=list_ranges, content_ranges=content_ranges)
            progress = dict(progress)
            progress['list_ranges'] = list_ranges
            progress['content_ranges'] = content_ranges

        return progress

    def get_uncovered_date_ranges(self, key: str, start_date: str, end_date: str,
                                  with_content: bool, verify_db: bool = True,
                                  min_hole_days: int = 3) -> List[Tuple[str, str]]:
        """返回 [start_date, end_date] 中尚未采集的 (sub_start_date, sub_end_date) 列表（从新到旧排序）。

        verify_db=True 时，会对进度表声称已覆盖的区间执行二分法数据库核验，自动揪出漏爬断档。
        """
        if verify_db:
            progress = self._audit_and_heal_progress(
                key, start_date, end_date, with_content=with_content, min_hole_days=min_hole_days
            )
        else:
            progress = self.get_progress(key)

        if with_content:
            ranges = progress.get('content_ranges') or []
        else:
            ranges = list(progress.get('list_ranges') or []) + list(progress.get('content_ranges') or [])

        req_low = f'{start_date} 00:00:00'
        req_high = f'{end_date} 23:59:59'
        raw_gaps = uncovered_subranges(ranges, req_low, req_high)
        date_gaps: List[Tuple[str, str]] = []
        for s_ts, e_ts in raw_gaps:
            d_start, d_end = s_ts[:10], e_ts[:10]
            if d_start <= d_end:
                if date_gaps and d_start <= date_gaps[-1][1]:
                    prev_s, prev_e = date_gaps[-1]
                    date_gaps[-1] = (min(prev_s, d_start), max(prev_e, d_end))
                else:
                    date_gaps.append((d_start, d_end))
        date_gaps.sort(key=lambda pair: pair[1], reverse=True)
        return date_gaps

    def update_one(self, filter_or_doc: dict, update_fields: Optional[dict] = None,
                   upsert: bool = True):
        """按过滤条件更新字段；若只传入一个含 _id 的字典，则自动以 _id 匹配并 $set 其余字段。"""
        if update_fields is None:
            if not filter_or_doc or '_id' not in filter_or_doc:
                raise ValueError('单参数调用 update_one 时字典必须包含 _id')
            doc_id = filter_or_doc['_id']
            payload = {k: v for k, v in filter_or_doc.items() if k != '_id'}
            if not payload:
                return None
            return self.collection.update_one({'_id': doc_id}, {'$set': payload}, upsert=upsert)
        payload = {k: v for k, v in update_fields.items() if k != '_id'}
        return self.collection.update_one(filter_or_doc, {'$set': payload}, upsert=upsert)

    def drop(self) -> None:
        self.collection.drop()
