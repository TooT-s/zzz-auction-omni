"""拍卖大亨 · 全能一条龙（auction_omni）。

一个插件根内同时持有：行情监控、盘面/终拍感知、估值与决策、自动执行、
结果账本、看板与异常恢复。引擎实现位于 ``auction_omni.engine``（纯标准库 +
numpy），本文件所在目录只放一条龙适配层（节点、配置、桥、账本、巡检）。
"""

__all__ = ["const", "config", "factory", "app", "bridge", "intents", "watchdog"]
