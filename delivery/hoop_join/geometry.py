"""最小坐标刻度（tick grid）与近刻度容差。

两台机器的物理量统一用 pyembroidery 内部单位（1/10 mm）表达，但各自的
最小坐标刻度不同：

* DST 机：原生 0.1 mm 步进（tick = 1 个内部单位）；
* G-code 机：mm 刻度，写出时按 1 mm（10 个内部单位）量化。

判断"读回点是否对应某个原针"时，不能用精确等值，必须按读回机器自身的
刻度做近刻度匹配，并允许半个 tick 的量化误差，再叠加夹具对齐许可。
"""

# 容差模式：近允许刻度（nearest allowed tick）。
TOL_MODE_NEAREST = "nearest_allowed_tick"

# pyembroidery 内部单位与毫米换算。
UNITS_PER_MM = 10.0


class TickGrid:
    """描述一台机器的最小坐标刻度。

    tick       -- 单轴最小步进，内部单位（0.1mm 机=1，1mm 机=10）
    alignment  -- 夹具对齐许可（内部单位，两轴同值，可按轴给元组）
    extra      -- 额外的非刻度容差（内部单位，默认 0）
    """

    def __init__(self, tick, alignment=0.0, extra=0.0):
        if tick <= 0:
            raise ValueError("tick must be positive")
        self.tick = float(tick)
        if isinstance(alignment, (tuple, list)):
            self.alignment = (float(alignment[0]), float(alignment[1]))
        else:
            self.alignment = (float(alignment), float(alignment))
        self.extra = float(extra)

    def snap(self, value):
        """把坐标量化到本机最近的允许刻度，返回量化后的值。"""
        t = self.tick
        return round(value / t) * t

    def quantize_error(self, value):
        """该值到本机最近允许刻度的距离（内部单位，非负）。"""
        return abs(value - self.snap(value))

    def match_radius(self, axis=None):
        """近刻度匹配半径：半个 tick（量化误差上界）+ 夹具对齐许可 + 额外容差。"""
        if axis is None:
            align = max(self.alignment)
        else:
            align = self.alignment[axis]
        return 0.5 * self.tick + align + self.extra


def snap_distance(dx, dy, grid):
    """两点坐标差在给定刻度下、逐轴量化后的欧氏距离（内部单位）。"""
    ex = grid.quantize_error(dx)
    ey = grid.quantize_error(dy)
    return (ex * ex + ey * ey) ** 0.5


def near_tick(x1, y1, x2, y2, grid):
    """点 (x1,y1) 与 (x2,y2) 是否落在该刻度机器的近刻度邻域内。

    逐轴判定：坐标差不超过该轴的近刻度匹配半径。
    """
    rx = grid.match_radius(0)
    ry = grid.match_radius(1)
    return abs(x1 - x2) <= rx + 1e-9 and abs(y1 - y2) <= ry + 1e-9
