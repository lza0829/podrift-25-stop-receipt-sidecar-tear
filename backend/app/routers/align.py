from __future__ import annotations
from fastapi import APIRouter
from app.db import db
from app.services.common import rows
from app.services import sidecar as sc
from app.services import sidecar_mask
from app.services import sidecar_mask_panel
from app.services import sidecar_mask_ledger

router = APIRouter(tags=["对读屏"])


def _surface_align_impl():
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
            # 停止成功绝不与 sidecar 残留同框：必须是「最近一单是已完成的停止」，
            # 且主舱确已停止、无任何残留，三者同时成立才认成功。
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
    out = _surface_align_impl()
    with db() as _sc:
        return sidecar_mask_panel.panel_align_overlay(sidecar_mask.overlay_overview(out, _sc), _sc)

