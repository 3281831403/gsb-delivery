#!/usr/bin/env python3
"""换框接合主管线。

流程：
  1. 用真实读取器读入原花样（JSON 主输入）与两台机器的真实读回
     （DST / G-code），全部经 pyembroidery 读取，不手工解析；
  2. 按各自最小刻度与夹具对齐许可，双读取器独立核对后交叉合并，
     结合权威完工清单恢复漏针；
  3. 由统一实物账构建后段，报告接合冲突、必要空移、无可用续接色段；
  4. 后段同时写出 DST 与 G-code 两种真实格式，供两台机器独立复读；
  5. 落盘逐原编号审计表与汇总报告。

所有输入路径以参数传入，脚本不在夹具目录内运行（python -I 隔离）。
"""
import argparse
import csv
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DELIVERY = os.path.dirname(HERE)
ROOT = os.path.dirname(DELIVERY)
sys.path.insert(0, ROOT)
sys.path.insert(0, DELIVERY)

from pyembroidery import read  # noqa: E402
from pyembroidery.EmbConstant import COMMAND_MASK  # noqa: E402

from hoop_join.geometry import TickGrid  # noqa: E402
from hoop_join.reconcile import cross_check  # noqa: E402
from hoop_join.builder import build_back_segment, scale_pending_motifs  # noqa: E402


def load_json(path):
    with open(path) as f:
        return json.load(f)


def main():
    ap = argparse.ArgumentParser(description="hoop-change join pipeline")
    ap.add_argument("--original", required=True)
    ap.add_argument("--readback-dst", required=True)
    ap.add_argument("--readback-gcode", required=True)
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--alignment", required=True)
    ap.add_argument("--outdir", required=True)
    ap.add_argument("--min-stitch-spacing", type=float, default=8.0)
    ap.add_argument("--scale", type=float, default=None,
                    help="放大不参与接合花片的系数（受接合容差约束）")
    args = ap.parse_args()

    os.makedirs(args.outdir, exist_ok=True)

    # 1) 真实读取器读入。
    original = read(args.original)
    rb_dst = read(args.readback_dst)
    rb_gcode = read(args.readback_gcode)
    manifest = load_json(args.manifest)
    align = load_json(args.alignment)

    grid_a = TickGrid(align["machine_A"]["tick"],
                      align["machine_A"]["alignment_tolerance"])
    grid_b = TickGrid(align["machine_B"]["tick"],
                      align["machine_B"]["alignment_tolerance"])

    # 2) 双读取器交叉核对。
    ledger, reports, disagreements = cross_check(
        original,
        [("DstReader", rb_dst, grid_a),
         ("GcodeReader", rb_gcode, grid_b)],
        authoritative_done=manifest["completed_original_indices"],
    )

    # 3) 构建后段（用新机刻度与可达窗口）。
    #    可达窗口取新框覆盖范围：本场景即所有待完成针的包围盒外扩，
    #    这里直接用新机全幅，死段由完工区包围盒几何判定。
    segment = build_back_segment(
        original, ledger, grid_b,
        min_stitch_spacing=args.min_stitch_spacing,
    )

    if args.scale is not None:
        # 接合容差 = 新机近刻度匹配半径，峰值位移不得超过它。
        scale_pending_motifs(
            segment, original, args.scale, grid_b.match_radius()
        )

    # 4) 双格式写出（两种真实写入器，产物可被对应真实读取器复读）。
    dst_out = os.path.join(args.outdir, "back_segment.dst")
    gcode_out = os.path.join(args.outdir, "back_segment.gcode")
    json_out = os.path.join(args.outdir, "back_segment_master.json")
    segment.write(dst_out)
    segment.write(gcode_out)
    segment.write(json_out)

    # 5) 审计表：逐原编号复查。
    audit_out = os.path.join(args.outdir, "audit_by_original_index.csv")
    with open(audit_out, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["original_index", "x_0p1mm", "y_0p1mm", "command",
                    "ledger_state", "in_back_segment", "evidence_sources"])
        included = set(segment.included_indices)
        cmd_names = {0: "STITCH", 1: "JUMP", 2: "TRIM", 3: "STOP",
                     4: "END", 5: "COLOR_CHANGE"}
        for i, (x, y, flags) in enumerate(original.stitches):
            state = ledger.state_of(i) or "-"
            ev = ledger.evidence_of(i)
            sources = ";".join(sorted({e.get("source", e.get("reader", "?"))
                                       for e in ev}))
            w.writerow([i, x, y, cmd_names.get(flags & COMMAND_MASK, "?"),
                        state, i in included, sources])

    # 6) 汇总报告。
    summary = {
        "readers": [r.summary() for r in reports],
        "reader_disagreements": disagreements,
        "ledger": {
            "done": list(ledger.done),
            "remain": list(ledger.remain),
            "movement": list(ledger.movement),
            "unclaimed_points": ledger.unclaimed,
            "physical_count_once": ledger.count_physical(),
        },
        "back_segment": {
            "entry_original_index": segment.entry_index,
            "last_done_original_index": segment.last_done_index,
            "entry_jump_delta": segment.entry_jump,
            "included_original_indices": segment.included_indices,
            "join_conflicts": [c.as_dict() for c in segment.conflicts],
            "dead_color_blocks": segment.dead_color_blocks,
            "peak_displacement": segment.peak_displacement,
        },
        "outputs": {
            "dst": dst_out, "gcode": gcode_out, "json_master": json_out,
            "audit_csv": audit_out,
        },
    }
    report_out = os.path.join(args.outdir, "join_report.json")
    with open(report_out, "w") as f:
        json.dump(summary, f, indent=2)

    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
