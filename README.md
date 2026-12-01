# 惰光 · 社区黑白暗房红灯滤色片换档复照

青迳社区暗房由三个志愿值班员轮换黑白课。红灯滤色片换装时，肉眼亮度不能说明不同相纸的感光变化。旧流程偶尔拿错相纸批次，把未曝光条与实物混记，或在旧序号已经变更时继续签原任务。本服务跟踪灯框与序号、传感器剂量、同批次对照纸条和换档签单。数据与阈值均为合成课堂模拟。

| 角色 | 职责 |
|---|---|
| operator | 开复照、录三通道、提交估计及独立实纸执据 |
| admin | 录参考照度和签物理换档 |
| viewer | 查设备、相纸、模型及换档证 |

1. 09:00 查 `RED-HALL` 当前装片 `R-OLD`。
2. 09:03 核 `R-NEW` 适配矩形框，与相纸批 `RC-J08` 同次测试。
3. 09:10 抄传感器三通道和试照分钟数。
4. 09:15 模型给出相纸增雾预测。漏蓝高则提示保持旧片。
5. 09:25 修正后复测，另留未照纸条和同批曝光纸条。
6. 09:35 核实物差值 0.013 与候选装片序号。
7. 09:40 主管用现场定位签交换序号。

## 启动

```sh
cp .env.example .env
docker compose config --quiet
docker compose up -d --build --wait
docker compose exec -T backend python -m scripts.seed_demo
```

查 `docker compose port gateway 80`、`GET /health`、`GET /openapi.json`。 `POST /auth/login` 接收 `username`、`password` 返回 Bearer Token。演示账号 `admin`、`operator`、`viewer` 的密码依次为 `admin-wangxu-demo`、`operator-wangxu-demo`、`viewer-wangxu-demo`。

读 `GET /darkrooms/RED-HALL`。 用 `POST /filter-trials` 开案，在试验子路径 `/photometer`、`/fog-model`、`/paper-exposure` 和 `/replacement` 依次提交，或读取 `GET /jobs/{id}`、`GET /filter-trials/{code}`。

| 技术 | 用途 |
|---|---|
| Python 3.12 / FastAPI | 资产、相纸和换装接口 |
| NumPy / scikit-learn | 主成分和岭回归 |
| PostgreSQL | 独立读数、纸片与实物签 |
| Redis / Nginx | worker 心跳、网关 |
| Docker Compose | 五服务 |

`.env.example` 提供三端口、数据库、JWT 和 seed 配置。初次可覆写 `DEMO_ADMIN_PASSWORD`、`DEMO_OPERATOR_PASSWORD`、`DEMO_VIEWER_PASSWORD`，关闭 demo 用 `SEED_DEMO=false`。本机进入 `backend/` 安装依赖，设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET`、`PROJECT_ID` 后运行 `uvicorn main:app` 和 `python -m core.queue_worker`。

模型只用同相纸类历史，将通道读数乘试照时间。标准化剂量后取两主成分并拟合增雾，记录 explained variance、残差与参考摘要。释放规则审查预测加均方根误差、同批相纸实测和物理序号。 `PaperClass` 见 `backend/domain/contracts.py`、迁移 010。MIT License，见 [LICENSE](LICENSE)。

## 撤样与红灯停用 / 复亮（受潮纸样规则）

校准纸样受潮必须撤样。撤样只登记标记（`sample_withdrawals`），不删除 `photometry_reference` 原行；所有预测（`/fog-model` 与 worker）只使用未撤样的同纸类历史，预测结果额外记录 `sample_refs` 训练清单。

- `POST /sample-withdrawals`（operator/admin）：`{sample_ref, reason?, detail?, idempotency_key?}`。`reason` 接受 `damp` 或“受潮”等别名。同一 `sample_ref`（或同一 `idempotency_key`）重试返回同一撤样记录（HTTP 200、`replayed=true`），**不重复开停用单**。路径别名：`POST /photometric-reference/{sample_ref}/withdraw`、`POST /samples/{sample_ref}/withdraw`；`GET /sample-withdrawals`、`GET /photometric-reference`（带 `withdrawn` 标记）。
- 撤样后对账在用红灯：若该暗房当前装片对应的原换档签单（`filter_releases`，按 `candidate_serial=installed_filters.serial` 定位）所用预测引用了被撤纸样，则自动开一张 `lamp_disable_orders`（`reason=withdrawn_sample`，`(source_withdrawal, room)` 唯一）并把 `lamp_states` 置为 `disabled`。**滤片留在框内**（不改 `installed_filters`），**原换档签单留存**（不删 `filter_releases`）。所有引用该纸样的旧预测在 `prediction_returns` 登记“退回”，`GET /jobs/{id}` 会返回 `returned` 与 `returned_by_withdrawal`；此后 `/replacement` 与 `/relight` 均拒绝使用这些 job。
- `POST /filter-trials/{code}/trace-check` 与 `POST /lamps/{room}/trace-check`（body 可带 `trial`）：核对同纸类换档签单能否凭 job 的 `sample_refs` + `training_sha256` 复原所用纸样。查不清时按该签单幂等开 `reason=untraceable_signoff` 停用单（`source_release` 部分唯一索引），灯先停用。
- 复亮走专用复验案：`POST /filter-trials` 开 `purpose="recheck"` 的试验，`current_serial` 与 `candidate_serial` 必须都等于当前装片序号（滤片留框），并带 `disable_ref`（或在 `/lamps/{room}/relight` body 带 `order_ref`）；`paper_batch` 必须与停用单记录的**原相纸批次**一致。随后照常 `/photometer` → `/fog-model`（按撤样后的历史重做预测）→ `/paper-exposure`（独立纸条，检验人不得等于复亮签字人，密度差窗口同换档验收）。
- `POST /filter-trials/{code}/relight`（admin/operator，签字与纸条检验人分离）或 `POST /lamps/{room}/relight`（body 可省略 `trial`，按停用单关联复验案解析；接受 `disable_ref/order_ref`、`disable_order_id/order_id`）：预测 `ready`、指纹与当前未撤样历史一致、纸条合格后才写 `lamp_relights` 复亮凭据、关闭停用单并重算灯态；仍有未关闭停用单时灯保持 `disabled`。同一复验案不得重复复亮。
- 并发提交：撤样与换档验收/复亮在同一暗房上以房间级事务咨询锁串行化。撤样先提交则旧预测被退回、签字/复亮 409；签字先提交则撤样对账仍会补开停用单（压力测试覆盖两种次序）。需要单请求同时提交时用 `POST /withdrawal-submissions`（或 `/sample-withdrawals/combined`），body 在撤样之外带 `action: {kind:"replacement"|"relight", ...}`；动作用保存点执行，被退回时撤样与停用单仍保留，响应 `action.ok=false`。
- 查灯与凭据核对：`GET /lamps/{room}` 返回灯态、当前装片/滤片、全部停用单（含嵌入的复亮凭据与逐项 `verification.checks`）；`GET /lamps`、`GET /lamp-disable-orders`、`GET /lamp-disable-orders/{order_ref}`、`POST /lamps/{room}/verify` 可核对停用与复亮凭据链（撤样记录、原签单、重做 job 成功且 ready、训练指纹、独立纸条密度与签字分离、单据开闭时间）。`GET /darkrooms/{code}` 的 `lamp` 字段内嵌同一视图，`GET /filter-trials/{code}` 增加 `lamp_relight`。

迁移见 `backend/migrations/030_lamp_withdrawal.sql`。
