"""实物账：每个原落针在实物账中只记真实一份。

账本以原花样的针次编号（original index）为主键，逐针登记：

* ST_DONE      -- 实物已完成的真实落针（由真实读回证实）
* ST_REMAIN    -- 尚未完成、需由后段继续的真实落针
* ST_MOVEMENT  -- 空移（JUMP/TRIM 等），不是落针，永不计入实物
* ST_UNCLAIMED -- 读回里出现、但无法在原编号中找到对应项的可疑点
                  （典型来源：空移被读成落针、重复下发、错位）

账本的不变量：
  1. 每个原编号至多处于一个状态；
  2. ST_DONE 集合与读回证据一一对应，重复读回只记一次；
  3. ST_MOVEMENT 永远不会被登记为实物落针。
"""

ST_DONE = "done"
ST_REMAIN = "remain"
ST_MOVEMENT = "movement"
ST_UNCLAIMED = "unclaimed"

# 不产生真实落针的命令（空移类）。
MOVEMENT_COMMANDS = ("JUMP", "TRIM")


class PhysicalLedger:
    def __init__(self):
        # 原编号 -> 状态
        self._state = {}
        # 原编号 -> 佐证列表（每条是一个 evidence dict）
        self._evidence = {}
        # 无法对应到原编号的读回点
        self.unclaimed = []

    # ---- 登记 ----------------------------------------------------------
    def mark(self, index, state, evidence=None):
        """登记原编号的状态；同一针重复登记为同一状态时只保留一份实物。"""
        if index in self._state:
            prev = self._state[index]
            if prev == state:
                # 重复读回/重复下发：实物只记一份，但保留佐证以便审计。
                if evidence is not None:
                    self._evidence.setdefault(index, []).append(evidence)
                return False
            raise ValueError(
                "original stitch %d reclassified %s -> %s" % (index, prev, state)
            )
        self._state[index] = state
        if evidence is not None:
            self._evidence[index] = [evidence]
        else:
            self._evidence[index] = []
        return True

    def mark_unclaimed(self, point):
        self.unclaimed.append(point)

    # ---- 查询 ----------------------------------------------------------
    def state_of(self, index):
        return self._state.get(index)

    def indices(self, state):
        return tuple(sorted(i for i, s in self._state.items() if s == state))

    @property
    def done(self):
        return self.indices(ST_DONE)

    @property
    def remain(self):
        return self.indices(ST_REMAIN)

    @property
    def movement(self):
        return self.indices(ST_MOVEMENT)

    def evidence_of(self, index):
        return tuple(self._evidence.get(index, ()))

    def count_physical(self):
        """实物落针总数：已完成 + 待完成，每个原编号恰计一次。"""
        return len(self.done) + len(self.remain)

    def audit_rows(self):
        """逐原编号输出可复查的审计行。"""
        rows = []
        for index in sorted(self._state):
            rows.append(
                {
                    "original_index": index,
                    "state": self._state[index],
                    "evidence": list(self._evidence.get(index, ())),
                }
            )
        return rows

    def assert_invariants(self, total_physical_indices):
        """核对账本不变量。total_physical_indices 为原花样真实落针编号集合。"""
        # 每个真实落针编号必须且只登记一次（done 或 remain）。
        seen = self.done + self.remain
        assert sorted(seen) == sorted(total_physical_indices), (
            "ledger does not partition physical stitches exactly once"
        )
        # 空移编号不得出现在实物集合里。
        assert not (set(self.movement) & set(seen)), "movement counted as physical"
        # 佐证唯一性：每个 done 编号的证据去重后仍指向同一原编号。
        for i in self.done:
            for ev in self._evidence[i]:
                assert ev["matched_index"] == i
