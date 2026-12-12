#!/usr/bin/env python3
"""生成换框接合任务的全部夹具（不可信输入数据）。

产物（全部写入 fixtures/）：
  original_master.json  原 pyembroidery 输入（JSON 无损，保留完整命令与坐标，
                        数组下标即原编号；由 JsonReader 真实复读）
  original.dst          原花样的 DST 形态（机器 A 格式的机读副本）
  original_audit.csv    原编号 -> 坐标/命令的人工审计表（非机器输入）
  readback_old.dst      旧工位（机器 A，0.1mm 刻度）完工段真实读回，含：
                          - 漏针（应保留却被误删的那针）
                          - 空移被误读成落针
                          - 重复下发
  readback_new.gcode    新工位（机器 B，1mm 刻度）真实读回
                          （GcodeWriter 丢空移、读回全是 STITCH 的真实机理）

夹具场景：
  * 一片叶穿过新旧框重叠区，跨出旧框边界后再回到新框；
  * 近允许刻度：新框 1mm 量化使读回点偏离原 0.1mm 坐标；
  * 一个色段无可用续接（只剩接合点之前、不可达的针）。
"""
import csv
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)

from pyembroidery import EmbPattern, read  # noqa: E402
from pyembroidery.EmbConstant import (  # noqa: E402
    STITCH,
    JUMP,
    TRIM,
    COLOR_CHANGE,
    END,
)

OUT = os.path.join(HERE, "..", "fixtures")


# ---------------------------------------------------------------- 原花样
def build_original():
    """构造花样。返回 (pattern, 场景标注 dict)。

    布局（内部单位 1/10mm；重叠区 x∈[40,60]，旧框边界 x=600）：
      色段 0：叶片 A —— 穿过重叠区、跨出旧框再回来的那片叶
      色段 1：花片 B —— 普通待完成花片
      色段 2：死段   —— 全部针都在接合点之前，无可用续接
    """
    p = EmbPattern()
    p.add_thread({"hex": "00AA00", "description": "leaf-green", "brand": "FIX"})
    p.add_thread({"hex": "AA0000", "description": "petal-red", "brand": "FIX"})
    p.add_thread({"hex": "0000AA", "description": "dead-blue", "brand": "FIX"})

    notes = {"leaf": [], "near_tick": None, "dead": [], "jump_overlap": None}

    # --- 色段 0：叶片 A -------------------------------------------------
    # 旧框内已绣部分（编号 0..7 为落针），其中 i4 是"被误删却应保留"的针。
    leaf = [
        (100, 100),   # 0
        (120, 103),   # 1
        (140, 110),   # 2
        (155, 122),   # 3
        (168, 130),   # 4  <- 按位置去针时被误删，但实物其实已完成
        (180, 140),   # 5
        (200, 146),   # 6
        (220, 150),   # 7  旧工位实际完工到这里
    ]
    for x, y in leaf:
        p.add_stitch_absolute(STITCH, x, y)
    notes["leaf_done"] = list(range(len(leaf)))

    # 空移：跨过叶片缺口（这一针在损坏读回里会被误当成真实落针）。
    p.add_stitch_absolute(TRIM, 220, 150)
    notes["jump_overlap"] = len(p.stitches) - 1
    p.add_stitch_absolute(JUMP, 300, 170)
    notes["jump_gap_index"] = len(p.stitches) - 1

    # 重叠区 + 跨出旧框又回来的叶尖（待完成）。
    crossing = [
        (420, 180),   # 重叠区内
        (520, 188),   # 重叠区边缘
        (610, 195),   # 跨出旧框边界 (x>600)
        (640, 200),   # 叶尖，框外
        (590, 190),   # 回到新框
        (470, 182),   # 再回重叠区
        (330, 172),   # 回到新框内侧
        (224, 152),   # 叶回到重叠区，贴近完工针 i7(220,150) -> 接合冲突
    ]
    start_idx = len(p.stitches)
    for x, y in crossing:
        p.add_stitch_absolute(STITCH, x, y)
    notes["leaf_crossing"] = list(range(start_idx, start_idx + len(crossing)))
    # 近刻度点：带 0.1mm 零头，机 B 的 1mm 刻度无法精确表达（留在待完成范围）。
    p.add_stitch_absolute(STITCH, 333, 177)
    notes["near_tick_fractional"] = len(p.stitches) - 1
    notes["leaf_remain"] = notes["leaf_crossing"] + [notes["near_tick_fractional"]]
    notes["conflict_pair"] = [7, start_idx + len(crossing) - 1]

    p.add_stitch_absolute(COLOR_CHANGE, 0, 0)

    # --- 色段 1：花片 B（普通待完成） -----------------------------------
    b_start = len(p.stitches)
    petal = [
        (-300, -200),
        (-260, -150),
        (-220, -120),
        (-180, -150),
        (-140, -200),
    ]
    p.add_stitch_absolute(JUMP, -300, -200)
    for x, y in petal[1:]:
        p.add_stitch_absolute(STITCH, x, y)
    notes["petal_block"] = list(range(b_start, len(p.stitches)))
    p.add_stitch_absolute(COLOR_CHANGE, 0, 0)

    # --- 色段 2：死段（针全部位于接合点之前，无可用续接） ----------------
    d_start = len(p.stitches)
    p.add_stitch_absolute(STITCH, 110, 105)
    p.add_stitch_absolute(STITCH, 130, 112)
    notes["dead"] = list(range(d_start, len(p.stitches)))
    p.add_stitch_absolute(END, 0, 0)

    return p, notes


