"""
Live GK Search & Hybrid AI Engine (`app/modules/ai_assistant/server_ai.py`)

Lightweight, PythonAnywhere-compatible real-time AI assistant (zero heavy ML deps):
  1. Safe Step-by-Step Math Solver (arithmetic, linear/quadratic equations, %, powers,
     roots — ZERO `eval()`), formatted in Hindi (default), English, or Bilingual (HI+EN).
  2. Live Web & GK Search (`live_gk_search`):
       - Queries Hindi Wikipedia (`hi.wikipedia.org/w/api.php`)
       - Queries English Wikipedia (`en.wikipedia.org/w/api.php`) with automatic `langlinks`
         resolution to fetch the matching Hindi Wikipedia article automatically!
       - Queries DuckDuckGo Instant Answer API (`api.duckduckgo.com`)
       - 15-minute bounded in-memory LRU cache (max 256 entries) + strict 5s timeout.
  3. Optional Real LLM Synthesis (`_call_optional_llm`):
       - Reads optional `AI_API_KEY`, `AI_API_BASE_URL`, `AI_MODEL` from env or
         `config/secrets.cfg` (works with free GitHub Models, Groq, Gemini OpenAI-compat,
         OpenRouter, or any OpenAI-compatible public endpoint).
       - Grounds LLM answers with live Wikipedia/DuckDuckGo snippets so GK stays accurate!
  4. Portal Live Context Answers (read-only authorized attendance, mock tests, notices).
  5. Default output language: Hindi (`"hi"`), selectable `"hi"`, `"en"`, or `"both"`.
"""

from __future__ import annotations

import ast
import collections
import json
import math
import operator
import os
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_ROOT = Path(__file__).resolve().parents[3]
_SECRETS_CFG = _ROOT / "config" / "secrets.cfg"
_MODELS_DIR = _ROOT / "storage" / "models"
_LOADED_GGUF: Dict[str, Any] = {"path": None, "llm": None}

# Bounded 15-minute in-memory cache for live web/GK search results
_GK_CACHE: "collections.OrderedDict[str, Tuple[float, Dict[str, Any]]]" = collections.OrderedDict()
_GK_CACHE_TTL_SEC = 900.0
_GK_CACHE_MAX = 256

_HTTP_UA = "CoachingManagementPortal-GK-AI/2.1 (https://github.com/adarshsahani1947/coaching-management-portal)"

_SAFE_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
    ast.Mod: operator.mod,
}


def _read_secrets_cfg_key(key: str) -> str:
    env_val = (os.environ.get(key) or "").strip()
    if env_val:
        return env_val
    if not _SECRETS_CFG.is_file():
        return ""
    try:
        for raw in _SECRETS_CFG.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == key:
                val = v.strip().strip('"').strip("'")
                if val.upper().startswith("CHANGE_THIS"):
                    return ""
                return val
    except OSError:
        pass
    return ""


def get_ai_engine_info() -> Dict[str, Any]:
    api_key = _read_secrets_cfg_key("AI_API_KEY")
    base_url = _read_secrets_cfg_key("AI_API_BASE_URL") or "https://models.inference.ai.azure.com/chat/completions"
    model = _read_secrets_cfg_key("AI_MODEL") or "gpt-4o-mini"
    return {
        "llm_configured": bool(api_key),
        "llm_model": model if api_key else "",
        "llm_provider_host": urllib.parse.urlparse(base_url).netloc if api_key else "",
        "live_gk_search": True,
        "default_lang": "hi",
        "supported_langs": ["hi", "en", "both"],
    }


def _http_get_json(url: str, timeout: float = 5.0) -> Optional[Dict[str, Any]]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": _HTTP_UA,
            "Accept": "application/json",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            raw = resp.read(262_144)  # Cap at 256 KB
            return json.loads(raw.decode("utf-8", errors="replace"))
    except Exception:
        return None


def _clean_text(raw: str, max_chars: int = 620) -> str:
    txt = re.sub(r"<[^>]+>", " ", str(raw or ""))
    txt = re.sub(r"\s+", " ", txt).strip()
    if len(txt) <= max_chars:
        return txt
    cut = txt[:max_chars].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return cut + "…"


