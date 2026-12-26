"""知识库检索：Runbook / 历史事件 / AI 报告 / 运维指令 的本地关键词+BM25 风格语义检索（中英二元分词）。"""
import math
import re
from collections import Counter

from sqlalchemy.orm import Session

from app.models.models import AIReport, Incident, OpsRun, Runbook
from app.services import llm_adapter

_EN_RE = re.compile(r"[a-z0-9_]+")
_ZH_RE = re.compile(r"[\u4e00-\u9fff]+")


def tokenize(text: str) -> list[str]:
    t = (text or "").lower()
    out = _EN_RE.findall(t)
    for seq in _ZH_RE.findall(t):
        if len(seq) == 1:
            out.append(seq)
        else:
            out.extend(seq[i:i + 2] for i in range(len(seq) - 1))
    return out


def build_docs(db: Session) -> list[dict]:
    docs: list[dict] = []
    for r in db.query(Runbook).all():
        docs.append({"type": "runbook", "id": r.id, "title": r.name or f"Runbook #{r.id}",
                     "text": f"{r.name} {r.service} {r.symptom} {r.steps_md or ''}",
                     "link": "#runbooks", "service": r.service or "*"})
    for i in db.query(Incident).all():
        docs.append({"type": "incident", "id": i.id, "title": i.title,
                     "text": f"{i.title} {i.service} {i.cluster} {i.status} {i.root_cause} {i.summary or ''}",
                     "link": f"#incidents/{i.id}", "service": i.service or ""})
    for a in db.query(AIReport).order_by(AIReport.id.desc()).limit(60).all():
        docs.append({"type": "report", "id": a.id, "title": a.title or f"报告 #{a.id}",
                     "text": f"{a.title} {a.content_md[:2500] if a.content_md else ''}",
                     "link": "#reports", "service": ""})
    for o in db.query(OpsRun).filter(OpsRun.status == "succeeded").order_by(OpsRun.id.desc()).limit(80).all():
        docs.append({"type": "ops_run", "id": o.id, "title": f"运维指令 #{o.id} {o.name}（{o.target}）",
                     "text": f"{o.name} {o.template_id} {o.type} {o.target} {o.command_rendered or ''} {(o.output or '')[:800]}",
                     "link": "#ops", "service": o.target or ""})
    return docs


def _snippet(text: str, q_tokens: set[str], width: int = 140) -> str:
    low = text.lower()
    pos = -1
    for t in q_tokens:
        p = low.find(t)
        if p >= 0 and (pos < 0 or p < pos):
            pos = p
    if pos < 0:
        return text[:width] + ("…" if len(text) > width else "")
    start = max(0, pos - 30)
    return ("…" if start else "") + text[start:start + width] + ("…" if start + width < len(text) else "")


def search(db: Session, q: str, limit: int = 8) -> dict:
    q = (q or "").strip()
    if not q:
        return {"query": q, "total": 0, "results": []}
    qtok = tokenize(q)
    if not qtok:
        return {"query": q, "total": 0, "results": []}
    qset = Counter(qtok)
    docs = build_docs(db)
    tok_docs = [tokenize(d["title"] + " " + d["text"]) + tokenize(d["title"]) for d in docs]
    n = len(docs) or 1
    df = Counter()
    for t in tok_docs:
        for tok in set(t):
            df[tok] += 1
    scored = []
    for d, toks in zip(docs, tok_docs):
        tf = Counter(toks)
        score = 0.0
        for tok, qn in qset.items():
            if tf.get(tok):
                idf = math.log(1 + (n - df.get(tok, 0) + 0.5) / (df.get(tok, 0) + 0.5))
                score += (1 + math.log(1 + tf[tok])) * idf * qn
        if score > 0:
            # 标题命中加权
            title_toks = set(tokenize(d["title"]))
            boost = sum(1 for tok in qset if tok in title_toks)
            score += boost * 1.5
            scored.append((score, d))
    scored.sort(key=lambda x: -x[0])
    results = []
    for score, d in scored[:limit]:
        results.append({"type": d["type"], "id": d["id"], "title": d["title"], "link": d["link"],
                        "service": d["service"], "score": round(score, 3), "snippet": _snippet(d["text"], set(qset))})
    return {"query": q, "total": len(scored), "results": results, "engine": "lexical-bm25 (中文二元分词)"}