def write_audit_csv(pattern, path):
    """人工审计表：原编号 -> 坐标/命令（机器输入以 JSON/DST 为准）。"""
    names = {
        STITCH: "STITCH",
        JUMP: "JUMP",
        TRIM: "TRIM",
        COLOR_CHANGE: "COLOR_CHANGE",
        END: "END",
    }
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["original_index", "x_0p1mm", "y_0p1mm", "command"])
        for i, (x, y, flags) in enumerate(pattern.stitches):
            w.writerow([i, x, y, names[flags & 0xFF]])


# ------------------------------------------------- 旧工位损坏读回（DST）
def build_old_readback(original, notes, path):
    """模拟旧工位机器 A 的真实读回，并注入三类损坏。

    机器 A 忠实记录命令语义（STITCH/JUMP 分开），但现场按位置去针时：
      1. 漏针：原编号 4（leaf 中第 5 针）从完工记录里缺失；
      2. 空移误读：JUMP(300,170) 被记成了 STITCH；
      3. 重复下发：原编号 6 的位置被执行/记录两次。
    读回只覆盖完工段（叶片 A 旧框内部分），不含待完成针。
    """
    rb = EmbPattern()
    done_indices = list(notes["leaf_done"])
    for i in done_indices:
        if i == 4:
            continue  # 损坏 1：应保留的完工针被误删
        x, y, _ = original.stitches[i]
        rb.add_stitch_absolute(STITCH, x, y)
        if i == 6:
            rb.add_stitch_absolute(STITCH, x, y)  # 损坏 3：重复下发
    # 损坏 2：把空移 JUMP(300,170) 当成真实落针写进读回。
    jx, jy, _ = original.stitches[notes["jump_gap_index"]]
    rb.add_stitch_absolute(STITCH, jx, jy)
    rb.add_stitch_absolute(END, 0, 0)
    rb.write(path)


# ------------------------------------------------- 新工位读回（G-code）
# 机 B 物理轴最小刻度 = 1mm（10 个内部单位）。G-code 传输本身精度很细，
# 但机 B 的轴分辨率只有 1mm，读回坐标先量化到 1mm 网格再落盘。
MACHINE_B_TICK = 10.0


def _snap_b(value):
    return round(value / MACHINE_B_TICK) * MACHINE_B_TICK


