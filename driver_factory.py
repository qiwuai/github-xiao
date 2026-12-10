# -*- coding: utf-8 -*-
"""统一创建 Chrome 浏览器实例。

把 Chrome、chromedriver 路径与反自动化配置集中在一处，避免在各个爬虫类中重复维护。
两者的大版本必须一致，否则 chromedriver 会拒绝启动浏览器。

路径优先级：环境变量 > 下面的默认值。
    set CHROME_BINARY=F:\path\to\chrome.exe
    set CHROMEDRIVER=F:\path\to\chromedriver.exe
    set CHROME_PROFILE=F:\path\to\profile
    set CHROME_USER_AGENT=Mozilla/5.0 ...
"""
import logging
import os

from selenium import webdriver
from selenium.webdriver.chrome.service import Service

logger = logging.getLogger(__name__)

# 便携版 Chrome 与配套 chromedriver（若本地不存在则回退给 Selenium Manager 自动管理）
DEFAULT_CHROME_BINARY = r'F:\work\chrome\chrome-win64\chrome-win64\chrome.exe'
DEFAULT_CHROMEDRIVER = r'F:\work\chrome\chromedriver-win64\chromedriver-win64\chromedriver.exe'

# 持久化浏览器配置目录：登录一次后 cookie 留在这里，后续采集自动复用
DEFAULT_PROFILE_DIR = r'F:\work\chrome\profile'

_STEALTH_JS_CACHE = None


def chrome_binary() -> str:
    return os.environ.get('CHROME_BINARY') or DEFAULT_CHROME_BINARY


def chromedriver_binary() -> str:
    return os.environ.get('CHROMEDRIVER') or DEFAULT_CHROMEDRIVER


def profile_dir() -> str:
    return os.environ.get('CHROME_PROFILE') or DEFAULT_PROFILE_DIR


def _load_stealth_js() -> str:
    """读取并缓存 stealth.min.js（显式使用 UTF-8，避免 Windows GBK 解码报错）。"""
    global _STEALTH_JS_CACHE
    if _STEALTH_JS_CACHE is not None:
        return _STEALTH_JS_CACHE
    current_dir = os.path.dirname(os.path.abspath(__file__))
    js_path = os.path.join(current_dir, 'stealth.min.js')
    if not os.path.exists(js_path):
        _STEALTH_JS_CACHE = ''
        return _STEALTH_JS_CACHE
    with open(js_path, 'r', encoding='utf-8') as f:
        _STEALTH_JS_CACHE = f.read()
    return _STEALTH_JS_CACHE


def create_driver(persist_profile: bool = True, headless: bool = False,
                  inject_stealth: bool = True):
    """新建一个 Chrome 实例。

    persist_profile=True 时使用固定的配置目录，登录状态可跨运行保留；
    同一目录同时只能被一个 Chrome 使用，多线程采集或目录被占用时需改为 False。
    """
    options = webdriver.ChromeOptions()
    options.add_argument('--lang=zh-CN')

    # 默认保留真实 Chrome 原生 User-Agent，避免因引号或旧版本号（如 Chrome/111）与
    # 浏览器实际 sec-ch-ua / JS 指纹不一致而触发风控；仅在显式配置环境变量时覆盖。
    custom_ua = (os.environ.get('CHROME_USER_AGENT') or '').strip().strip('"').strip("'")
    if custom_ua:
        options.add_argument(f'--user-agent={custom_ua}')

    # 降低自动化特征暴露
    options.add_argument('--disable-blink-features=AutomationControlled')
    options.add_experimental_option('excludeSwitches', ['enable-automation'])
    options.add_experimental_option('useAutomationExtension', False)

    # 便携版 Chrome 在部分环境下其自带沙箱会拒绝访问自身可执行文件，需附加以下参数
    options.add_argument('--no-sandbox')
    options.add_argument('--disable-gpu')
    options.add_argument('--disable-dev-shm-usage')
    options.add_argument('--no-first-run')

    if headless:
        options.add_argument('--headless=new')

    if persist_profile:
        path = profile_dir()
        try:
            os.makedirs(path, exist_ok=True)
            options.add_argument(f'--user-data-dir={path}')
        except OSError as exc:
            logger.warning('无法创建浏览器配置目录 %s（%s），改用临时配置', path, exc)

    binary = chrome_binary()
    if os.path.exists(binary):
        options.binary_location = binary

    driver_path = chromedriver_binary()
    service = Service(driver_path) if os.path.exists(driver_path) else Service()

    driver = webdriver.Chrome(service=service, options=options)

    if inject_stealth:
        js = _load_stealth_js()
        if js:
            try:
                driver.execute_cdp_cmd('Page.addScriptToEvaluateOnNewDocument', {'source': js})
            except Exception as exc:
                logger.warning('注入 stealth.min.js 失败：%s', exc)

    return driver
