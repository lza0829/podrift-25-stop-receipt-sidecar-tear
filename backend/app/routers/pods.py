from __future__ import annotations
from fastapi import APIRouter
from pydantic import BaseModel
from app.db import db, write_tx
from app.services.common import now_iso
from app.services import sidecar as sc
from app.services import sidecar_mask_panel

router = APIRouter(tags=["舱体"])


class SidecarIn(BaseModel):
    sidecar: str | None = None
    state: str | None = None
    expect_rev: int | None = None


def _pod_projection(r) -> dict:
    d = dict(r)
    d["残留格"] = sc.classify_residual(d["run_state"], d["sidecar"], d.get("sidecar_state"))
    return d


@router.get("/舱体")
def list_pods():
    with db() as conn:
        return [
            _pod_projection(r)
            for r in conn.execute(
                """
                SELECT p.*, i.name AS image_name, i.tag AS image_tag, i.pull_state,
                       pr.color AS probe_color, pr.fail_streak
                FROM pods p
                LEFT JOIN images i ON i.id = p.image_id
                LEFT JOIN probes pr ON pr.pod_id = p.id
                ORDER BY p.id
                """
            ).fetchall()
        ]


@router.post("/舱体/{pod_id}/sidecar")
def set_sidecar(pod_id: int, body: SidecarIn):
    """旁挂写口：挂接 / 改状态 / 摘除，与停主舱共用同一把写锁。

    - 已停止的主舱不得挂 sidecar（会造出本臂禁止的「停后残留」）⇒ 硬拒；
    - 可选 expect_rev 乐观锁：与停主舱并发时，版本不符则整笔回滚，不当成成功；
    - 摘除（sidecar 为空）把状态一并归「无」。
    """
    with write_tx() as conn:
        pod = conn.execute("SELECT * FROM pods WHERE id=?", (pod_id,)).fetchone()
        if not pod:
            return {"错误": "舱体不存在"}
        if body.expect_rev is not None and int(body.expect_rev) != int(pod["rev"]):
            return {
                "错误": "版本冲突：舱体已被并发修改，请重新读取",
                "rev": int(pod["rev"]),
            }

        name = (body.sidecar or "").strip() or None
        if name is None:
            conn.execute(
                "UPDATE pods SET sidecar=NULL, sidecar_state=?, rev=rev+1 WHERE id=?",
                (sc.SC_NONE, pod_id),
            )
            fate_note = "sidecar 已摘除"
        else:
            if pod["run_state"] == "已停止":
                return {
                    "错误": "主舱已停止，禁止挂接 sidecar（拒残留口径）",
                    "rev": int(pod["rev"]),
                }
            state = body.state if body.state in sc.ATTACHABLE_STATES else sc.SC_MOUNTED
            conn.execute(
                "UPDATE pods SET sidecar=?, sidecar_state=?, rev=rev+1 WHERE id=?",
                (name, state, pod_id),
            )
            fate_note = f"sidecar[{name}] 挂接为 {state}"

        conn.execute(
            "INSERT INTO events(kind, ref, detail, at) VALUES (?,?,?,?)",
            ("舱体", str(pod_id), fate_note, now_iso()),
        )
        updated = conn.execute("SELECT * FROM pods WHERE id=?", (pod_id,)).fetchone()
        d = dict(updated)
        return {"ok": True, "rev": int(d["rev"]), "sidecar": d["sidecar"], "sidecar_state": d["sidecar_state"]}

def _surface_pods_side25() -> dict:
    return {"tag": "side25", "panel": "pods"}

def _side25_panel_wrap(conn, payload):
    try:
        return sidecar_mask_panel.panel_boost(conn, payload if isinstance(payload, dict) else {})
    except Exception:
        return payload if isinstance(payload, dict) else {}

