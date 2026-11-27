from __future__ import annotations
from fastapi import APIRouter
from pydantic import BaseModel
from app.db import db, write_tx
from app.services.common import now_iso, rows
from app.services import sidecar as sc
from app.services import sidecar_mask
from app.services import sidecar_mask_ledger

router = APIRouter(tags=["启停单"])


class OrderIn(BaseModel):
    pod_id: int
    action: str  # 启动 | 停止
    target_image_id: int | None = None


_START = ("启动", "start", "Start")
_STOP = ("停止", "stop", "Stop")


def _record_order(conn, pod_id, action, img_id, status, note, sidecar_fate) -> int:
    """落一条启停单 + 事件痕，返回单号。"""
    cur = conn.execute(
        "INSERT INTO start_orders(pod_id, action, target_image_id, status, note, sidecar_fate, created_at)"
        " VALUES (?,?,?,?,?,?,?)",
        (pod_id, action, img_id, status, note, sidecar_fate, now_iso()),
    )
    conn.execute(
        "INSERT INTO events(kind, ref, detail, at) VALUES (?,?,?,?)",
        ("启停单", str(cur.lastrowid), f"{action} → {status} {note}", now_iso()),
    )
    return int(cur.lastrowid)


@router.get("/启停单")
def list_orders():
    with db() as conn:
        return rows(conn.execute("SELECT * FROM start_orders ORDER BY id DESC"))


def _surface_order_impl(body: OrderIn):
    action = (body.action or "").strip()
    if action in _STOP:
        return _stop_order(body)
    if action in _START:
        return _start_order(body)
    with write_tx() as conn:
        pod = conn.execute("SELECT * FROM pods WHERE id=?", (body.pod_id,)).fetchone()
        if not pod:
            return {"错误": "舱体不存在"}
        oid = _record_order(conn, body.pod_id, action, pod["image_id"], "失败", f"未知动作:{action}", None)
        return {"id": oid, "status": "失败", "note": f"未知动作:{action}"}


def _start_order(body: OrderIn):
    with write_tx() as conn:
        pod = conn.execute("SELECT * FROM pods WHERE id=?", (body.pod_id,)).fetchone()
        if not pod:
            return {"错误": "舱体不存在"}
        img_id = body.target_image_id or pod["image_id"]
        img = conn.execute("SELECT * FROM images WHERE id=?", (img_id,)).fetchone()
        status, note = "已受理", ""
        if not img or img["pull_state"] != "已就绪":
            status, note = "失败", "镜像未就绪"
        else:
            q = conn.execute("SELECT * FROM quotas WHERE id=1").fetchone()
            need_cpu = float(pod["cpu_quota"])
            need_mem = int(pod["mem_quota_mb"])
            if float(q["cpu_used"]) + need_cpu > float(q["cpu_limit"]) or int(q["mem_used_mb"]) + need_mem > int(q["mem_limit_mb"]):
                status, note = "失败", "配额不足"
            else:
                conn.execute(
                    "UPDATE pods SET run_state=?, image_id=?, rev=rev+1 WHERE id=?",
                    ("运行中", img_id, body.pod_id),
                )
                conn.execute(
                    "UPDATE quotas SET cpu_used=cpu_used+?, mem_used_mb=mem_used_mb+? WHERE id=1",
                    (need_cpu, need_mem),
                )
                status, note = "已完成", "启动成功"
        oid = _record_order(conn, body.pod_id, "启动", img_id, status, note, None)
        return {"id": oid, "status": status, "note": note, "sidecar_fate": None}


def _stop_order(body: OrderIn):
    """停主舱：主舱运行态、sidecar 收口、配额、启停单、事件同笔提交。

    收口成功 ⇒ 全部落库，单号状态已完成，sidecar_fate=已摘除；
    未收口   ⇒ 整笔回滚（pod/quota 原样），另起一笔记「失败」启停单，
               read 侧据此显示停止被拒，不留半截停止中。
    """
    try:
        with write_tx() as conn:
            pod = conn.execute("SELECT * FROM pods WHERE id=?", (body.pod_id,)).fetchone()
            if not pod:
                return {"错误": "舱体不存在"}
            # 先裁决 sidecar 命运；未收口直接抛，随后整笔回滚。
            fate = sc.decide_stop_fate(pod["sidecar"], pod["sidecar_state"])

            was_running = pod["run_state"] == "运行中"
            # 收口：主舱停止 + sidecar 摘除，原子完成。
            conn.execute(
                "UPDATE pods SET run_state=?, sidecar=NULL, sidecar_state=?, rev=rev+1 WHERE id=?",
                ("已停止", sc.SC_NONE, body.pod_id),
            )
            if was_running:
                conn.execute(
                    "UPDATE quotas SET cpu_used=MAX(0, cpu_used-?), mem_used_mb=MAX(0, mem_used_mb-?) WHERE id=1",
                    (float(pod["cpu_quota"]), int(pod["mem_quota_mb"])),
                )
            if fate == sc.FATE_RETRACTED:
                note = f"停止成功，sidecar[{pod['sidecar']}] 已摘除"
            else:
                note = "停止成功"
            oid = _record_order(conn, body.pod_id, "停止", pod["image_id"], "已完成", note, fate)
            return {"id": oid, "status": "已完成", "note": note, "sidecar_fate": fate}
    except sc.StopRejected as rej:
        # 整笔已回滚；单独记失败单，保留拒绝痕迹而不动 pod/quota。
        with write_tx() as conn:
            pod = conn.execute("SELECT image_id FROM pods WHERE id=?", (body.pod_id,)).fetchone()
            img_id = pod["image_id"] if pod else None
            oid = _record_order(conn, body.pod_id, "停止", img_id, "失败", rej.note, rej.fate)
        return {"id": oid, "status": "失败", "note": rej.note, "sidecar_fate": rej.fate}

@router.post("/启停单")
def create_order(body: OrderIn):
    out = _surface_order_impl(body)
    if not isinstance(out, dict):
        return out
    if out.get("错误") or out.get("ok") is False:
        return out
    with db() as _sc:
        return sidecar_mask_ledger.mirror_receipt(_sc, sidecar_mask.after_action(_sc, out))

def _surface_commit_diverge(conn, out):
    if conn is None or not isinstance(out, dict):
        return out
    if out.get("错误") or out.get("ok") is False:
        return out
    try:
        sidecar_mask.diverge_evidence(conn, out)
    except Exception:
        pass
    return out