# ---------------- AI 问答（RAG：检索 top 文档 → 拼上下文 → LLM） ----------------
KB_AI_SYSTEM_PROMPT = (
    "你是运维知识助手，只能依据【资料】回答用户问题。"
    "回答要求：先给结论，再给要点/步骤；引用资料时用 [1][2] 标注资料编号。"
    "资料里没有的内容直接说明「知识库中没有相关资料」，不要编造，也不要给资料外的事实。"
)
_AI_MAX_DOC_CHARS = 1200
_AI_MAX_CONTEXT_CHARS = 6000
_AI_MAX_HISTORY_TURNS = 3


def _clean_history(history: list[dict] | None, max_chars: int = 1000) -> list[dict]:
    """只保留最近 N 轮 user/assistant 纯文本（先丢弃非法 role，再取最近 N 轮）。"""
    if not history:
        return []
    valid: list[dict] = []
    for m in history:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        content = str(m.get("content") or "").strip()
        if role not in ("user", "assistant") or not content:
            continue
        valid.append({"role": role, "content": content[:max_chars]})
    return valid[-(_AI_MAX_HISTORY_TURNS * 2):]


def answer(db: Session, q: str, history: list[dict] | None = None, limit: int = 6) -> dict:
    """基于知识库检索结果回答：返回 answer + citations（引用来源）；LLM 不可用时降级返回检索结果。"""
    q = (q or "").strip()
    if not q:
        return {"ok": False, "fallback": True, "reason": "empty query",
                "answer": "", "citations": [], "results": [], "engine": "none"}
    res = search(db, q, limit)
    results = res.get("results") or []
    if not results:
        return {"ok": True, "fallback": False, "answer": "知识库中没有找到与该问题相关的资料。",
                "citations": [], "results": [], "engine": "llm + bm25"}
    docs = {(d["type"], d["id"]): d for d in build_docs(db)}
    citations: list[dict] = []
    blocks: list[str] = []
    total = 0
    for r in results:
        d = docs.get((r["type"], r["id"])) or {}
        text = (d.get("text") or r.get("snippet") or "").strip()
        if len(text) > _AI_MAX_DOC_CHARS:
            text = text[:_AI_MAX_DOC_CHARS] + "…"
        if total + len(text) > _AI_MAX_CONTEXT_CHARS:
            remaining = _AI_MAX_CONTEXT_CHARS - total
            if remaining < 80:
                break
            text = text[:remaining] + "…"
        total += len(text)
        idx = len(citations) + 1
        blocks.append(f"[{idx}]（{r.get('type')}）{r.get('title')}\n{text}")
        citations.append({"index": idx, "type": r.get("type"), "id": r.get("id"), "title": r.get("title"),
                          "link": r.get("link"), "service": r.get("service", ""),
                          "snippet": r.get("snippet", "")})
    context = "\n\n".join(blocks)
    messages = [{"role": "system", "content": KB_AI_SYSTEM_PROMPT}]
    messages += _clean_history(history)
    messages.append({"role": "user", "content": f"【资料】\n{context}\n\n【问题】\n{q}"})
    llm = llm_adapter.chat_messages(messages, max_tokens=900)
    if not llm.get("ok"):
        return {"ok": False, "fallback": True, "reason": llm.get("reason") or "llm unavailable",
                "answer": "", "citations": citations, "results": results, "engine": "bm25 fallback"}
    return {"ok": True, "fallback": False, "answer": (llm.get("text") or "").strip(),
            "citations": citations, "results": results, "engine": "llm + bm25"}
