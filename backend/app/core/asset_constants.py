"""资产分组与阿里云 CMS 命名空间映射（云资产管理模块）。"""

GROUP_LABELS: dict[str, str] = {
    "data-tier": "数据服务",
    "k8s-cluster": "K8s 集群",
    "app-tier": "业务应用",
    "network": "网络层",
    "infra-edge": "基础设施",
}

SERVICE_GROUPS: dict[str, str] = {
    "ADB": "data-tier",
    "DTS": "data-tier",
    "RDS": "data-tier",
    "Redis": "data-tier",
    "MySQL-SHI": "data-tier",
    "PostgreSQL-SHI": "data-tier",
    "MongoDB-SHI": "data-tier",
    "Zookeeper-SHI": "data-tier",
    "Redis-SHI": "data-tier",
    "Elasticsearch": "data-tier",
    "Kafka": "data-tier",
    "ACK": "k8s-cluster",
    "CR": "k8s-cluster",
    "ECS": "app-tier",
    "SLB": "app-tier",
    "ALB": "app-tier",
    "EIP": "network",
    "VPC": "network",
    "NAT": "network",
    "VPN": "network",
    "WireGuard-SHI": "network",
    "OSS": "infra-edge",
    "SLS": "infra-edge",
    "NAS": "infra-edge",
}

CMS_NAMESPACES: dict[str, str] = {
    "ECS": "acs_ecs_dashboard",
    "RDS": "acs_rds_dashboard",
    "SLB": "acs_slb_dashboard",
    "Redis": "acs_kvstore",
    "OSS": "acs_oss_dashboard",
    "ADB": "acs_adb",
    "ALB": "acs_alb",
    "Elasticsearch": "acs_elasticsearch",
    "Kafka": "acs_kafka",
    "NAS": "acs_nas",
    "NAT": "acs_nat_gateway",
    "VPN": "acs_vpn",
    "EIP": "acs_vpc_eip",
    "ACK": "acs_cs",
    "DTS": "acs_dts",
    "SLS": "acs_sls_dashboard",
}

CMS_DIMENSION_KEYS: dict[str, str] = {
    "ECS": "instanceId", "RDS": "instanceId", "SLB": "instanceId", "Redis": "instanceId",
    "OSS": "BucketName", "ADB": "instanceId", "ALB": "loadBalancerId",
    "Elasticsearch": "instanceId", "Kafka": "instanceId", "NAS": "fileSystemId",
    "NAT": "instanceId", "VPN": "instanceId", "EIP": "instanceId", "ACK": "cluster",
    "DTS": "instanceId", "SLS": "project",
}

MOCK_SERVICES: list[str] = [
    "ECS", "RDS", "Redis", "SLB", "VPC", "NAT", "EIP", "OSS", "NAS", "ACK", "SLS", "Kafka",
]

# 精简 demo 规模：单 region 共 14 个资产（避免 mock 数据把大盘刷满）
MOCK_COUNTS: dict[str, int] = {
    "ECS": 3, "RDS": 1, "Redis": 1, "SLB": 1, "VPC": 1, "NAT": 1,
    "EIP": 1, "OSS": 1, "NAS": 1, "ACK": 1, "SLS": 1, "Kafka": 1,
}

SPECS: dict[str, list[str]] = {
    "ECS": ["ecs.t5-lc1m1.small", "ecs.c7a.xlarge", "ecs.g7.large"],
    "RDS": ["pg.n2.serverless.1c"],
    "Redis": ["redis.shard.small.2.ce"],
    "DTS": ["small", "medium", "large"],
    "SLB": ["slb.s2.medium"],
    "OSS": ["Standard"],
    "SLS": ["Project"],
    "ACK": ["ManagedKubernetes 1.24"],
    "ADB": ["flexible"],
}

# 资产告警阈值（用于把指标异常送入 Incident 引擎）
METRIC_THRESHOLDS: dict[str, tuple[float, str, str]] = {
    # metric: (threshold, severity, alertname)
    "cpu": (88.0, "critical", "HighCPUUsage"),
    "mem": (88.0, "critical", "HighMemoryUsage"),
    "disk": (90.0, "warning", "DiskSpaceLow"),
    "usage": (90.0, "warning", "StorageUsageHigh"),
    "bandwidth": (88.0, "warning", "NetworkBandwidthHigh"),
}