def build_new_readback(original, notes, path):
    """新工位机器 B 的真实读回：1mm 物理刻度 + G-code 传输。

    两条真实机理同时存在：
      1. 机 B 轴分辨率 1mm，带 0.1mm 零头的点被量化（近允许刻度场景）；
      2. GcodeWriter 写出时丢弃 JUMP/TRIM，GcodeReader 读回只剩 STITCH
         （空移语义丢失、轨迹错连）。
    机器 B 重新装框后先试走重叠区核对，读回覆盖完工段 + 重叠区前两针。
    """
    rb = EmbPattern()
    # 完工段（机器 B 视角的实物状态），同样含漏针 i4；坐标被 1mm 轴量化。
    for i in notes["leaf_done"]:
        if i == 4:
            continue
        x, y, _ = original.stitches[i]
        rb.add_stitch_absolute(STITCH, _snap_b(x), _snap_b(y))
    # 空移在原序列里存在，但 G-code 写出时会被吞掉（真实机理，非手工损坏）。
    rb.add_stitch_absolute(JUMP, _snap_b(300), _snap_b(170))
    # 新框重叠区已试绣的两针（量化后与原 0.1mm 坐标有近刻度偏移）。
    for i in notes["leaf_crossing"][:2]:
        x, y, _ = original.stitches[i]
        rb.add_stitch_absolute(STITCH, _snap_b(x), _snap_b(y))
    rb.add_stitch_absolute(END, 0, 0)
    rb.write(path)


def write_completion_manifest(notes, path):
    """权威完工清单（实际完成状态可查）：机器 A 控制器自己的针次账。

    现场按位置去针损坏了导出的读回文件，但控制器针次账未受影响：
    它如实记录原编号 0..7 全部完成，包括在读回里被误删的 i4。
    交叉核对以它为实物状态的权威来源，读回文件只作证据。
    """
    import json

    manifest = {
        "source": "machine-A controller stitch log",
        "completed_original_indices": list(notes["leaf_done"]),
        "note": "i4 physically complete but missing from damaged DST export",
    }
    with open(path, "w") as f:
        json.dump(manifest, f, indent=2)


def write_alignment_spec(path):
    """两机格式与夹具对齐许可（可查）。单位：内部单位 1/10mm。"""
    import json

    spec = {
        "machine_A": {
            "format": "dst",
            "tick": 1,
            "alignment_tolerance": 0,
        },
        "machine_B": {
            "format": "gcode",
            "tick": 10,
            "alignment_tolerance": 2,
        },
    }
    with open(path, "w") as f:
        json.dump(spec, f, indent=2)


def main():
    os.makedirs(OUT, exist_ok=True)
    pattern, notes = build_original()
    json_path = os.path.join(OUT, "original_master.json")
    audit_path = os.path.join(OUT, "original_audit.csv")
    dst_path = os.path.join(OUT, "original.dst")
    old_path = os.path.join(OUT, "readback_old.dst")
    new_path = os.path.join(OUT, "readback_new.gcode")
    manifest_path = os.path.join(OUT, "completion_manifest.json")
    align_path = os.path.join(OUT, "alignment_spec.json")

    pattern.write(json_path)
    write_audit_csv(pattern, audit_path)
    pattern.write(dst_path)
    build_old_readback(pattern, notes, old_path)
    build_new_readback(pattern, notes, new_path)
    write_completion_manifest(notes, manifest_path)
    write_alignment_spec(align_path)

    # 场景标注也落盘，供测试与人工复查（数据本身仍以机器文件为准）。
    import json

    with open(os.path.join(OUT, "scenario_notes.json"), "w") as f:
        json.dump(notes, f, indent=2)
    for p in (json_path, audit_path, dst_path, old_path, new_path,
              manifest_path, align_path):
        print("wrote", os.path.relpath(p, ROOT))


if __name__ == "__main__":
    main()
