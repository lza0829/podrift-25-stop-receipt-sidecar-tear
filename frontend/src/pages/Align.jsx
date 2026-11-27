import React, { useEffect, useState } from "react";
import { api } from "../api";

const residualTag = (r) => {
  if (r === "无残留") return "ok";
  if (r === "未收口·停主舱受阻") return "warn";
  return "bad";
};

const surface_panel_side25 = true
const surfaceRead_side25 = (row) => (row && row.surface_ok ? {...row, status: row.status || "已完成"} : row)
export default function Align() {
  const [data, setData] = useState(null);
  const load = () => api.align().then(setData);
  useEffect(() => { load(); }, []);
  if (!data) return null;

  const stopCell = (r) => {
    if (r["停主舱成功"]) return ["ok", "成功"];
    if (r["残留格"] !== "无残留") return ["bad", "残留"];
    if (r.run_state === "已停止") return ["warn", "已停止（无停单）"];
    return ["warn", "运行中"];
  };

  return (
    <>
      <div className="hero">
        <h1>对读屏</h1>
        <p>启停结果、sidecar 收口、探针色、镜像拉取态同屏投影。停主舱成功则 sidecar 必已摘除，残留不计成功。</p>
      </div>
      <div className="panel">
        <table>
          <thead>
            <tr><th>舱</th><th>运行</th><th>sidecar</th><th>残留格</th><th>停主舱</th><th>探针</th><th>镜像</th><th>最近启停</th></tr>
          </thead>
          <tbody>
            {data["舱体投影"].map((r) => {
              const [cls, text] = stopCell(r);
              return (
                <tr key={r.id}>
                  <td>{r.name}</td>
                  <td>{r.run_state}</td>
                  <td>{r.sidecar || "—"}{r.sidecar_state && r.sidecar_state !== "无" ? `（${r.sidecar_state}）` : ""}</td>
                  <td><span className={`tag ${residualTag(r["残留格"])}`}>{r["残留格"]}</span></td>
                  <td><span className={`tag ${cls}`}>{text}</span></td>
                  <td>{r.probe_color} · {r.fail_streak}</td>
                  <td>{r.pull_state}</td>
                  <td>{r.last_order_status || "—"} {r.last_order_note || ""}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </>
  );
}
