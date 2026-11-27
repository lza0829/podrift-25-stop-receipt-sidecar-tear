from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

# 在导入 app 之前锁定测试库路径：config 只在导入时读一次环境变量。
_TMP = Path(tempfile.mkdtemp(prefix="podrift-test-"))
os.environ["PODRIFT_DB"] = str(_TMP / "podrift.db")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402


@pytest.fixture()
def client():
    """每个用例从干净种子库起步：删库→重建 schema→重新播种。"""
    from app.config import DB_PATH
    from app.db import connect, init_schema
    from app.seed import seed_if_empty
    from fastapi.testclient import TestClient
    from app.main import app

    p = Path(DB_PATH)
    if p.exists():
        p.unlink()
    conn = connect()
    init_schema(conn)
    conn.close()
    seed_if_empty()

    return TestClient(app)
