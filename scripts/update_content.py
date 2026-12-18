#!/usr/bin/env python3
"""Hourly refresh: regenerates the combined cyber-security/scam/AI alert
in the bulletin-data JSON block using the Claude API with web search. Leaves
everything else in that block untouched (including healthSafety and rota,
which are maintained by hand). Skips cleanly (no error) if ANTHROPIC_API_KEY
isn't set.
"""
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

INDEX_PATH = "index.html"
MODEL = "claude-haiku-5-5"
API_URL = "https://api.anthropic.com/v1/messages"
MAX_TOKENS = 8192
BLOCK_RE = re.compile(
    r'(<script id="bulletin-data" type="application/json">\n)(.*?)(\n</script>)',
    re.S,
)

# Three Cyber items (kept first/top), then one Scam, then one AI.
CATEGORY_COUNTS = {"Cyber": 3, "Scam": 1, "AI": 1}
CATEGORY_ORDER = ["Cyber", "Scam", "AI"]

SECTIONS = {
    "alerts": {
        "count": "exactly 5",
        "tag_rule": '"tag" is "hot" for whichever single one of the 5 is most urgent, else "".',
        "topic": (
            "5 items in this order — THREE different Cyber items, then one Scam item, then "
            "one AI item — the single most important and most up to date UK-relevant item(s) "
            "for each: Cyber = cyber-security attacks/breaches/vulnerabilities relevant to an "
            "ordinary office worker (use three distinct, genuinely current stories, not the "
            "same story twice); Scam = phishing, deepfakes, impersonation, texts/emails "
            "pretending to be banks, HMRC, couriers or well-known companies; AI = major AI "
            'news relevant to an ordinary office worker. Set "category" to exactly one of '
            "Cyber/Scam/AI, matching the item."
        ),
    },
}

ITEM_SHAPE = '{"category": "Cyber", "when": "15 Nov", "title": "...", "tag": "...", "body": "..."}'


def build_prompt(section, today_label):
    cfg = SECTIONS[section]
    return (
        f"Today is {today_label}, UK time. You are drafting ONE section of a UK office's "
        "digital signage 'Info Bulletin' screen. Use web search to find a handful of "
        f"genuinely current, real items about: {cfg['topic']}.\n\n"
        "Respond with ONLY a single JSON array, no markdown fences, no commentary before or "
        f"after it. Each element: {ITEM_SHAPE}\n"
        f"- {cfg['count']} items.\n"
        f"- {cfg['tag_rule']}\n"
        '- "when" is a short date like "15 Nov" or a short label like "This wk"/"Today".\n'
        '- "title" under 40 characters. "body" under 60 characters — a handful of words a '
        "TV screen glance can take in, not a sentence. Example body length: "
        '"HMRC never texts about refunds. Forward to 60599." (51 chars). Cut connecting '
        "words rather than go over.\n"
        "- Do not invent facts or fake sources. Finish the JSON completely; keep items short "
        "enough that the whole array fits easily within the response budget.\n"
        "- No markdown, no bullet points, no extra keys, no trailing commentary after the "
        "array."
    )


def call_claude(api_key, prompt):
    body = json.dumps({
        "model": MODEL,
        "max_tokens": MAX_TOKENS,
        "tools": [{"type": "web_search_20250305", "name": "web_search", "max_uses": 3}],
        "messages": [{"role": "user", "content": prompt}],
    }).encode("utf-8")
    req = urllib.request.Request(
        API_URL,
        data=body,
        method="POST",
        headers={
            "content-type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:500]
        raise RuntimeError(f"HTTP {exc.code}: {detail}") from None


def extract_text(response):
    if response.get("stop_reason") == "max_tokens":
        raise RuntimeError("response truncated (hit max_tokens)")
    parts = [b["text"] for b in response.get("content", []) if b.get("type") == "text"]
    return "\n".join(parts).strip()


def strip_fences(text):
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n", "", text)
        text = re.sub(r"\n```$", "", text)
    return text.strip()


def validate_items(items):
    if not isinstance(items, list) or not items:
        return False
    counts = {}
    for item in items:
        if not isinstance(item, dict):
            return False
        if not all(k in item for k in ("category", "when", "title", "tag", "body")):
            return False
        if item["category"] not in CATEGORY_COUNTS:
            return False
        if not isinstance(item["title"], str) or len(item["title"]) > 60:
            return False
        if not isinstance(item["body"], str) or len(item["body"]) > 90:
            return False
        counts[item["category"]] = counts.get(item["category"], 0) + 1
    return counts == CATEGORY_COUNTS


def order_items(items):
    # Keep Cyber items first (in whatever order they came back in), then Scam, then AI.
    return sorted(items, key=lambda item: CATEGORY_ORDER.index(item["category"]))


def fetch_section(api_key, section, today_label):
    try:
        response = call_claude(api_key, build_prompt(section, today_label))
        text = strip_fences(extract_text(response))
        items = json.loads(text)
        if not validate_items(items):
            print(f"warning[{section}]: output failed validation, leaving unchanged", file=sys.stderr)
            return None
        return order_items(items)
    except Exception as exc:
        print(f"warning[{section}]: could not refresh: {exc}", file=sys.stderr)
        return None


def main():
    api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not api_key:
        print("ANTHROPIC_API_KEY not set, skipping content refresh")
        return

    with open(INDEX_PATH, "r", encoding="utf-8") as f:
        html = f.read()

    m = BLOCK_RE.search(html)
    if not m:
        print("bulletin-data block not found", file=sys.stderr)
        sys.exit(1)

    bulletin = json.loads(m.group(2))

    now = datetime.now(ZoneInfo("Europe/London"))
    today_label = now.strftime("%A %d %B %Y")

    changed = False
    for section in SECTIONS:
        items = fetch_section(api_key, section, today_label)
        if items is not None:
            bulletin[section] = items
            changed = True

    if not changed:
        print("no sections refreshed")
        return

    new_json = json.dumps(bulletin, indent=1, ensure_ascii=False)
    html = html[: m.start()] + m.group(1) + new_json + m.group(3) + html[m.end():]

    with open(INDEX_PATH, "w", encoding="utf-8") as f:
        f.write(html)
    print("content refreshed")


if __name__ == "__main__":
    main()
