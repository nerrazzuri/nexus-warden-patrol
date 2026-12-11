"""D1 Ultra(W)适配器(MP-ULTRA-01 骨架 → MP-ULTRA-02 接 SDK)。导入时登记它自己的能力档案。"""
from __future__ import annotations

from nexwar_adapter_d1ultra.profile import D1ULTRA, register_profile

register_profile()

__all__ = ["D1ULTRA"]
