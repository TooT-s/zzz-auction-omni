"""应用工厂：一条龙在插件管理页的注册入口。"""
from __future__ import annotations

from typing import TYPE_CHECKING

from one_dragon.base.operation.application.application_config import ApplicationConfig
from one_dragon.base.operation.application.application_factory import ApplicationFactory
from one_dragon.base.operation.application_base import Application

from . import const

if TYPE_CHECKING:
    from zzz_od.context.zzz_context import ZContext


class AuctionOmniFactory(ApplicationFactory):
    def __init__(self, ctx: "ZContext") -> None:
        ApplicationFactory.__init__(self, const)
        self.ctx: "ZContext" = ctx

    def create_application(self, instance_idx: int, group_id: str) -> Application:
        from .app import AuctionOmniApp

        return AuctionOmniApp(ctx=self.ctx, config=self.create_config(instance_idx, group_id))

    def create_config(self, instance_idx: int, group_id: str) -> ApplicationConfig:
        from .config import AuctionOmniConfig

        return AuctionOmniConfig(instance_idx=instance_idx, group_id=group_id)
