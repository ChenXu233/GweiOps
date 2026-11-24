# 插件协议

`plugin.proto` 不依赖 Python 类型或核心实现。服务、生命周期、配置、事件、Hook 和效果四阶段都在这一份协议里。

## 可重复生成检查

```bash
python scripts/check_proto_languages.py --out build/proto-check
```

完整检查需要系统 `protoc`,生成 Python gRPC 桩、C++ 消息源码、Java 消息源码和 `FileDescriptorSet`,并核对 `PluginService` 的全部 RPC。只装 `grpcio-tools` 不算多语言环境。可用 `--python-only` 单独检查 Python 与描述符。生成目录是临时产物,不应提交。

## 其他语言的服务桩

先安装对应语言的 `protoc` 与 gRPC 插件,再从仓库根执行:

```bash
# Go
protoc -I proto --go_out=. --go-grpc_out=. proto/plugin.proto

# Java(消息由 java_out 生成,服务由 grpc-java 插件生成)
protoc -I proto --java_out=build/proto/java --grpc-java_out=build/proto/java \
  --plugin=protoc-gen-grpc-java=/path/to/protoc-gen-grpc-java proto/plugin.proto

# C#
protoc -I proto --csharp_out=build/proto/csharp --grpc_out=build/proto/csharp \
  --plugin=protoc-gen-grpc=grpc_csharp_plugin proto/plugin.proto
```

Node.js/TypeScript 可用 `@grpc/proto-loader` 直接加载 `proto/plugin.proto`,不需要把 Python 生成物带进插件进程。
