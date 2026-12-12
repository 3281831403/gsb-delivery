"""交叉核对：原 pyembroidery 输入 × 新工位真实读回（可双读取器）。

输入
----
original : pyembroidery.EmbPattern
    原始花样（原编号即 pattern.stitches 的下标，含 STITCH/JUMP/TRIM/
    COLOR_CHANGE/END 全部命令，原编号逐项可复查）。
readback : pyembroidery.EmbPattern
    机器真实读回，由真实读取器（DstReader / GcodeReader）读得。读回可能：
    把空移误当落针、漏掉真实落针、重复下发同一点、按本机刻度产生量化偏移。
grid : TickGrid
    读回机器的最小刻度与夹具对齐许可。
authoritative_done : 可迭代对象，可选
    权威完工清单中的原编号（实际完成状态的可查来源）。读回文件被现场
    操作损坏时，用它恢复"被误删却应保留"的完工针；读回只作佐证。

输出
----
PhysicalLedger + ReconcileReport，每个原落针在账本中恰记一次。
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

from .geometry import near_tick
from .ledger import (
    PhysicalLedger,
    ST_DONE,
    ST_REMAIN,
    ST_MOVEMENT,
)


class ReconcileReport:
    def __init__(self, reader_name):
        self.reader_name = reader_name
        self.matched = []            # (原编号, 读回序号) 真实落针匹配
        self.duplicates = []         # 重复读回/重复下发证据
        self.movement_misreads = []  # 空移被读成落针的读回序号
        self.readback_missing = []   # 权威已完成、但该读取器缺失的原编号
        self.unclaimed = []          # 读回里找不到原编号的点
        self.near_tick_hits = []     # 仅在近刻度容差内才成立的匹配

    def summary(self):
        return {
            "reader": self.reader_name,
            "matched": len(self.matched),
            "duplicates": len(self.duplicates),
            "movement_misreads": len(self.movement_misreads),
            "readback_missing": len(self.readback_missing),
            "unclaimed": len(self.unclaimed),
            "near_tick_hits": len(self.near_tick_hits),
        }


def _command(flag):
    return flag & COMMAND_MASK


# 空移类命令：在原花样里就不是落针。
_MOVEMENT = {JUMP, TRIM}
# 结构性命令：既非落针也非空移，核对时跳过但保留在原序列里。
_STRUCTURAL = {COLOR_CHANGE, STOP, END}


def physical_stitch_indices(original):
    """原花样中真实落针（STITCH）的编号集合（按序）。"""
    return [
        i
        for i, (_, _, flags) in enumerate(original.stitches)
        if _command(flags) == STITCH
    ]


def reconcile(original, readback, grid, reader_name="reader",
              authoritative_done=None):
    """把单个真实读取器的读回核对回原编号，返回 (ledger, report)。"""
    ledger = PhysicalLedger()
    report = ReconcileReport(reader_name)

    physical = physical_stitch_indices(original)
    physical_set = set(physical)
    auth_done = set(authoritative_done if authoritative_done is not None else [])
    # 权威清单只能引用真实落针编号，否则数据本身有误。
    assert auth_done <= physical_set, "authoritative manifest references non-stitch"

    # 1) 原编号先分类：空移归 movement，结构命令不进实物账。
    for i, (_, _, flags) in enumerate(original.stitches):
        if _command(flags) in _MOVEMENT:
            ledger.mark(i, ST_MOVEMENT)

    # 2) 读回点按顺序与原 STITCH 编号做近刻度匹配（单调指针，禁止回退）。
    cursor = 0
    matched_originals = set()

    for r_idx, (rx, ry, rflags) in enumerate(readback.stitches):
        if _command(rflags) in _STRUCTURAL:
            continue
        candidate = None
        used_tolerance = False
        for k in range(cursor, len(physical)):
            o_idx = physical[k]
            ox, oy, _ = original.stitches[o_idx]
            if near_tick(ox, oy, rx, ry, grid):
                candidate = (k, o_idx)
                if (ox, oy) != (rx, ry):
                    used_tolerance = True
                break
        if candidate is None:
            # 无未来候选：先回查已匹配集，识别重复下发（同一原针再次读到）。
            dup = _find_duplicate(original, rx, ry, grid, matched_originals)
            if dup is not None:
                evidence = {
                    "reader": reader_name,
                    "readback_index": r_idx,
                    "matched_index": dup,
                    "near_tick": (
                        original.stitches[dup][0] != rx
                        or original.stitches[dup][1] != ry
                    ),
                    "delta": (rx - original.stitches[dup][0],
                              ry - original.stitches[dup][1]),
                }
                report.duplicates.append(evidence)
                ledger.mark(dup, ST_DONE, evidence)  # 实物仍只记一份
                continue
            movement_hit = _matches_movement(original, rx, ry, grid, physical_set)
            point = {
                "reader": reader_name,
                "readback_index": r_idx,
                "x": rx,
                "y": ry,
                "movement_source": movement_hit,
            }
            ledger.mark_unclaimed(point)
            report.unclaimed.append(point)
            if movement_hit is not None:
                report.movement_misreads.append(r_idx)
            continue

        k, o_idx = candidate
        evidence = {
            "reader": reader_name,
            "readback_index": r_idx,
            "matched_index": o_idx,
            "near_tick": used_tolerance,
            "delta": (rx - original.stitches[o_idx][0],
                      ry - original.stitches[o_idx][1]),
        }
        if o_idx in matched_originals:
            # 理论上由 _find_duplicate 提前处理；保留兜底，不新增实物。
            report.duplicates.append(evidence)
            ledger.mark(o_idx, ST_DONE, evidence)
        else:
            ledger.mark(o_idx, ST_DONE, evidence)
            matched_originals.add(o_idx)
            report.matched.append((o_idx, r_idx))
            if used_tolerance:
                report.near_tick_hits.append((o_idx, r_idx))
        cursor = k + 1

    # 3) 权威完工状态：恢复读取器漏掉的完工针（被误删却应保留的那针）。
    for o_idx in sorted(auth_done):
        if o_idx not in matched_originals:
            ledger.mark(
                o_idx,
                ST_DONE,
                {
                    "reader": reader_name,
                    "source": "authoritative_manifest",
                    "matched_index": o_idx,
                },
            )
            report.readback_missing.append(o_idx)

    # 4) 其余真实落针 -> 待完成。
    for o_idx in physical:
        if ledger.state_of(o_idx) is None:
            ledger.mark(o_idx, ST_REMAIN)

    ledger.assert_invariants(physical_set)
    return ledger, report


def cross_check(original, reader_results, authoritative_done=None):
    """合并多个真实读取器的核对结果，产出交叉核对后的统一实物账。

    reader_results : [(name, readback_pattern, TickGrid), ...]
    任一原落针在统一实物账中只记真实一份；同时输出读取器间分歧。
    返回 (ledger, per_reader_reports, disagreements)。
    """
    physical_set = set(physical_stitch_indices(original))
    auth_done = set(authoritative_done if authoritative_done is not None else [])

    per_reader_ledgers = {}
    reports = []
    for name, rb_pattern, grid in reader_results:
        led, rep = reconcile(
            original, rb_pattern, grid,
            reader_name=name, authoritative_done=auth_done,
        )
        per_reader_ledgers[name] = led
        reports.append(rep)

    merged = PhysicalLedger()
    for i, (_, _, flags) in enumerate(original.stitches):
        if _command(flags) in _MOVEMENT:
            merged.mark(i, ST_MOVEMENT)

    # 完成判定：权威清单 OR 任一读取器证实。
    disagreements = []
    for o_idx in sorted(physical_set):
        reader_done = {
            name: (led.state_of(o_idx) == ST_DONE)
            for name, led in per_reader_ledgers.items()
        }
        confirmed = o_idx in auth_done or any(reader_done.values())
        if len(set(reader_done.values())) > 1:
            # 读取器之间对同一原编号结论不一致，登记分歧但不重复计数。
            disagreements.append(
                {"original_index": o_idx, "reader_states": reader_done}
            )
        if confirmed:
            ev = {"source": "authoritative_manifest", "matched_index": o_idx} \
                if o_idx in auth_done else \
                {"source": "reader_union", "matched_index": o_idx}
            merged.mark(o_idx, ST_DONE, ev)
        else:
            merged.mark(o_idx, ST_REMAIN)

    # 合并 unclaimed（空移误读等），保留全部读取器的证据。
    for name, led in per_reader_ledgers.items():
        for point in led.unclaimed:
            merged.mark_unclaimed(point)

    merged.assert_invariants(physical_set)
    return merged, reports, disagreements


def _find_duplicate(original, rx, ry, grid, matched_originals):
    """在已匹配的原落针里找近刻度重合者（重复下发识别），取最近的一个。"""
    best = None
    best_dist = None
    for o_idx in matched_originals:
        ox, oy, _ = original.stitches[o_idx]
        if near_tick(ox, oy, rx, ry, grid):
            d = (rx - ox) ** 2 + (ry - oy) ** 2
            if best_dist is None or d < best_dist:
                best, best_dist = o_idx, d
    return best


def _matches_movement(original, rx, ry, grid, physical_set):
    """该读回点是否与原序列中的某个空移位置吻合（空移误读识别）。"""
    for i, (x, y, flags) in enumerate(original.stitches):
        if i in physical_set:
            continue
        if _command(flags) in _MOVEMENT and near_tick(x, y, rx, ry, grid):
            return i
    return None
