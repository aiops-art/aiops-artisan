"""监控平台适配器注册表：source -> parse(payload: dict) -> list[NormalizedAlert]"""
from app.integrations.adapters import aliyun, alertmanager, generic, grafana, zabbix

ADAPTERS = {
    "alertmanager": alertmanager.parse,
    "zabbix": zabbix.parse,
    "grafana": grafana.parse,
    "aliyun": aliyun.parse,
    "generic": generic.parse,
}
