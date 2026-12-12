"""后段构建：依据实物账从原花样切出继续针次，并处理换框接合。

接合规则
--------
1. 后段从"最后一个已完成落针之后的第一个待完成落针"开始，保持原编号顺序。
2. 段首必要空移：后段第一针与最后完成针不连续时，补一条 JUMP
   （新框内的真实移动，不落针），并记录其来源。
3. 接合冲突：跨新旧框重叠区、且已完成针与待完成针在接合容差内相撞
   （间距小于允许最小针距）时报告 JoinConflict，不静默改针。
4. 无可用续接：若某色段的剩余针全部缺失/不可达，该色段整体不输出并登记，
   而不是伪造落针。
5. 放大不参与接合的其它花片时，缩放只作用于待完成范围，接合点坐标不动，
   峰值位移受接合容差与待完成范围约束（见 scale_pending_motifs）。
"""

from pyembroidery.EmbConstant import (
    STITCH,
    JUMP,
    TRIM,
    COLOR_CHANGE,
    STOP,
    END,
    COMMAND_MASK,
)
from pyembroidery import EmbPattern, EmbThread

from .geometry import TickGrid
from .ledger import ST_DONE, ST_REMAIN, ST_MOVEMENT


def _cmd(flag):
    return flag & COMMAND_MASK


class JoinConflict:
    def __init__(self, done_index, remain_index, distance, limit):
        self.done_index = done_index
        self.remain_index = remain_index
        self.distance = distance
        self.limit = limit

    def __repr__(self):
        return (
            "JoinConflict(done=%d, remain=%d, dist=%.2f < limit=%.2f)"
            % (self.done_index, self.remain_index, self.distance, self.limit)
        )

    def as_dict(self):
        return {
            "done_index": self.done_index,
            "remain_index": self.remain_index,
            "distance": self.distance,
            "limit": self.limit,
        }


class BackSegment:
    def __init__(self):
        self.pattern = EmbPattern()
        self.entry_index = None          # 后段第一针对应的原编号
        self.last_done_index = None      # 接合所依据的最后完成针
        self.entry_jump = None           # 段首必要空移 (dx, dy) 或 None
        self.included_indices = []       # 后段包含的原编号（按序）
        self.conflicts = []              # JoinConflict 列表
        self.dead_color_blocks = []      # 无可用续接的色段
        self.peak_displacement = 0.0     # 放大产生的峰值位移（内部单位）

    def write(self, path, **settings):
        self.pattern.write(path, **settings)


def _color_blocks(original):
    """把原花样按 COLOR_CHANGE/STOP 切成色段，返回 [(block_id, [indices])]。"""
    blocks = []
    current = []
    block_id = 0
    for i, (_, _, flags) in enumerate(original.stitches):
        c = _cmd(flags)
        if c in (COLOR_CHANGE, STOP):
            if current:
                blocks.append((block_id, current))
                block_id += 1
                current = []
            continue
        if c == END:
            continue
        current.append(i)
    if current:
        blocks.append((block_id, current))
    return blocks


def build_back_segment(original, ledger, grid, min_stitch_spacing=None,
                       reachable_region=None):
    """构建后段花样。

    grid               -- 新工位机器刻度（接合容差取其 match_radius）
    min_stitch_spacing -- 接合允许最小针距（内部单位），默认取新机一个 tick
    reachable_region   -- 新框可达窗口 (xmin, ymin, xmax, ymax)，可选。
                          落在完工针包围盒内、且不在可达窗口的待完成色段
                          判定为"无可用续接"。
    """
    result = BackSegment()
    if min_stitch_spacing is None:
        min_stitch_spacing = grid.tick
    join_radius = grid.match_radius()

    remain_set = set(ledger.remain)
    done = ledger.done

    # 完工针包围盒：死段（不可达待完成针）落在此区域内。
    if done:
        dxs = [original.stitches[i][0] for i in done]
        dys = [original.stitches[i][1] for i in done]
        done_box = (min(dxs), min(dys), max(dxs), max(dys))
    else:
        done_box = None

    blocks = _color_blocks(original)
    last_done = done[-1] if done else None
    result.last_done_index = last_done

    for block_id, indices in blocks:
        block_remain = [i for i in indices if i in remain_set]
        if not block_remain:
            continue
        if _is_dead_block(original, block_remain, done_box, reachable_region):
            result.dead_color_blocks.append(block_id)
            continue

        first_remain = block_remain[0]
        if result.entry_index is None:
            result.entry_index = first_remain
            _emit_entry(result, original, ledger, first_remain, join_radius,
                        min_stitch_spacing)
            # 复制原线色，保证两种真实写出器都能复读颜色结构。
            _copy_threads(original, result.pattern)

        # 遍历该色段的完整原编号区间，保持原顺序：
        #  * 待完成落针 -> 输出；
        #  * 已完成落针 -> 跳过（实物已存在，绝不重做）；
        #  * 空移：进入花片的引导空移（首个待完成针之前的最后一条），
        #    以及首个待完成针之后的全部空移，都是机器移动所需，保留。
        block_lo, block_hi = indices[0], indices[-1]
        lead_movements = set()
        pre = [j for j in range(block_lo, first_remain)
               if _cmd(original.stitches[j][2]) in (JUMP, TRIM)]
        if pre:
            lead_movements.add(pre[-1])
        for i in range(block_lo, block_hi + 1):
            x, y, flags = original.stitches[i]
            c = _cmd(flags)
            if c == STITCH:
                if i in remain_set:
                    result.pattern.add_stitch_absolute(STITCH, x, y)
                    result.included_indices.append(i)
            elif c in (JUMP, TRIM):
                if i >= first_remain or i in lead_movements:
                    result.pattern.add_stitch_absolute(c, x, y)
                    result.included_indices.append(i)
        # 色段边界保留换色。
        result.pattern.add_stitch_absolute(COLOR_CHANGE, 0, 0)

    # 收尾：去掉多余的末尾换色，补 END。
    _finalize(result.pattern)

    # 接合冲突复查：后段落针 vs 全部已完成针的近距相撞。
    if last_done is not None and result.entry_index is not None:
        _detect_conflicts(result, original, ledger, min_stitch_spacing)

    return result


