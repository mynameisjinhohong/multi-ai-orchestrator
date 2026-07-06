"""External linked-document source helpers."""

from __future__ import annotations

import html
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import List, Optional


USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0 Safari/537.36"
RSS_ITEM_LIMIT = 5
DESCRIPTION_LIMIT = 220


@dataclass
class BlogPostSummary:
    title: str
    url: str
    summary: str


def build_linked_source_context(linked_docs: List[str]) -> str:
    sections: List[str] = []
    for url in linked_docs:
        section = _naver_blog_context(url)
        if section:
            sections.append(section)
    return "\n\n".join(section.strip() for section in sections if section.strip())


def _naver_blog_context(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    if parsed.netloc not in {"blog.naver.com", "m.blog.naver.com"}:
        return ""
    blog_id = _extract_naver_blog_id(parsed)
    if not blog_id:
        return ""
    items = _fetch_naver_blog_rss(blog_id)
    if not items:
        return ""
    lines = [
        "Naver Blog Source Context:",
        f"- 블로그 ID: {blog_id}",
        f"- RSS: https://rss.blog.naver.com/{blog_id}.xml",
        "- 최근 글 요약:",
    ]
    for item in items[:RSS_ITEM_LIMIT]:
        lines.append(f"  - 제목: {item.title}")
        lines.append(f"    링크: {item.url}")
        if item.summary:
            lines.append(f"    요약: {item.summary}")
    lines.append("- 블로그 홈은 frameset 구조일 수 있으니, 필요하면 위 모바일 포스트 링크를 우선 사용하세요.")
    return "\n".join(lines)


def _extract_naver_blog_id(parsed: urllib.parse.ParseResult) -> str:
    host = parsed.netloc
    if host in {"blog.naver.com", "m.blog.naver.com"}:
        if parsed.path and parsed.path != "/":
            first = parsed.path.strip("/").split("/", 1)[0]
            if first and first.lower() != "postview.naver":
                return first
        qs = urllib.parse.parse_qs(parsed.query)
        blog_id = (qs.get("blogId") or [""])[0].strip()
        if blog_id:
            return blog_id
    return ""


def _fetch_naver_blog_rss(blog_id: str) -> List[BlogPostSummary]:
    rss_url = f"https://rss.blog.naver.com/{blog_id}.xml"
    payload = _fetch_text(rss_url)
    if not payload:
        return []
    try:
        root = ET.fromstring(payload)
    except ET.ParseError:
        return []
    items: List[BlogPostSummary] = []
    channel = root.find("channel")
    if channel is None:
        return items
    for item in channel.findall("item"):
        title = _clean_text(item.findtext("title", default="").strip())
        link = _clean_text(item.findtext("link", default="").strip())
        description = _clean_text(item.findtext("description", default="").strip())
        if not link:
            continue
        items.append(
            BlogPostSummary(
                title=title or "(제목 없음)",
                url=_normalize_naver_mobile_post_url(link, blog_id),
                summary=_trim(description),
            )
        )
    return items


def _normalize_naver_mobile_post_url(link: str, blog_id: str) -> str:
    parsed = urllib.parse.urlparse(link)
    if parsed.netloc not in {"blog.naver.com", "m.blog.naver.com"}:
        return link
    if parsed.netloc == "m.blog.naver.com":
        return link
    path_parts = [part for part in parsed.path.split("/") if part]
    log_no: Optional[str] = None
    if len(path_parts) >= 2 and path_parts[0] == blog_id:
        log_no = path_parts[1]
    if not log_no:
        query = urllib.parse.parse_qs(parsed.query)
        log_no = (query.get("logNo") or [""])[0].strip() or None
    if not log_no:
        return link
    return f"https://m.blog.naver.com/PostView.naver?blogId={blog_id}&logNo={log_no}"


def _fetch_text(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.read().decode("utf-8", "ignore")
    except (urllib.error.URLError, TimeoutError, ValueError):
        return ""


def _clean_text(value: str) -> str:
    text = html.unescape(value)
    text = text.replace("<br>", "\n").replace("<br/>", "\n").replace("<br />", "\n")
    text = re.sub(r"<img[^>]*>", " ", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = text.replace("\xa0", " ")
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _trim(value: str) -> str:
    if len(value) <= DESCRIPTION_LIMIT:
        return value
    return value[: DESCRIPTION_LIMIT - 1].rstrip() + "…"
