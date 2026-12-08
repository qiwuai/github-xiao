# -*- coding: utf-8 -*-
"""统一创建 Chrome 浏览器实例。

把 Chrome 与 chromedriver 的路径集中在一处，避免在 PostCrawler / CommentCrawler /
PostParser 里各写一份。两者的大版本必须一致，否则 chromedriver 会拒绝启动浏览器。

路径优先级：环境变量 > 下面的默认值。
    set CHROME_BINARY=F:\path\to\chrome.exe
    set CHROMEDRIVER=F:\path\to\chromedriver.exe
"""
import os

from selenium import webdriver
from selenium.webdriver.chrome.service import Service

# 便携版 Chrome 与配套 chromedriver（当前均为 160.0.8171.0）
DEFAULT_CHROME_BINARY = r'F:\work\chrome\chrome-win64\chrome-win64\chrome.exe'
DEFAULT_CHROMEDRIVER = r'F:\work\chrome\chromedriver-win64\chromedriver-win64\chromedriver.exe'

# 持久化浏览器配置目录：登录一次后 cookie 留在这里，后续采集自动复用
DEFAULT_PROFILE_DIR = r'F:\work\chrome\profile'

USER_AGENT = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) '
              'Chrome/111.0.0.0 Safari/537.36')


def chrome_binary() -> str:
    return os.environ.get('CHROME_BINARY') or DEFAULT_CHROME_BINARY


def chromedriver_binary() -> str:
    return os.environ.get('CHROMEDRIVER') or DEFAULT_CHROMEDRIVER


def profile_dir() -> str:
    return os.environ.get('CHROME_PROFILE') or DEFAULT_PROFILE_DIR


def create_driver(persist_profile: bool = True):
    """新建一个 Chrome 实例。

    persist_profile=True 时使用固定的配置目录，登录状态可跨运行保留；
    同一目录同时只能被一个 Chrome 使用，多线程采集时需改为 False。
    """
    options = webdriver.ChromeOptions()
    options.add_argument('lang=zh_CN.UTF-8')
    options.add_argument(f'user-agent="{USER_AGENT}"')
    # 便携版 Chrome 在部分环境下其自带沙箱会拒绝访问自身可执行文件：
    #   Sandbox cannot access executable ... (0x5) 拒绝访问
    # 后果是网络进程启动即崩溃，页面加载成空白（表现为"一条帖子都找不到"）。
    # 下面几个参数是自动化场景的常规做法，能绕开该问题。
    options.add_argument('--no-sandbox')
    options.add_argument('--disable-gpu')
    options.add_argument('--disable-dev-shm-usage')
    options.add_argument('--no-first-run')

    if persist_profile:
        path = profile_dir()
        try:
            os.makedirs(path, exist_ok=True)
            options.add_argument('--user-data-dir={}'.format(path))
        except OSError:
            print('无法创建浏览器配置目录 {}，改用临时配置'.format(path))

    binary = chrome_binary()
    if os.path.exists(binary):
        options.binary_location = binary

    driver_path = chromedriver_binary()
    service = Service(driver_path) if os.path.exists(driver_path) else Service()

    return webdriver.Chrome(service=service, options=options)
