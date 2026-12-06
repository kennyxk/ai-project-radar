#!/usr/bin/env python3
"""
build_readme.py — 从 ai_radar.json 生成 GitHub 仓库首页 README.md
==============================================================
用法：
    python3 build_readme.py --data data/ai-projects.json --out README.md

产出结构：
    1. 标题 + 说明
    2. 🔥 今日最热 Top10（按 star 增长速度）
    3. 🚀 本月新晋爆款 Top10（30 天内新建）
    4. 📂 分类收藏（6 大类，按 star 排）
    5. 数据方法论说明（口径透明，不吹牛）
"""

import argparse
import json
import os
from datetime import datetime

# 与 ai_radar.py 保持一致的分类定义（emoji + 中文名）
CATS = {
    "agent": ("🤖", "Agent 框架"),
    "harness": ("🧰", "Harness / 编码代理"),
    "models": ("🧠", "模型 / 基座"),
    "infra": ("⚙️", "推理 / 训练基础设施"),
    "rag": ("🔍", "RAG / 检索 / 记忆"),
    "eval": ("📊", "评测 / 可观测"),
}


def esc(text):
    """Markdown 里 | 和换行会破坏表格，统一转义"""
    return (text or "").replace("|", "\\|").replace("\n", " ").strip()


def build(data):
    L = []
    gen = data.get("generated_at", "")
    gen_date = gen[:10]
    gen_time = gen[11:19] if len(gen) > 19 else ""

    L.append("# 🛰️ AI Project Radar")
    L.append("")
    L.append("**自动采集 GitHub 上 AI 方向的开源项目**，按「今日最热」和「本月新晋爆款」两套口径排序。")
    L.append("")
    L.append("覆盖范围：Agent 框架 · Harness / 编码代理 · 模型基座 · 推理训练基础设施 · RAG 检索记忆 · 评测可观测")
    L.append("")
    L.append(f"> 🕐 最近更新：**{gen_date} {gen_time} UTC** · 本次采集 **{data['stats']['unique_repos']}** 个 AI 项目")
    L.append("> 🤖 由 [OpenClaw](https://github.com/openclaw/openclaw) 自动生成，每日刷新")
    L.append("")
    L.append("---")
    L.append("")

    # ── 今日最热 ──
    L.append("## 🔥 今日最热 Top10")
    L.append("")
    L.append("*按 star 增长速度排序——不是累计 star，是「多快在涨」。*")
    L.append("")
    L.append("| # | 项目 | 分类 | Star | 速度/日 | 说明 |")
    L.append("|---|------|------|-----:|---------|------|")
    for i, r in enumerate(data.get("today_hot", []), 1):
        emoji, label = CATS.get(r.get("primary_cat", ""), ("📦", "其他"))
        L.append(
            f"| {i} | [{r['full_name']}]({r['url']}) | {emoji} {label} | "
            f"{r['stars']:,} | **{r['velocity']}** | {esc(r['description'])[:70]} |"
        )
    L.append("")
    L.append("---")
    L.append("")

    # ── 本月新晋爆款 ──
    L.append("## 🚀 本月新晋爆款 Top10")
    L.append("")
    L.append("*30 天内新建、star 总量最高的一批——新项目里跑出来的。*")
    L.append("")
    L.append("| # | 项目 | 分类 | Star | 创建日 | 速度/日 | 说明 |")
    L.append("|---|------|------|-----:|--------|--------:|------|")
    for i, r in enumerate(data.get("new_breakout", []), 1):
        emoji, label = CATS.get(r.get("primary_cat", ""), ("📦", "其他"))
        L.append(
            f"| {i} | [{r['full_name']}]({r['url']}) | {emoji} {label} | "
            f"{r['stars']:,} | {r['created_at']} | {r['velocity']} | {esc(r['description'])[:60]} |"
        )
    L.append("")
    L.append("---")
    L.append("")

    # ── 分类收藏 ──
    L.append("## 📂 分类收藏")
    L.append("")
    for key, rows in data.get("by_cat", {}).items():
        if not rows:
            continue
        emoji, label = CATS.get(key, ("📦", key))
        L.append(f"### {emoji} {label}")
        L.append("")
        L.append("| 项目 | Star | 语言 | 说明 |")
        L.append("|------|-----:|------|------|")
        for r in rows:
            L.append(
                f"| [{r['full_name']}]({r['url']}) | {r['stars']:,} | {r.get('language', '-')} | "
                f"{esc(r['description'])[:75]} |"
            )
        L.append("")

    L.append("---")
    L.append("")

    # ── 方法论 ──
    L.append("## 📐 榜单口径（透明起见）")
    L.append("")
    L.append("**今日最热** 不是按累计 star 排——那只会排出「永远是大厂」的名单。真实口径：")
    L.append("")
    L.append("1. **优先用 GitHub Trending 页的真实当日新增 star**（最准）")
    L.append("2. Trending 没覆盖到的，用 `star ÷ 存活天数`（日均增速）兜底")
    L.append("3. 建仓超过 120 天的老项目**不进此榜**——它的累计摊薄增速不等于「今天很热」")
    L.append("   （老项目仍然保留在下面的分类收藏里）")
    L.append("")
    L.append("**本月新晋爆款**：30 天内新建 + star 总量 Top10，「爆款」看绝对量。")
    L.append("")
    L.append("**分类归属**：每个项目只归一类（按专用 topic 的优先级判定），避免同一项目刷屏所有分类。")
    L.append("")
    L.append("**数据源**：GitHub Search API + Trending 页，无人工筛选。")
    L.append("")
    L.append("---")
    L.append("")
    L.append("### 📄 完整数据")
    L.append("")
    L.append("- [`data/ai-projects.json`](data/ai-projects.json) — 本次采集的全量项目 + topic + 分类")
    L.append("- [`scripts/ai_radar.py`](scripts/ai_radar.py) — 采集脚本")
    L.append("- [`scripts/build_readme.py`](scripts/build_readme.py) — README 生成器")
    L.append("")
    L.append("## ⭐ 相关项目")
    L.append("")
    L.append("- [OpenClaw](https://github.com/openclaw/openclaw) — 个人 AI 助手")
    L.append("- [learnprompt/ai-news-radar](https://github.com/learnprompt/ai-news-radar) — AI 新闻雷达")
    L.append("")
    L.append("## 📄 License")
    L.append("")
    L.append("MIT")
    L.append("")
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data/ai-projects.json")
    ap.add_argument("--out", default="README.md")
    args = ap.parse_args()

    with open(args.data, encoding="utf-8") as f:
        data = json.load(f)

    md = build(data)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(md)
    print(f"✅ README 生成 → {args.out} ({len(md)} 字符)", flush=True)


if __name__ == "__main__":
    main()
