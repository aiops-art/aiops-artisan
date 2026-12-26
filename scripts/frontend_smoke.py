#!/usr/bin/env python3
"""前端冒烟测试（Playwright）：所有视图加载 + 事件抽屉 + 趋势/拓扑 SVG + 设置渠道路由区块 + 无横向溢出。

用法：
  1) 启动后端：cd backend && python3 -m uvicorn app.main:app --port 8081
  2) python3 scripts/frontend_smoke.py
本地可用 CHROME_PATH="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" 复用系统 Chrome（免下载浏览器）。
"""
import os
import sys

from playwright.sync_api import sync_playwright

BASE = os.environ.get("AIOPS_BASE_URL", "http://127.0.0.1:8081").rstrip("/")
CHROME = os.environ.get("CHROME_PATH", "")
VIEWS = ["incidents", "assets", "graph", "remediation", "ops", "quality", "trends", "security", "reports", "sla", "inspections", "knowledge", "settings"]
checks = []
errors = []


def ok(name: str, cond) -> None:
    checks.append(name)
    print(("ok    " if cond else "FAIL  ") + name)
    if not cond:
        raise SystemExit(1)


def main() -> None:
    with sync_playwright() as p:
        kwargs = {"headless": True}
        if CHROME:
            kwargs["executable_path"] = CHROME
        browser = p.chromium.launch(**kwargs)
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
        page.on("console", lambda m: errors.append(f"console: {m.text}") if m.type == "error" else None)

        page.goto(BASE + "/#incidents", wait_until="networkidle")
        page.wait_for_timeout(400)
        # 登录页（SSO + DEMO 模式）：首次访问未登录时显示
        if page.locator("#loginScreen:not(.hidden)").count() == 1:
            ok("login.screen", page.locator("#btnLoginSso").count() == 1 and page.locator("#btnLoginDemo").count() == 1)
            ok("login.sso_button_state", page.eval_on_selector("#btnLoginDemo", "el => !el.disabled"))
            page.click("#btnLoginDemo")
            page.wait_for_function("document.getElementById('loginScreen').classList.contains('hidden')", timeout=5000)
            page.wait_for_timeout(600)
            ok("login.demo_enter", page.locator("#loginScreen.hidden").count() == 1)
            ok("login.logout_btn", page.locator("#btnLogout").is_visible())
        ok("incidents.kpi", page.locator("#m_open").inner_text().strip() not in ("", "-"))
        ok("incidents.rows", page.locator("#inc_rows tr").count() >= 1)
        row = page.locator("#inc_rows tr.clickable").first
        if row.count() > 0:
            row.click()
            page.wait_for_selector("#incidentDrawer.open", timeout=5000)
            ok("incident.drawer_open", page.locator("#incidentDrawer.open").count() == 1)
            page.keyboard.press("Escape")
            page.wait_for_timeout(150)
            ok("incident.drawer_closed", page.locator("#incidentDrawer.open").count() == 0)

        for v in VIEWS:
            page.goto(f"{BASE}/#{v}", wait_until="networkidle")
            page.wait_for_timeout(250)
            ok(f"view.{v}", page.locator(f"#view-{v}.active").count() == 1)

        page.goto(BASE + "/#trends", wait_until="networkidle")
        page.wait_for_timeout(400)
        ok("trends.ops_svg", page.locator("#trend_ops_chart svg").count() >= 1)

        page.goto(BASE + "/#graph", wait_until="networkidle")
        page.wait_for_timeout(400)
        ok("graph.svg", page.locator("#graph_wrap svg").count() >= 1)
        ok("graph.flow_dots", page.locator(".g-flow-dot").count() >= 1)
        no_hscroll = page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 2")
        ok("graph.no_horizontal_scroll", no_hscroll)

        page.goto(BASE + "/#sla", wait_until="networkidle")
        page.wait_for_timeout(500)
        ok("sla.kpi_rendered", page.locator("#sla_avail").inner_text().strip() not in ("", "-"))
        page.goto(BASE + "/#settings", wait_until="networkidle")
        page.wait_for_timeout(500)
        ok("settings.retention", page.locator("#ret_days").count() == 1)
        ok("settings.channels", page.locator("#notify_body").count() == 1 and page.locator("#tab-notify").count() == 1)
        ok("settings.inbound", page.locator("#inbound_sources").count() == 1)
        ok("settings.token_input", page.locator("#api_token_input").count() == 1)
        ok("settings.sso_form", page.locator("#sso_authorize_url").count() == 1 and page.locator("#sso_cfg_badge").count() == 1)
        page.goto(BASE + "/#knowledge", wait_until="networkidle")
        page.wait_for_timeout(700)
        ok("knowledge.rb_collapsed", page.locator("#kb-tab-runbooks").is_visible() and page.locator("#kb-tab-search").is_visible()
           and not page.locator("#kb_rb_body").is_visible())
        page.locator("#kb-tab-runbooks .panel-head").first.click()
        page.wait_for_timeout(600)
        ok("knowledge.rb_expand", page.locator("#kb_rb_body").is_visible() and page.locator("#rb_rows tr").count() >= 1)
        page.locator("#kbTabs .tab[data-tab=ai]").click()
        page.wait_for_timeout(400)
        ok("knowledge.ai_tab", page.locator("#kb-tab-ai").is_visible() and page.locator("#kb_ai_q").count() == 1
           and page.locator("#kb_ai_send").is_visible() and page.locator("#kb-tab-runbooks").is_visible())
        page.goto(BASE + "/#runbooks", wait_until="networkidle")
        page.wait_for_timeout(700)
        ok("route.runbooks_redirect", page.evaluate("location.hash") == "#knowledge" and page.locator("#kb-tab-runbooks").is_visible())
        browser.close()

    if errors:
        print("page errors:", errors[:5])
        raise SystemExit(1)
    print(f"\nfrontend smoke OK: {len(checks)} checks")


if __name__ == "__main__":
    main()
