# 部署指南

## Docker Compose

```bash
cp backend/.env.example backend/.env
docker compose up -d --build
```

默认映射 `8081:8080`，自带 PostgreSQL 16（卷 `artisan-pgdata`，密码用环境变量 `POSTGRES_PASSWORD` 覆盖，默认 `artisan` 仅演示用）。应用启动时自动执行 Alembic 迁移。

## systemd（裸机）

```bash
sudo useradd --system --home /opt/aiops-artisan --shell /usr/sbin/nologin artisan
sudo mkdir -p /opt/aiops-artisan && sudo chown artisan:artisan /opt/aiops-artisan
# 将仓库代码放到 /opt/aiops-artisan（backend/ frontend/ scripts/）
sudo python3 -m venv /opt/aiops-artisan/.venv
sudo /opt/aiops-artisan/.venv/bin/pip install -r /opt/aiops-artisan/backend/requirements.txt
sudo cp backend/.env.example /opt/aiops-artisan/backend/.env
sudo chown artisan:artisan /opt/aiops-artisan/backend/.env && chmod 600 /opt/aiops-artisan/backend/.env
# 编辑 .env：DATABASE_URL、AUTH_ENABLED=true、API_TOKEN / SESSION_SECRET 等
```

### PostgreSQL

```bash
sudo -u postgres psql -c "CREATE USER artisan WITH PASSWORD 'change-me';" \\
                      -c "CREATE DATABASE aiops_artisan OWNER artisan;"
# .env:
# DATABASE_URL=postgresql+psycopg://artisan:change-me@127.0.0.1:5432/aiops_artisan
# 首次建表/升级（服务启动也会自动 upgrade head）
sudo -u artisan /opt/aiops-artisan/.venv/bin/alembic -c /opt/aiops-artisan/backend/alembic.ini upgrade head
# PostgreSQL 集成回归（单测用 aiops_artisan_pgtest，不碰生产库）
PG_TEST_URL='postgresql+psycopg://artisan:change-me@127.0.0.1:5432/aiops_artisan_pgtest' \
  bash scripts/run_pg_tests.sh
```

默认 SQLite 仍可直接使用；数据库从 SQLite 切换到 PostgreSQL 只需改 `DATABASE_URL` 并执行迁移。

`/etc/systemd/system/aiops-artisan.service`：

```ini
[Unit]
Description=AIOps Artisan
After=network.target

[Service]
User=artisan
Group=artisan
WorkingDirectory=/opt/aiops-artisan/backend
EnvironmentFile=/opt/aiops-artisan/backend/.env
ExecStart=/opt/aiops-artisan/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8200
Restart=on-failure
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload && sudo systemctl enable --now aiops-artisan
curl -s http://127.0.0.1:8200/api/health
curl -s http://127.0.0.1:8200/health/live
curl -s http://127.0.0.1:8200/health/ready
```

## 反向代理（HTTPS 必配）

建议在其前面放 Nginx / Caddy / Traefik 做 TLS、限流与访问日志。Nginx 要点（完整示例请按自己的证书路径调整）：

```nginx
# 仅内网可访问的运维/调试入口
location = /docs        { allow 127.0.0.1; deny all; proxy_pass http://127.0.0.1:8200; }
location = /openapi.json{ allow 127.0.0.1; deny all; proxy_pass http://127.0.0.1:8200; }
location = /metrics     { allow 127.0.0.1; deny all; proxy_pass http://127.0.0.1:8200; }

# DEMO 登录单独限速
location = /api/auth/demo-login {
  limit_req zone=artisan_login burst=3 nodelay;
  limit_req_status 429;
  proxy_pass http://127.0.0.1:8200;
}

location / {
  limit_req zone=artisan_api burst=20 nodelay;
  proxy_pass http://127.0.0.1:8200;
  proxy_set_header Host $host;
  proxy_set_header X-Real-IP $remote_addr;
  proxy_set_header X-Forwarded-Proto $scheme;
}
```

公网暴露时建议：

- `AUTH_ENABLED=true`、`DEMO_ROLE=viewer`、`DEMO_RISK_BYPASS=false`
- 设置独立 `SESSION_SECRET`、`API_TOKEN`、`WEBHOOK_SIGNING_SECRET`（不要留空）
- 配 HTTPS、安全响应头、限流与访问日志；如需访问统计，设置 `ACCESS_LOG_PATH` 指向该代理的 access log
- 不要将真实生产凭据写入演示实例

## 备份 / 恢复 / 重置

```bash
# PostgreSQL（推荐）：pg_dump -Fc + 源码归档，保留最近 14 份（环境变量 KEEP 可调）
ROOT=/opt/aiops-artisan bash scripts/backup_pg.sh
# 恢复（先建空库再 pg_restore）
pg_restore --clean --if-exists --no-owner --dbname="$DATABASE_URL" backups/pg/aiops_artisan-<ts>.dump

# SQLite（旧部署）
python3 scripts/backup_db.py                     # 备份数据库到 backups/
python3 scripts/restore_db.py backups/<file>.db  # 恢复（先 integrity_check + 自动再备份）

python3 scripts/reset_demo.py --yes              # 重置演示数据（执行前自动备份）
bash scripts/run_tests.sh                        # 全量测试
```

## Helm

`deploy/helm/aiops-artisan/` 提供最小 chart（Deployment + Service）；生产使用请自行补齐 Secret / Ingress / PVC。

## 健康检查与验证

```bash
curl -s http://127.0.0.1:8200/api/health
curl -s http://127.0.0.1:8200/health/live
curl -s http://127.0.0.1:8200/health/ready
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8200/api/incidents   # 匿名应为 401
```
