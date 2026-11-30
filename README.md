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
