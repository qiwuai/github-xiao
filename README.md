# 东方财富股吧爬虫

> 本项目基于 [zcyeee/EastMoney_Crawler](https://github.com/zcyeee/EastMoney_Crawler) 架构重构与增强。

基于 Selenium 与 MongoDB 的东方财富股吧定向数据采集工具，支持普通个股（6 位股票代码）与指数吧（如上证指数吧 `zssh000001`、深证成指吧 `zssz399001`）的**发帖列表**、**帖子正文**及**一/二级评论**采集。

## 核心特性

- **交互式菜单 + 一键续跑**：运行 `python main.py` 按提示操作，无需修改源码；自动记录上次任务设置到 `.last_task.json`，中途中断后直接按回车或执行 `python main.py -r` 即可一键继续。
- **高效内嵌 JSON 解析**：列表页直接解析内嵌 `var article_list`（单次请求获取 80 条含精确到秒时间的元数据），详情页解析 `var post_article` 提取纯文本正文；提供“仅列表”与“列表 + 正文”两种模式，支持先采列表、后续按日期自动回填缺失正文。
- **二分定位与双页边界确认**：按日期区间采集时通过倍增 + 二分查找自动定位起始页，剔除置顶老帖干扰，并在起始页与结束边界进行双页交叉核验。
- **区间化断点续采 + 二分空洞自愈**：采集进度以已覆盖时间闭区间列表持久化在 `_crawl_progress` 中；启动时对数据库执行毫秒级二分空洞检测，若发现断档空洞会自动修正进度并纳入补采队列。
- **登录态复用与人工介入接管**：支持通过内置登录流程持久化 Chrome 配置目录以减少滑块验证；遇到风控拦截时自动暂停并提示人工处理后继续（多线程下自动加锁串行交互）。
- **幂等存储与工程化工具**：帖子与评论均具备确定性幂等主键，自动创建常用索引；日志滚动写入 `logs/crawler.log`；内置二分空洞体检脚本与流式 CSV 导出脚本。

## 项目结构

| 文件 | 说明 |
| --- | --- |
| `main.py` | 交互式启动入口，支持 4 种采集模式、登录会话保存及 `--resume` 一键续跑 |
| `crawler.py` | 核心采集模块，包含 `PostCrawler`、`CommentCrawler`、`PostDetailCrawler` 与滚动日志配置 |
| `guba_parser.py` | 纯解析模块，负责内嵌 JSON 提取、HTML 转纯文本、数值单位换算与评论幂等键生成 |
| `driver_factory.py` | Chrome / chromedriver 统一工厂，集中管理反自动化参数与 `stealth.min.js` UTF-8 缓存注入 |
| `mongodb.py` | MongoDB 连接池封装、幂等批量写入、自动建索引、区间进度管理及二分空洞检测 |
| `check_data.py` | 数据体检脚本，查看库内集合统计并执行二分日期空洞扫描 |
| `export_csv.py` | 游标流式导出 CSV（UTF-8 BOM，Excel 直接打开不乱码，支持百万级数据低内存导出） |
| `smoke_test.py` / `comment_test.py` | 发帖与评论最小冒烟测试脚本 |
| `tests/test_core.py` | 核心解析、区间续采、二分空洞检测与任务记忆单元测试 |
| `stealth.min.js` | 通过 CDP 注入的反自动化检测脚本 |

## 环境准备

### 1. 安装 Python 依赖

支持 Python 3.8+，项目仅依赖 `selenium` 与 `pymongo`：

```bash
python -m pip install -r requirements.txt
```

### 2. 启动 MongoDB

确保本地（或远程）MongoDB 服务正常运行。默认连接 `localhost:27017`，可通过环境变量覆盖：

```bash
# Windows PowerShell 示例
$env:MONGO_HOST = "localhost"
$env:MONGO_PORT = "27017"
# 或直接使用连接串（优先级更高，支持鉴权）
$env:MONGO_URI  = "mongodb://user:pass@localhost:27017"
```

采集数据将自动写入 `post_info`（帖子）与 `comment_info`（评论）数据库，并在首次运行时自动创建索引。

### 3. 配置 Chrome 与 chromedriver

`driver_factory.py` 默认读取内置路径；若路径不存在，Selenium 4 会自动通过 Selenium Manager 管理驱动。推荐将专用便携版 Chrome 与同大版本 chromedriver 路径通过环境变量指定：

```bash
# Windows PowerShell 示例
$env:CHROME_BINARY     = "F:\work\chrome\chrome-win64\chrome.exe"
$env:CHROMEDRIVER      = "F:\work\chrome\chromedriver-win64\chromedriver.exe"
$env:CHROME_PROFILE    = "F:\work\chrome\profile"
# 可选：自定义 User-Agent（默认使用浏览器原生 UA）
$env:CHROME_USER_AGENT = ""
```

## 使用指南

### 1. 启动交互式爬虫

```bash
python main.py
```

主菜单功能如下：
1. **爬发帖信息（按页码）**：按起始页 ~ 结束页批量采集帖子元数据。
2. **爬评论信息（按日期范围）**：从已入库帖子中筛选 `comment_num > 0` 的帖子抓取一级与二级评论。
3. **续爬评论（按 `_id` 范围）**：按帖子 `_id` 区间定点续采评论。
4. **爬帖子完整数据（按日期范围）**：推荐模式，自动二分定位起始页，支持“仅列表”与“列表 + 正文”两种方式。
5. **登录（保存会话）**：打开浏览器手动登录东方财富，会话保存在配置目录中供后续采集复用。
6. **一键继续 / 重跑上次任务**：免填参数直接按 `.last_task.json` 继续；若上次任务中途中断，打开菜单直接按回车即可启动。

命令行零交互一键续跑：

```bash
python main.py -r
# 或
python main.py --resume
```

### 2. 数据体检与空洞检测

```bash
# 扫描所有集合概况与日期空洞
python check_data.py

# 指定集合与日期范围做二分空洞检测
python check_data.py post_zssh000001 2023-01-01 2023-12-31
```

### 3. 流式导出 CSV

```bash
python export_csv.py                       # 默认导出 post_000333
python export_csv.py post_zssh000001       # 导出为 post_zssh000001.csv
python export_csv.py comment_000333 out.csv
```

### 4. 运行测试

```bash
# 运行全部单元测试（无需启动浏览器或连接线上站点）
python -m unittest discover -s tests -v

# 最小冒烟测试（实际抓取 000333 第 1 页）
python smoke_test.py
```

## 数据表结构

### 帖子集合：`post_info.post_{symbol}`

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `_id` | int | 帖子唯一 ID（业务主键，幂等去重） |
| `post_title` | string | 帖子标题 |
| `post_content` | string | 帖子纯文本正文（仅“列表 + 正文”模式包含） |
| `content_status` | string | 正文状态：`ok`（已抓正文）或 `skipped`（仅列表，可后续自动回填） |
| `post_date` | string | 发帖日期 `YYYY-MM-DD` |
| `post_time` | string | 发帖时间 `HH:MM:SS` |
| `post_publish_time` | string | 完整发帖时间 `YYYY-MM-DD HH:MM:SS` |
| `post_view` | int | 阅读数（数值型） |
| `comment_num` | int | 评论数（数值型） |
| `post_author` | string | 发帖人昵称 |
| `post_url` | string | 帖子详情页链接 |
| `bar_name` / `origin_bar` | string | 股吧名称与来源吧代码 |
| `crawled_at` | datetime | 采集入库时间 |

### 评论集合：`comment_info.comment_{symbol}`

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `_id` / `comment_key` | string | 确定性幂等主键（优先使用原生 `reply_id`，重跑不重复） |
| `post_id` | int | 关联 `post_info.post_{symbol}._id` |
| `comment_content` | string | 评论内容 |
| `comment_like` | int | 点赞数（数值型） |
| `comment_date` | string | 评论日期 |
| `comment_time` | string | 评论时间 `HH:MM` |
| `sub_comment` | int | 层级标记：`0` 一级评论，`1` 二级评论 |
| `crawled_at` | datetime | 采集入库时间 |
