"""Generate and publish discovery cards using only public inputs and the server model."""
import argparse
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
from html import unescape
import json
from pathlib import Path
import re
import urllib.request
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET

import ai_insights
from publish_card import FEED, excluded_ids, validate

SOURCES = {
    "github": ("trending.json", "repos", "GitHub 인기 프로젝트"),
    "services": ("services.json", "items", "새로운 서비스"),
    "development": ("pain.json", "items", "개발 문제"),
    "life": ("life.json", "items", "실생활 문제"),
    "civic": ("civic.json", "items", "공공 민원"),
    "insights": (None, None, "공식 발표"),
}
NEWS = {
    "https://news.microsoft.com/source/feed/": "Microsoft",
    "https://openai.com/news/rss.xml": "OpenAI",
    "https://blog.google/innovation-and-ai/technology/ai/rss/": "Google",
    "https://blogs.nvidia.com/feed/": "NVIDIA",
    "https://blog.cloudflare.com/rss/": "Cloudflare",
}
PRIVATE = re.compile(
    r"[A-Z0-9_.+-]+@[A-Z0-9.-]+\.[A-Z]{2,}|(?<!\d)0\d{1,2}[- .]?\d{3,4}[- .]?\d{4}(?!\d)|"
    r"(?<!\d)\d{6}[- ]?[1-8]\d{6}(?!\d)|(?<!\d)\d{1,4}동\s*\d{1,4}호|https?://", re.I)
EVIDENCE = "evidence_quote"
OUTPUT = ("id", "title", "fact", "insight", "question", EVIDENCE)
INSTRUCTIONS = (
    "제공된 공개 자료에서만 사실을 확인하세요. 보안 취약점 악용법, 개인정보, 개인 비난, 증명되지 않은 혐의는 제외하세요. "
    "리뷰와 민원은 제보된 불편으로만 표현하고 하나의 사례를 전체 사람의 수요로 일반화하지 마세요. "
    "제보 내용은 보편적 불편으로 바꿔 쓰고 사용자 이름, 연락처, 상세 주소, 직접 인용을 출력 본문에 넣지 마세요. "
    "공식 발표는 실제 공개 기능을 우선하고 업체 주장을 독립 검증처럼 쓰지 마세요. "
    "주간 별과 누적 별 수를 혼동하지 말고 제공되지 않은 숫자나 기능을 추측하지 마세요. "
    "evidence_quote는 해당 후보의 source 안에 그대로 있는 연속 12~125자로 반환하세요. "
    "증거 인용은 내부 검증에만 쓰입니다. 초안이 없으면 빈 배열을 반환하세요."
)


def html_text(text):
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", text or "")).split())


def feed_news(now):
    rows = []
    reachable = 0
    for address, name in NEWS.items():
        try:
            request = urllib.request.Request(address, headers={"User-Agent": "Discovery/5.9"})
            with urllib.request.urlopen(request, timeout=12) as response:
                raw = response.read(3_000_001)
                if len(raw) > 3_000_000 or b"<!DOCTYPE" in raw or response.geturl() != address:
                    raise ValueError("Unexpected RSS response")
            channel = ET.fromstring(raw).find("channel")
            if channel is None:
                raise ValueError("Missing RSS channel")
            reachable += 1
            articles = []
            for item in channel.findall("item"):
                try:
                    stamp = parsedate_to_datetime(item.findtext("pubDate", ""))
                except ValueError:
                    continue
                link = item.findtext("link", "")
                if stamp.tzinfo is None or urlsplit(link).hostname != urlsplit(address).hostname or not 0 <= (now - stamp).total_seconds() <= 604800:
                    continue
                plain = html_text(item.findtext("{http://purl.org/rss/1.0/modules/content/}encoded")
                                  or item.findtext("description"))
                articles.append({"title": name + " · " + html_text(item.findtext("title")),
                                 "description": plain, "url": link, "source_id": link,
                                 "introduced_at_ms": int(stamp.timestamp() * 1000)})
            rows.extend(articles[:2])
        except (OSError, ValueError, ET.ParseError):
            print(f"RSS unavailable: {name}")
    if not reachable:
        raise RuntimeError("No official feeds reachable")
    return rows


def canonical(url):
    parts = urlsplit(url)
    path = parts.path.rstrip("/")
    if parts.hostname == "github.com" and not parts.query:
        path = path.lower().removesuffix(".git")
    return parts.hostname, path, parts.query


