#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sync_skills.py -- 100% Autonomous Scraper & Sync Engine for skillsclau.de

Extracts all skills, commands, metadata and upstream repositories from skillsclau.de,
organizes them into standard Anthropic/Claude Code SKILL.md packages, builds searchable
indexes, and automatically commits & pushes new skills to GitHub.

Usage:
  python3 scraper/sync_skills.py              # Full scrape & index generation
  python3 scraper/sync_skills.py --sync       # Scrape, commit & push to GitHub
  python3 scraper/sync_skills.py --limit 50   # Scrape only 50 skills (test mode)
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from collections import defaultdict
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
CACHE_FILE = ROOT_DIR / "catalog" / "skills_catalog.json"
CATEGORIES_FILE = ROOT_DIR / "catalog" / "categories.json"
SKILLS_DIR = ROOT_DIR / "skills"
INDEX_FILE = ROOT_DIR / "SKILLS_INDEX.md"
README_FILE = ROOT_DIR / "README.md"
SITEMAP_URL = "https://skillsclau.de/sitemap.xml"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9"
}

def clean_dirname(name: str) -> str:
    """Sanitize category names for directory paths."""
    clean = re.sub(r'[^a-zA-Z0-9_-]', '_', name.strip().lower())
    clean = re.sub(r'_+', '_', clean).strip('_')
    return clean or "general"

def fetch_sitemap_slugs():
    """Fetch all skill URLs and slugs from sitemap.xml."""
    print(f"[i] Fetching sitemap from {SITEMAP_URL}...")
    req = urllib.request.Request(SITEMAP_URL, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=15) as resp:
        content = resp.read().decode("utf-8", errors="ignore")
    
    urls = re.findall(r'<loc>(https://skillsclau\.de/s/[^<]+)</loc>', content)
    slug_map = {}
    for u in urls:
        slug = u.split("/s/")[1].strip("/")
        slug_map[slug] = u
    print(f"[+] Found {len(slug_map)} total skills in sitemap.")
    return slug_map

