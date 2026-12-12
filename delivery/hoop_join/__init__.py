"""换框接合交付包：由原 pyembroidery 输入与新工位真实读回交叉核对，生成后段花样。"""

from .geometry import TickGrid, snap_distance, near_tick, TOL_MODE_NEAREST
from .ledger import PhysicalLedger, ST_DONE, ST_REMAIN, ST_MOVEMENT, ST_UNCLAIMED
from .reconcile import reconcile, ReconcileReport
from .builder import build_back_segment, BackSegment, JoinConflict

__all__ = [
    "TickGrid",
    "snap_distance",
    "near_tick",
    "TOL_MODE_NEAREST",
    "PhysicalLedger",
    "ST_DONE",
    "ST_REMAIN",
    "ST_MOVEMENT",
    "ST_UNCLAIMED",
    "reconcile",
    "ReconcileReport",
    "build_back_segment",
    "BackSegment",
    "JoinConflict",
]
