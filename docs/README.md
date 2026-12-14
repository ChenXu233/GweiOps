# GweiOps 文档

> 状态:现行 | 日期:2026-11-22
> 读者:所有使用或修改 GweiOps 的人
> 口径:只描述当前 HEAD;实现历史在 git,不在文档里。

## 先读哪份

| 你想做什么 | 读这些文档 |
| --- | --- |
| 第一次了解平台 | [目标](explanation/goals.md) → [平台架构](explanation/platform-architecture.md) |
| 本地跑起来 | [根 README](../README.md) 的快速开始 |
| 写一个插件 | [写插件](how-to/write-a-plugin.md) → [插件系统](reference/plugin-system.md) |
| 查当前运行行为 | [运行时参考](reference/runtime.md) → [插件系统](reference/plugin-system.md) |
| 想知道一次自动变更的边界 | [变更单元契约](explanation/change-unit-contract.md) |
| 想让外部插件当一个来源(接 Caddy / Grafana / 扫描器) | [来源适配器协议](explanation/source-adapter-protocol.md) |
| 想让一个插件提供一种沙箱(CNB / ssh / 别家的执行面) | [沙箱提供者协议](explanation/sandbox-provider-protocol.md) |
| 评审整体 UX、开通与插件组合 | [产品 UX 与插件系统设计](explanation/product-ux-and-plugin-system.md) |
| 改界面、对齐交互 | [议题工作台](explanation/issue-workspace.md) → [工作区模型](explanation/workspace-model.md) |
| 改鉴权、成员、一人多工作区 | [身份与授权](explanation/identity-and-authorization.md) → [运行时参考 · 控制台鉴权](reference/runtime.md#控制台鉴权) |
| 想清楚卖的是什么(共享 SaaS / 专属实例) | [SaaS 交付形态](explanation/saas-delivery.md) → [工作分解 §6](plan/wbs.md) |
| 用/改界面右下角的助手 | [运行时参考 · 控制台助手](reference/runtime.md#控制台助手) |
| 提交 PR 前想知道 CI 会查什么 | [CI 校验](../CI-CHECKS.md) |
| 把 tag 部署到服务器 / 内网怎么连 | [根 README · 部署 CI](../README.md#部署-cidogfood) |
| 看接下来做什么 | [工作分解](plan/wbs.md) → [Harness 执行层](explanation/harness-execution-layer.md) |

## 文档地图

| 目录 | 装什么 | 读者 |
| --- | --- | --- |
| `explanation/` | 为什么这样设计、决策与愿景 | 架构、产品 |
| `reference/` | 字段、清单、端点、当前运行事实 | 插件作者、后端 |
| `how-to/` | 完成一件具体事 | 插件作者、运维 |
| `plan/` | 当前未完成的工作 | 维护者 |
