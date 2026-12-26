from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    app_name: str = "AIOps Artisan"
    database_url: str = "sqlite:///./aiops_artisan.db"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:8080,http://localhost:8081,http://127.0.0.1:8081"
    incident_window_minutes: int = 30

    llm_enabled: bool = False
    llm_provider: str = "openai_compatible"
    llm_base_url: str = "http://127.0.0.1:11434/v1"
    llm_model: str = "qwen2.5:7b"
    llm_api_key: str = ""
    llm_timeout: int = 20

    prometheus_url: str = ""
    loki_url: str = ""
    k8s_api_url: str = ""
    k8s_token: str = ""
    collector_timeout: int = 5
    collector_demo: bool = True

    auth_enabled: bool = True
    api_token: str = ""
    # RBAC：viewer（只读）< operator（可执行写操作）< admin（配置/维护）；AUTH_ENABLED=false 时全部放行
    # 逗号分隔，支持 sub / name / email（大小写不敏感）
    rbac_admins: str = ""
    rbac_operators: str = ""
    rbac_default_role: str = "viewer"   # SSO 用户未命中名单时的默认角色
    demo_role: str = "viewer"           # DEMO 模式登录角色（安全默认 viewer；本地演示可设 operator）
    demo_risk_bypass: bool = False       # true 才允许未配置通知渠道时用 demo-approve 模拟高危审批（仅本地演示）
    demo_session_ttl_hours: int = 4       # DEMO 会话有效期（短于普通会话）
    demo_login_max_per_10min: int = 10     # 单 IP 10 分钟内 DEMO 登录次数上限
    admin_password: str = ""            # 管理员密码登录（设置后可在登录页输入密码获取 admin 会话；留空禁用）
    incident_reopen_cooldown_minutes: int = 5  # 已解决事件在冷却期内同源复发 → 重开而非新建
    ops_precheck_probe: bool = False     # true 时运维指令预检对 ssh 模板做 TCP 可达探测
    ops_ssh_probe_port: int = 22
    # 变更窗口：CHANGE_WINDOW_ENFORCE=true 时写操作必须在活动 window 内；freeze 始终拦截写操作
    change_window_enforce: bool = False
    # 巡检定时轮询（秒，0=关闭，手动触发 /api/inspections/run-due 始终可用）
    inspection_poll_interval: int = 0
    # 登录页（SSO + DEMO 演示模式入口）：true 时前端未登录先展示登录页；false 跳过登录页
    login_page_enabled: bool = True
    session_secret: str = ""
    session_ttl_hours: int = 12
    # 通用 OIDC/SSO（如 Authing OIDC）：四项必填（authorize/token/userinfo/client_id）
    sso_provider: str = "SSO"
    sso_authorize_url: str = ""
    sso_token_url: str = ""
    sso_userinfo_url: str = ""
    sso_client_id: str = ""
    sso_client_secret: str = ""
    sso_redirect_uri: str = ""
    sso_scopes: str = "openid profile email"

    # 通知渠道（飞书 / 钉钉 / Slack / 通用 webhook）
    notify_enabled: bool = False
    notify_provider: str = "feishu"          # feishu | dingtalk | slack | webhook
    notify_webhook_url: str = ""
    notify_secret: str = ""                  # 飞书/钉钉 加签密钥（可选）
    notify_min_severity: str = "critical"    # critical | warning | info
    notify_timeout: int = 8

    # 操作人（审批/回填等审计留痕用；生产可接 SSO 后覆盖）
    operator_name: str = "user"

    # 入站 Webhook 共享密钥（设置后需带 X-Webhook-Token 头；留空不校验）
    webhook_secret: str = ""
    # 入站 Webhook HMAC 签名（推荐）：X-Timestamp + X-Signature=hex(hmac_sha256(secret, f"{ts}.{raw_body}"))，含时间窗与防重放
    webhook_signing_secret: str = ""
    webhook_timestamp_tolerance: int = 300

    # 数据保留天数（审计日志 / 变更事件 / AI 报告 / 安全评分快照）
    retention_days: int = 90

    # 安全态势：TLS 证书巡检目标（host[:port],host2:port），留空则不联网检查
    security_tls_targets: str = ""

    # 故障自愈：advice（默认，只出计划）/ executable（计划可走审批）
    remediation_mode: str = "advice"

    # 自愈外部执行通道（M3）：审批通过后可回调外部执行器；回调结果用 HMAC 验签
    remediation_executor_url: str = ""
    remediation_signing_secret: str = ""

    # 运维指令外部执行器（可选）：配置后指令派发给外部 SSH/Ansible/AWX 执行器；留空走本地演示模拟
    ops_executor_url: str = ""
    # 本机 ansible-runner worker：开启后 type=ansible 模板用真实 ansible-playbook（connection=local 安全演练）执行
    ops_local_ansible: bool = False
    ops_ansible_timeout: int = 60

    # 高危动作 IM 人工审批（飞书/钉钉/企微等）：外链基地址、签名密钥、链接有效期
    public_base_url: str = ""             # 如 https://aiops.example.com；为空用 http://127.0.0.1:8081
    risk_approval_secret: str = ""        # 为空时回退 REMEDIATION_SIGNING_SECRET，再回退内置默认值
    risk_approval_ttl_minutes: int = 30
    risk_approval_approvers: str = ""     # 审批人白名单（逗号分隔，如 138xxxx,alice@corp.com）；为空则任意填写但会留痕

    # Zabbix 拉模式（可选）：配置后启动 problem.get 轮询（无 webhook 的老版本/内网场景）
    zabbix_api_url: str = ""            # 如 http://zabbix.example.com 或 .../api_jsonrpc.php
    zabbix_api_token: str = ""          # Zabbix 5.4+ API Token（Bearer）
    zabbix_api_user: str = ""           # 或用户名 + 密码登录
    zabbix_api_password: str = ""
    zabbix_poll_interval: int = 60      # 秒；0 = 关闭后台轮询（仍可手动 POST /api/integrations/zabbix/poll）
    zabbix_api_timeout: int = 8

    # 变更关联：故障前 N 分钟内的发布/配置变更参与 RCA 与置信度加权
    change_correlation_minutes: int = 60

    # 资产纳管（云资产管理模块）：mock 扫描区域与首启自动纳管
    asset_regions: str = "cn-hangzhou"
    # 知识检索 AI 问答（RAG）：总开关 + 每 IP 频控（10 分钟窗口，超限 429）
    kb_ai_enabled: bool = False
    kb_ai_max_per_10min: int = 20
    access_log_path: str = "/var/log/nginx/artisan-access.log"  # nginx 访问日志路径（访问统计用）
    traffic_exclude_ips: str = ""        # 访问统计排除的 IP（逗号分隔，如自测/办公出口 IP）
    asset_demo_seed: bool = True

    class Config:
        env_file = ".env"


settings = Settings()
