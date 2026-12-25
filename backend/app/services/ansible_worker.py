"""本机 ansible-runner worker：真实调用 ansible-playbook（默认 connection=local 安全演练）。

用途：运维指令 type=ansible 的本地执行通道，演示「平台编排 → 真实 ansible-playbook → 回写输出」闭环；
生产化时可把同一 playbook 交给 AWX / ansible-runner 远端 worker（配置 OPS_EXECUTOR_URL 即可切换）。
"""
import shutil
import time
from pathlib import Path

PLAYBOOK_DIR = Path(__file__).resolve().parents[1] / "playbooks"
RUNS_DIR = Path(__file__).resolve().parents[2] / ".ansible_runs"


def available() -> tuple[bool, str]:
    if not shutil.which("ansible-playbook"):
        return False, "ansible-playbook 不在 PATH"
    try:
        import ansible_runner  # noqa: F401
    except Exception as e:  # pragma: no cover
        return False, f"ansible_runner 未安装：{e}"
    return True, ""


def _sanitize_paths(text: str) -> str:
    """执行输出脱敏：去掉本机用户目录 / 项目绝对路径。"""
    try:
        text = text.replace(str(RUNS_DIR), ".ansible_runs").replace(str(Path.home()), "~")
        backend_dir = str(Path(__file__).resolve().parents[2])
        text = text.replace(backend_dir, ".")
    except Exception:
        pass
    return text


def _resolve_playbook(rel_path: str) -> Path | None:
    if not rel_path:
        return None
    rel_path = rel_path.lstrip("/")
    if rel_path.startswith("playbooks/"):
        rel_path = rel_path[len("playbooks/"):]
    p = (PLAYBOOK_DIR / rel_path).resolve()
    try:
        p.relative_to(PLAYBOOK_DIR.resolve())
    except ValueError:
        return None  # 防路径穿越
    return p if p.is_file() else None


def run_playbook(run, timeout: int = 60) -> tuple[str, int, float, str]:
    """执行 OpsRun 对应的 playbook：返回 (output_text, exit_code, elapsed_sec, artifact_dir)。"""
    ok, why = available()
    if not ok:
        return f"[本机 ansible-runner worker] 不可用：{why}", 127, 0.0, ""
    tpl_playbook = str(run.command_rendered or "").split()[1] if str(run.command_rendered or "").startswith("ansible-playbook ") else ""
    if not tpl_playbook:
        # 兜底：按模板 id 找同名 playbook
        tpl_playbook = f"{run.template_id}.yml"
    pb = _resolve_playbook(tpl_playbook)
    if not pb:
        return f"[本机 ansible-runner worker] playbook 不存在：{tpl_playbook}", 2, 0.0, ""

    import ansible_runner

    extravars = dict(run.params or {})
    extravars["ansible_python_interpreter"] = shutil.which("python3") or "/usr/bin/python3"
    inventory = {"all": {"hosts": {"localhost": {"ansible_connection": "local"}}}}
    artifact_dir = RUNS_DIR / f"run_{run.id}"
    artifact_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    try:
        res = ansible_runner.run(
            private_data_dir=str(artifact_dir),
            playbook=str(pb),
            inventory=inventory,
            extravars=extravars,
            quiet=True,
            timeout=int(timeout),
        )
        elapsed = round(time.time() - t0, 2)
        rc = int(res.rc if res.rc is not None else 1)
        status = str(res.status)
        stdout = res.stdout if isinstance(getattr(res, "stdout", None), str) else ""
        if not stdout:
            # ansible-runner 2.x 未挂 event_handler 时 res.stdout 为空，直接读 artifact stdout
            try:
                outs = sorted((artifact_dir / "artifacts").glob("*/stdout"), key=lambda f: f.stat().st_mtime)
                if outs:
                    stdout = outs[-1].read_text(encoding="utf-8", errors="replace")
            except Exception:
                stdout = ""
        header = (
            f"[本机 ansible-runner worker] ansible-playbook {pb.name} target={run.target} "
            f"connection=local status={status} rc={rc} elapsed={elapsed}s\n"
            f"artifact_dir=.ansible_runs/run_{run.id}\n"  # 只展示相对路径，不暴露本机用户目录
        )
        text = header + (stdout or "(无 stdout)")
        text = _sanitize_paths(text)
        return text, (0 if status == "successful" and rc == 0 else (rc or 1)), elapsed, str(artifact_dir)
    except Exception as e:
        elapsed = round(time.time() - t0, 2)
        return _sanitize_paths(f"[本机 ansible-runner worker] 执行异常：{e}"), 1, elapsed, str(artifact_dir)
