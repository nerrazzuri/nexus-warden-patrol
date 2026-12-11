"""D1 Ultra 适配器骨架(MP-ULTRA-01)。导入时登记它自己的全 UNKNOWN 能力档案。"""
from __future__ import annotations

from nexwar_adapter_d1ultra.profile import D1ULTRA, register_profile

register_profile()

__all__ = ["D1ULTRA"]