def candidates(group, rows, published, now):
    used = {card["id"] for card in published} | excluded_ids()
    used_urls = {canonical(card["url"]) for card in published}
    result = {}
    for row in rows:
        title = " ".join((row.get("title") or row.get("name") or "").split())
        summary = " ".join((row.get("description") or "").split())
        # Civic input is strictly the already-public index title. Never fetch or copy the body.
        if group == "civic":
            if row.get("index_only") is not True:
                continue
            summary = title
        if group == "github":
            summary = " ".join(filter(None, (summary, row.get("readme_excerpt", ""))))
        if not title or len(summary) < (12 if group == "civic" else 25):
            continue
        if group in {"life", "civic", "development"} and PRIVATE.search(title + " " + summary):
            continue
        if group in {"services", "insights"}:
            stamp = row.get("introduced_at_ms", 0)
            if not 0 <= now.timestamp() - stamp / 1000 <= 604800:
                continue
        url = row.get("product_url" if group == "services" else "url", "")
        original_key = canonical(url)
        identity = row.get("github_id") if group == "github" else row.get("source_id")
        if not identity:
            identity = original_key
        digest = hashlib.sha256(str(identity).encode()).hexdigest()[:23]
        ident = f"auto-{group}-{digest}"
        try:
            validate({"id": ident, "url": url, "title": title[:100], "description": summary[:150]})
        except ValueError:
            continue
        if ident in used or original_key in used_urls:
            continue
        used.add(ident)
        used_urls.add(original_key)
        result[ident] = {"id": ident, "title": title[:100], "source": summary[:620],
                         "url": url}
        if group == "github":
            result[ident].update(language=row.get("language"), weekly_stars=row.get("weekly_stars"))
        if len(result) == 9:
            break
    return result


def prepare(group, response, pool, count):
    if not isinstance(response, dict) or set(response) != {"cards"}:
        raise ValueError("Unexpected output")
    rows = response["cards"]
    if not isinstance(rows, list) or len(rows) > count:
        raise ValueError("Unexpected output length")
    result = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != set(OUTPUT) or any(not isinstance(v, str) for v in row.values()):
            continue
        ident = row["id"]
        if ident not in pool or ident in seen:
            continue
        quote = " ".join(row[EVIDENCE].split())
        if not 12 <= len(quote) <= 125 or quote not in pool[ident]["source"]:
            continue
        parts = [row[field].strip() for field in ("title", "fact", "insight", "question")]
        if not all(re.search("[가-힣]", part) and not PRIVATE.search(part) for part in parts):
            continue
        label = SOURCES[group][2]
        card = {"id": ident, "title": parts[0], "url": pool[ident]["url"],
                "description": f"{label} · AI 요약\n\n{parts[1]}\n\n{parts[2]}\n\n생각해 볼 점 · {parts[3]}"}
        try:
            validate(card)
        except ValueError:
            continue
        result.append(card)
        seen.add(ident)
    if rows and not result:
        raise ValueError("No generated card passed source and format validation")
    return result


def generate(group, count):
    now = datetime.now(timezone.utc)
    filename, key, _ = SOURCES[group]
    rows = feed_news(now) if filename is None else json.loads(Path(filename).read_text())[key]
    pool = candidates(group, rows, json.loads(FEED.read_text())["cards"], now)
    if not pool:
        return []
    ai_insights.wait_for_model()
    for size in (9, 4):
        try:
            result = draft(group, dict(list(pool.items())[:size]), count)
        except ValueError as error:
            print(f"{group}: invalid model response ({error})", flush=True)
            if size == 4:
                if group == "github":
                    return github_source_cards(pool, count)
                raise
            continue
        if result:
            return result
    return github_source_cards(pool, count) if group == "github" else []


