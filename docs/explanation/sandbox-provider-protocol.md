# 沙箱提供者协议

> 状态:已落地(2026-12-14) | 读者:架构 / 后端 / 插件作者
> 上游:[Harness 执行层](harness-execution-layer.md)、[插件系统参考](../reference/plugin-system.md)
> 口径:本文只写「一个插件怎么提供一种执行面」这份合同。现状以代码为准:[沙箱契约](../../engine/harness/sandbox.py)、[插件系统参考](../reference/plugin-system.md#沙箱声明)。

## 1 一句话

**换一个地方跑 = 换一个插件。** 核心只留 `local`(一条命令,进程与工作区都在本机)。CNB 托管执行面与常开的 ssh 会话是官方包,别的执行面(别家的 CI、另一台机器、一个容器池)各写一个 `sandbox.provide` 的包,调用面一行不改。

两侧的入口各一处:核心这侧是 [engine/harness/sandbox.py](../../engine/harness/sandbox.py) 的五个 `*_of()` 函数,插件那侧是 `grpc_server.py` 里把 wire 参数换回实参那一段。调用方不必知道对面在哪个进程里跑。

## 2 曾经缺的是什么

这张表留着当判据用:第三列全部是"能",走法见 §4。

| 问什么 | 在哪问 | 进程外能答吗 |
| --- | --- | --- |
| 这个沙箱叫什么 | 清单 `sandbox.name` | 能 |
| 显示名是什么 | 清单 `sandbox.label` | 能 |
| 缺配置时该填哪个变量 | 清单 `sandbox.config_hint` | 能 |
| `prepare(workspace, files)` | `run_harness` | 能 |
| `handshake(handle)` | `run_harness` | 能 |
| `invoke(handle, command, env, timeout_s)` | `run_harness` / 独立复检 | 能 |
| `fetch(handle, paths)` | `run_harness` | 能 |
| `entries(handle)` | `run_harness` | 能 |

**曾经的问题**:`engine/harness/sandbox.py` 里是一段 `if kind == "local" / "ssh" / "cnb"` 的硬枚举,`cnb_sandbox.py` 707 行在核心里,`Settings` 里 7 个 `sandbox_cnb_*` 字段。要接一个执行面只有两条路:改核心,或者把核心里的 CNB 代码复制一份改成自己那家。这条路对第三方进程外插件根本不通——`GrpcPluginProxy` 只抄了清单的 `binding` 与 `tenant`,五个动作一个都调不到。

这一条改的是执行面,它不改产品外形:入口仍是 `SANDBOX=<名字>`,报告里仍是 `sandbox: {provider, id, url}`。

## 3 声明:清单里一块 `sandbox`

形状照 [来源声明](../reference/plugin-system.md#来源声明) 抄:声明在清单,执行在插件,核心在加载期解释。

```yaml
name: sandbox-cnb
type: action
capabilities: [sandbox.provide]
sandbox:
  name: cnb                       # SANDBOX=<这个名字> 按它解析
  label: CNB                      # 页面上给人看的名字
  config_hint: GWEI_SANDBOX_CNB_REPO   # 还差配置时,告诉人去填哪个变量
```

规则,全部是加载期判据:

1. `sandbox.name` 必须匹配 `^[a-z0-9][a-z0-9._-]{0,63}$`——与 [signal.normalize](../../engine/ingest/signal.py) 同一份词法。
2. 有 `sandbox` 块就必须声明 `sandbox.provide`;声明了 `sandbox.provide` 却没有 `sandbox` 块,加载期**拒绝**。否则就是「装上了但 `SANDBOX=<哪个>` 不知道交给谁」。
3. `sandbox` 块里有不认识的键就拒,不静默丢掉。
4. 同一个 `sandbox.name` 出现在两个清单里,加载期拒绝;运行期 `sandbox_provider()` 也拒「猜一个」。
5. 清单的 `sandbox.name` 与实例的 `name` 属性**不许同时说两种话**:清单是唯一声明源,实例属性只在清单没写时兜底。

`local` 不在任何一个清单里:它是核心自带的那一个,永远在 `sandbox_catalog()` 里,不依赖任何插件。

## 4 调用:复用现有 wire,不加 rpc

核心侧唯一的调用面是 `engine/harness/sandbox.py` 的五个 `*_of()`。与来源协议同一条路子:任务名 + JSON 参数 + `metadata["sandbox"]`,不改 `proto/plugin.proto`。

| 动作 | 任务 | 参数 | 远端返回 |
| --- | --- | --- | --- |
| 把目录树送进去 | `sandbox.prepare` | `{"workspace_name": str, "files": {name: base64}}` | `{"handle": ...}` |
| 认一下它还在不在 | `sandbox.handshake` | `{"handle": ...}` | `{"ok": bool}` |
| 跑一条命令 | `sandbox.invoke` | `{"handle", "command", "env", "timeout_s"}` | `{"report", "exit_code", "output", "error", "timed_out", "entry"}` |
| 取产物 | `sandbox.fetch` | `{"handle", "paths": [...]}` | `{"files": {path: base64}}` |
| 说清它跑在哪 | `sandbox.entries` | `{"handle": ...}` | `{"entry": {"provider", "id", "url", "home", ...}}` |

表里的「任务」只是标签:远端按 `metadata["sandbox"]` 分派(`prepare` / `handshake` / `invoke` / `fetch` / `entries`),然后调自己的同名方法。插件写起来与进程内一模一样:

```python
class MySandbox:
    async def prepare(self, *, workspace, files): ...        # -> handle(任何 JSON 形状)
    async def handshake(self, handle): ...                    # -> bool
    async def invoke(self, handle, *, command, env, timeout_s): ...  # -> SandboxResult 或同形 dict
    async def fetch(self, handle, paths): ...                 # -> {path: bytes}
    async def entries(self, handle): ...                      # -> Entry 或同形 dict
```

三处形状上的决定:

- **文件与产物过 wire 是 base64 的原始字节**。代码、任务书、改动包都是字节;先 JSON 化再解析回来的已经不是同一串(可能是非 UTF-8、带 NUL 的二进制)。
- **`handle` 对核心是不透明的**。核心原样存、原样带回来,不解释它;远端可以把它当自增 id、文件名或签过名的令牌用。随 wire 走的是 JSON。
- **缺方法说得出「我不知道」**。远端没实现某动作时回 `{"unsupported": true, "reason": ...}`,核心据此抛 `SandboxError`。那句「这个沙箱缺哪一格」的话只有核心一处(`MISSING_PHRASE`),远端不复述一份近义的。

**方法名与进程内的同名方法刻意一致**(`prepare` / `handshake` / `invoke` / `fetch` / `entries`):它们是动作,不是装饰;代理上的入口叫 `sandbox_call`,与 `source_call` 同一个口径——同名的协程在 `if provider.handshake(handle)` 里恒真,那一关会被静默跳过。这件事由**代理的入口不同名**保证,不由插件改方法名保证。

## 5 进程外的三件代价,说清楚

1. **字节多过一次 base64**。这一场的目录树与改动包进 `prepare` / 出来 `fetch` 各一次编码。小仓库无所谓;`blobs.MAX_ARCHIVE_BYTES` 那一档(128 MB)的仓库过 base64 是 170 MB 的 JSON,这条路不该走——大载荷要用对象存储(见 [Harness 执行层](harness-execution-layer.md) §3.2)。
2. **每一场多几次 RTT**。五个动作各是一次 `ExecuteTask`;`prepare` / `handshake` / `fetch` / `entries` 用 `PLUGINS_GRPC_TIMEOUT_S` 的既有超时。`invoke` 例外:一次 harness 运行可能就是半小时(默认 `harness_timeout_s` 1800),所以它的 RPC 超时是这一场的预算加一点余量——用 10 秒去等一场构建,等到的永远是一个超时。
3. **插件进程挂了 = 这个沙箱挂了**。`build_from_settings()` 找不到它就说「认不出这个沙箱」并列出可选的名字,不悄悄回落到 `local`——**回落等于让人以为隔离还在**。

## 6 凭证:两个方向,别混

| 方向 | 走哪 | 规矩 |
| --- | --- | --- |
| 核心 → 插件 | 既有 `Configure` 推 scope 值 | 与所有进程外插件同一条路,不新开 |
| 插件 → 沙箱 | 它自己那一层的凭据(CNB 令牌、ssh 私钥) | 只开沙箱,不开生产;沙箱里没有生产凭据 |

沙箱里的东西能做的事仍然只有一件——调出口。这条边界在 [Harness 执行层](harness-execution-layer.md) §4 已经画过,协议不改它。

## 7 不解决什么

- **`SANDBOX` 仍是整个部署一份**,不是按租户一份。`sandbox.provide` 的实例声明 `binding: ""`,一个部署一套执行面。
- **独立复检(`harness-env.check_command`)仍只在 `local` 上成立**。别的提供者报 `status=unavailable` 并如实说「PR 已创建,代码未验证」——不因为它是插件就变成能做。
- **不给提供者加权限模型**。沙箱能做什么由核心的出口清单决定(`effects`),不因为它是一个插件就多一分。
- **进程内的 builtin 提供者与进程外走同一条判据,但不走同一条 RTT**。`sandbox-cnb` 与 `sandbox-ssh` 是内置包,进程内直接调同名方法。

## 8 怎么算做完

四条判据,都能机检:

1. 一个 `endpoint` 插件按 §3 声明 `sandbox`,装上后在 `sandbox_catalog()` 里;五个动作经 `*_of()` 走通,原始字节过 wire 后逐字节相同。(`tests/test_integration/test_sandbox_plugin.py`)
2. `sandbox.provide` 却没有 `sandbox` 块、反过来、写错的键、不合规的名字、两个清单抢同一个名字、清单与实例属性不一致:都在加载期被拒,各有自己的错误消息。(同一份用例。)
3. `SANDBOX=<name>` 按名字找装着的那一个;认不出的名字把可选的名字列出来,不回落 `local`;`local` 永远在名单里。(同一份用例。)
4. `engine/` 里没有一行 `CnbSandbox` / `cnb_sandbox`:搬出去之后核心不认识任何一家执行面。(同一份用例的最后一条。)
