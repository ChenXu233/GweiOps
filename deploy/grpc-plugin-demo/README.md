# 进程外插件示例

一个最小的 gRPC 插件:自己的进程、自己的依赖,核心只通过 `plugin.yaml` 里的
`endpoint` 找到它。能力、任务名映射、效果声明、配置声明全在清单里声明——wire 只承载调用。

它演示的不是"能连上",而是两件在进程外最容易漏的事:

- **当一个效果提供者**:`scan.todos` 是一条真效果。执行在目标目录落一个印记,句柄就是印记文件名,撤销 = 删掉它,验证 = 印记还在不在。变更单元推得完、撤得掉。
- **拿到自己的配置**:进程外读不到核心的环境变量与库,值由核心经 `Configure` 推下来。

字段与失败语义见[插件系统参考](../../docs/reference/plugin-system.md#进程外grpc插件)。

## 跑一次

```bash
# 默认开发编排会同时起 postgres、redis、独立 gRPC demo 和引擎。
# demo 健康后引擎才启动;清单挂到 /plugins-extra,endpoint 覆盖为编排内网服务名。
docker compose up --build

# 看它有没有被认出来
curl -sS -H 'x-gwei-token: console-operate-token-2026' localhost:8000/api/plugins | jq '.[] | select(.name=="demo-remote-scan")'
#    返回值里 capabilities 有 scan.todos,enabled 为 true

# 给它的配置(核心会推下去;插件把它写进印记)
curl -sS -X PUT localhost:8000/api/settings/scopes/demo-remote-scan \
  -H 'x-gwei-token: console-operate-token-2026' \
  -H 'content-type: application/json' \
  -d '{"values": {"note": "手工验证的印记"}}'

# 当效果用:走出口或 intent 都会落成一个变更单元,
#    执行后在目标目录里能看到 <句柄>.gwei-scan.json
```

清单默认启用;它只在部署方把目录放进 `PLUGINS_EXTRA_DIRS` 时被发现。开发编排显式挂载这个目录,生产编排不会因此自动获得 demo。

目录没有清单时,`PLUGINS_GRPC` 也支持临时接入(`name=host:port`),但该方式没有清单,
也就没有任何能力声明,只能用来确认远端可达。正式接入把 `plugin.yaml` 放进插件目录。

## 换个语言写

`proto/plugin.proto` 就是全部合同,任何有 gRPC 的语言都能照着实现:

```bash
python scripts/check_proto_languages.py --out build/proto-check  # Python/C++/Java + 描述符
# Go、Java gRPC、C# 与 Node 加载方式见 proto/README.md
```
