#!/usr/bin/env python3
"""
Lightweight URL & PDF fetcher for DAAD programme evaluation workers.
Extracts clean main-body text (stripping nav/footer/scripts), relevant links,
DAAD detail metadata, and in-memory PDF text (using pypdf with smart filtering
for large Prüfungsordnung/Zulassungsordnung PDFs).

Usage:
  python3 /root/AGY/fetch_clean.py <url> [<url2> ...] [--links] [--max-chars 14000]
"""

import argparse
import hashlib
import html as html_lib
from html.parser import HTMLParser
import io
import re
from urllib.parse import urljoin
import requests

try:
    from pypdf import PdfReader
except ImportError:
    PdfReader = None

HEADERS = {
    "User-Agent": "Mozilla/5.0",
}

SKIP_TAGS = {"script", "style", "noscript", "svg", "nav", "footer", "aside", "iframe"}
BLOCK_TAGS = {"p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "dt", "dd", "br", "section", "article"}
LINK_KEYWORDS = (
    "admiss", "require", "apply", "applic", "deadlin", "tuition", "fee", "beitrag",
    "cost", "language", "english", "toefl", "ielts", "gre", "exam", "regulat",
    "ordnung", "satzung", "zulassung", "mpo", "spo", "faq", "master", "robot",
    "mechatron", "curricul", "modul", "pdf", "studien", "bewerb", "fristen",
)
PDF_KEY_TERMS = (
    "zugang", "zulassung", "voraussetzung", "admiss", "require", "ects", "credit",
    "note", "grade", "gpa", "2,5", "2.5", "2,0", "2.0", "auflage", "condition",
    "gre", "gmat", "toefl", "ielts", "english", "englisch", "deutsch", "german",
    "a1", "a2", "b2", "c1", "frist", "deadlin", "gebühr", "fee", "tuition",
    "interview", "gespräch", "eignung", "aptitude", "informatik", "computer science",
    "mathematik", "math", "auslauf", "eingestellt", "discontin",
)


class CleanHTMLParser(HTMLParser):
    def __init__(self, base_url):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.skip_depth = 0
        self.chunks = []
        self.links = []
        self._cur_href = None
        self._cur_link_text = []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in SKIP_TAGS:
            self.skip_depth += 1
            return
        if self.skip_depth > 0:
            return
        if tag in BLOCK_TAGS:
            self.chunks.append("\n")
        if tag == "a":
            attr_dict = dict(attrs)
            href = attr_dict.get("href")
            if href and not href.startswith(("#", "javascript:", "mailto:", "tel:")):
                self._cur_href = urljoin(self.base_url, href.strip())
                self._cur_link_text = []

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in SKIP_TAGS:
            if self.skip_depth > 0:
                self.skip_depth -= 1
            return
        if self.skip_depth > 0:
            return
        if tag in BLOCK_TAGS:
            self.chunks.append("\n")
        if tag == "a" and self._cur_href:
            label = re.sub(r"\s+", " ", "".join(self._cur_link_text)).strip()
            self.links.append((label, self._cur_href))
            self._cur_href = None
            self._cur_link_text = []

    def handle_data(self, data):
        if self.skip_depth > 0:
            return
        self.chunks.append(data)
        if self._cur_href is not None:
            self._cur_link_text.append(data)


def parse_daad_summary(raw_html):
    """Extract key structured fields from a DAAD HSK detail page."""
    out = {}
    adm = re.search(
        r"Admission semester\s*</h3>\s*<p[^>]*>(.*?)</p>",
        raw_html,
        re.DOTALL | re.IGNORECASE,
    )
    if adm:
        out["admissionTerm"] = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", adm.group(1))).strip()

    web = re.search(
        r'<a[^>]+href="([^"]+)"[^>]*>(?:(?!</a>).)*?>\s*Website\s*<',
        raw_html,
        re.DOTALL | re.IGNORECASE,
    )
    if web:
        out["officialUrl"] = html_lib.unescape(web.group(1).strip())

    fee_sec = re.search(
        r'id="hsk-detail-fees"(.*?)(?=<[a-z]+\b[^>]*id="hsk-detail-|<footer|</main)',
        raw_html,
        re.DOTALL | re.IGNORECASE,
    )
    if fee_sec:
        txt = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", fee_sec.group(1))).strip()
        txt = re.sub(r"<[^>]*$", "", txt).strip()
        txt = re.sub(r"^[^>]*>\s*Tuition fees\s*Tuition fees\s*", "", txt, flags=re.IGNORECASE).strip()
        out["tuitionFees"] = txt[:240]

    return out


def extract_pdf_text(content_bytes, url, max_chars=14000, pdf_query=None):
    """Extract clean PDF text in-memory; for large PDFs, filter to relevant pages."""
    if PdfReader is not None:
        try:
            reader = PdfReader(io.BytesIO(content_bytes))
            pages = []
            for idx, page in enumerate(reader.pages, start=1):
                txt = (page.extract_text() or "").strip()
                if txt:
                    txt = re.sub(r"[ \t]+", " ", txt)
                    txt = re.sub(r"\n{3,}", "\n\n", txt)
                    pages.append((idx, txt))
            if pages:
                full = "\n\n".join(f"[Page {idx}]\n{txt}" for idx, txt in pages)
                if len(full) <= max_chars and not pdf_query:
                    print(f"PDF_EXTRACTED ({len(reader.pages)} pages, full text):")
                    print(full)
                    return

                terms = tuple(q.strip().lower() for q in pdf_query.split(",") if q.strip()) if pdf_query else PDF_KEY_TERMS
                scored = []
                for idx, txt in pages:
                    low = txt.lower()
                    hits = sum(1 for t in terms if t in low)
                    if idx <= 3 or hits > 0:
                        scored.append((hits + (2 if idx <= 2 else 0), idx, txt))
                scored.sort(key=lambda x: (-x[0], x[1]))

                selected = []
                skipped_pages = []
                used = 0
                pdf_cap = max(max_chars, 28000)
                for _, idx, txt in scored:
                    block = f"[Page {idx}]\n{txt}"
                    if used + len(block) > pdf_cap and selected:
                        skipped_pages.append(idx)
                        continue
                    selected.append((idx, block))
                    used += len(block) + 2
                selected.sort(key=lambda x: x[0])
                omitted = sorted(set(idx for idx, _ in pages) - set(idx for idx, _ in selected))
                note = f"; OMITTED_PAGES={omitted} (re-run with --pdf-query if needed)" if omitted else ""
                print(f"PDF_EXTRACTED ({len(reader.pages)} pages; showing {len(selected)} key pages{note}):")
                print("\n\n".join(b for _, b in selected))
                return
        except Exception as exc:
            print(f"PDF_TEXT_EXTRACT_WARN: {exc}")

    # Fallback: save to /tmp only when text extraction yielded nothing (e.g. scanned PDF)
    h = hashlib.sha256(url.encode("utf-8")).hexdigest()[:10]
    path = f"/tmp/fc_{h}.pdf"
    with open(path, "wb") as f:
        f.write(content_bytes)
    print(f"PDF_SAVED: {path} ({len(content_bytes)} bytes) -> read with read_file and rm -f after reading.")


def score_link(label, href):
    combined = f"{label} {href}".lower()
    score = sum(1 for kw in LINK_KEYWORDS if kw in combined)
    if href.lower().endswith(".pdf"):
        score += 2
    return score


def fetch_one(url, show_links=False, max_chars=14000, pdf_query=None):
    print(f"=== URL: {url} ===")
    try:
        resp = requests.get(url, headers=HEADERS, timeout=14, allow_redirects=True)
    except Exception as exc:
        print(f"ERROR: {exc}\n")
        return

    print(f"FINAL_URL: {resp.url} | STATUS: {resp.status_code}")
    if resp.status_code >= 400:
        print(f"HTTP_ERROR: {resp.status_code}\n")
        return

    ctype = (resp.headers.get("Content-Type") or "").lower()
    if "application/pdf" in ctype or (resp.url.lower().split("?")[0].endswith(".pdf") and resp.content[:4] == b"%PDF"):
        extract_pdf_text(resp.content, resp.url, max_chars=max_chars, pdf_query=pdf_query)
        print()
        return

    raw_html = resp.text
    if "daad.de/" in resp.url and "hsk-detail-" in raw_html:
        daad_meta = parse_daad_summary(raw_html)
        if daad_meta:
            print("DAAD_PARSED:", daad_meta)

    parser = CleanHTMLParser(resp.url)
    parser.feed(raw_html)

    raw_text = "".join(parser.chunks)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in raw_text.splitlines()]
    clean_text = "\n".join(ln for ln in lines if ln)
    if len(clean_text) > max_chars:
        clean_text = clean_text[:max_chars] + f"\n... [TRUNCATED {len(clean_text) - max_chars} chars]"
    print(clean_text)

    if show_links and parser.links:
        seen = set()
        ranked = []
        for label, href in parser.links:
            if href in seen:
                continue
            seen.add(href)
            sc = score_link(label, href)
            if sc > 0:
                ranked.append((sc, label[:80], href))
        ranked.sort(key=lambda x: x[0], reverse=True)
        if ranked:
            print("\nRELEVANT_LINKS:")
            for _, label, href in ranked[:25]:
                print(f"  - [{label or 'link'}] {href}")
    print()


def main():
    p = argparse.ArgumentParser(description="Clean web/PDF fetcher for DAAD evaluation workers")
    p.add_argument("urls", nargs="+", help="One or more URLs to fetch")
    p.add_argument("--links", action="store_true", help="Print ranked relevant links from HTML pages")
    p.add_argument("--max-chars", type=int, default=14000, help="Max clean text characters per URL")
    p.add_argument("--pdf-query", default=None, help="Comma-separated search terms for filtering large PDFs")
    args = p.parse_args()

    per_url_cap = max(4000, args.max_chars // max(1, len(args.urls)))
    for u in args.urls:
        fetch_one(u, show_links=args.links, max_chars=per_url_cap, pdf_query=args.pdf_query)


if __name__ == "__main__":
    main()
