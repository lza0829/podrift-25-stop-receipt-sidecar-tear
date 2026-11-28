"""sidecar 旁挂生命周期与「停主舱」时的收口裁决。

收口架构【A：同命运可核】——全仓唯一路线，一次写死，不再切换：
  - 停止成功 ⇒ sidecar 必须被摘除（收口），主舱停态、伴随解挂、残留水位、
    停舱审计在同一个 BEGIN IMMEDIATE 事务内同笔同命运；
  - 「已停净」宣称必须四源可核：主舱停态 ∪ 伴随旁读（sidecar 已解挂）
    ∪ 残留水位（无残留）∪ 停舱审计旁读（最近停止单已完成），缺一侧即不认；
  - sidecar 卡在「未收口」⇒ 停主舱整笔硬拒、全量回滚，不留半截停止中；
  - 对读屏残留格绝不把「已停止仍挂着 sidecar」计成普通在册挂接或停止成功；
  - 禁止任何事务外的涂色/回挂/表面覆盖层：读侧只投影库里的同事实，
    回执只表达事务真实结局，探针等其它写口不得触碰 pods/启停单。

另一条「放行残留 / 残留缺口账」臂（停后仍挂、回执先绿再记缺口）在本仓不启用，
残留口径一经选定不再切换，故不提供对应写口。

状态机（pods.sidecar_state）：
  无       —— 未旁挂（sidecar 名为 NULL）
  在册     —— 正常运行伴随的旁挂，可被收口
  未收口   —— 旁挂存在但无法收回（在途不可让渡），停主舱必须硬拒

非法态势（读侧一律判残留、不计成功）：
  已停止 + sidecar_state ∉ {无}   —— 正是本臂要消灭的「停主舱 sidecar 仍挂」。
"""

from __future__ import annotations

SC_NONE = "无"
SC_MOUNTED = "在册"
SC_UNCLOSED = "未收口"

# 允许由「改 sidecar」写口设置的旁挂状态（无 由摘除隐式到达）。
ATTACHABLE_STATES = (SC_MOUNTED, SC_UNCLOSED)

# 停主舱裁决结果
FATE_NONE = "无旁挂"
FATE_RETRACTED = "已摘除"
FATE_REJECTED = "未收口拒停"

# 只读发射的残留分类
RESIDUAL_NONE = "无残留"
RESIDUAL_ILLEGAL = "残留·不合法"      # 已停止却仍挂着 sidecar（本臂禁止）
RESIDUAL_IN_FLIGHT = "未收口·停主舱受阻"  # 运行中且 sidecar 未收口


class StopRejected(Exception):
    """停主舱被硬拒（sidecar 未收口）。整笔回滚，不写任何 pod/quota 变更。"""

    def __init__(self, fate: str, note: str):
        super().__init__(note)
        self.fate = fate
        self.note = note


class ConcurrentModification(Exception):
    """写入途中版本号不匹配：并发改 sidecar 抢先落库，本票整笔回滚。"""


def normalize_state(sidecar, state) -> str:
    """把 (sidecar 名, 状态) 归一成合法状态值。

    名字为空 ⇒ 无。名字在、状态缺省 ⇒ 在册（既有数据旁挂默认按在册读）。
    """
    if not sidecar:
        return SC_NONE
    if state in ATTACHABLE_STATES:
        return state
    if state == SC_NONE:
        # 名字在却标「无」属脏数据，按在册收口而非放行残留。
        return SC_MOUNTED
    return SC_MOUNTED


def decide_stop_fate(sidecar, state) -> str:
    """停主舱时 sidecar 的裁决（不改库，纯判定）。

    返回 FATE_*；若必须硬拒则抛 StopRejected。
    """
    st = normalize_state(sidecar, state)
    if st == SC_NONE:
        return FATE_NONE
    if st == SC_MOUNTED:
        return FATE_RETRACTED
    # 剩余只能是未收口（含任何无法归一的脏态）：硬拒。
    raise StopRejected(
        FATE_REJECTED,
        f"sidecar[{sidecar}] 未收口，停主舱被拒（整笔回滚）",
    )


def classify_residual(run_state: str, sidecar, state) -> str:
    """读侧残留格分类，供对读屏/舱体列直接展示。

    - 已停止且 sidecar 名为空           ⇒ 无残留
    - 已停止且 sidecar 名在（任何状态） ⇒ 残留·不合法（绝不计成功）
    - 运行中且 sidecar 未收口           ⇒ 未收口·停主舱受阻
    - 运行中且 sidecar 在册/无          ⇒ 无残留
    """
    st = normalize_state(sidecar, state)
    stopped = run_state == "已停止"
    if stopped:
        return RESIDUAL_NONE if st == SC_NONE else RESIDUAL_ILLEGAL
    if st == SC_UNCLOSED:
        return RESIDUAL_IN_FLIGHT
    return RESIDUAL_NONE
