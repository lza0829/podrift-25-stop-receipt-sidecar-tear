from __future__ import annotations
from fastapi import APIRouter
from app.db import db
from app.services.common import rows
from app.services import sidecar as sc

router = APIRouter(tags=["对读屏"])


def _build_align_view():
    with db() as conn:
        pods = rows(
            conn.execute(
                """
                SELECT p.id, p.name, p.run_state, p.sidecar, p.sidecar_state,
                       pr.color AS probe_color, pr.fail_streak,
                       i.pull_state, o.action AS last_order_action,
                       o.status AS last_order_status, o.note AS last_order_note,
                       o.sidecar_fate AS last_sidecar_fate
                FROM pods p
                LEFT JOIN probes pr ON pr.pod_id = p.id
                LEFT JOIN images i ON i.id = p.image_id
                LEFT JOIN start_orders o ON o.id = (
                  SELECT MAX(id) FROM start_orders WHERE pod_id = p.id
                )
                ORDER BY p.id
                """
            )
        )
        for p in pods:
            done = p["last_order_status"] == "已完成" and p["last_order_action"] == "停止"
            residual = sc.classify_residual(p["run_state"], p["sidecar"], p.get("sidecar_state"))
            p["残留格"] = residual
            # 架构 A 四源合一，缺一不认：
            #   ① 最近一单确为「已完成的停止」（停舱审计旁读）
            #   ② 主舱 run_state 确为已停止（主舱停态）
            #   ③ 残留水位 = 无残留（伴随旁读：sidecar 必已解挂）
            # 任一源对不上（含已停止仍挂 sidecar 的非法态）一律压下「已停净」宣称。
            p["停主舱成功"] = bool(
                done
                and p["run_state"] == "已停止"
                and residual == sc.RESIDUAL_NONE
            )
        quota = dict(conn.execute("SELECT * FROM quotas WHERE id=1").fetchone())
        policy = dict(conn.execute("SELECT * FROM restart_policy WHERE id=1").fetchone())
        return {"舱体投影": pods, "配额": quota, "重启策": policy}

@router.get("/对读")
def align_view():
    # 只读真实投影：不做任何表面覆盖，对读残留格与停舱审计同库同事实。
    return _build_align_view()