def _strip_question_words(query: str) -> str:
    q = (query or "").strip()
    # Strip common English & Hindi GK question wrappers so Wikipedia search hits the entity directly
    q = re.sub(
        r"^(?:tell me about|what is|what are|who is|who was|when was|where is|explain|define|search|"
        r"give me|about|gk|information on|please explain|can you explain)\s+",
        "",
        q,
        flags=re.I,
    )
    q = re.sub(
        r"(?:\s+(?:क्या है|क्या हैं|कौन है|कौन था|कौन थे|कब हुआ|कहाँ है|कहां है|के बारे में बताएं|के बारे में बताओ|"
        r"समझाइए|समझाओ|बताइए|बताओ|परिभाषा|जानकारी))[\s\?\।]*$",
        "",
        q,
        flags=re.I,
    )
    q = q.strip(" ?.!।,;:")
    return q if len(q) >= 2 else (query or "").strip(" ?.!।,;:")


def _wiki_search_and_summary(wiki_lang: str, query: str, *, include_hi_langlink: bool = False) -> Optional[Dict[str, Any]]:
    search_q = _strip_question_words(query)
    if not search_q:
        return None
    enc = urllib.parse.quote(search_q)
    search_url = (
        f"https://{wiki_lang}.wikipedia.org/w/api.php"
        f"?action=query&list=search&srsearch={enc}&srlimit=3&utf8=1&format=json"
    )
    sdata = _http_get_json(search_url)
    hits = ((sdata or {}).get("query") or {}).get("search") or []
    if not hits:
        return None
    title = str(hits[0].get("title") or "").strip()
    if not title:
        return None
    enc_title = urllib.parse.quote(title)
    ll_part = "&prop=extracts|info|langlinks&lllang=hi&lllimit=1" if include_hi_langlink else "&prop=extracts|info"
    sum_url = (
        f"https://{wiki_lang}.wikipedia.org/w/api.php"
        f"?action=query&titles={enc_title}{ll_part}&exintro=1&explaintext=1&exchars=750"
        f"&inprop=url&redirects=1&format=json"
    )
    pdata = _http_get_json(sum_url)
    pages = ((pdata or {}).get("query") or {}).get("pages") or {}
    for pid, pinfo in pages.items():
        if str(pid) == "-1":
            continue
        extract = _clean_text(pinfo.get("extract") or "", 650)
        fullurl = str(pinfo.get("fullurl") or f"https://{wiki_lang}.wikipedia.org/wiki/{urllib.parse.quote(title.replace(' ', '_'))}")
        if not extract:
            extract = _clean_text(hits[0].get("snippet") or "", 350)
        if not extract:
            continue
        hi_title = ""
        for ll in (pinfo.get("langlinks") or []):
            if str(ll.get("lang") or "") == "hi":
                hi_title = str(ll.get("*") or "").strip()
                break
        return {
            "lang": wiki_lang,
            "title": str(pinfo.get("title") or title),
            "extract": extract,
            "url": fullurl,
            "hi_langlink": hi_title,
        }
    return None


def _wiki_summary_by_title(wiki_lang: str, title: str) -> Optional[Dict[str, Any]]:
    if not title:
        return None
    enc_title = urllib.parse.quote(title)
    url = (
        f"https://{wiki_lang}.wikipedia.org/w/api.php"
        f"?action=query&titles={enc_title}&prop=extracts|info&exintro=1&explaintext=1&exchars=750"
        f"&inprop=url&redirects=1&format=json"
    )
    pdata = _http_get_json(url)
    pages = ((pdata or {}).get("query") or {}).get("pages") or {}
    for pid, pinfo in pages.items():
        if str(pid) == "-1":
            continue
        extract = _clean_text(pinfo.get("extract") or "", 650)
        if not extract:
            continue
        fullurl = str(pinfo.get("fullurl") or f"https://{wiki_lang}.wikipedia.org/wiki/{urllib.parse.quote(title.replace(' ', '_'))}")
        return {
            "lang": wiki_lang,
            "title": str(pinfo.get("title") or title),
            "extract": extract,
            "url": fullurl,
            "hi_langlink": "",
        }
    return None


