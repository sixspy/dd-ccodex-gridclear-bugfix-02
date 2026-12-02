# 电力现货出清台（22-gridclear）

- **所属领域**：其它垂类行业  
- **子方向**：电力现货市场出清与结算  
- **端口**：`12540:8000`（`docker compose up -d --build`）

## 骨架一句话

交易日申报截止后须先封存边际出清快照，才能回写正式结算电量；未封存出清快照则正式结算电量零增；阻塞管理锁定后才能入账偏差考核。

## H3 备择写路径

| 链路 | 路径甲 | 路径乙 |
| --- | --- | --- |
| 出清快照→结算 | 未封存整笔拒写正式结算 | 影子结算草案待封存后原子升正 |
| 阻塞锁→偏差考核 | 缺阻塞锁整笔拒写考核 | 影子考核草案 |
| 闸门→出清演算 | 未关闸禁跑正式出清 | 试算出清不落正式封存链 |

## 账号

| 用户名 | 密码 | 角色 |
| --- | --- | --- |
| dispatcher | grid123 | 出清调度 |
| trader | bid123 | 申报员 |
| viewer | view123 | 只读 |

## 一键起栈

```bash
cd projects/22-gridclear
docker compose up -d --build
# 浏览器 http://127.0.0.1:12527
```

## 本地开发

```bash
cd projects/22-gridclear
pip install -r requirements.txt
python -m uvicorn app:app --app-dir backend --reload --port 8000
pytest
python scripts/count_loc.py
```

## 业务模块（后端）

`clearing_engine` · `gates_svc` · `cert_svc` · `clearing_svc` · `snapshots_svc` · `settlements_svc` · `congestion_svc` · `imbalance_svc` · `market_svc` · `audit_svc` · `locks_svc` · `stubs_scada` · `stubs_cim`

## 前端视图

出清看板 · 申报闸（证书有效期×放行记录联查） · 申报曲线 · 结算流水 · 阻塞锁 · 偏差考核 · 交易日历 · 机组 · 主体（证书有效期栏+补证） · 空桩桥 · 操作审计

## gridclear-bugfix-02 证书过期主体禁过申报闸

- 夹具：`fixtures/certificates.json` 中 `GEN-EAST` 证书有效期至 `2026-06-30`（运行日 2026-12-02 已过期），名下 `U-TH-01/U-TH-02/U-GAS-04` 曲线此前仍过闸。
- 写法甲（事务硬闸，`POST /api/gates/cert-release`）：证书有效核验与 `gate_release_records` 正式放行行捆同一事务，抢 `cert_gate_mutex`「过期放行互斥」键；过期则事务回滚、正式放行无新行，拒放/败方另开独立事务记审计。
- 写法乙（影子拒放，`POST /api/gates/cert-intent` + `cert_reject_shadow`）：过期意图进影子表，正式放行升正前不增；`POST /api/certificates/renew` 补证时同事务原子结案并写「证书过期拒放」审计。
- 闸页联查：`GET /api/gates/overview`（时段×主体：证书有效期、`reportable`、正式放行计数、影子待结）；曲线提交 `POST /api/market/bids` 同样受证书闸约束。
- 红灯测试（先红后绿）：`pytest tests/gc_b02_cert_gate.py tests/gc_b02_mirage_cert.py tests/gc_b02_race_cert.py`（已纳入 `pytest.ini` 的 `python_files`，裸 `pytest` 全量 32 项）。
- 并发压迫：`python scripts/race_gc_b02_cert_gate.py --pressure 120`（`PRESSURE_TARGET=120 > 110`；支持 `--base-url` 打真实 HTTP 栈）。