def github_source_cards(pool, count):
    """Publish observed repository facts when a model summary cannot be verified."""
    cards = []
    for ident, row in pool.items():
        url = urlsplit(row["url"])
        if url.hostname != "github.com" or not re.fullmatch(r"/[\w.-]+/[\w.-]+/?", url.path, re.ASCII):
            continue
        title = url.path.strip("/")
        details = []
        language = row["language"]
        if isinstance(language, str) and re.fullmatch(r"[A-Za-z0-9 +#.-]{1,32}", language):
            details.append(f"GitHub 목록의 언어는 {language}입니다.")
        weekly = row["weekly_stars"]
        if type(weekly) is int and weekly > 0:
            details.append(f"수집 당시 이번 주 별 증가량은 {weekly:,}개입니다.")
        if not details:
            continue
        card = {"id": ident, "title": title, "url": row["url"],
                "description": "GitHub 주간 인기 목록 · 수집 데이터\n\n"
                               + " ".join(details)
                               + " 기능과 설치 방법은 원문 README에서 확인할 수 있어요."}
        try:
            validate(card)
        except ValueError:
            continue
        cards.append(card)
        if len(cards) == count:
            break
    return cards


def draft(group, pool, count):
    schema = json.loads(json.dumps(ai_insights.SCHEMA))
    cards = schema["properties"]["cards"]
    cards["maxItems"] = count
    fields = cards["items"]["properties"]
    cards["items"]["required"].append(EVIDENCE)
    options = {}
    for index, (ident, row) in enumerate(pool.items(), 1):
        code = str(index)
        excerpt = row["source"][:100].rstrip()
        options[code] = (ident, {
            "id": code, "title": row["title"], "source": row["source"],
            "allowed_evidence": excerpt,
        })
    fields["id"]["enum"] = list(options)
    fields[EVIDENCE] = {"type": "string", "enum": list(dict.fromkeys(
        row["allowed_evidence"] for _, row in options.values()
    ))}
    prompt = ai_insights.EDITOR + "\n" + INSTRUCTIONS + (
        f"\n{SOURCES[group][2]} 카드 최대 {count}장. "
        "각 카드의 id는 후보에 주어진 숫자 문자열을 쓰세요. "
        "evidence_quote에는 같은 id 후보의 allowed_evidence를 한 글자도 바꾸지 말고 넣으세요. "
        "회사의 지원 기능이나 사용자가 실제로 겪은 상황이 보이는 후보를 우선하세요."
    )
    public_inputs = {code: row for code, (_, row) in options.items()}
    response = ai_insights.ask_model(public_inputs, editor=prompt, schema=schema)
    if isinstance(response, dict) and isinstance(response.get("cards"), list):
        for row in response["cards"]:
            if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"] in options:
                ident, original = options[row["id"]]
                row["id"] = ident if row.get(EVIDENCE) == original["allowed_evidence"] else ""
    return prepare(group, response, pool, count)


def apply(cards):
    state = json.loads(FEED.read_text())
    if state.get("version") != 1 or not isinstance(state.get("cards"), list):
        raise ValueError("Unsupported feed")
    existing = state["cards"]
    by_id = {card["id"] for card in existing} | excluded_ids()
    urls = {canonical(card["url"]) for card in existing}
    new = []
    for card in cards:
        validate(card)
        url = canonical(card["url"])
        if card["id"] in by_id or url in urls:
            continue
        by_id.add(card["id"])
        urls.add(url)
        new.append(card)
    if not new:
        return 0
    combined = existing + new
    excess = max(0, len(combined) - 200)
    for card in existing:
        if excess and card["id"].startswith("auto-"):
            combined.remove(card)
            excess -= 1
    if excess:
        raise ValueError("Feed has no remaining space for automatic cards")
    FEED.write_text(json.dumps({"version": 1, "cards": combined}, ensure_ascii=False, indent=2) + "\n")
    return len(new)


def generate_daily(count):
    cards = []
    failed = []
    for group in SOURCES:
        try:
            batch = generate(group, count)
        except Exception as error:
            print(f"{group}: {type(error).__name__}", flush=True)
            failed.append(group)
            continue
        print(f"{group}: {len(batch)} validated", flush=True)
        cards.extend(batch)
    return cards, failed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--generate", choices=[*SOURCES, "all"])
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--count", type=int, choices=range(1, 4), default=3)
    parser.add_argument("--batch", type=Path, required=True)
    args = parser.parse_args()
    if args.generate == "all":
        cards, failed = generate_daily(args.count)
        args.batch.write_text(json.dumps(cards, ensure_ascii=False))
        if failed:
            parser.exit(1, f"Some categories failed: {', '.join(failed)}\n")
    elif args.generate:
        args.batch.write_text(json.dumps(generate(args.generate, args.count), ensure_ascii=False))
    else:
        print(apply(json.loads(args.batch.read_text())))
