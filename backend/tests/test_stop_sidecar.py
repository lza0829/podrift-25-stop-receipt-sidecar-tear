"""停主舱 × sidecar 命运夹具。

覆盖题面要求的四类：
  1. 停主舱拒残留：未收口 sidecar 存在时停主舱硬拒、全量回滚；
  2. 停后放行残留：本仓选定「拒残留」臂，放行不被接受——
     禁止制造「已停止 + sidecar 仍挂」的合法路径（已停止挂载被硬拒）；
  3. 并发改 sidecar：停主舱与改 sidecar 并发只产生单一结局；
  4. 半截脏停止回滚：收口途中任一步失败，pod/quota/启停单整票回滚。

以及读侧契约：对读屏残留格与停止单成败一致，残留绝不计成功。
"""

from __future__ import annotations

import sqlite3
import threading

import pytest


def _pods(client):
    return {p["name"]: p for p in client.get("/api/舱体").json()}


def _align(client):
    return {p["name"]: p for p in client.get("/api/对读").json()["舱体投影"]}


def _quota(client):
    return client.get("/api/配额").json()


def _orders(client):
    return client.get("/api/启停单").json()


# ---------------------------------------------------------------- 场景 1
def test_stop_with_mounted_sidecar_retracts_and_succeeds(client):
    pods = _pods(client)
    web = pods["web-a"]
    # 先启动主舱。
    r = client.post("/api/启停单", json={"pod_id": web["id"], "action": "启动"}).json()
    assert r["status"] == "已完成"

    # 挂一个「在册」sidecar。
    p = _pods(client)["web-a"]
    r = client.post(f"/api/舱体/{p['id']}/sidecar", json={"sidecar": "log-ship", "state": "在册", "expect_rev": p["rev"]}).json()
    assert r["ok"] is True

    before = _quota(client)
    r = client.post("/api/启停单", json={"pod_id": web["id"], "action": "停止"}).json()
    assert r["status"] == "已完成"
    assert r["sidecar_fate"] == "已摘除"

    after = _pods(client)["web-a"]
    assert after["run_state"] == "已停止"
    assert after["sidecar"] is None and after["sidecar_state"] == "无"
    assert after["残留格"] == "无残留"
    align = _align(client)["web-a"]
    assert align["停主舱成功"] is True

    # 同一笔启停单携带 sidecar 命运。
    o = _orders(client)[0]
    assert o["status"] == "已完成" and o["sidecar_fate"] == "已摘除"

    # 配额随停主舱退回。
    q = _quota(client)
    assert q["cpu_used"] < before["cpu_used"]


# ---------------------------------------------------------------- 场景 1b
def test_stop_rejected_when_sidecar_unclosed_and_full_rollback(client):
    web_id = _pods(client)["web-a"]["id"]
    client.post("/api/启停单", json={"pod_id": web_id, "action": "启动"})
    p = _pods(client)["web-a"]
    r = client.post(f"/api/舱体/{p['id']}/sidecar", json={"sidecar": "log-ship", "state": "未收口", "expect_rev": p["rev"]}).json()
    assert r["ok"] is True

    before_pod = _pods(client)["web-a"]
    before_q = _quota(client)
    r = client.post("/api/启停单", json={"pod_id": web_id, "action": "停止"}).json()
    assert r["status"] == "失败"
    assert r["sidecar_fate"] == "未收口拒停"

    # 主舱仍运行、sidecar 原样、配额未退——没有半截停止中。
    after_pod = _pods(client)["web-a"]
    assert after_pod["run_state"] == "运行中"
    assert after_pod["sidecar"] == "log-ship" and after_pod["sidecar_state"] == "未收口"
    assert after_pod["rev"] == before_pod["rev"]  # 拒绝不动版本
    assert _quota(client) == before_q

    align = _align(client)["web-a"]
    assert align["残留格"] == "未收口·停主舱受阻"
    assert align["停主舱成功"] is False


# ---------------------------------------------------------------- 场景 2
def test_post_stop_attach_is_hard_rejected(client):
    """「停后放行残留」不被接受：已停止主舱不得挂 sidecar。"""
    web_id = _pods(client)["web-a"]["id"]
    # web-a 初始即已停止。
    p = _pods(client)["web-a"]
    assert p["run_state"] == "已停止"
    r = client.post(f"/api/舱体/{p['id']}/sidecar", json={"sidecar": "log-ship", "state": "在册", "expect_rev": p["rev"]}).json()
    assert "错误" in r
    # 主舱仍是干净的停止态，无任何残留。
    after = _pods(client)["web-a"]
    assert after["sidecar"] is None and after["残留格"] == "无残留"


