"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。

业务链路（business）含 /api/business/... 固定路径，必须先于通配的
资源路由 /api/{module}/{entry_id} 注册，否则单段端点会被动态路径抢先匹配。
"""
from __future__ import annotations

from app.routers import business, resource

ROUTERS = [business, resource]
