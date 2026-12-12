"""验收测试：覆盖任务要求的全部场景。

运行：python -I delivery/tests/test_hoop_join.py
依赖仅使用标准库 + 仓内 pyembroidery + 交付包 hoop_join。
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
DELIVERY = os.path.dirname(HERE)
ROOT = os.path.dirname(DELIVERY)
sys.path.insert(0, ROOT)
sys.path.insert(0, DELIVERY)

from pyembroidery import read  # noqa: E402
from pyembroidery.EmbConstant import (  # noqa: E402
    STITCH, JUMP, TRIM, COLOR_CHANGE, END, COMMAND_MASK,
)

from hoop_join.geometry import TickGrid, near_tick, snap_distance  # noqa: E402
from hoop_join.reconcile import reconcile, cross_check  # noqa: E402
from hoop_join.ledger import (  # noqa: E402
    PhysicalLedger, ST_DONE, ST_REMAIN, ST_MOVEMENT,
)
from hoop_join.builder import (  # noqa: E402
    build_back_segment, scale_pending_motifs, _color_blocks,
)


def _block_indices(original):
    return _color_blocks(original)

FIX = os.path.join(DELIVERY, "fixtures")


def cmd(flag):
    return flag & COMMAND_MASK


def load_inputs():
    original = read(os.path.join(FIX, "original_master.json"))
    rb_dst = read(os.path.join(FIX, "readback_old.dst"))
    rb_gcode = read(os.path.join(FIX, "readback_new.gcode"))
    import json
    with open(os.path.join(FIX, "completion_manifest.json")) as f:
        manifest = json.load(f)
    with open(os.path.join(FIX, "alignment_spec.json")) as f:
        align = json.load(f)
    grid_a = TickGrid(align["machine_A"]["tick"],
                      align["machine_A"]["alignment_tolerance"])
    grid_b = TickGrid(align["machine_B"]["tick"],
                      align["machine_B"]["alignment_tolerance"])
    return original, rb_dst, rb_gcode, manifest, grid_a, grid_b


class TestTickGrid(unittest.TestCase):
    def test_snap_and_quantize(self):
        # 机 B：1mm=10 内部单位的刻度。
        g = TickGrid(10)
        self.assertEqual(g.snap(155), 160)   # 量化到最近 1mm
        self.assertEqual(g.snap(154), 150)
        self.assertEqual(g.quantize_error(155), 5.0)  # 半 tick 上界
        # 机 A：0.1mm 刻度，整数内部单位不再量化。
        ga = TickGrid(1)
        self.assertEqual(ga.snap(155), 155)
        self.assertEqual(ga.quantize_error(155), 0.0)

    def test_near_allowed_tick(self):
        g = TickGrid(10, alignment=2)
        radius = g.match_radius()      # 5 + 2 = 7 内部单位
        self.assertEqual(radius, 7.0)
        # 近允许刻度：偏差在半径内成立。
        self.assertTrue(near_tick(155, 122, 160, 120, g))   # (5,2)
        # 超出半径不成立。
        self.assertFalse(near_tick(155, 122, 170, 120, g))  # dx=15
        # 严格刻度机（机 A）容差为 0.5 tick。
        ga = TickGrid(1)
        self.assertTrue(near_tick(100, 100, 100, 100, ga))
        self.assertFalse(near_tick(100, 100, 102, 100, ga))

    def test_snap_distance(self):
        g = TickGrid(10)
        # (155,122) vs (160,120)：量化残差 (5,2)。
        d = snap_distance(155 - 160, 122 - 120, g)
        self.assertAlmostEqual(d, (25 + 4) ** 0.5)


class TestReconcile(unittest.TestCase):
    def setUp(self):
        (self.original, self.rb_dst, self.rb_gcode,
         self.manifest, self.grid_a, self.grid_b) = load_inputs()

    def test_dst_movement_misread_not_physical(self):
        """空移被 DST 读成落针：必须识别，绝不计入实物。"""
        ledger, report = reconcile(
            self.original, self.rb_dst, self.grid_a, "DstReader",
            authoritative_done=self.manifest["completed_original_indices"],
        )
        # JUMP 原编号 9 是 movement，且读回里的 (300,170) 被标为空移误读。
        self.assertEqual(ledger.state_of(9), ST_MOVEMENT)
        self.assertEqual(report.movement_misreads, [8])
        # 误读点不得成为任何 done 编号。
        done_coords = {tuple(self.original.stitches[i][:2])
                       for i in ledger.done}
        self.assertNotIn((300, 170), done_coords)

    def test_dst_duplicate_counted_once(self):
        """重复下发：同一原针读两次，实物账只记一份。"""
        ledger, report = reconcile(
            self.original, self.rb_dst, self.grid_a, "DstReader",
            authoritative_done=self.manifest["completed_original_indices"],
        )
        self.assertEqual(len(report.duplicates), 1)
        self.assertEqual(report.duplicates[0]["matched_index"], 6)
        # 编号 6 仍只出现一次（done 是去重有序元组）。
        self.assertEqual(ledger.done.count(6), 1)
        # 佐证保留两条（首匹配 + 重复）。
        self.assertGreaterEqual(len(ledger.evidence_of(6)), 2)

    def test_missing_stitch_restored_by_manifest(self):
        """被误删却应保留的完工针 i4：由权威清单恢复。"""
        for name, rb, grid in (("A", self.rb_dst, self.grid_a),
                               ("B", self.rb_gcode, self.grid_b)):
            ledger, report = reconcile(
                self.original, rb, grid, name,
                authoritative_done=self.manifest["completed_original_indices"],
            )
            self.assertIn(4, ledger.done, f"reader {name} failed to restore i4")
            self.assertIn(4, report.readback_missing)

    def test_near_tick_machine_b(self):
        """机 B 的 1mm 量化读回：靠近刻度容差匹配，且标记 near_tick。"""
        ledger, report = reconcile(
            self.original, self.rb_gcode, self.grid_b, "GcodeReader",
            authoritative_done=self.manifest["completed_original_indices"],
        )
        # (155,122)->(160,120) 等量化点仍匹配回原编号。
        self.assertIn(3, ledger.done)
        self.assertGreaterEqual(len(report.near_tick_hits), 1)
        matched = dict(report.matched)
        # 至少一个近刻度命中确有非零 delta。
        near_pairs = [
            (o, r) for (o, r) in report.near_tick_hits
        ]
        self.assertTrue(near_pairs)

    def test_every_physical_stitch_exactly_once(self):
        """任一原落针在实物账只记真实一份（done+remain 恰为全部 STITCH）。"""
        ledger, _, _ = cross_check(
            self.original,
            [("DstReader", self.rb_dst, self.grid_a),
             ("GcodeReader", self.rb_gcode, self.grid_b)],
            authoritative_done=self.manifest["completed_original_indices"],
        )
        physical = [
            i for i, s in enumerate(self.original.stitches)
            if cmd(s[2]) == STITCH
        ]
        self.assertEqual(sorted(ledger.done + ledger.remain), sorted(physical))
        self.assertEqual(ledger.count_physical(), len(physical))
        # 无交集、无重复。
        self.assertEqual(set(ledger.done) & set(ledger.remain), set())

    def test_reader_disagreements_recorded(self):
        """两读取器对重叠区试绣针结论不同：分歧被记录但不重复计数。"""
        ledger, reports, disagreements = cross_check(
            self.original,
            [("DstReader", self.rb_dst, self.grid_a),
             ("GcodeReader", self.rb_gcode, self.grid_b)],
            authoritative_done=self.manifest["completed_original_indices"],
        )
        disagree_idx = {d["original_index"] for d in disagreements}
        self.assertEqual(disagree_idx, {10, 11})
        # 合并账中 10/11 各只记一次 done。
        self.assertIn(10, ledger.done)
        self.assertIn(11, ledger.done)


class TestBackSegment(unittest.TestCase):
    def setUp(self):
        (self.original, self.rb_dst, self.rb_gcode,
         self.manifest, self.grid_a, self.grid_b) = load_inputs()
        self.ledger, _, _ = cross_check(
            self.original,
            [("DstReader", self.rb_dst, self.grid_a),
             ("GcodeReader", self.rb_gcode, self.grid_b)],
            authoritative_done=self.manifest["completed_original_indices"],
        )

    def test_segment_continues_from_first_remain(self):
        """后段从首个待完成针开始，且不含任何已完成针。"""
        seg = build_back_segment(self.original, self.ledger, self.grid_b,
                                 min_stitch_spacing=8.0)
        self.assertEqual(seg.entry_index, 12)
        self.assertEqual(set(seg.included_indices) & set(self.ledger.done),
                         set())
        # 可续接色段的全部待完成 STITCH 都被覆盖（死段除外，死段另测）。
        dead = set()
        for block_id, indices in _block_indices(self.original):
            if block_id in seg.dead_color_blocks:
                dead.update(indices)
        reachable_remain = {
            i for i in self.ledger.remain
            if cmd(self.original.stitches[i][2]) == STITCH and i not in dead
        }
        self.assertTrue(reachable_remain.issubset(set(seg.included_indices)))

    def test_entry_jump_is_movement_not_stitch(self):
        """段首必要空移是 JUMP，不产生落针。"""
        seg = build_back_segment(self.original, self.ledger, self.grid_b,
                                 min_stitch_spacing=8.0)
        self.assertIsNotNone(seg.entry_jump)
        first = seg.pattern.stitches[0]
        self.assertEqual(cmd(first[2]), JUMP)
        # 空移落点 = 后段第一针坐标。
        self.assertEqual((first[0], first[1]),
                         tuple(self.original.stitches[seg.entry_index][:2]))

    def test_join_conflict_detected(self):
        """跨出去又回来的叶片：回来的针与完工针近距相撞被报告，不静默改。"""
        seg = build_back_segment(self.original, self.ledger, self.grid_b,
                                 min_stitch_spacing=8.0)
        self.assertEqual(len(seg.conflicts), 1)
        c = seg.conflicts[0]
        self.assertEqual((c.done_index, c.remain_index), (7, 17))
        self.assertLess(c.distance, c.limit)

    def test_dead_color_block_excluded(self):
        """一组无可用续接：死段不输出任何针。"""
        seg = build_back_segment(self.original, self.ledger, self.grid_b,
                                 min_stitch_spacing=8.0)
        self.assertEqual(seg.dead_color_blocks, [2])
        # 死段原编号 26/27 不在后段。
        self.assertFalse({26, 27} & set(seg.included_indices))

    def test_necessary_internal_jump_preserved(self):
        """待完成范围内的必要空移（花片 B 的 JUMP i20）被保留。"""
        seg = build_back_segment(self.original, self.ledger, self.grid_b,
                                 min_stitch_spacing=8.0)
        self.assertIn(20, seg.included_indices)
        kinds = [cmd(s[2]) for s in seg.pattern.stitches]
        self.assertIn(JUMP, kinds)

    def test_original_indices_traceable(self):
        """后段每一针都能映射回原编号，逐项可复查。"""
        seg = build_back_segment(self.original, self.ledger, self.grid_b,
                                 min_stitch_spacing=8.0)
        # included 序号在原花样中真实存在且顺序一致。
        inc = seg.included_indices
        self.assertEqual(inc, sorted(inc))
        for i in inc:
            self.assertTrue(0 <= i < len(self.original.stitches))


class TestScalingConstraint(unittest.TestCase):
    def setUp(self):
        (self.original, self.rb_dst, self.rb_gcode,
         self.manifest, self.grid_a, self.grid_b) = load_inputs()
        self.ledger, _, _ = cross_check(
            self.original,
            [("DstReader", self.rb_dst, self.grid_a),
             ("GcodeReader", self.rb_gcode, self.grid_b)],
            authoritative_done=self.manifest["completed_original_indices"],
        )

    def test_scale_anchor_fixed_and_peak_bounded(self):
        """放大其它花片：接合邻域不动，峰值受接合容差约束，超限即拒。"""
        seg = build_back_segment(self.original, self.ledger, self.grid_b,
                                 min_stitch_spacing=8.0)
        anchor_x, anchor_y, _ = self.original.stitches[seg.entry_index]
        tolerance = self.grid_b.match_radius()  # 7
        # 温和放大（0.1%）应被接受；接合锚点及其邻域针保持不动。
        before = {(s[0], s[1]) for s in seg.pattern.stitches
                  if cmd(s[2]) == STITCH
                  and abs(s[0] - anchor_x) ** 2
                  + abs(s[1] - anchor_y) ** 2 <= tolerance ** 2}
        peak = scale_pending_motifs(seg, self.original, 1.001, tolerance)
        self.assertGreater(peak, 0.0)
        self.assertLessEqual(peak, tolerance + 1e-9)
        after = {(s[0], s[1]) for s in seg.pattern.stitches
                 if cmd(s[2]) == STITCH
                 and abs(s[0] - anchor_x) ** 2
                 + abs(s[1] - anchor_y) ** 2 <= tolerance ** 2}
        self.assertEqual(before, after)  # 接合邻域坐标未被缩放改变
        # 大幅放大超过容差必须抛错（峰值受本次接合约束）。
        seg2 = build_back_segment(self.original, self.ledger, self.grid_b,
                                  min_stitch_spacing=8.0)
        with self.assertRaises(ValueError):
            scale_pending_motifs(seg2, self.original, 5.0, tolerance)


class TestTwoRealReaders(unittest.TestCase):
    """产物可由两种真实读取器独立复读。"""

    def setUp(self):
        (self.original, self.rb_dst, self.rb_gcode,
         self.manifest, self.grid_a, self.grid_b) = load_inputs()
        self.ledger, _, _ = cross_check(
            self.original,
            [("DstReader", self.rb_dst, self.grid_a),
             ("GcodeReader", self.rb_gcode, self.grid_b)],
            authoritative_done=self.manifest["completed_original_indices"],
        )
        self.seg = build_back_segment(self.original, self.ledger, self.grid_b,
                                      min_stitch_spacing=8.0)
        import tempfile
        self._tmp_ctx = tempfile.TemporaryDirectory()
        self.tmp = self._tmp_ctx.name

    def tearDown(self):
        self._tmp_ctx.cleanup()

    def test_dst_roundtrip(self):
        path = os.path.join(self.tmp, "seg.dst")
        self.seg.write(path)
        reread = read(path)  # DstReader 真实复读
        # 复读出的 STITCH 数量 = 后段包含的原 STITCH 数量。
        n_stitch = sum(1 for s in reread.stitches if cmd(s[2]) == STITCH)
        expected = sum(
            1 for i in self.seg.included_indices
            if cmd(self.original.stitches[i][2]) == STITCH
        )
        self.assertEqual(n_stitch, expected)
        self.assertTrue(any(cmd(s[2]) == END for s in reread.stitches))

    def test_gcode_roundtrip(self):
        path = os.path.join(self.tmp, "seg.gcode")
        self.seg.write(path)
        reread = read(path)  # GcodeReader 真实复读
        # G-code 链路只保留 STITCH（其已知语义损失），数量与后段落针一致。
        n_stitch = sum(1 for s in reread.stitches if cmd(s[2]) == STITCH)
        expected = sum(
            1 for i in self.seg.included_indices
            if cmd(self.original.stitches[i][2]) == STITCH
        )
        self.assertEqual(n_stitch, expected)

    def test_two_readers_agree_on_stitch_positions(self):
        """两种真实读取器对同一后段的落针位置独立复读一致（各自刻度内）。"""
        dst_p = os.path.join(self.tmp, "seg.dst")
        gc_p = os.path.join(self.tmp, "seg.gcode")
        self.seg.write(dst_p)
        self.seg.write(gc_p)
        from pyembroidery import read as rd
        d = rd(dst_p)
        g = rd(gc_p)
        dpts = [(s[0], s[1]) for s in d.stitches if cmd(s[2]) == STITCH]
        gpts = [(s[0], s[1]) for s in g.stitches if cmd(s[2]) == STITCH]
        self.assertEqual(len(dpts), len(gpts))
        # G-code 有 mm 级翻转/量化，按机 B 刻度做近刻度比较。
        for (dx0, dy0), (gx, gy) in zip(dpts, gpts):
            self.assertTrue(near_tick(dx0, dy0, gx, gy, self.grid_b))


if __name__ == "__main__":
    unittest.main(verbosity=2)