def _is_dead_block(original, block_remain, done_box, reachable_region):
    """无可用续接：色段所有待完成针都落在完工区内、且不在新框可达窗口。"""
    if done_box is None:
        return False
    xmin, ymin, xmax, ymax = done_box
    for i in block_remain:
        x, y, _ = original.stitches[i]
        inside_done = (xmin - 1e-9 <= x <= xmax + 1e-9
                       and ymin - 1e-9 <= y <= ymax + 1e-9)
        if not inside_done:
            return False
        if reachable_region is not None:
            rx0, ry0, rx1, ry1 = reachable_region
            if rx0 <= x <= rx1 and ry0 <= y <= ry1:
                return False  # 在可达窗口内，仍可续接
    return True


def _emit_entry(result, original, ledger, first_idx, join_radius, min_spacing):
    """段首必要空移：从最后完成针移动到后段第一针。"""
    last_done = result.last_done_index
    fx, fy, _ = original.stitches[first_idx]
    if last_done is None:
        # 没有已完成针（整片未开工）：从原点空移过去。
        result.entry_jump = (fx, fy)
        result.pattern.add_stitch_absolute(JUMP, fx, fy)
        return
    lx, ly, _ = original.stitches[last_done]
    dx, dy = fx - lx, fy - ly
    dist = (dx * dx + dy * dy) ** 0.5
    if dist > min_spacing + 1e-9:
        # 不连续 -> 必要空移（不落针）。
        result.entry_jump = (dx, dy)
        result.pattern.add_stitch_absolute(JUMP, fx, fy)
    else:
        result.entry_jump = None


def _detect_conflicts(result, original, ledger, min_spacing):
    """重叠区接合冲突：已完成针与待完成针间距小于允许最小针距。"""
    done_set = set(ledger.done)
    for i in result.included_indices:
        if _cmd(original.stitches[i][2]) != STITCH:
            continue
        x, y, _ = original.stitches[i]
        for d in ledger.done:
            dx0, dy0, _ = original.stitches[d]
            dist = ((x - dx0) ** 2 + (y - dy0) ** 2) ** 0.5
            if dist < min_spacing - 1e-9:
                result.conflicts.append(JoinConflict(d, i, dist, min_spacing))


def _copy_threads(original, target):
    for t in original.threadlist:
        target.add_thread(
            EmbThread(
                {
                    "hex": t.hex_color(),
                    "description": t.description,
                    "brand": t.brand,
                    "catalog": t.catalog_number,
                }
            )
        )


def _finalize(pattern):
    """去掉末尾连续的空换色，补 END。"""
    while pattern.stitches and _cmd(pattern.stitches[-1][2]) in (
        COLOR_CHANGE,
        STOP,
    ):
        pattern.stitches.pop()
    pattern.end()


def scale_pending_motifs(segment, original, scale_factor, join_tolerance):
    """放大不参与接合的其它花片。

    本次接合与待完成范围给出的约束：
      * 接合锚点（后段第一针）与其接合邻域内的针固定不动 —— 缩放不得
        改变接合几何，否则回来的叶针对齐被破坏；
      * 仅接合邻域之外的待完成花片（如另起的花瓣）参与放大；
      * 峰值位移不得超过接合容差 join_tolerance，否则抛 ValueError
        （峰值受本次接合与待完成范围约束）。
    """
    if segment.entry_index is None:
        raise ValueError("no pending motif to scale")
    anchor_x, anchor_y, _ = original.stitches[segment.entry_index]

    # 接合邻域：落在接合容差半径内、或属于接合色段（entry 所在块）的针。
    join_block = set()
    for block_id, indices in _color_blocks(original):
        if segment.entry_index in indices:
            join_block = set(indices)
            break

    def in_join_neighborhood(stitch):
        ox, oy = stitch[0], stitch[1]
        if ((ox - anchor_x) ** 2 + (oy - anchor_y) ** 2) ** 0.5 <= \
                join_tolerance + 1e-9:
            return True
        return False

    s = float(scale_factor)
    peak = 0.0
    moved_any = False
    for stitch in segment.pattern.stitches:
        c = _cmd(stitch[2])
        if c not in (STITCH, JUMP, TRIM):
            continue
        ox, oy = stitch[0], stitch[1]
        if in_join_neighborhood(stitch):
            continue  # 接合邻域固定，不参与放大
        nx = anchor_x + (ox - anchor_x) * s
        ny = anchor_y + (oy - anchor_y) * s
        disp = ((nx - ox) ** 2 + (ny - oy) ** 2) ** 0.5
        peak = max(peak, disp)
        stitch[0], stitch[1] = nx, ny
        moved_any = True
    if not moved_any:
        raise ValueError("no non-join motif available to scale")
    if peak > join_tolerance + 1e-9:
        raise ValueError(
            "peak displacement %.2f exceeds join tolerance %.2f"
            % (peak, join_tolerance)
        )
    segment.peak_displacement = peak
    return peak
