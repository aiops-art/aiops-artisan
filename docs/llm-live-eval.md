# LLM 真实联调评估（2026-12-24 01:10）

- 端点：`http://127.0.0.1:11434/v1` · 模型：`deepseek-r1:7b` · 输入事件：故障复盘（checkout-api / HighMemoryUsage，2 条告警 + 1 条指标证据）

| 指标 | 模板降级（LLM 关闭） | LLM 真实生成 |
| --- | --- | --- |
| fallback | True | False |
| 模型 | - | deepseek-r1:7b |
| 墙钟耗时 | 2 ms | 58334 ms |
| 字符数 / 行数 | 974 / 39 | 1364 / 42 |
| 章节数 | 8 | 8 |

## 模板降级内容节选
```markdown
# 故障复盘报告 #1：checkout-api / HighMemoryUsage

## 基本信息
- 状态：open　严重级别：critical　默认置信度：84%
- 服务：checkout-api　集群：prod-k8s　命名空间：prod
- 开始时间：2026-12-24 01:00:00　恢复时间：-
- 关联告警数：2

## 影响面
服务 checkout-api，集群 prod-k8s，命名空间 prod，涉及 2 条告警，严重级别 critical。

## 关键时间指标
- MTTD（告警→首条证据）：0s
- MTTA（告警→确认）：-
- MTTR（告警→解决）：-

## 根因判断

**内存压力/OOM**（置信度 84%）

故障前时间窗内无匹配变更

## 时间线
- 2026-12-23 17:09:39 [rule] 初始根因判断：内存压力/OOM（82%）
- 2026-12-23 17:09:39 [alert] HighMemoryUsage [critical] 容器内存使用率 96%，OOM 风险
- 2026-12-23 17:09:39 [alert] HighMemoryUsage [warning] 容器内存使用率 91%
- 2026-12-23 17:09:39 [metric] Prometheus containe
```

## LLM 生成内容节选
```markdown
# 故障复盘报告 #1：checkout-api / HighMemoryUsage

## 基本信息
- 状态：open　严重级别：critical　默认置信度：84%
- 服务：checkout-api　集群：prod-k8s　命名空间：prod
- 开始时间：2026-12-24 01:00:00　恢复时间：-
- 关联告警数：2

## 影响面
{
 "service": "checkout-api",
 "cluster": "prod-k8s",
 "namespace": "prod"
}

## 关键时间指标
- MTTD（告警→首条证据）：0s
- MTTA（告警→确认）：-
- MTTR（告警→解决）：-

## 根因判断

**内存压力/OOM（置信度 84%）**（置信度 84%）

[{'type': 'service升级', 'content': '最近一次服务升级可能引入了新的内存管理机制，导致类似问题出现。建议进一步调查升级内容对内存的影响。', 'source': '相似事件分析'}]

## 时间线
- 2026-12-23 17:09:39 [rule] 初始根因判断：内存压力/OOM（82%）
- 2026-12-23 17:09:39 [alert] HighMemoryUsage [critical] 容器内存使用率 96%，OOM 风险
```