# ---------------------------------------------------------------- 场景 3
def test_concurrent_stop_and_sidecar_has_single_outcome(client):
    """停主舱与改 sidecar 并发：只允许单一结局，不出现双写脏态。"""
    web_id = _pods(client)["web-a"]["id"]
    client.post("/api/启停单", json={"pod_id": web_id, "action": "启动"})
    p = _pods(client)["web-a"]
    client.post(f"/api/舱体/{p['id']}/sidecar", json={"sidecar": "log-ship", "state": "在册", "expect_rev": p["rev"]})

    start = threading.Barrier(2)
    results: dict[str, dict] = {}

    def do_stop():
        start.wait()
        results["stop"] = client.post("/api/启停单", json={"pod_id": web_id, "action": "停止"}).json()

    def do_attach():
        start.wait()
        cur = _pods(client)["web-a"]
        results["attach"] = client.post(
            f"/api/舱体/{cur['id']}/sidecar",
            json={"sidecar": "trace-agent", "state": "未收口", "expect_rev": cur["rev"]},
        ).json()

    t1, t2 = threading.Thread(target=do_stop), threading.Thread(target=do_attach)
    t1.start(); t2.start(); t1.join(); t2.join()

    final = _pods(client)["web-a"]
    stop_ok = results["stop"]["status"] == "已完成"
    attach_ok = "错误" not in results["attach"]
    # 恰好单一结局：
    #  - 停主舱成功 ⇒ 最终已停止且 sidecar 被摘，挂载方必因主舱已停而拿到失败；
    #  - 停主舱失败（看到未收口）⇒ 最终仍运行、sidecar 为未收口，挂载已落库。
    if stop_ok:
        assert final["run_state"] == "已停止"
        assert final["sidecar"] is None and final["残留格"] == "无残留"
        assert attach_ok is False
    else:
        assert results["stop"]["sidecar_fate"] == "未收口拒停"
        assert final["run_state"] == "运行中"
        assert final["sidecar"] == "trace-agent" and final["sidecar_state"] == "未收口"
        assert attach_ok is True
    # 任何分支都不允许出现「已停止仍挂 sidecar」的非法双结局。
    assert not (final["run_state"] == "已停止" and final["sidecar"])


# ---------------------------------------------------------------- 场景 4
def test_half_failure_stop_rolls_back_whole_ticket(client, monkeypatch):
    """收口途中失败：pod/quota 整票回滚，不留半截。"""
    web_id = _pods(client)["web-a"]["id"]
    client.post("/api/启停单", json={"pod_id": web_id, "action": "启动"})
    p = _pods(client)["web-a"]
    client.post(f"/api/舱体/{p['id']}/sidecar", json={"sidecar": "log-ship", "state": "在册", "expect_rev": p["rev"]})

    before_pod = _pods(client)["web-a"]
    before_q = _quota(client)

    from app.routers import orders as orders_mod
    real = orders_mod._record_order

    def boom(conn, pod_id, action, img_id, status, note, sidecar_fate):
        if action == "停止" and status == "已完成":
            raise RuntimeError("模拟写单中断")
        return real(conn, pod_id, action, img_id, status, note, sidecar_fate)

    monkeypatch.setattr(orders_mod, "_record_order", boom)
    with pytest.raises(RuntimeError):
        client.post("/api/启停单", json={"pod_id": web_id, "action": "停止"})

    after_pod = _pods(client)["web-a"]
    # 主舱仍运行、sidecar 原样、配额未退——半截停止被整票抹掉。
    assert after_pod["run_state"] == "运行中"
    assert after_pod["sidecar"] == "log-ship"
    assert after_pod["rev"] == before_pod["rev"]
    assert _quota(client) == before_q


# ---------------------------------------------------------------- 读侧契约
def test_align_never_counts_illegal_residual_as_success(client):
    """直接注入非法态：已停止却挂 sidecar，读侧不得说成功。"""
    from app.config import DB_PATH

    conn = sqlite3.connect(DB_PATH)
    conn.execute("UPDATE pods SET run_state='已停止', sidecar='ghost', sidecar_state='在册' WHERE name='web-a'")
    conn.commit()
    conn.close()

    align = _align(client)["web-a"]
    assert align["残留格"] == "残留·不合法"
    assert align["停主舱成功"] is False


def test_successful_start_is_not_counted_as_stop_success(client):
    """最近一单是「启动」成功，读侧不得误当停主舱成功。"""
    web_id = _pods(client)["web-a"]["id"]
    client.post("/api/启停单", json={"pod_id": web_id, "action": "启动"})
    align = _align(client)["web-a"]
    assert align["run_state"] == "运行中"
    assert align["残留格"] == "无残留"
    assert align["停主舱成功"] is False
