# Alertmanager 真实投递验收

这组配置让官方 Prometheus 持续评估一条 firing 告警并交给官方 Alertmanager,再经共享令牌投到引擎。Alertmanager 不支持自定义 webhook 请求头,所以验收编排用独立 Nginx 代理注入 `X-Gwei-Token`,不改核心入口。效果是使用独立 gRPC demo 在隔离卷里落一个扫描印记,不会修改生产服务、GitHub 或 CNB。

```bash
docker compose -f docker-compose.yml -f docker-compose.override.yml -f deploy/alertmanager/docker-compose.yml up --build -d
```

启动后可用 `python scripts/acceptance_alertmanager.py` 等待真实 firing、kept 账本与重复投递断言。

告警注解 `gwei_effect` 声明 `scan.todos`,所以真实路径是 Alertmanager → 信号 → 事故 → intent → 变更单元 → kept。相同 fingerprint 与 startsAt 的重复投递必须返回 `duplicate`,不得重复入队。引擎未配置 `ALERTMANAGER_WEBHOOK_TOKEN` 时入口必须返回 503。

同一份 `prometheus.yml` 里还有一个 `gwei` 抓取作业:被它运维的系统都在 Prometheus 里,它自己也得在。抓的是引擎的 `GET /api/metrics/prometheus`(文本格式 0.0.4)。引擎开了鉴权时这个端点要一把只读令牌;令牌由 `GWEI_METRICS_TOKEN` 给出(默认是这份验收编排里那把控制台令牌)。

`http_headers` 的值**不展开环境变量**(Prometheus 只对 external_labels 展开),写 `${GWEI_METRICS_TOKEN}` 发出去的是那串字符,抓到的永远是 401。所以这个 compose 里 prometheus 的 entrypoint 先把变量落成 `/tmp/gwei_metrics_token`,`prometheus.yml` 的 `files:` 再把它读走 —— 令牌仍然不进仓库的明文。
