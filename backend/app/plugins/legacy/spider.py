"""采集框架入口（还原自原版 MediaSpider 内置脚本）。

原版把 `backend/scripts/spider.py` 随 exe 打包（--add-data），使采集脚本里的
`from spider import SpiderFramework, KEYS` 在打包后依然可用。此处按当前项目的
包结构做等价适配：导出的仍是同一套框架 API（含原版的 Excel、冷却、风控检测能力）。

用法：
    from spider import SpiderFramework, KEYS

    spider = SpiderFramework()
    spider.goto("file:///demo.html")
    spider.extract("//h1")
    spider.excel_newline()

    spider.keyboard(KEYS.Enter)
    spider.keyboard("Ctrl+C")
"""

from backend.app.spider.framework import KEYS, SpiderFramework

__all__ = ["SpiderFramework", "KEYS"]