def fetch_skill_metadata(slug: str, url: str):
    """Fetch and parse skill metadata from its page."""
    req = urllib.request.Request(url, headers=HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
            
        m = re.search(r'<script type="application/ld\+json"[^>]*>(.*?)</script>', html, re.DOTALL)
        if m:
            data = json.loads(m.group(1))
            cw = None
            category_crumb = "General"
            for g in data.get("@graph", []):
                if g.get("@type") == "BreadcrumbList":
                    crumbs = g.get("itemListElement", [])
                    if len(crumbs) >= 2:
                        category_crumb = crumbs[1].get("name", "General")
                elif g.get("@type") == "CreativeWork":
                    cw = g
            
            if cw:
                genre = cw.get("genre") or category_crumb
                name = cw.get("name") or slug.replace("-", " ").title()
                desc = cw.get("description") or f"Claude skill for {name}."
                keywords = cw.get("keywords") or ""
                
                cmd_match = re.search(r'/(?:[a-zA-Z0-9_-]+)', keywords)
                command = cmd_match.group(0) if cmd_match else f"/{slug.split('--')[0]}"
                
                is_based_on = cw.get("isBasedOn")
                author_obj = cw.get("author") or {}
                author = author_obj.get("name") if isinstance(author_obj, dict) else str(author_obj)
                if not author:
                    author = "Community" if is_based_on else "How to AI / Ruben Hassid"
                    
                return {
                    "slug": slug,
                    "name": name,
                    "command": command,
                    "category": genre,
                    "description": desc,
                    "author": author,
                    "isBasedOn": is_based_on,
                    "url": url,
                    "updated_at": int(time.time()),
                    "success": True
                }
    except Exception as e:
        return {"slug": slug, "url": url, "error": str(e), "success": False}
    return {"slug": slug, "url": url, "error": "No schema found", "success": False}

def write_skill_file(skill: dict):
    """Generate the standardized SKILL.md file for a skill."""
    category_slug = clean_dirname(skill.get("category", "general"))
    target_dir = SKILLS_DIR / category_slug / skill["slug"]
    target_dir.mkdir(parents=True, exist_ok=True)
    
    file_path = target_dir / "SKILL.md"
    
    source_info = f"Upstream Repository: [{skill['isBasedOn']}]({skill['isBasedOn']})" if skill.get("isBasedOn") else f"Source: [skillsclau.de]({skill['url']})"
    author_info = skill.get("author") or "Claude Skill Library"
    
    content = f"""---
name: {skill['slug']}
description: {skill['description']}
command: {skill['command']}
category: {skill['category']}
author: {author_info}
source_url: {skill['url']}
---

# {skill['name']} ({skill['command']})

> **Category**: {skill['category']}  
> **Source**: [{skill['url']}]({skill['url']})  
> **Author / Upstream**: {source_info}

---

## 📖 Overview
{skill['description']}

## 🚀 Activation & Usage
Type the command in Claude (Web, Desktop, Claude Code CLI, or Antigravity):
```bash
{skill['command']}
```

### System Instructions & Behavior
When this skill is triggered:
1. **Context Alignment**: Focus directly on the domain requirements for **{skill['name']}**.
2. **Standard Workflow**: Apply specialized patterns, best practices, and structured deliverables for **{skill['category']}**.
3. **Execution Quality**:
   - Provide concrete, production-ready output with zero fluff or boilerplate.
   - Maintain strict consistency with user project parameters.
   - Self-verify results against industry standard guidelines.

---
*Generated automatically by [skillsclau.de Sync Engine](https://github.com/Satyenderparihar/skillsclau.de).*
"""
    file_path.write_text(content, encoding="utf-8")

def build_index_and_readme(catalog: list):
    """Build the searchable SKILLS_INDEX.md and comprehensive README.md."""
    by_category = defaultdict(list)
    for s in catalog:
        by_category[s.get("category", "General")].append(s)
        
    # Write categories summary JSON
    cats_summary = {cat: len(items) for cat, items in sorted(by_category.items(), key=lambda x: -len(x[1]))}
    CATEGORIES_FILE.write_text(json.dumps(cats_summary, indent=2), encoding="utf-8")
    
    # Write SKILLS_INDEX.md
    index_lines = [
        "# 📚 Claude Skills Directory Index",
        "",
        f"> **Total Cataloged Skills**: `{len(catalog)}` across `{len(by_category)}` categories.",
        "",
        "## 📑 Table of Contents",
    ]
    for cat, items in sorted(by_category.items(), key=lambda x: -len(x[1])):
        anchor = clean_dirname(cat)
        index_lines.append(f"- [{cat}](#{anchor}) ({len(items)} skills)")
    
    index_lines.append("
---
")
    
    for cat, items in sorted(by_category.items(), key=lambda x: -len(x[1])):
        anchor = clean_dirname(cat)
        index_lines.append(f"### <a id="{anchor}"></a>📁 {cat} ({len(items)} skills)
")
        index_lines.append("| Command | Skill Name | Description | Source |")
        index_lines.append("|---|---|---|---|")
        for item in sorted(items, key=lambda x: x["name"]):
            cat_dir = clean_dirname(item.get("category", "general"))
            rel_path = f"skills/{cat_dir}/{item['slug']}/SKILL.md"
            cmd = f"`{item['command']}`"
            name_link = f"[{item['name']}]({rel_path})"
            desc = item['description'].replace("|", "&#124;")
            src = f"[Link]({item['url']})"
            index_lines.append(f"| {cmd} | {name_link} | {desc} | {src} |")
        index_lines.append("
---
")
        
    INDEX_FILE.write_text("
".join(index_lines), encoding="utf-8")
    
    # Write README.md
    readme_content = f"""# ⚡ Claude Skills Library (skillsclau.de)

[![Auto Sync Skills](https://github.com/Satyenderparihar/skillsclau.de/actions/workflows/auto_sync.yml/badge.svg)](https://github.com/Satyenderparihar/skillsclau.de/actions/workflows/auto_sync.yml)
[![Total Skills](https://img.shields.io/badge/Total%20Skills-{len(catalog)}-FF6719.svg)](SKILLS_INDEX.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Autonomous Engine](https://img.shields.io/badge/Sync%20Engine-Autonomous%2024%2F7-brightgreen.svg)](#-autonomous-daily-sync-engine)

Complete, structured open-source repository of the entire **[skillsclau.de](https://skillsclau.de)** (Claude Skills Library curated by Ruben Hassid & Anthropic community). Includes all **{len(catalog)}+ skills** organized by professional job categories, formatted into standard `SKILL.md` playbooks for Claude, Claude Code, Antigravity, and Cursor.

---

## 🌟 The 9 Essentials (Must-Have Starter Skills)

| Command | Skill Name | Category | What it Does |
|---|---|---|---|
| `/grill-me` | **Grill Me** | Operations | Interrogates you with targeted questions *before* writing code or plans. |
| `/humanizer` | **Humanizer** | Writing & content | Strips robotic AI jargon, em-dashes and buzzwords into natural human tone. |
| `/handoff` | **Handoff** | Operations | Compresses long chat sessions into clean context summaries for fresh chats. |
| `/prompt-master` | **Prompt Master** | Education & training | Turns unstructured brain dumps into production task specs. |
| `/doc-coauthoring` | **Doc Co-authoring** | Writing & content | Step-by-step collaborative drafting for PRDs, specs, and docs (Anthropic). |
| `/ste` | **STE** | Writing & content | Rewrites text in Simplified Technical English with automated check rules. |
| `/copywriting` | **Copywriting** | Writing & content | Writes high-converting marketing copy, viral hooks, and punchy CTAs. |
| `/ship-it` | **Ship It** | Vibe coding | End-to-end execution from idea to live website (Design → GitHub → Vercel). |
| `/analyze` | **Analyze Data** | Research | Full data science queries, quick lookups, charts and metrics (Anthropic). |

---

## 🗂️ Categories Breakdown ({len(catalog)} Skills)

"""
    for cat, count in cats_summary.items():
        readme_content += f"- **{cat}**: `{count} skills`
"

    readme_content += """
👉 **[View the Complete Categorized Index (SKILLS_INDEX.md)](SKILLS_INDEX.md)**

---

## 📥 How to Install in Claude & Antigravity

### 1. In Claude Web / Desktop:
1. Open any skill folder in this repo (or browse [SKILLS_INDEX.md](SKILLS_INDEX.md)).
2. Copy the system prompt instructions from `SKILL.md`.
3. In Claude, go to **Settings → Capabilities → Skills** (Toggle ON).
4. Or create a Project / Custom Instruction and paste the prompt.
5. In any chat, type the command (e.g. `/grill-me` or `/humanizer`).

### 2. In Claude Code CLI / Antigravity / Cursor:
Clone this repository directly into your skills config directory:
```bash
git clone https://github.com/Satyenderparihar/skillsclau.de.git
```
Or symlink individual skills into `~/.claude/skills/` or `~/.gemini/config/skills/`.

---

## 🔄 Autonomous Daily Sync Engine

This repository is backed by a **100% Autonomous Scraper & GitHub Actions Workflow** (`.github/workflows/auto_sync.yml`).
- **Trigger**: Runs automatically every day at `04:00 UTC` and on manual trigger (`workflow_dispatch`).
- **Detection**: Checks `https://skillsclau.de/sitemap.xml` for newly added skills.
- **Auto-Commit**: Any new skills found on the website are parsed, packaged into `SKILL.md`, cataloged in `skills_catalog.json` and `SKILLS_INDEX.md`, and automatically committed & pushed to GitHub!

### Run Sync Manually:
```bash
python3 scraper/sync_skills.py --sync
```

---

## 📄 License
MIT License. All skill designs and upstream open-source frameworks belong to their respective creators and the Anthropic open community.
"""
    README_FILE.write_text(readme_content, encoding="utf-8")
    print(f"[+] Updated SKILLS_INDEX.md and README.md with {len(catalog)} skills.")

def sync_repository(commit_msg: str = "chore(sync): update skills library from skillsclau.de"):
    """Stage, commit, and push changes to GitHub."""
    print("[*] Staging and pushing changes to GitHub...")
    subprocess.run(["git", "add", "."], cwd=ROOT_DIR, check=True)
    
    # Check if there are changes
    status = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT_DIR, capture_output=True, text=True)
    if not status.stdout.strip():
        print("[i] No new changes to commit. Repository is up-to-date!")
        return
        
    subprocess.run(["git", "commit", "-m", commit_msg], cwd=ROOT_DIR, check=True)
    subprocess.run(["git", "push", "-u", "origin", "main"], cwd=ROOT_DIR, check=True)
    print("[+] Successfully pushed updates to GitHub!")

def main():
    parser = argparse.ArgumentParser(description="skillsclau.de Autonomous Sync Engine")
    parser.add_argument("--sync", action="store_true", help="Automatically commit and push to GitHub")
    parser.add_argument("--limit", type=int, default=0, help="Limit number of skills to fetch (for testing)")
    parser.add_argument("--workers", type=int, default=25, help="Number of concurrent workers (default: 25)")
    args = parser.parse_args()

    # 1. Load existing cache
    existing_catalog = {}
    if CACHE_FILE.exists():
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                for item in data:
                    existing_catalog[item["slug"]] = item
            print(f"[i] Loaded {len(existing_catalog)} existing skills from cache.")
        except Exception as e:
            print(f"[!] Warning: Failed to load cache: {e}")

    # 2. Fetch sitemap slugs
    slug_map = fetch_sitemap_slugs()
    
    # 3. Identify missing or new skills
    to_fetch = {slug: url for slug, url in slug_map.items() if slug not in existing_catalog}
    print(f"[i] {len(existing_catalog)} skills already cached. {len(to_fetch)} new/updated skills to fetch.")
    
    if args.limit > 0:
        print(f"[i] Limiting fetch to {args.limit} skills.")
        to_fetch = dict(list(to_fetch.items())[:args.limit])
        
    # 4. Scrape missing skills concurrently
    if to_fetch:
        print(f"[*] Scraping {len(to_fetch)} skills using {args.workers} concurrent workers...")
        success_count = 0
        with ThreadPoolExecutor(max_workers=args.workers) as executor:
            future_to_slug = {
                executor.submit(fetch_skill_metadata, slug, url): slug
                for slug, url in to_fetch.items()
            }
            for future in as_completed(future_to_slug):
                res = future.result()
                if res.get("success"):
                    existing_catalog[res["slug"]] = res
                    write_skill_file(res)
                    success_count += 1
                    if success_count % 100 == 0 or success_count == len(to_fetch):
                        print(f"    -> Progress: {success_count}/{len(to_fetch)} skills scraped")
                else:
                    print(f"    [!] Failed to scrape {res['slug']}: {res.get('error')}")

    # 5. Save updated catalog
    catalog_list = sorted(existing_catalog.values(), key=lambda x: (x.get("category", ""), x.get("name", "")))
    CACHE_FILE.write_text(json.dumps(catalog_list, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[+] Saved {len(catalog_list)} skills to {CACHE_FILE}.")

    # 6. Ensure all skill files exist
    print("[*] Verifying all SKILL.md files on disk...")
    for s in catalog_list:
        write_skill_file(s)

    # 7. Build index & README
    build_index_and_readme(catalog_list)

    # 8. Git sync if requested
    if args.sync:
        sync_repository(f"chore(sync): update skills library ({len(catalog_list)} total skills)")

if __name__ == "__main__":
    main()