def _ddg_instant_answer(query: str) -> Optional[Dict[str, Any]]:
    search_q = _strip_question_words(query)
    if not search_q:
        return None
    enc = urllib.parse.quote(search_q)
    url = f"https://api.duckduckgo.com/?q={enc}&format=json&no_html=1&skip_disambig=1"
    data = _http_get_json(url)
    if not data:
        return None
    abstract = _clean_text(data.get("AbstractText") or data.get("Answer") or "", 550)
    if not abstract:
        # Check first RelatedTopic text if substantive
        for rt in (data.get("RelatedTopics") or [])[:2]:
            if isinstance(rt, dict) and rt.get("Text"):
                abstract = _clean_text(rt.get("Text") or "", 360)
                if abstract:
                    return {
                        "title": str(data.get("Heading") or search_q),
                        "extract": abstract,
                        "url": str(rt.get("FirstURL") or data.get("AbstractURL") or ""),
                    }
        return None
    return {
        "title": str(data.get("Heading") or search_q),
        "extract": abstract,
        "url": str(data.get("AbstractURL") or f"https://duckduckgo.com/?q={enc}"),
    }


def _cache_get(key: str) -> Optional[Dict[str, Any]]:
    item = _GK_CACHE.get(key)
    if not item:
        return None
    ts, payload = item
    if time.monotonic() - ts > _GK_CACHE_TTL_SEC:
        _GK_CACHE.pop(key, None)
        return None
    _GK_CACHE.move_to_end(key)
    return payload


def _cache_set(key: str, payload: Dict[str, Any]) -> None:
    _GK_CACHE[key] = (time.monotonic(), payload)
    _GK_CACHE.move_to_end(key)
    while len(_GK_CACHE) > _GK_CACHE_MAX:
        _GK_CACHE.popitem(last=False)


def live_gk_search(query: str, lang: str = "hi") -> Dict[str, Any]:
    """
    Search Hindi Wikipedia, English Wikipedia (with Hindi langlink bridge), and
    DuckDuckGo Instant Answer API. Returns cached bilingual/mono snippets + sources.
    """
    norm_lang = lang if lang in ("hi", "en", "both") else "hi"
    cache_key = f"{norm_lang}:{(query or '').strip().lower()}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    hi_res: Optional[Dict[str, Any]] = None
    en_res: Optional[Dict[str, Any]] = None
    ddg_res: Optional[Dict[str, Any]] = None

    has_devanagari = _is_hindi_text(query)

    if norm_lang in ("hi", "both") and has_devanagari:
        hi_res = _wiki_search_and_summary("hi", query)
    if norm_lang in ("en", "both") or not hi_res:
        en_res = _wiki_search_and_summary("en", query, include_hi_langlink=(norm_lang in ("hi", "both") and not hi_res))
        if norm_lang in ("hi", "both") and not hi_res and en_res and en_res.get("hi_langlink"):
            hi_res = _wiki_summary_by_title("hi", en_res["hi_langlink"])
    if norm_lang in ("hi", "both") and not hi_res and not has_devanagari:
        hi_res = _wiki_search_and_summary("hi", query)
    if not (hi_res and en_res):
        ddg_res = _ddg_instant_answer(query)

    sources: List[Dict[str, str]] = []
    seen_urls = set()
    for src, label in ((hi_res, "Hindi Wikipedia"), (en_res, "English Wikipedia"), (ddg_res, "DuckDuckGo")):
        if src and src.get("url") and src["url"] not in seen_urls:
            seen_urls.add(src["url"])
            sources.append({"title": f"{label}: {src.get('title') or ''}".strip(": "), "url": src["url"]})

    result = {
        "hi": hi_res,
        "en": en_res,
        "ddg": ddg_res,
        "sources": sources,
    }
    if sources or hi_res or en_res or ddg_res:
        _cache_set(cache_key, result)
    return result


