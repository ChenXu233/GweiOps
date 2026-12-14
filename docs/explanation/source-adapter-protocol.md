# 来源适配器协议

> 状态:已落地(2026-12-14) | 读者:架构 / 后端 / 插件作者
> 上游:[平台架构](platform-architecture.md) §4.6、[目标](goals.md) 第 3 条
> 口径:本文只写「一个外部进程怎么当来源」这份合同。现状以代码为准:[webhook 入口](../../engine/api/routes/webhook.py)、[来源契约](../../engine/ingest/source.py)、[插件系统参考](../reference/plugin-system.md#webhook-适配器)。

## 1 一句话

**接一个新系统 = 一个适配器插件**,这句话对进程内与进程外现在都成立:来源的声明进清单(§3),调用走已有的 wire(§4),`proto/plugin.proto` 一个字节没改。

两侧的入口各一处:核心这侧是 [engine/ingest/source.py](../../engine/ingest/source.py) 的七个 `*_of()` 函数,插件那侧是 `grpc_server.py` 里把 wire 参数换回实参那一段。调用方不必知道对面在哪个进程里跑。

## 2 曾经缺的是什么

这张表留着当判据用:第三列从 [工作分解](../plan/wbs.md) 2.5 起全部是"能",走法见 §4。

| 问什么 | 在哪问 | 进程外能答吗 |
| --- | --- | --- |
| `source` 是谁 | 清单 `source.name` | 能(2.4) |
| `mentions` 是什么 | 清单 `source.mentions` | 能(2.4) |
| `produces` 是 event 还是 signal | 清单 `source.produces` | 能(2.4) |
| `config_hint` 是什么 | 清单 `source.config_hint` | 能(2.4) |
| `webhook_configured()` | 入口与 `source_catalog()` | 能(2.5) |
| `verify_webhook(headers, body)` | 入口 | 能(2.5) |
| `parse_webhook()` / `parse_signals()` | 入口 | 能(2.5) |
| `workspace_source(repo)` | `workflows/pipeline.py` | 能(2.5) |
| `read_pull()` / `list_issues()` | `pipeline.py` / `projects/connect.py` | 能(2.5) |

进程外插件在核心眼里是一个 `GrpcPluginProxy`,它只抄了清单里的 `binding` 与 `tenant`(`grpc_loader.py`)。所以这几件事只能由清单与 wire 回答,不能靠 `getattr` 打在实例上。

「官方插件强」曾经只能靠往 builtin 里堆:第三方进程外插件写不了来源,生态从源头被堵死。这一条改的是执行面,它不改产品外形。

## 3 声明:清单里一块 `source`

> 2.4 已落地。加载期的全部判据在 [插件系统参考](../reference/plugin-system.md#来源声明)。

形状照 [效果声明](../reference/plugin-system.md#效果声明) 抄:声明在清单,执行在插件,核心在加载期解释。声明权在清单的理由和效果一样——控制台在对面进程没起来时也要讲得清它是什么。

```yaml
name: caddy-adapter
type: adapter
class_name: CaddyAdapter          # 换成 endpoint,其余一个字段不用改

capabilities: [webhook.receive, webhook.verify]
tasks:
  webhook.receive: parse_signals  # 能力名 → 任务名,缺省为能力名下划线形式
  webhook.verify: verify_webhook

source:
  name: caddy                     # /webhook/<name> 按它分发
  label: Caddy                    # 页面上给人看的名字
  produces: signal                # event | signal,缺省 event
  mentions: []                    # 评论触发词;空 = 这个来源不接评论触发
  config_hint: CADDY_WEBHOOK_TOKEN
```

规则,全部是加载期判据:

1. `source.name` 必须匹配 `^[a-z0-9][a-z0-9._-]{0,63}$`——与 [signal.normalize](../../engine/ingest/signal.py) 同一份词法,不接受两份不一致的正则。
2. 有 `source` 块就必须声明 `webhook.receive`;声明了 `webhook.receive` 却没有 `source` 块,加载期**拒绝**。否则就是「装上了但接不上」——那种状态比没装更费解,因为页面上它明明是启用的。
3. `produces: signal` 必须声明 `webhook.receive` 的任务能交出信号列表;`produces: event` 必须能交出归一化事件。这一条由任务返回值校验(§4),不在加载期猜。
4. 同一个 `source.name` 出现在两个清单里,加载期拒绝。运行期 `webhook_adapter()` 也会抛「拒绝猜一个」,但那已经太晚:发现阶段就该让人看到冲突。
5. 清单里的 `mentions` 与实例属性 `mentions` **不许同时说两种话**:清单是唯一声明源,实例属性只在清单没写时兜底;两边都写了且不一致,加载期拒绝并指出是哪个字段。两处声明就是两处会漂移。

## 4 调用:复用现有 wire,不加 rpc

> 2.5 已落地。核心侧唯一的调用面是 `engine/ingest/source.py` 的七个 `*_of()`。


效果四方法已经证明过一条路:**任务名 + JSON 参数 + `metadata`** 能把语义送过去(`grpc_loader.py` 的 `_phase()`)。来源协议走同一条,不新增 rpc,也不改 `proto/plugin.proto`。

| 核心要的 | 任务 | 参数 | 远端返回 |
| --- | --- | --- | --- |
| 配了吗 | `source.status` | `{}` | `{"configured": bool}` |
| 验签 | 清单 `tasks.webhook.verify` | `{"headers": {...}, "body_b64": "..."}` | `{"ok": bool, "reason": ""}` |
| 产事件 | 清单 `tasks.webhook.receive` | 同上 | `{"event": {...} \| null}` |
| 产信号 | 清单 `tasks.webhook.receive` | 同上 | `{"signals": [...]}` |
| 代码从哪来 | `source.workspace` | `{"repo": "acme/api"}` | `{"archive_url", "token", "branch"}` |
| 接着改哪个 PR | `source.read_pull` | `{"repo", "number"}` | `{"pull": {...} \| null}` |
| 已有的议题 | `source.list_issues` | `{"repo", "cursor": ""}` | `{"issues": [...], "cursor": ""}` |

表里的「任务」那一列只是标签:远端按 `metadata["source"]` 分派(`status` / `verify` / `receive` / `signals` / `workspace` / `read_pull` / `list_issues`),任务名仍按清单的 `tasks` 映射走一遍,与效果四方法同一个口径——声明在清单,执行在插件。

前四行是接投递必需的,后三行可选。可选的意思是:远端说「没有这一格」时,核心照实说不拿默认值兜。`source.*` 这几个名字只是约定,核心按字符串调,不解释名字里的点。

三处形状上的决定:

- **body 过 wire 是 base64 的原始字节**。验签对原始字节算 HMAC,先 JSON 化再解析回来的字节已经不是同一串,验签会静默地永远失败。
- **`null` 要能表达**。`{"event": null}` 是「这条投递我不关心」,`{"signals": []}` 是「这次没查出什么」。这两种答案入口本来就分得开(`ignored` 与 `queued: 0`),wire 上不能塌成一个空对象。
- **缺方法说得出「我不知道」**。远端没实现某方法时回 `{"unsupported": true, "reason": ...}`,核心据此抛 `LookupError` 并报 `listed=false` 加原因。那句"这个来源缺哪一格"的话只有核心一处(`MISSING_PHRASE`),远端不复述一份近义的:两处措辞会漂移,而下游的 `listed` 判据靠它。

`mentions` **不上 wire**:它是静态声明,入队前在核心内存里判一次就够,为它多一次 RTT 只是让每条评论都慢一拍。

## 5 进程外的三件代价,说清楚

1. **验签发生在核心之外**。核心只能保证「没验过签就不入队」,保证不了「对面真验了」。这是把执行面交出去的必然代价,与效果提供者同一性质——平台登记并兑现,不代它负责。想要「核心自己验」的来源,就写进程内插件,这条路不关。
2. **投递路径上多一次 RTT**。webhook 本来就要落库、入队,多一次毫秒级调用不算瓶颈;但对面卡住会拖慢入口,所以沿用 `PLUGINS_GRPC_TIMEOUT_S` 的既有超时,超时按「验不了签」回 503,不 200。
3. **插件进程挂了 = 这个来源挂了**。入口要按「没装适配器」同一口径回 503 并点名来源——两种情况人能做的事不同,但「现在收不了投递」这件事是一样的,不该给人两种含糊。

## 6 凭证:两个方向,别混

| 方向 | 走哪 | 规矩 |
| --- | --- | --- |
| 核心 → 插件 | 既有 `Configure` 推 scope 值 | 与所有进程外插件同一条路,不新开 |
| 插件 → 核心 | `source.workspace` 的 `token` | 平台代持一次:只用于那一次归档下载,不进沙箱、不进账本、不进日志 |

第二条是这份协议里唯一一个「插件把秘密交给核心」的地方。它必须只用于下载:凭证进沙箱等于把来源的开代码权限交给一个跑模型的地方,那条线在 [Harness 执行层](harness-execution-layer.md) §4 已经画过。

## 7 不解决什么

- **入口只有一个,不变**。仍是 `POST /webhook/{source}`,仍按来源名分发,仍没有默认来源。
- **归一化的说法不变**。事件仍是 [events.py](../../engine/ingest/events.py) 那一种,信号仍是 [signal.py](../../engine/ingest/signal.py) 那一种。接一个新来源不需要动它们。
- **多租户没有因此变好**。signal 型投递到今天的租户来源仍是 `default_tenant_slug`;这条与本文无关,单独处理,别指望顺带解决。
- **不给来源加权限模型**。适配器能做什么仍由它声明的效果决定(`comment.create` / `pr.open`),不因为它是「来源」就多一分。

## 8 怎么算做完

三条判据,都能机检:

1. 一个 `endpoint` 插件按 §3 声明 `source`,装上后在 `GET /api/repos/sources` 里,`POST /webhook/<name>` 能把投递接到它并联到事故或三条工作流;原始字节过 wire 后验签仍成立;远端没实现 `list_issues` 时 `listed=false` 且给出原因。**接这个来源本身不改核心一行**——协议搬上 wire 的那一次改动不算。(判据在 `tests/test_integration/test_source_on_wire.py`,真起一个进程外适配器与真的 HTTP 入口。)
2. 声明了 `webhook.receive` 却没有 `source` 块、两个清单抢同一个来源名、清单与实例属性说法不一致:三种都在加载期被拒,各有自己的错误消息。(判据在 `tests/test_integration/test_source_declaration.py`。)
3. 同一份清单在进程内与进程外各装一次,核心读到的来源声明逐字相同。(同一份用例的最后一条:两次读取落在同一个解释函数上,与实例在哪里跑无关。builtin 四个适配器的语义没改,`tests/test_integration/test_source_adapters.py` 全绿。)
