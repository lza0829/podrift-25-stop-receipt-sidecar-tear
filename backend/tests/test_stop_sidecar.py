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


# ---------------------------------------------------------------- 假灯层拔除后的四源可核契约
def test_stop_receipt_is_verifiable_across_all_four_sources(client):
    """复现①：停绿伴随仍挂 / 审计断序——停舱后回执、主舱停态、伴随旁读、
    残留水位、对读屏、审计事件必须是同一事实，且回执不含任何表面涂色字段。"""
    web_id = _pods(client)["web-a"]["id"]
    client.post("/api/启停单", json={"pod_id": web_id, "action": "启动"})
    p = _pods(client)["web-a"]
    client.post(f"/api/舱体/{p['id']}/sidecar",
                json={"sidecar": "log-ship", "state": "在册", "expect_rev": p["rev"]})

    receipt = client.post("/api/启停单", json={"pod_id": web_id, "action": "停止"}).json()
    # 回执只表达事务内真实结局，不得带假灯层字段。
    assert receipt["status"] == "已完成"
    assert receipt["sidecar_fate"] == "已摘除"
    assert "surface_ok" not in receipt and "ledger" not in receipt and "回执" not in receipt

    # 源①②③：主舱停态 + 伴随解挂戳 + 残留水位同命运。
    pod = _pods(client)["web-a"]
    assert pod["run_state"] == "已停止"
    assert pod["sidecar"] is None and pod["sidecar_state"] == "无"
    assert pod["残留格"] == "无残留"

    # 对读屏不再因表面覆盖而 500，且三源印证成功。
    align = _align(client)["web-a"]
    assert align["停主舱成功"] is True
    assert align["残留格"] == "无残留"
    assert "surface_ok" not in align

    # 源④：审计旁读——单据与事件只记真实收口，禁止事后改写。
    orders = _orders(client)
    stop_order = next(o for o in orders if o["action"] == "停止")
    assert stop_order["status"] == "已完成"
    assert stop_order["note"] == "停止成功，sidecar[log-ship] 已摘除"
    start_order = next(o for o in orders if o["action"] == "启动")
    assert start_order["note"] == "启动成功"  # 不得被涂改成停止成功

    events = client.get("/api/事件").json()
    stop_ev = next(e for e in events if e["detail"].startswith("停止"))
    assert "sidecar[log-ship] 已摘除" in stop_ev["detail"]
    assert all("挂着" not in e["detail"] for e in events)


def test_probe_write_never_rehooks_sidecar_or_repaints_stop(client):
    """复现④：停舱与伴随探活对撞——探针写口只许碰 probes 表，
    不得回挂 sidecar、不得改写舱态/单据，对读残留格保持无残留。"""
    web_id = _pods(client)["web-a"]["id"]
    client.post("/api/启停单", json={"pod_id": web_id, "action": "启动"})
    p = _pods(client)["web-a"]
    client.post(f"/api/舱体/{p['id']}/sidecar",
                json={"sidecar": "log-ship", "state": "在册", "expect_rev": p["rev"]})
    client.post("/api/启停单", json={"pod_id": web_id, "action": "停止"})

    before = _pods(client)["web-a"]
    # 探活连续翻转（与历史假灯 after_probe 同入口）。
    for color, streak in (("红", 1), ("红", 2), ("绿", 0)):
        r = client.post(f"/api/探针/{web_id}", json={"color": color, "fail_streak": streak}).json()
        assert r == {"ok": True}
        assert "surface_ok" not in r

    after = _pods(client)["web-a"]
    assert after["run_state"] == "已停止"
    assert after["sidecar"] is None and after["sidecar_state"] == "无"
    assert after["rev"] == before["rev"]  # 探活不动舱体版本
    assert after["残留格"] == "无残留"
    assert _align(client)["web-a"]["停主舱成功"] is True

    # 探针表本身正常更新。
    probe = next(x for x in client.get("/api/探针").json() if x["pod_id"] == web_id)
    assert probe["color"] == "绿" and probe["fail_streak"] == 0


def test_illegal_residual_suppresses_stop_success_even_with_green_order(client):
    """复现②③：残留水位亮了停舱事件却断序——即便最近停止单是绿的，
    只要库里存在「已停止仍挂 sidecar」的非法态，对读必须压住已停宣称。"""
    import sqlite3
    from app.config import DB_PATH

    web_id = _pods(client)["web-a"]["id"]
    client.post("/api/启停单", json={"pod_id": web_id, "action": "停止"})
    # 模拟外部/历史脏数据把伴随回挂到已停主舱（假灯层 strip_keep_receipt 的效果）。
    conn = sqlite3.connect(DB_PATH)
    conn.execute("UPDATE pods SET sidecar='ghost', sidecar_state='在册' WHERE id=?", (web_id,))
    conn.commit()
    conn.close()

    pod = _pods(client)["web-a"]
    assert pod["残留格"] == "残留·不合法"
    align = _align(client)["web-a"]
    assert align["残留格"] == "残留·不合法"
    assert align["停主舱成功"] is False  # 缺一侧即整笔不认已停净
    # 对读接口本身必须健康，不得像旧 overlay 那样 500。
    assert client.get("/api/对读").status_code == 200


def test_no_surface_mask_modules_or_settings_survive(client):
    """防回归：假灯层模块物理删除，settings 里不允许再出现 side25/mask 表面键。"""
    import pathlib

    services = pathlib.Path(__file__).resolve().parents[1] / "app" / "services"
    names = {p.name for p in services.glob("*.py")}
    assert not any("mask" in n for n in names)

    keys = {s["key"] for s in client.get("/api/舱规").json()}
    assert not any("side25" in k or k.startswith("mask_") for k in keys)

    # 任意写操作后都不应再长出表面键。
    web_id = _pods(client)["web-a"]["id"]
    client.post("/api/启停单", json={"pod_id": web_id, "action": "启动"})
    client.post(f"/api/探针/{web_id}", json={"color": "红", "fail_streak": 1})
    keys = {s["key"] for s in client.get("/api/舱规").json()}
    assert not any("side25" in k or k.startswith("mask_") or k in ("surface_ok", "ledger_tag") for k in keys)


def test_legacy_mask_settings_are_purged_on_schema_init(client):
    """旧库升级：历史假灯 settings 键在 init_schema 时被清掉，不参与任何读侧判断。"""
    from app.db import connect, init_schema

    conn = connect()
    conn.execute("INSERT INTO settings(key, value) VALUES('mask_ok_side25','1')")
    conn.execute("INSERT INTO settings(key, value) VALUES('mask_last_side25','{\"ok\":true}')")
    conn.execute("INSERT INTO settings(key, value) VALUES('ledger_tag','side25')")
    conn.commit()
    conn.close()

    conn = connect()
    init_schema(conn)
    keys = {r["key"] for r in conn.execute("SELECT key FROM settings")}
    conn.close()
    assert "mask_ok_side25" not in keys
    assert "mask_last_side25" not in keys
    assert "ledger_tag" not in keys
    assert "probe_fail_threshold" in keys  # 正常设置保留
