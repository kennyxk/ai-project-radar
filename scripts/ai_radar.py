#!/usr/bin/env python3
"""
ai_radar.py — AI 方向 GitHub 项目雷达
=========================================
用途：采集 AI 方向的开源项目（agent / harness / models / infra / rag / eval ...），
      按「今日最热」和「本月新晋爆款」两套口径排序，产出 Markdown + JSON。

设计要点（踩坑记录见文末）：
1. **velocity（增长速度）**是「今日最热」的核心。GitHub Search API 只有累计 star，
   排不出"今天多热"。两个来源：
   - trending 页（github.com/trending?since=daily）→ 真实 `N stars today`
   - search 结果 → 兜底 `stars / 存活天数`（日均增速）
   优先用 stars_today，没有就用兜底值。
2. **分类用 topic 但必须加 AI 相关性过滤**：纯 topic 匹配会把 `affaan-m/ECC`
   （317k star，topic 挂了一堆）这类泛用大仓混进每个分类。
   → 用 topic ∩ (name/description AI 关键词) 双重判定 + 负向排除词。
3. **search 限流是 30/min**（不是 core 的 5000/h），必须节流，否则跑到一半 403。
   → 每次 query 之间 sleep 2.6s。
4. `stargazers` REST 端点在本机网关下恒 404、GraphQL 的 edges 也返回空，
   → 无法用 API 精确算 star 时间戳，只能靠 trending 页。

用法：
    python3 ai_radar.py                # 完整采集 + 输出
    python3 ai_radar.py --json-only    # 只出 JSON（不渲染 Markdown）
    python3 ai_radar.py --cats agent   # 只跑指定分类（调试用）
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------

GITHUB_SEARCH = "https://api.github.com/search/repositories"
TRENDING_URL = "https://github.com/trending?since={since}"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"

# search API 限流 30/min → 每次 query 之间必须留 2.6s
SEARCH_SLEEP = 2.6
SEARCH_RETRIES = 3

# 分类定义：topic 组合（逗号=OR）+ 展示名 + emoji
# topic 用 OR 语义（实测：topic:a,b stars:>100 → 7060 条；topic:a topic:b → 517 条）
CATEGORIES = {
    "agent": {
        "label": "Agent 框架",
        "emoji": "🤖",
        "topics": "ai-agent,agent,agents,autonomous-agents,multi-agent,agentic,llm-agent,ai-agents,agent-framework",
        # signature = 判定「就是这一品类」的专用 topic（比 topics 窄，用于独占归类）
        "signature": "ai-agent,autonomous-agents,multi-agent,llm-agent,ai-agents,agent-framework,agentic",
    },
    "harness": {
        "label": "Harness / 编码代理",
        "emoji": "🧰",
        "topics": "agent-harness,ai-harness,coding-agent,ai-coding-assistant,claude-code,ai-cli,developer-tools,agentic-workflow",
        "signature": "agent-harness,ai-harness,coding-agent,ai-coding-assistant,claude-code,agentic-workflow,ai-cli",
    },
    "models": {
        "label": "模型 / 基座",
        "emoji": "🧠",
        "topics": "llm,large-language-model,language-model,foundation-model,transformers,diffusion-models,reasoning-models,multimodal,text-to-image",
        "signature": "llm,large-language-model,language-model,foundation-model,transformers,diffusion-models,reasoning-models,multimodal,text-to-image",
    },
    "infra": {
        "label": "推理 / 训练基础设施",
        "emoji": "⚙️",
        "topics": "llm-inference,inference,vllm,llmops,mlops,training,fine-tuning,quantization,gguf,model-serving,ai-infrastructure",
        "signature": "llm-inference,vllm,llmops,mlops,fine-tuning,quantization,gguf,model-serving,ai-infrastructure,sglang",
    },
    "rag": {
        "label": "RAG / 检索 / 记忆",
        "emoji": "🔍",
        "topics": "rag,retrieval-augmented-generation,vector-database,embeddings,memory,knowledge-graph,graphrag,semantic-search",
        "signature": "retrieval-augmented-generation,vector-database,graphrag,semantic-search,knowledge-graph,embeddings,rag",
    },
    "eval": {
        "label": "评测 / 可观测",
        "emoji": "📊",
        "topics": "llm-evaluation,evaluation,benchmark,llm-benchmark,observability,tracing,prompt-engineering,agent-evaluation",
        "signature": "llm-evaluation,llm-benchmark,agent-evaluation,observability,tracing,prompt-engineering,benchmark,evaluation",
    },
}

# 独占归类优先级：越靠前越具体，命中即停
# harness 比 agent 具体（agent harness 是 agent 的子类）；infra 比 models 具体（推理框架不是基座模型）；models 最泛 → 兼底
CATEGORY_PRIORITY = ["harness", "agent", "infra", "rag", "eval", "models"]

# AI 相关性判定：仓库名 + 描述里必须命中至少一个
AI_KEYWORDS = [
    "ai", "llm", "gpt", "agent", "agentic", "mcp", "model", "prompt", "rag",
    "embedding", "neural", "inference", "transformer", "diffusion", "genai",
    "generative", "machine learning", "deep learning", "chatbot", "fine-tun",
    "reasoning", "multimodal", "openai", "anthropic", "claude", "gemini",
    "llama", "qwen", "deepseek", "mistral", "langchain", "vllm", "sglang",
    "mlops", "vector", "token", "hallucination", "alignment", "rlhf", "rlcd",
    "vibe coding", "copilot", "coding assistant", "text-to-image", "text-to-speech",
    "speech-to-text", "vision-language", "world-model", "openclaw", "cursor",
]

# 负向排除：通用大仓（跟 AI 沾边但不是 AI 项目）
NEGATIVE_KEYWORDS = [
    "java guide", "interview", "leetcode", "awesome-list of", "curated list",
    "roadmap", "bootcamp", "tutorial series", "cheat sheet", "learning path",
    "free courses", "certification", "awesome cheatsheet",
]

# 主题页排除：sponsors/ topics/ collections/ 等非仓库路径
_TRENDING_NON_REPO = ("sponsors/", "topics/", "collections/", "trending/", "login", "join")


def get_token():
    """
    取 API token。优先级：
      1. 环境变量 GITHUB_TOKEN / GH_TOKEN（GitHub Actions 里自带）
      2. gh CLI 已认证的 token（本地 `gh auth login` 过的账号，scope 需含 repo）

    ⚠️ launchd 陷阱（2026-12-06 踩到）：
       launchd 的默认 PATH = /usr/bin:/bin:/usr/sbin:/sbin，**不含 /opt/homebrew/bin**，
       直接 subprocess 调 "gh" 会抛 FileNotFoundError。
       → 这里用 shutil.which + 已知绝对路径逐个试。
    """
    for env in ("GITHUB_TOKEN", "GH_TOKEN"):
        tok = os.environ.get(env)
        if tok:
            return tok.strip()

    # 依次尝试：PATH 里的 gh → Homebrew → 常见安装位置
    candidates = []
    which = shutil.which("gh")
    if which:
        candidates.append(which)
    candidates += [
        "/opt/homebrew/bin/gh",
        "/usr/local/bin/gh",
        os.path.expanduser("~/.local/bin/gh"),
    ]
    for exe in candidates:
        if not exe or not os.path.isfile(exe):
            continue
        try:
            p = subprocess.run([exe, "auth", "token"], capture_output=True, text=True)
            tok = p.stdout.strip()
            if tok:
                return tok
        except Exception:
            continue

    sys.exit(
        "❌ 取不到 API token：launchd 环境下 gh 可能不在 PATH。\n"
        "   排查：1) `which gh` 看路径  2) 给 launchd plist 加 EnvironmentVariables/PATH\n"
        "   或直接设 GITHUB_TOKEN 环境变量。"
    )


TOKEN = None  # 延迟初始化


def http_get(url, accept="application/vnd.github+json", timeout=25):
    """带认证的 GET，失败自动重试（search 限流 403 时退避）"""
    headers = {
        "Accept": accept,
        "User-Agent": UA,
    }
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"

    for attempt in range(SEARCH_RETRIES):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:200]
            if e.code in (403, 429) and attempt < SEARCH_RETRIES - 1:
                # 命中限流 → 等到重置窗口
                wait = 12 * (attempt + 1)
                print(f"   ⏳ 限流 ({e.code})，等 {wait}s 再试", file=sys.stderr)
                time.sleep(wait)
                continue
            return None
        except Exception:
            if attempt < SEARCH_RETRIES - 1:
                time.sleep(3)
                continue
            return None
    return None


# ---------------------------------------------------------------------------
# AI 相关性判定
# ---------------------------------------------------------------------------

def is_ai_related(full_name, description, topics):
    """topic 命中 + 名称/描述 AI 关键词命中 + 负向排除"""
    blob = f"{full_name} {description or ''} {' '.join(topics or [])}".lower()

    # 负向排除优先（泛用大仓）
    for neg in NEGATIVE_KEYWORDS:
        if neg in blob:
            return False

    # AI 关键词命中（名称 + 描述，不看 topic——topic 已由 query 保证）
    text = f"{full_name} {description or ''}".lower()
    if not any(kw in text for kw in AI_KEYWORDS):
        return False

    return True


def classify_cats(full_name, description, topics):
    """按 topic 判定属于哪些分类（一个仓库可属多类）"""
    tset = set(t or [] for t in (topics or []))
    hits = []
    for key, cfg in CATEGORIES.items():
        cat_topics = set(cfg["topics"].split(","))
        if tset & cat_topics:
            hits.append(key)
    return hits


def classify_primary(topics):
    """
    独占归类：每个仓库只归一个类（否则 ECC/hermes-agent 会在每个分类重复出现）
    ────────────────────────────────────────────────────────────────
    规则：按 CATEGORY_PRIORITY 顺序，用 signature（专用 topic）判定，命中即停。
    全不命中 → 归 models（最泛的 AI 桶）。
    """
    tset = set(t or [] for t in (topics or []))
    for key in CATEGORY_PRIORITY:
        sig = set(CATEGORIES[key]["signature"].split(","))
        if tset & sig:
            return key
    return "models"


# ---------------------------------------------------------------------------
# 数据采集
# ---------------------------------------------------------------------------

def fetch_trending(since="daily"):
    """
    抓 trending 页拿真实 star 速度（stars today / stars this week）。
    这是唯一能拿到「今天多热」的免鉴权来源。
    """
    out = {}
    for s in (since, "weekly"):
        url = TRENDING_URL.format(since=s)
        html = http_get(url, accept="text/html")
        if not html:
            continue
        cards = re.findall(r'<article class="Box-row">(.*?)</article>', html, re.S)
        for card in cards:
            names = re.findall(r'href="/([^"/]+/[^"/?#]+)"', card)
            repo = next(
                (n for n in names
                 if n.count("/") == 1 and not n.startswith(_TRENDING_NON_REPO)),
                None,
            )
            if not repo:
                continue
            m = re.search(r'([\d,]+)\s*stars\s+(today|this week)', card)
            if not m:
                continue
            out[repo] = {
                "stars_period": int(m.group(1).replace(",", "")),
                "period": m.group(2),
            }
        time.sleep(1.0)
    return out


def search_repos(query, per_page=30):
    """调 search API，q 里已含 stars:>N 等 qualifier"""
    url = (f"{GITHUB_SEARCH}?q={urllib.parse.quote(query)}"
           f"&sort=stars&order=desc&per_page={per_page}")
    raw = http_get(url)
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return []
    return data.get("items", [])


def collect_category(cat_key, cfg, per_cat=40):
    """采集一个分类的候选池（含存量大仓 + 新晋仓库）"""
    # 两个 query：
    # q1 存量大仓（topic 池 + star 高）→ 给分类精选用
    # q2 近期新建（created 窗口）→ 给「本月新晋爆款」用
    # 注意：sort=stars 会把老仓霸榜，新仓库必须用 created 限定单独捞
    cutoff_new = (datetime.now() - timedelta(days=60)).strftime("%Y-%m-%d")
    queries = [
        f"topic:{cfg['topics']} stars:>150",
        f"topic:{cfg['topics']} stars:>50 created:>={cutoff_new}",
    ]
    seen = {}
    for q in queries:
        items = search_repos(q, per_page=per_cat)
        for it in items:
            seen.setdefault(it["full_name"], it)
        time.sleep(SEARCH_SLEEP)

    kept = []
    for it in seen.values():
        if not is_ai_related(it["full_name"], it.get("description"), it.get("topics")):
            continue
        kept.append(it)
    return kept


def repo_detail(full_name):
    """取单个仓库详情（topics 常常 search 结果里不全）"""
    raw = http_get(f"https://api.github.com/repos/{full_name}")
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


# ---------------------------------------------------------------------------
# 打分与排序
# ---------------------------------------------------------------------------

def age_days(created_at):
    try:
        created = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    except Exception:
        return 365
    return max(1, (datetime.now(timezone.utc) - created).days)


def velocity(repo, trending_map):
    """
    返回 (velocity值, velocity来源说明)
    - trending 页有记录 → 用真实 stars today（最准）
    - 否则 → stars / 存活天数（日均增速，兜底）
    """
    full = repo["full_name"]
    if full in trending_map:
        t = trending_map[full]
        val = t["stars_period"]
        if t["period"] == "this week":
            # 周数据折算成日均，和日榜可比
            val = round(val / 7)
            src = "trending 周增折日均"
        else:
            src = "trending 今日新增 star"
        return val, src

    stars = repo.get("stargazers_count", 0)
    days = age_days(repo.get("created_at", ""))
    return round(stars / days, 2), f"日均增速（{stars:,}★/{days}天）"


def rank_today_hot(candidates, trending_map, topn=10, hot_window_days=120):
    """
    今日最热：只收「当下真在热」的仓库
    ────────────────────────────────────────
    口径说明（避免被老仓霸榜）：
      - trending 页命中 → 真实 stars today，直接进榜
      - 近 hot_window_days 内新建 → 用日均增速（真在加速的新仓）
      - 老仓（建仓超过窗口）的「累计摊薄增速」不代表今日热度 → 排除出此榜，
        它们仍然保留在分类精选（按总 star 排，衡量品类代表项目）
    """
    scored = []
    for r in candidates:
        full = r["full_name"]
        days = age_days(r.get("created_at", ""))
        is_trending = full in trending_map
        if not is_trending and days > hot_window_days:
            continue  # 老仓：不是"今日热"

        v, src = velocity(r, trending_map)
        scored.append({
            "full_name": full,
            "url": r.get("html_url", ""),
            "description": (r.get("description") or "").strip(),
            "language": r.get("language") or "-",
            "stars": r.get("stargazers_count", 0),
            "velocity": v,
            "velocity_src": src,
            "created_at": (r.get("created_at") or "")[:10],
            "age_days": days,
            "primary_cat": classify_primary(r.get("topics", [])),
            "cats": classify_cats(full, r.get("description"), r.get("topics")),
            "topics": r.get("topics", []),
        })
    # trending 命中优先（真实速度），同组内按 velocity 降序
    scored.sort(key=lambda x: (x["velocity_src"].startswith("trending"), x["velocity"]), reverse=True)
    return scored[:topn]


def rank_new_breakout(candidates, topn=10, window_days=30):
    """
    本月新晋爆款：窗口内新建 + star 数高（爆款 = 绝对量）
    ────────────────────────────────────────────────────
    「爆款」看绝对 star 总量（社交证明），日均增速作为并列参考。
    """
    cutoff = (datetime.now() - timedelta(days=window_days)).strftime("%Y-%m-%d")
    fresh = []
    for r in candidates:
        created = (r.get("created_at") or "")[:10]
        if not created or created < cutoff:
            continue
        days = age_days(r.get("created_at", ""))
        fresh.append({
            "full_name": r["full_name"],
            "url": r.get("html_url", ""),
            "description": (r.get("description") or "").strip(),
            "language": r.get("language") or "-",
            "stars": r.get("stargazers_count", 0),
            "velocity": round(r.get("stargazers_count", 0) / days, 1),
            "velocity_src": f"日均增速（{r.get('stargazers_count',0):,}★/{days}天）",
            "created_at": created,
            "age_days": days,
            "primary_cat": classify_primary(r.get("topics", [])),
            "cats": classify_cats(r["full_name"], r.get("description"), r.get("topics")),
            "topics": r.get("topics", []),
        })
    # 新晋榜按 star 总数排（爆款 = 绝对量），日均增速作为参考
    fresh.sort(key=lambda x: x["stars"], reverse=True)
    return fresh[:topn]


# ---------------------------------------------------------------------------
# 渲染
# ---------------------------------------------------------------------------

def render_markdown(data):
    """渲染飞书可读的 Markdown 报告"""
    today = data["generated_at"][:10]
    L = []
    L.append(f"🦀 **AI 项目雷达 · {today}**")
    L.append("")
    L.append(f"共采集 {data['stats']['unique_repos']} 个 AI 项目 · "
             f"{len(data['stats']['cats_scanned'])} 个分类")
    L.append("")
    L.append("━━━━━━━━━━━━━━━━━━━━")
    L.append("")

    # ── 今日最热 ──
    L.append("🔥 **今日最热 Top10**（按 star 增长速度）")
    L.append("")
    for i, r in enumerate(data["today_hot"], 1):
        pc = r.get("primary_cat", "models")
        cat_emoji = CATEGORIES.get(pc, {}).get("emoji", "📦")
        cat_label = CATEGORIES.get(pc, {}).get("label", "")
        L.append(f"{i}. {r['full_name']} [{r['language']}] ⭐{r['stars']:,}  {cat_emoji} {cat_label}")
        if r["description"]:
            L.append(f"   {r['description'][:80]}")
        L.append(f"   🚀 {r['velocity']} /日 · {r['velocity_src']}")
        L.append(f"   {r['url']}")
        L.append("")

    # ── 本月新晋爆款 ──
    L.append("🚀 **本月新晋爆款 Top10**（30 天内新建）")
    L.append("")
    for i, r in enumerate(data["new_breakout"], 1):
        pc = r.get("primary_cat", "models")
        cat_emoji = CATEGORIES.get(pc, {}).get("emoji", "📦")
        cat_label = CATEGORIES.get(pc, {}).get("label", "")
        L.append(f"{i}. {r['full_name']} [{r['language']}] ⭐{r['stars']:,}  {cat_emoji} {cat_label}")
        if r["description"]:
            L.append(f"   {r['description'][:80]}")
        L.append(f"   📅 创建 {r['created_at']} · 🚀 {r['velocity']} /日")
        L.append(f"   {r['url']}")
        L.append("")

    # ── 分类精选 ──
    L.append("━━━━━━━━━━━━━━━━━━━━")
    L.append("")
    L.append("📂 **分类精选**")
    L.append("")
    for cat_key in data["stats"]["cats_scanned"]:
        cfg = CATEGORIES[cat_key]
        items = data["by_cat"].get(cat_key, [])
        if not items:
            continue
        L.append(f"{cfg['emoji']} **{cfg['label']}**")
        for r in items[:8]:
            L.append(f"  • {r['full_name']} ⭐{r['stars']:,} — {(r['description'] or '')[:60]}")
        L.append("")

    L.append("━━━━━━━━━━━━━━━━━━━━")
    L.append("")
    L.append(f"🔗 数据源：GitHub Search API + trending 页 · 生成于 {data['generated_at'][:19]}")
    return "\n".join(L)


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def main():
    global TOKEN
    ap = argparse.ArgumentParser()
    ap.add_argument("--json-only", action="store_true", help="只输出 JSON")
    ap.add_argument("--no-md", action="store_true", help="不生成 Markdown（只要 JSON 时用）")
    ap.add_argument("--cats", nargs="*", help="只跑指定分类")
    ap.add_argument("--out", default="/tmp/ai_radar.json", help="JSON 输出路径")
    args = ap.parse_args()

    TOKEN = get_token()
    cats_to_scan = args.cats or list(CATEGORIES.keys())

    print(f"📡 抓 trending 页（拿真实 star 速度）...", file=sys.stderr)
    trending_map = fetch_trending()
    print(f"   → 命中 {len(trending_map)} 个仓库", file=sys.stderr)

    all_candidates = []
    by_cat = {}
    for key in cats_to_scan:
        cfg = CATEGORIES[key]
        print(f"🔍 采集 [{cfg['label']}]...", file=sys.stderr)
        items = collect_category(key, cfg)
        print(f"   → {len(items)} 个通过 AI 相关性过滤", file=sys.stderr)
        by_cat[key] = items
        all_candidates.extend(items)

    # 去重合并（同一仓库可能命中多个分类）
    merged = {}
    for r in all_candidates:
        if r["full_name"] in merged:
            # 合并 topics（补全分类判定）
            merged[r["full_name"]]["topics"] = list(set(
                merged[r["full_name"]].get("topics", []) + r.get("topics", [])))
        else:
            merged[r["full_name"]] = r
    unique = list(merged.values())

    # 补全 topics（search 结果 topics 字段可能不全，直接影响独占归类）
    # 策略：没 topics 的 + star 最高的（榜单候选）都要补，core 限额 5000/h 够用
    need_detail = [r for r in unique if not r.get("topics")]
    need_detail += sorted(unique, key=lambda x: x.get("stargazers_count", 0), reverse=True)[:40]
    seen_names = set()
    todo = []
    for r in need_detail:
        if r["full_name"] not in seen_names:
            seen_names.add(r["full_name"])
            todo.append(r)
    todo = todo[:120]
    print(f"🔧 补全 {len(todo)} 个仓库的 topics（独占归类要用）…", file=sys.stderr)
    for r in todo:
        d = repo_detail(r["full_name"])
        if d:
            r["topics"] = d.get("topics", r.get("topics", []))
            r["stargazers_count"] = d.get("stargazers_count", r.get("stargazers_count", 0))
        time.sleep(0.15)

    today_hot = rank_today_hot(unique, trending_map, topn=10)
    new_breakout = rank_new_breakout(unique, topn=10)

    # 分类精选：独占归类（每个仓库只进一个分类）+ 按总 star 排
    # 衡量的是「品类代表项目」，与 velocity 榜口径不同
    by_cat_ranked = {}
    for key in cats_to_scan:
        rows = []
        for r in unique:
            if classify_primary(r.get("topics", [])) != key:
                continue
            rows.append({
                "full_name": r["full_name"],
                "stars": r.get("stargazers_count", 0),
                "description": (r.get("description") or "").strip(),
                "language": r.get("language") or "-",
                "url": r.get("html_url", ""),
            })
        rows.sort(key=lambda x: x["stars"], reverse=True)
        by_cat_ranked[key] = rows[:8]

    data = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "stats": {
            "unique_repos": len(unique),
            "cats_scanned": cats_to_scan,
            "trending_hits": len(trending_map),
        },
        "today_hot": today_hot,
        "new_breakout": new_breakout,
        "by_cat": by_cat_ranked,
        "all_repos": [{
            "full_name": r["full_name"],
            "url": r.get("html_url", ""),
            "description": (r.get("description") or "").strip(),
            "stars": r.get("stargazers_count", 0),
            "language": r.get("language") or "-",
            "primary_cat": classify_primary(r.get("topics", [])),
            "cats": classify_cats(r["full_name"], r.get("description"), r.get("topics")),
            "topics": r.get("topics", []),
            "created_at": (r.get("created_at") or "")[:10],
        } for r in unique],
    }

    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"💾 JSON → {args.out}", file=sys.stderr)

    if not args.json_only and not args.no_md:
        md = render_markdown(data)
        md_path = args.out.replace(".json", ".md")
        with open(md_path, "w", encoding="utf-8") as f:
            f.write(md)
        print(f"💾 Markdown → {md_path}", file=sys.stderr)
        print(md)

    return data


if __name__ == "__main__":
    main()
