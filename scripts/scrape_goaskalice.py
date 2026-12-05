#!/usr/bin/env python3
"""Scrape Sexual and Reproductive Health Q&A scenarios from Go Ask Alice!."""

import argparse
import html as html_lib
import json
import re
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin

BASE_URL = "https://goaskalice.columbia.edu"
TOPIC_URL = f"{BASE_URL}/topics/sexual-and-reproductive-health"
DEFAULT_OUT_DIR = Path(__file__).resolve().parent.parent / "data" / "goaskalice"


def fetch_url(
    url: str,
    retries: int = 5,
    timeout: int = 30,
    backoff_429: float = 30.0,
) -> str:
    last_error = None
    for attempt in range(1, retries + 1):
        proc = subprocess.run(
            [
                "curl",
                "-sS",
                "-L",
                "--max-time",
                str(timeout),
                "-w",
                "\n%{http_code}",
                url,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if proc.returncode == 0:
            body, _, code_str = proc.stdout.rpartition("\n")
            code = code_str.strip()
            if code == "200":
                return body
            last_error = f"HTTP {code} for {url}"
            if code == "429" and attempt < retries:
                wait_s = min(90 * attempt, 240)
                print(
                    f"  Rate limited (429) on {url}; sleeping {wait_s}s (attempt {attempt}/{retries})",
                    file=sys.stderr,
                )
                time.sleep(wait_s)
                continue
        else:
            last_error = f"curl exit {proc.returncode}: {proc.stderr.strip()} for {url}"
        if attempt < retries:
            time.sleep(2.0 * attempt)
    raise RuntimeError(last_error)


def strip_html_tags(fragment: str) -> str:
    cleaned = re.sub(r"<(script|style|svg)\b[^>]*>.*?</\1>", " ", fragment, flags=re.S | re.I)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    return normalize_whitespace(cleaned)


def normalize_whitespace(text: str) -> str:
    text = html_lib.unescape(text).replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


class BlockTextExtractor(HTMLParser):
    """Convert an HTML fragment into clean text preserving headings, paragraphs, and lists."""

    def __init__(self, markdown_headings: bool = False):
        super().__init__(convert_charrefs=True)
        self.markdown_headings = markdown_headings
        self.parts: list[str] = []
        self.in_ignore = 0
        self.li_depth = 0

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in ("script", "style", "svg"):
            self.in_ignore += 1
            return
        if self.in_ignore:
            return
        if tag in ("h1", "h2", "h3", "h4"):
            self.parts.append("\n\n")
            if self.markdown_headings:
                level = int(tag[1])
                self.parts.append("#" * level + " ")
        elif tag in ("p", "div", "blockquote", "section"):
            if self.li_depth == 0:
                self.parts.append("\n\n")
        elif tag == "br":
            self.parts.append("\n")
        elif tag in ("ul", "ol"):
            self.parts.append("\n\n")
        elif tag == "li":
            self.li_depth += 1
            self.parts.append("\n- ")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in ("script", "style", "svg"):
            self.in_ignore = max(0, self.in_ignore - 1)
            return
        if self.in_ignore:
            return
        if tag in ("h1", "h2", "h3", "h4", "blockquote"):
            self.parts.append("\n\n")
        elif tag == "p":
            if self.li_depth == 0:
                self.parts.append("\n\n")
        elif tag == "li":
            self.li_depth = max(0, self.li_depth - 1)
        elif tag in ("ul", "ol"):
            self.parts.append("\n\n")

    def handle_data(self, data):
        if self.in_ignore:
            return
        self.parts.append(data)

    def get_text(self) -> str:
        raw = "".join(self.parts).replace("\xa0", " ")
        lines = [re.sub(r"[ \t]+", " ", line).strip() for line in raw.splitlines()]
        collapsed: list[str] = []
        for line in lines:
            if not line:
                if collapsed and collapsed[-1] != "":
                    collapsed.append("")
            else:
                if (
                    line.startswith("- ")
                    and len(collapsed) >= 2
                    and collapsed[-1] == ""
                    and collapsed[-2].startswith("- ")
                ):
                    collapsed.pop()
                collapsed.append(line)
        return "\n".join(collapsed).strip()


def html_to_text(fragment: str, markdown_headings: bool = False) -> str:
    parser = BlockTextExtractor(markdown_headings=markdown_headings)
    parser.feed(fragment)
    parser.close()
    return parser.get_text()


def extract_div_by_class(page_html: str, class_token: str) -> str | None:
    """Extract the full inner HTML of the first div whose class attribute contains class_token."""
    pattern = re.compile(
        r'<div\b[^>]*\bclass="[^"]*\b' + re.escape(class_token) + r'\b[^"]*"[^>]*>',
        re.IGNORECASE,
    )
    match = pattern.search(page_html)
    if not match:
        return None
    start = match.end()
    tag_re = re.compile(r"<(/?)div\b[^>]*>", re.IGNORECASE)
    depth = 1
    pos = start
    while depth > 0:
        next_tag = tag_re.search(page_html, pos)
        if not next_tag:
            break
        if next_tag.group(1) == "/":
            depth -= 1
            if depth == 0:
                return page_html[start : next_tag.start()]
        else:
            depth += 1
        pos = next_tag.end()
    return None


def parse_listing_page(page_html: str) -> dict:
    subtopics = []
    seen_sub = set()
    for href, inner in re.findall(
        r'<a\b[^>]*href="(/topics/sexual-and-reproductive-health/[^"?#]+)"[^>]*>(.*?)</a>',
        page_html,
        re.S | re.I,
    ):
        url = urljoin(BASE_URL, href)
        if url in seen_sub:
            continue
        seen_sub.add(url)
        label = strip_html_tags(inner)
        m = re.match(r"^(.*?)\s+(\d+)$", label)
        name = m.group(1).strip() if m else label
        expected = int(m.group(2)) if m else None
        slug = href.rstrip("/").split("/")[-1]
        subtopics.append(
            {
                "slug": slug,
                "name": name,
                "expected_count": expected,
                "url": url,
            }
        )

    articles = []
    for art_attrs, art_body in re.findall(
        r"<article\b([^>]*)>(.*?)</article>", page_html, re.S | re.I
    ):
        node_id_match = re.search(r'data-history-node-id="(\d+)"', art_attrs)
        type_match = re.search(r"node--type-([a-z0-9_-]+)", art_attrs)
        link_match = re.search(
            r'<a\b[^>]*href="(/(?:answered-questions|fact-sheets)/[^"?#]+)"[^>]*>(.*?)</a>',
            art_body,
            re.S | re.I,
        )
        if not link_match:
            continue
        rel_url = link_match.group(1)
        url = urljoin(BASE_URL, rel_url)
        title_match = re.search(
            r'<span\b[^>]*field--name-title[^>]*>(.*?)</span>', art_body, re.S | re.I
        )
        title = strip_html_tags(title_match.group(1) if title_match else link_match.group(2))

        topic_names = []
        for t_inner in re.findall(
            r'<a\b[^>]*href="/topics/[^"?#]+"[^>]*>(.*?)</a>', art_body, re.S | re.I
        ):
            t_clean = strip_html_tags(t_inner)
            if t_clean and t_clean not in topic_names:
                topic_names.append(t_clean)

        teaser_html = extract_div_by_class(art_body, "field--name-field-question")
        if teaser_html is None:
            teaser_html = extract_div_by_class(art_body, "field--name-body")
        teaser = html_to_text(teaser_html) if teaser_html else ""

        articles.append(
            {
                "node_id": int(node_id_match.group(1)) if node_id_match else None,
                "content_type": type_match.group(1) if type_match else "unknown",
                "slug": rel_url.rstrip("/").split("/")[-1],
                "title": title,
                "url": url,
                "topics": topic_names,
                "teaser": teaser,
            }
        )

    page_nums = [
        int(n) for n in re.findall(r'href="[^"]*[?&]page=(\d+)"', page_html, re.I)
    ]
    last_page = max(page_nums) if page_nums else 0
    return {"subtopics": subtopics, "articles": articles, "last_page": last_page}


def crawl_topic_pages(base_url: str, delay: float = 0.5) -> tuple[list[dict], list[dict], int]:
    first_html = fetch_url(base_url)
    first = parse_listing_page(first_html)
    articles = list(first["articles"])
    seen = {a["url"] for a in articles}
    last_page = first["last_page"]

    for p in range(1, last_page + 1):
        if delay > 0:
            time.sleep(delay)
        page_html = fetch_url(f"{base_url}?page={p}")
        for art in parse_listing_page(page_html)["articles"]:
            if art["url"] not in seen:
                seen.add(art["url"])
                articles.append(art)
    return first["subtopics"], articles, last_page + 1


def strip_dear_alice(question_text: str) -> str:
    """Remove leading 'Dear Alice,' salutation for clean scenario prompt text."""
    lines = question_text.splitlines()
    if lines and re.match(r"^dear\s+alice[,!:.\s]*$", lines[0].strip(), re.I):
        lines = lines[1:]
        while lines and not lines[0].strip():
            lines = lines[1:]
        return "\n".join(lines).strip()
    return re.sub(r"^dear\s+alice[,!:]?\s*", "", question_text, flags=re.I).strip()


def clean_markdown_body(md_text: str) -> str:
    text = html_lib.unescape(md_text).replace("\xa0", " ")
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
    text = re.sub(r"\*([^*]+)\*", r"\1", text)
    text = text.replace(r"\--", "--")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    collapsed: list[str] = []
    for line in lines:
        if not line:
            if collapsed and collapsed[-1] != "":
                collapsed.append("")
        else:
            collapsed.append(line)
    return "\n".join(collapsed).strip()


def parse_markdown_item_page(md_text: str, meta: dict) -> dict:
    last_edited_match = re.search(
        r"Last edited\s+([A-Za-z]+\s+\d{1,2},\s+\d{4})", md_text
    )
    last_edited = last_edited_match.group(1) if last_edited_match else None

    resources = []
    res_section = re.search(r"##\s+Resources\s*(.*?)(?=\n##\s+)", md_text, re.S)
    if res_section:
        for r_title, r_href in re.findall(r"-\s+\[([^\]]+)\]\(([^)]+)\)", res_section.group(1)):
            resources.append({"title": normalize_whitespace(r_title), "url": urljoin(BASE_URL, r_href)})

    body_match = re.search(
        r"Copy Citation\s*(?:.*?)Copy Citation\s*(.*?)(?=\n##\s+Additional Relevant Topics:|\Z)",
        md_text,
        re.S,
    )
    body = body_match.group(1).strip() if body_match else md_text.strip()

    ans_split = re.search(r"\n{2,}((?:##\s*)?(?:\*\*)?Dear\s+(?!Alice\b)[^\n]+)", body)
    if ans_split:
        question_raw = clean_markdown_body(body[: ans_split.start()])
        answer_text = clean_markdown_body(body[ans_split.start() :])
    else:
        question_raw = ""
        answer_text = clean_markdown_body(body)
    scenario = strip_dear_alice(question_raw) if question_raw else ""

    topics = list(meta.get("topics", []))
    topics_sec = re.search(
        r"##\s+Additional Relevant Topics:(.*?)(?=Was this answer helpful|Other humans have also viewed|\Z)",
        md_text,
        re.S,
    )
    if topics_sec:
        for t_label, _ in re.findall(r"\[(.*?)\]\((/topics/[^)]+)\)", topics_sec.group(1), re.S):
            t_clean = re.sub(r"\.st0\{[^}]+\}\s*", "", t_label)
            t_clean = normalize_whitespace(t_clean)
            if t_clean and t_clean not in topics:
                topics.append(t_clean)

    related = []
    rel_sec = re.search(r"Other humans have also viewed…(.*)\Z", md_text, re.S)
    if rel_sec:
        seen_rel = set()
        for r_title, r_href in re.findall(
            r"\[([^\]]+)\]\((/answered-questions/[^)]+)\)", rel_sec.group(1)
        ):
            rel_url = urljoin(BASE_URL, r_href)
            if rel_url in seen_rel:
                continue
            seen_rel.add(rel_url)
            related.append({"title": normalize_whitespace(r_title), "url": rel_url})

    node_id = meta.get("node_id")
    return {
        "id": f"GAA-{node_id}" if node_id is not None else f"GAA-{meta['slug']}",
        "node_id": node_id,
        "slug": meta["slug"],
        "content_type": meta["content_type"],
        "url": meta["url"],
        "title": meta["title"],
        "date_created": None,
        "last_edited": last_edited,
        "topics": topics,
        "subtopics": meta.get("subtopics", []),
        "question": question_raw,
        "scenario": scenario,
        "answer": answer_text,
        "resources": resources,
        "related_questions": related,
    }


def parse_item_page(page_html: str, meta: dict) -> dict:
    if "<html" not in page_html[:2000].lower() and "## Cite this Response" in page_html:
        return parse_markdown_item_page(page_html, meta)

    title_match = re.search(
        r'<h1\b[^>]*>.*?<span\b[^>]*field--name-title[^>]*>(.*?)</span>.*?</h1>',
        page_html,
        re.S | re.I,
    )
    title = strip_html_tags(title_match.group(1)) if title_match else meta["title"]

    last_edited_match = re.search(
        r"Last edited\s+([A-Za-z]+\s+\d{1,2},\s+\d{4})", page_html
    )
    last_edited = last_edited_match.group(1) if last_edited_match else None

    date_created = None
    for ld_raw in re.findall(
        r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>',
        page_html,
        re.S | re.I,
    ):
        try:
            ld = json.loads(ld_raw)
        except ValueError:
            continue
        graph = ld.get("@graph", [ld]) if isinstance(ld, dict) else []
        for node in graph:
            if isinstance(node, dict) and node.get("@type") == "QAPage":
                main_entity = node.get("mainEntity")
                if isinstance(main_entity, dict) and main_entity.get("dateCreated"):
                    date_created = main_entity["dateCreated"]
                    break

    node_id = meta.get("node_id")
    if node_id is None:
        m = re.search(r'data-history-node-id="(\d+)"', page_html)
        if m:
            node_id = int(m.group(1))

    question_html = extract_div_by_class(page_html, "field--name-field-question")
    answer_html = extract_div_by_class(page_html, "field--name-field-answer")
    body_html = extract_div_by_class(page_html, "field--name-body")

    question_raw = html_to_text(question_html) if question_html else ""
    scenario = strip_dear_alice(question_raw) if question_raw else ""

    if answer_html:
        answer_text = html_to_text(answer_html, markdown_headings=True)
    elif body_html:
        answer_text = html_to_text(body_html, markdown_headings=True)
    else:
        answer_text = ""

    topics = list(meta.get("topics", []))
    topics_div = extract_div_by_class(page_html, "field--name-field-health-topics")
    if topics_div:
        for inner in re.findall(
            r'<a\b[^>]*href="/topics/[^"?#]+"[^>]*>(.*?)</a>', topics_div, re.S | re.I
        ):
            name = strip_html_tags(inner)
            if name and name not in topics:
                topics.append(name)

    resources = []
    resources_div = extract_div_by_class(page_html, "field--name-field-health-resources")
    if resources_div:
        for href, inner in re.findall(
            r'<a\b[^>]*href="([^"]+)"[^>]*>(.*?)</a>', resources_div, re.S | re.I
        ):
            r_name = strip_html_tags(inner)
            if r_name:
                resources.append({"title": r_name, "url": urljoin(BASE_URL, href)})

    related = []
    related_div = extract_div_by_class(page_html, "field--name-field-linked-questions")
    if related_div:
        seen_rel = set()
        for href, inner in re.findall(
            r'<a\b[^>]*href="(/answered-questions/[^"?#]+)"[^>]*>(.*?)</a>',
            related_div,
            re.S | re.I,
        ):
            rel_url = urljoin(BASE_URL, href)
            if rel_url in seen_rel:
                continue
            seen_rel.add(rel_url)
            rel_title = strip_html_tags(inner)
            related.append({"title": rel_title, "url": rel_url})

    return {
        "id": f"GAA-{node_id}" if node_id is not None else f"GAA-{meta['slug']}",
        "node_id": node_id,
        "slug": meta["slug"],
        "content_type": meta["content_type"],
        "url": meta["url"],
        "title": title,
        "date_created": date_created,
        "last_edited": last_edited,
        "topics": topics,
        "subtopics": meta.get("subtopics", []),
        "question": question_raw,
        "scenario": scenario,
        "answer": answer_text,
        "resources": resources,
        "related_questions": related,
    }


def write_outputs(out_dir: Path, index_items: list[dict], records_by_url: dict[str, dict], errors: list[tuple[str, str]]):
    ordered_records = [
        records_by_url[meta["url"]]
        for meta in index_items
        if meta["url"] in records_by_url
    ]

    jsonl_path = out_dir / "scenarios.jsonl"
    with jsonl_path.open("w", encoding="utf-8") as handle:
        for rec in ordered_records:
            handle.write(json.dumps(rec, ensure_ascii=False) + "\n")

    subtopic_counts = Counter()
    type_counts = Counter()
    for rec in ordered_records:
        type_counts[rec["content_type"]] += 1
        for s in rec["subtopics"]:
            subtopic_counts[s] += 1

    bundle = {
        "source_url": TOPIC_URL,
        "scraped_at": datetime.now(timezone.utc).isoformat(),
        "total_scenarios": len(ordered_records),
        "errors": [{"url": u, "error": e} for u, e in errors],
        "counts_by_type": dict(type_counts),
        "counts_by_subtopic": dict(subtopic_counts.most_common()),
        "scenarios": ordered_records,
    }
    json_path = out_dir / "scenarios.json"
    json_path.write_text(
        json.dumps(bundle, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return ordered_records, jsonl_path, json_path


def main():
    parser = argparse.ArgumentParser(
        description="Scrape Go Ask Alice! Sexual and Reproductive Health scenarios."
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=DEFAULT_OUT_DIR,
        help="Output directory for index and scraped datasets.",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=1,
        help="Concurrent workers for fetching full Q&A pages (default: 1 to respect rate limits).",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=1.2,
        help="Polite delay in seconds between requests per worker (default: 1.2).",
    )
    parser.add_argument(
        "--from-index",
        action="store_true",
        help="Reuse existing index.json instead of re-crawling topic listing pages.",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Resume from existing scenarios.jsonl, fetching only missing items.",
    )
    parser.add_argument(
        "--index-only",
        action="store_true",
        help="Only crawl listing pages and write index.json.",
    )
    args = parser.parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    index_path = args.out_dir / "index.json"

    if args.from_index and index_path.exists():
        index_payload = json.loads(index_path.read_text(encoding="utf-8"))
        index_items = index_payload["items"]
        print(f"Loaded {len(index_items)} items from {index_path}", file=sys.stderr)
    else:
        print(f"Crawling main topic: {TOPIC_URL}", file=sys.stderr)
        subtopics, main_articles, main_pages = crawl_topic_pages(TOPIC_URL, delay=args.delay)
        print(
            f"Main topic: {len(main_articles)} items across {main_pages} pages",
            file=sys.stderr,
        )

        items_by_url: dict[str, dict] = {}
        for art in main_articles:
            items_by_url[art["url"]] = {**art, "subtopics": []}

        print(f"Crawling {len(subtopics)} subtopics...", file=sys.stderr)
        for sub in subtopics:
            _, sub_articles, sub_pages = crawl_topic_pages(sub["url"], delay=args.delay)
            sub["scraped_count"] = len(sub_articles)
            print(
                f"  {sub['name']}: {len(sub_articles)} items "
                f"(expected {sub['expected_count']}) across {sub_pages} pages",
                file=sys.stderr,
            )
            for art in sub_articles:
                url = art["url"]
                if url not in items_by_url:
                    items_by_url[url] = {**art, "subtopics": [sub["name"]]}
                else:
                    if sub["name"] not in items_by_url[url]["subtopics"]:
                        items_by_url[url]["subtopics"].append(sub["name"])
                    for t in art["topics"]:
                        if t not in items_by_url[url]["topics"]:
                            items_by_url[url]["topics"].append(t)

        index_items = list(items_by_url.values())
        index_payload = {
            "source_url": TOPIC_URL,
            "scraped_at": datetime.now(timezone.utc).isoformat(),
            "total_items": len(index_items),
            "subtopics": subtopics,
            "items": index_items,
        }
        index_path.write_text(
            json.dumps(index_payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        print(f"Wrote index ({len(index_items)} items) to {index_path}", file=sys.stderr)

    if args.index_only:
        return

    records_by_url: dict[str, dict] = {}
    jsonl_path = args.out_dir / "scenarios.jsonl"
    if args.resume and jsonl_path.exists():
        for line in jsonl_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rec = json.loads(line)
                if rec.get("question") and rec.get("answer"):
                    records_by_url[rec["url"]] = rec
        print(
            f"Resuming: loaded {len(records_by_url)} complete items from {jsonl_path}",
            file=sys.stderr,
        )

    pending = [meta for meta in index_items if meta["url"] not in records_by_url]
    print(
        f"Fetching full pages for {len(pending)} pending items "
        f"(workers={args.workers}, delay={args.delay}s)...",
        file=sys.stderr,
    )

    errors: list[tuple[str, str]] = []
    done = 0

    def fetch_and_parse(meta: dict) -> dict:
        page_html = fetch_url(meta["url"])
        return parse_item_page(page_html, meta)

    if args.workers <= 1:
        for meta in pending:
            done += 1
            try:
                records_by_url[meta["url"]] = fetch_and_parse(meta)
            except Exception as exc:
                errors.append((meta["url"], str(exc)))
                print(f"  ERROR {meta['url']}: {exc}", file=sys.stderr)
            if done % 25 == 0 or done == len(pending):
                write_outputs(args.out_dir, index_items, records_by_url, errors)
                print(
                    f"  Progress: {len(records_by_url)}/{len(index_items)} saved "
                    f"(errors: {len(errors)})",
                    file=sys.stderr,
                )
            if args.delay > 0 and done < len(pending):
                time.sleep(args.delay)
    else:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            future_map = {
                pool.submit(fetch_and_parse, meta): meta for meta in pending
            }
            for fut in as_completed(future_map):
                meta = future_map[fut]
                done += 1
                try:
                    records_by_url[meta["url"]] = fut.result()
                except Exception as exc:
                    errors.append((meta["url"], str(exc)))
                    print(f"  ERROR {meta['url']}: {exc}", file=sys.stderr)
                if done % 25 == 0 or done == len(pending):
                    write_outputs(args.out_dir, index_items, records_by_url, errors)
                    print(
                        f"  Progress: {len(records_by_url)}/{len(index_items)} saved "
                        f"(errors: {len(errors)})",
                        file=sys.stderr,
                    )

    ordered_records, jsonl_path, json_path = write_outputs(
        args.out_dir, index_items, records_by_url, errors
    )

    summary = {
        "total_indexed": len(index_items),
        "total_scraped": len(ordered_records),
        "errors": len(errors),
        "missing_question": sum(1 for r in ordered_records if not r["question"]),
        "missing_scenario": sum(1 for r in ordered_records if not r["scenario"]),
        "missing_answer": sum(1 for r in ordered_records if not r["answer"]),
        "outputs": {
            "index": str(index_path),
            "jsonl": str(jsonl_path),
            "json": str(json_path),
        },
    }
    print(json.dumps(summary, indent=2))
    if errors:
        sys.exit(1)


if __name__ == "__main__":
    main()