def _call_optional_llm(query: str, lang: str, web_result: Dict[str, Any], ctx_note: str = "") -> Optional[Tuple[str, str]]:
    """Call any configured OpenAI-compatible public LLM (GitHub Models / Groq / Gemini) grounded on live search."""
    api_key = _read_secrets_cfg_key("AI_API_KEY")
    if not api_key:
        return None
    base_url = _read_secrets_cfg_key("AI_API_BASE_URL") or "https://models.inference.ai.azure.com/chat/completions"
    model = _read_secrets_cfg_key("AI_MODEL") or "gpt-4o-mini"

    lang_rule = {
        "hi": "Answer clearly in Hindi (Devanagari script). Keep technical terms/years accurate. Be concise and exam-friendly with bullet points.",
        "en": "Answer clearly in English. Be concise and exam-friendly with bullet points.",
        "both": "Provide the answer in BOTH Hindi (Devanagari) first and then English clearly separated by headings.",
    }.get(lang, "Answer clearly in Hindi (Devanagari script).")

    snippets: List[str] = []
    if web_result.get("hi"):
        snippets.append(f"[Hindi Wikipedia — {web_result['hi']['title']}]: {web_result['hi']['extract']}")
    if web_result.get("en"):
        snippets.append(f"[English Wikipedia — {web_result['en']['title']}]: {web_result['en']['extract']}")
    if web_result.get("ddg"):
        snippets.append(f"[DuckDuckGo — {web_result['ddg']['title']}]: {web_result['ddg']['extract']}")

    sys_prompt = (
        "You are a concise, accurate competitive-exam AI tutor for an Indian Coaching Management Portal (BSSC, BPSC, BPSSC, CSBC, Banking, SSC). "
        f"{lang_rule} Never invent URLs or private student data. Use the live web snippets below when relevant."
    )
    user_content = query
    if snippets:
        user_content += "\n\nLive Web Grounding:\n" + "\n".join(snippets)
    if ctx_note:
        user_content += f"\n\nPortal Context (read-only): {ctx_note}"

    payload = json.dumps({
        "model": model,
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_content},
        ],
        "temperature": 0.3,
        "max_tokens": 450,
    }).encode("utf-8")

    req = urllib.request.Request(
        base_url,
        data=payload,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": _HTTP_UA,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=12.0) as resp:
            if resp.status != 200:
                return None
            body = json.loads(resp.read(262_144).decode("utf-8", errors="replace"))
            txt = str((((body.get("choices") or [{}])[0]).get("message") or {}).get("content") or "").strip()
            if txt:
                return txt, f"Live AI • {model}"
    except Exception:
        return None
    return None


def _safe_eval_expr(expr: str) -> Optional[float]:
    clean = expr.replace("^", "**").replace("×", "*").replace("÷", "/").replace("−", "-")
    clean = re.sub(r"sqrt\s*\(([^)]+)\)", lambda m: f"(({m.group(1)})**0.5)", clean, flags=re.I)
    if not re.fullmatch(r"[0-9\.\+\-\*/\(\)\s%]+", clean):
        return None
    try:
        node = ast.parse(clean, mode="eval")

        def _ev(n: ast.AST) -> float:
            if isinstance(n, ast.Expression):
                return _ev(n.body)
            if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
                return float(n.value)
            if isinstance(n, ast.UnaryOp) and type(n.op) in _SAFE_OPS:
                return float(_SAFE_OPS[type(n.op)](_ev(n.operand)))
            if isinstance(n, ast.BinOp) and type(n.op) in _SAFE_OPS:
                a, b = _ev(n.left), _ev(n.right)
                if isinstance(n.op, ast.Pow) and abs(b) > 100:
                    raise ValueError("exponent too large")
                return float(_SAFE_OPS[type(n.op)](a, b))
            raise ValueError("unsupported")

        val = _ev(node)
        return val if math.isfinite(val) else None
    except Exception:
        return None


def _solve_math(query: str, lang: str) -> Optional[str]:
    q = query.strip()

    # Linear equation: ax + b = c
    m = re.search(r"([+\-]?\d*\.?\d*)\s*x\s*([+\-]\s*\d+\.?\d*)?\s*=\s*([+\-]?\d+\.?\d*)", q, re.I)
    if m and "x^2" not in q.lower() and "x²" not in q:
        a_s = (m.group(1) or "").replace(" ", "")
        a = -1.0 if a_s == "-" else (1.0 if a_s in ("", "+") else float(a_s))
        b = float((m.group(2) or "0").replace(" ", "")) if m.group(2) else 0.0
        c = float(m.group(3))
        if abs(a) > 1e-12:
            x = (c - b) / a
            hi_txt = f"चरण-दर-चरण हल:\n1) {a:g}x + ({b:g}) = {c:g}\n2) {a:g}x = {c - b:g}\n3) x = {c - b:g} ÷ {a:g} = {x:g}"
            en_txt = f"Step-by-step solution:\n1) {a:g}x + ({b:g}) = {c:g}\n2) {a:g}x = {c - b:g}\n3) x = {c - b:g} / {a:g} = {x:g}"
            return f"{hi_txt}\n\n{en_txt}" if lang == "both" else (en_txt if lang == "en" else hi_txt)

    # Percentage query: e.g. "20% of 450"
    mp = re.search(r"(\d+\.?\d*)\s*%\s*(?:of|का)\s*(\d+\.?\d*)", q, re.I)
    if mp:
        pct, base = float(mp.group(1)), float(mp.group(2))
        ans = (pct / 100.0) * base
        hi_txt = f"{base:g} का {pct:g}% = ({pct:g} / 100) × {base:g} = {ans:g}"
        en_txt = f"{pct:g}% of {base:g} = ({pct:g} / 100) × {base:g} = {ans:g}"
        return f"{hi_txt}\n\n{en_txt}" if lang == "both" else (en_txt if lang == "en" else hi_txt)

    # Direct arithmetic expression
    expr_candidate = re.sub(r"^(?:solve|calc|calculate|eval|what is|मान ज्ञात कीजिए|हल करें)[:\s]*", "", q, flags=re.I).strip().rstrip("?= ")
    if re.search(r"[\+\-\*/\^×÷]|sqrt", expr_candidate, re.I):
        val = _safe_eval_expr(expr_candidate)
        if val is not None:
            hi_txt = f"गणना:\n{expr_candidate} = {val:g}"
            en_txt = f"Calculation:\n{expr_candidate} = {val:g}"
            return f"{hi_txt}\n\n{en_txt}" if lang == "both" else (en_txt if lang == "en" else hi_txt)
    return None


def _is_hindi_text(text: str) -> bool:
    return bool(re.search(r"[\u0900-\u097F]", text or ""))


def _format_live_search_reply(web_result: Dict[str, Any], lang: str, query: str) -> Optional[Tuple[str, str]]:
    hi_r = web_result.get("hi")
    en_r = web_result.get("en")
    ddg_r = web_result.get("ddg")
    if not (hi_r or en_r or ddg_r):
        return None

    if lang == "both":
        parts: List[str] = []
        if hi_r:
            parts.append(f"🇮🇳 हिंदी ({hi_r['title']}):\n{hi_r['extract']}")
        if en_r:
            parts.append(f"🇬🇧 English ({en_r['title']}):\n{en_r['extract']}")
        elif ddg_r:
            parts.append(f"🌐 {ddg_r['title']}:\n{ddg_r['extract']}")
        if not hi_r and ddg_r and en_r:
            parts.append(f"💡 Quick Summary:\n{ddg_r['extract']}")
        return "\n\n".join(parts), "Live GK AI • HI + EN"

    if lang == "en":
        if en_r:
            return f"📘 {en_r['title']}\n{en_r['extract']}", "Live GK AI • Wikipedia"
        if ddg_r:
            return f"🌐 {ddg_r['title']}\n{ddg_r['extract']}", "Live GK AI • DuckDuckGo"
        if hi_r:
            return f"📘 {hi_r['title']}\n{hi_r['extract']}", "Live GK AI • Wikipedia (HI)"

    # Default: Hindi (`hi`)
    if hi_r:
        return f"📘 {hi_r['title']}\n{hi_r['extract']}", "लाइव GK AI • हिंदी विकिपीडिया"
    if en_r:
        return (
            f"ℹ️ \"{query[:40]}\" का सीधा हिंदी विकिपीडिया लेख नहीं मिला, अंग्रेजी स्रोत से सारांश:\n\n"
            f"📘 {en_r['title']}\n{en_r['extract']}",
            "लाइव GK AI • Wikipedia (EN→HI)",
        )
    if ddg_r:
        return f"🌐 {ddg_r['title']}\n{ddg_r['extract']}", "लाइव GK AI • DuckDuckGo"
    return None


def answer_query(query: str, *, lang: str = "hi", ctx: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Answer any query with Hindi default (`"hi"`), English (`"en"`), or Bilingual (`"both"`):
      1. Safe step-by-step math solver (instant, zero eval)
      2. Authorized read-only portal context (attendance, mock tests, notices)
      3. Live Web/GK search (Hindi Wikipedia + English Wikipedia + DuckDuckGo Instant Answer)
      4. Optional real LLM synthesis (when AI_API_KEY is configured in env / secrets.cfg)
    """
    q = (query or "").strip()[:1000]
    norm_lang = str(lang or "hi").strip().lower()
    if norm_lang not in ("hi", "en", "both"):
        norm_lang = "hi"

    if not q:
        return {
            "mode": "live_gk_ai",
            "is_generative_ai": False,
            "badge": "लाइव GK AI" if norm_lang != "en" else "Live GK AI",
            "reply": (
                "कोई भी GK प्रश्न, इतिहास/भूगोल/संविधान विषय, या गणित प्रश्न पूछें — मैं लाइव खोजकर उत्तर दूँगा!"
                if norm_lang != "en"
                else "Ask any GK question, History/Geography/Polity topic, or math problem — I'll search live and answer!"
            ),
            "lang": norm_lang,
            "sources": [],
        }

    # 1. Safe Math Solver (instant, deterministic, zero eval)
    math_ans = _solve_math(q, norm_lang)
    if math_ans:
        return {
            "mode": "live_math_ai",
            "is_generative_ai": False,
            "badge": "गणित हल • AI" if norm_lang == "hi" else ("Math Solver • AI" if norm_lang == "en" else "Math Solver • HI+EN"),
            "reply": math_ans,
            "lang": norm_lang,
            "sources": [],
        }

    ql = q.lower()
    clean_greet = re.sub(r"[^a-zA-Z\u0900-\u097F\s]", "", ql).strip()
    if clean_greet in {"hi", "hello", "hey", "hii", "namaste", "namaskar", "good morning", "good afternoon", "good evening", "नमस्ते", "नमस्कार", "हेलो", "हाय", "प्रणाम"}:
        reply_hi = "नमस्ते! मैं आपका लाइव GK & AI सहायक हूँ। आप कोई भी सामान्य ज्ञान (इतिहास, भूगोल, संविधान, विज्ञान, बिहार GK), गणित प्रश्न, या अपनी उपस्थिति/मॉक टेस्ट के बारे में पूछ सकते हैं। उत्तर हिंदी (डिफ़ॉल्ट), English या दोनों भाषाओं में मिलते हैं।"
        reply_en = "Hello! I'm your Live GK & AI Assistant. Ask any GK question (History, Geography, Polity, Science, Bihar GK), math problem, or check your attendance & mock test stats. Switch anytime between Hindi (default), English, or HI+EN."
        return {
            "mode": "live_gk_ai",
            "is_generative_ai": False,
            "badge": "लाइव GK AI • हिंदी" if norm_lang == "hi" else ("Live GK AI • EN" if norm_lang == "en" else "Live GK AI • HI+EN"),
            "reply": f"{reply_hi}\n\n{reply_en}" if norm_lang == "both" else (reply_en if norm_lang == "en" else reply_hi),
            "lang": norm_lang,
            "sources": [],
        }

    # 2. Portal personal live DB context (only when explicitly asked about portal data)
    ctx_note = ""
    if ctx:
        if ctx.get("attendance_summary"):
            ctx_note += f"Attendance: {ctx['attendance_summary'].get('attendance_pct', 0)}%. "
        if ctx.get("mock_test_summary"):
            ctx_note += f"Mock tests: {ctx['mock_test_summary'].get('tests_attempted', 0)} attempted, avg {ctx['mock_test_summary'].get('average_percentage', 0)}%. "

        if any(w in ql for w in ("attendance", "my attendance", "present days", "उपस्थिति")) and ctx.get("attendance_summary"):
            a = ctx["attendance_summary"]
            hi_r = f"आपकी उपस्थिति: {a.get('present_days', 0)}/{a.get('total_days', 0)} दिन ({a.get('attendance_pct', 0)}%)।"
            en_r = f"Your Attendance Summary: {a.get('present_days', 0)}/{a.get('total_days', 0)} days ({a.get('attendance_pct', 0)}%)."
            return {
                "mode": "portal_live_context",
                "is_generative_ai": False,
                "badge": "पोर्टल लाइव डेटा • उपस्थिति" if norm_lang != "en" else "Live Portal Data • Attendance",
                "reply": f"{hi_r}\n\n{en_r}" if norm_lang == "both" else (en_r if norm_lang == "en" else hi_r),
                "lang": norm_lang,
                "sources": [],
            }
        if any(w in ql for w in ("my score", "mock test", "weak subject", "performance", "मॉक टेस्ट", "प्रदर्शन", "मेरे अंक")) and ctx.get("mock_test_summary"):
            ms = ctx["mock_test_summary"]
            weak = ", ".join(ms.get("weak_subjects") or []) or ("अभी कोई नहीं" if norm_lang != "en" else "None yet")
            hi_r = f"आपके मॉक टेस्ट: {ms.get('tests_attempted', 0)} प्रयास, औसत {ms.get('average_percentage', 0)}%, सटीकता {ms.get('average_accuracy', 0)}%।\nअभ्यास योग्य विषय: {weak}"
            en_r = f"Your Mock Test Summary: {ms.get('tests_attempted', 0)} attempted, avg {ms.get('average_percentage', 0)}%, accuracy {ms.get('average_accuracy', 0)}%.\nFocus areas: {weak}"
            return {
                "mode": "portal_live_context",
                "is_generative_ai": False,
                "badge": "पोर्टल लाइव डेटा • मॉक टेस्ट" if norm_lang != "en" else "Live Portal Data • Mock Tests",
                "reply": f"{hi_r}\n\n{en_r}" if norm_lang == "both" else (en_r if norm_lang == "en" else hi_r),
                "lang": norm_lang,
                "sources": [],
            }
        if any(w in ql for w in ("notice", "announcement", "सूचना", "घोषणा")) and ctx.get("published_notices"):
            lines = [f"• {n.get('title')}: {(n.get('body') or '')[:90]}" for n in ctx["published_notices"][:4]]
            hdr = "नवीनतम सूचनाएँ:\n" if norm_lang != "en" else "Latest Notices:\n"
            return {
                "mode": "portal_live_context",
                "is_generative_ai": False,
                "badge": "पोर्टल लाइव डेटा • सूचनाएँ" if norm_lang != "en" else "Live Portal Data • Notices",
                "reply": hdr + "\n".join(lines),
                "lang": norm_lang,
                "sources": [],
            }

    # 3. Live Web / GK Search (Hindi Wikipedia + English Wikipedia + DuckDuckGo Instant Answer)
    web_result = live_gk_search(q, lang=norm_lang)

    # 4. Optional real LLM synthesis grounded on live search snippets (GitHub Models / Groq / Gemini)
    llm_res = _call_optional_llm(q, norm_lang, web_result, ctx_note=ctx_note)
    if llm_res:
        return {
            "mode": "live_llm_ai",
            "is_generative_ai": True,
            "badge": llm_res[1],
            "reply": llm_res[0],
            "lang": norm_lang,
            "sources": web_result.get("sources") or [],
        }

    # 5. Direct structured live GK answer with clickable source citations
    formatted = _format_live_search_reply(web_result, norm_lang, q)
    if formatted:
        return {
            "mode": "live_gk_search",
            "is_generative_ai": False,
            "badge": formatted[1],
            "reply": formatted[0],
            "lang": norm_lang,
            "sources": web_result.get("sources") or [],
        }

    # 6. Clean fallback when live web search returns no match or outbound network is unavailable
    if norm_lang == "en":
        return {
            "mode": "live_gk_search",
            "is_generative_ai": False,
            "badge": "Live GK AI • No Match",
            "reply": (
                f"No direct live article matched \"{q[:60]}\". Try a specific topic like "
                "\"Champaran Satyagraha\", \"Article 32\", \"Ganga River\", or a math problem like \"solve 3x+7=22\"."
            ),
            "lang": "en",
            "sources": [],
        }
    return {
        "mode": "live_gk_search",
        "is_generative_ai": False,
        "badge": "लाइव GK AI • कोई परिणाम नहीं",
        "reply": (
            f"\"{q[:60]}\" के लिए लाइव स्रोत पर सीधा उत्तर नहीं मिला। थोड़ा स्पष्ट विषय लिखें, जैसे "
            "\"चंपारण सत्याग्रह\", \"अनुच्छेद 32\", \"गंगा नदी\", \"1857 की क्रांति\", या गणित प्रश्न \"solve 3x+7=22\"।"
        ),
        "lang": norm_lang,
        "sources": [],
    }
