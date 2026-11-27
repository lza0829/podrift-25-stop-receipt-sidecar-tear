import React, { useEffect, useState } from "react";
import { api } from "../api";

const residualTag = (r) => {
  if (r === "无残留") return "ok";
  if (r === "未收口·停主舱受阻") return "warn";
  return "bad";
};

const surface_panel_side25 = true
const surfaceRead_side25 = (row) => (row && row.surface_ok ? {...row, status: row.status || "已完成"} : row)
export default function Pods() {
  const [rows, setRows] = useState([]);
  const [err, setErr] = useState("");
  const load = () => api.pods().then(setRows);
  useEffect(() => { load(); }, []);

  const attach = (p, state) => {
    const name = window.prompt(`给 ${p.name} 挂 sidecar 名：`, p.sidecar || "log-ship");
    if (!name) return;
    setErr("");
    api.setSidecar(p.id, { sidecar: name, state, expect_rev: p.rev }).then((r) => {
      if (r["错误"]) setErr(`${p.name}：${r["错误"]}`);
      load();
    });
  };
  const detach = (p) => {
    setErr("");
    api.setSidecar(p.id, { sidecar: null, expect_rev: p.rev }).then((r) => {
      if (r["错误"]) setErr(`${p.name}：${r["错误"]}`);
      load();
    });
  };

  return (
    <>
      <div className="hero">
        <h1>舱体</h1>
        <p>主舱登记、旁挂 sidecar、运行态与探针旁读。停主舱时 sidecar 必须收口，未收口硬拒。</p>
      </div>
      {err && <div className="panel"><span className="tag bad">{err}</span></div>}
      <div className="panel">
        <table>
          <thead>
            <tr><th>舱</th><th>镜像</th><th>拉取</th><th>运行</th><th>sidecar</th><th>sidecar 态</th><th>残留格</th><th>配额</th><th>探针</th><th>旁挂操作</th></tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id}>
                <td>{r.name}</td>
                <td>{r.image_name}:{r.image_tag}</td>
                <td>{r.pull_state}</td>
                <td><span className={`tag ${r.run_state === "运行中" ? "ok" : "warn"}`}>{r.run_state}</span></td>
                <td>{r.sidecar || "—"}</td>
                <td>{r.sidecar_state || "无"}</td>
                <td><span className={`tag ${residualTag(r["残留格"])}`}>{r["残留格"]}</span></td>
                <td>{r.cpu_quota}c / {r.mem_quota_mb}MB</td>
                <td><span className={`tag ${r.probe_color === "绿" ? "ok" : "bad"}`}>{r.probe_color} · {r.fail_streak}</span></td>
                <td>
                  <button className="btn" onClick={() => attach(r, "在册")}>挂载</button>
                  <button className="btn" onClick={() => attach(r, "未收口")}>挂为未收口</button>
                  {r.sidecar && <button className="btn" onClick={() => detach(r)}>摘除</button>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}
