#!/usr/bin/env python3
"""arxiv-paper-digest: a daily arXiv digest with TF-IDF ranking and an
optional full-text paper archive.

What it does
------------
1. Fetches the latest papers from the arXiv API for the categories you
   choose (default: cs.AR, cs.AI, eess.SP).
2. Ranks them by TF-IDF "centrality" (how strongly each abstract relates
   to the rest of the day's batch), extracts keywords and related papers,
   and writes a Markdown digest plus a JSON dump of the full ranking.
3. Optionally downloads the top-N PDFs, extracts full text with
   ``pdftotext`` (poppler, if installed), builds an inverted index,
   bigram statistics and full-text TF-IDF related-paper links, then
   packs everything into a sha256-verified ``.tar.xz`` archive.

Pure standard library. No API key needed. Designed to run from cron.

Examples
--------
    # Digest only, default categories, into ./paper-digest/
    python3 arxiv_digest.py

    # Custom categories, also archive the top 30 PDFs
    python3 arxiv_digest.py --categories cs.LG,cs.CL --download-pdfs 30

    # Small test run
    python3 arxiv_digest.py --categories cs.AR --max-results 5 --top 5

Please respect the arXiv API terms of use: keep the request delay
(``--delay``, default 10 s between category queries) and identify
yourself with ``--user-agent`` / the ``ARXIV_DIGEST_USER_AGENT``
environment variable if you run this regularly.
"""

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

NS = {"a": "http://www.w3.org/2005/Atom"}
STOP = set(
    "the a an and or of to in for with on by is are we our this that from "
    "as at be can using use used based via model models learning network "
    "networks data paper method approach results show proposed".split()
)
DEFAULT_CATEGORIES = "cs.AR,cs.AI,eess.SP"
# arXiv category names: an archive, optionally with a subject class
# (cs.AR, eess.SP, hep-th, cond-mat.mes-hall, physics.acc-ph).
# Anything else is rejected before it reaches the API query, where
# spaces/operators would silently broaden the search
# (e.g. "cs.AR OR cat:cs.AI" fetched a different digest than asked).
CATEGORY_RE = re.compile(r"^[A-Za-z][A-Za-z-]*(\.[A-Za-z][A-Za-z-]*)?$")
# Canonical arXiv ids: new style YYMM.NNNNN, old style
# archive[.XX]/YYMMNNN (hep-th/9901001, math.GT/0309136).  Feed
# entries whose id matches neither are not papers this tool can
# deduplicate or download -- a malformed/hostile id such as
# "../../etc/passwd" would otherwise flow into the PDF URL path
# and the archive file name.
ARXIV_ID_RE = re.compile(
    r"^(\d{4}\.\d{4,5}|[a-z][a-z-]*(\.[A-Z]{2})?/\d{7})$")
# Upper bound on one Atom response body.  The PDF path already caps
# its reads; the feed path must too, or one oversized/endless
# response exhausts memory on the small cron host before parsing.
MAX_FEED_BYTES = 32 * 1024 * 1024


DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _check_date_stamp(date):
    """Reject anything but a real YYYY-MM-DD stamp.

    The stamp becomes a file name (``<date>.md``, ``papers-<date>/``);
    the CLI validates it, but library callers could pass a traversal
    shape such as ``../../x`` and write outside the output/archive
    directory.  Same defense-in-depth as the canonical-id check.
    """
    if not isinstance(date, str) or not DATE_RE.match(date):
        raise ValueError("date must be YYYY-MM-DD, got %r" % (date,))
    try:
        datetime.strptime(date, "%Y-%m-%d")
    except ValueError:
        raise ValueError("date must be a real calendar date, got %r"
                         % (date,))
    return date


def parse_categories(raw):
    """Split a comma list, trimming blanks and dropping duplicates.

    Order is preserved; a repeated category would otherwise be fetched
    twice (wasting the courtesy delay) only to be deduplicated later.
    """
    seen, out = set(), []
    for cat in raw.split(","):
        cat = cat.strip()
        if cat and cat not in seen:
            seen.add(cat)
            out.append(cat)
    return out


def log(msg):
    print(f"{datetime.now(timezone.utc).isoformat()} {msg}", flush=True)


# --------------------------------------------------------------------------
# Fetching
# --------------------------------------------------------------------------

def normalize_arxiv_id(raw):
    """Canonical arXiv id from an Atom ``<id>`` URL or bare id.

    Strips the ``.../abs/`` prefix and any version suffix, so
    ``http://arxiv.org/abs/2601.00001v2`` -> ``2601.00001`` and the
    old-style ``http://arxiv.org/abs/hep-th/9901001v1`` ->
    ``hep-th/9901001`` (the archive prefix is part of the id; taking
    only the last path segment would lose it and break PDF URLs).
    Version stripping also makes v1/v2 of one paper deduplicate.
    ``/pdf/<id>v2.pdf`` URLs (as copied from a browser) work too.
    """
    ident = raw.strip()
    if "/abs/" in ident:
        ident = ident.split("/abs/", 1)[1]
    if "/pdf/" in ident:
        ident = ident.split("/pdf/", 1)[1]
    ident = ident.split("?", 1)[0].split("#", 1)[0].strip().rstrip("/")
    if ident.lower().endswith(".pdf"):
        ident = ident[:-4]
    return re.sub(r"(?<=\d)v\d+$", "", ident)


def parse_atom_feed(xml_bytes, category):
    """Parse one arXiv API Atom response into paper dicts (pure)."""
    root = ET.fromstring(xml_bytes)
    papers = []
    for entry in root.findall("a:entry", NS):
        paper_id = normalize_arxiv_id(entry.findtext("a:id", "", NS) or "")
        if not ARXIV_ID_RE.match(paper_id):
            # An id-less or malformed-id entry cannot be deduplicated
            # or downloaded; keeping it would merge id-less entries
            # into one ghost paper, and a traversal-shaped id would
            # flow into the PDF URL path and archive file name.
            continue
        papers.append({
            "id": paper_id,
            "cat": category,
            "cats": [category],
            "title": " ".join(
                (entry.findtext("a:title", "", NS) or "").split()),
            "summary": " ".join(
                (entry.findtext("a:summary", "", NS) or "").split()),
            "authors": [
                name for name in (
                    " ".join((a.findtext("a:name", "", NS) or "").split())
                    for a in entry.findall("a:author", NS))
                if name
            ][:5],
        })
    return papers


def dedupe_papers(papers):
    """Drop duplicates by canonical id, merging category lists.

    The same paper is often cross-listed in several queried
    categories (or fetched as different versions); keep the first
    copy, remember every category it appeared in, and show them all
    in ``cat`` so the digest does not hide the cross-listing.
    """
    seen, unique = {}, []
    for paper in papers:
        key = normalize_arxiv_id(paper["id"])
        paper["id"] = key
        if key not in seen:
            seen[key] = paper
            paper.setdefault("cats", [paper["cat"]])
            unique.append(paper)
        else:
            kept = seen[key]
            for cat in paper.get("cats", [paper["cat"]]):
                if cat not in kept["cats"]:
                    kept["cats"].append(cat)
            kept["cat"] = ", ".join(kept["cats"])
    return unique


def fetch_arxiv(category, max_results, user_agent, timeout=60):
    """Fetch the latest papers in one arXiv category via the public API."""
    if not CATEGORY_RE.match(category or ""):
        raise ValueError("invalid arXiv category %r" % (category,))
    if max_results < 1:
        raise ValueError("max_results must be >= 1, got %r" % (max_results,))
    query = urllib.parse.urlencode({
        "search_query": f"cat:{category}",
        "start": 0,
        "max_results": max_results,
        "sortBy": "submittedDate",
        "sortOrder": "descending",
    })
    req = urllib.request.Request(
        f"https://export.arxiv.org/api/query?{query}",
        headers={"User-Agent": user_agent},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = read_capped(resp, MAX_FEED_BYTES)
    if body is None:
        raise ValueError(
            "arXiv feed for %s exceeds %dMB cap, refusing to parse"
            % (category, MAX_FEED_BYTES // (1024 * 1024)))
    return parse_atom_feed(body, category)


# --------------------------------------------------------------------------
# TF-IDF ranking
# --------------------------------------------------------------------------

def tokens(text):
    return [w for w in re.findall(r"[a-z][a-z0-9\-]{2,}", text.lower())
            if w not in STOP]


def tfidf_vectors(docs):
    """docs: list[Counter] -> list of L2-normalized TF-IDF dicts."""
    df = Counter()
    for doc in docs:
        for word in doc:
            df[word] += 1
    n = len(docs)
    vecs = []
    for doc in docs:
        vec = {w: (1 + math.log(c)) * math.log((n + 1) / (df[w] + 1))
               for w, c in doc.items()}
        norm = math.sqrt(sum(x * x for x in vec.values())) or 1.0
        vecs.append({w: x / norm for w, x in vec.items()})
    return vecs


def cosine(a, b):
    if len(a) > len(b):
        a, b = b, a
    return sum(x * b.get(w, 0.0) for w, x in a.items())


def rank_papers(papers, similarity_threshold=0.25):
    """Score papers by centrality within the batch; add keywords/related."""
    if not math.isfinite(similarity_threshold) or \
            not 0.0 <= similarity_threshold <= 1.0:
        # NaN makes every sim > threshold comparison False, silently
        # dropping all related links; a negative threshold links
        # every pair.  Cosine similarity lives in [0, 1] here.
        raise ValueError(
            "similarity_threshold must be finite and in [0, 1], got %r"
            % (similarity_threshold,))
    docs = [Counter(tokens(p["title"] + " " + p["summary"])) for p in papers]
    vecs = tfidf_vectors(docs)
    scores = [0.0] * len(papers)
    related = [[] for _ in papers]
    for i in range(len(papers)):
        for j in range(i + 1, len(papers)):
            sim = cosine(vecs[i], vecs[j])
            if sim > similarity_threshold:
                related[i].append((sim, j))
                related[j].append((sim, i))
                scores[i] += sim
                scores[j] += sim
    for i, paper in enumerate(papers):
        top_kw = sorted(vecs[i].items(), key=lambda kv: -kv[1])[:6]
        paper["keywords"] = [w for w, _ in top_kw]
        paper["score"] = round(scores[i], 3)
        paper["related"] = [papers[j]["id"]
                            for _, j in sorted(related[i], reverse=True)[:3]]
    return sorted(papers, key=lambda p: -p["score"])


# --------------------------------------------------------------------------
# Digest output
# --------------------------------------------------------------------------

def truncate(text, limit=400):
    """Collapse whitespace; add an ellipsis only when actually cut."""
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
        # A negative limit slices from the end (flat[:-1]) and
        # still appends an ellipsis, corrupting the abstract.
        raise ValueError("limit must be an integer >= 0, got %r" % (limit,))
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[:limit].rstrip() + "..."


def write_digest(ranked, output_dir, date, top, categories):
    _check_date_stamp(date)
    if isinstance(top, bool) or not isinstance(top, int) or top < 0:
        # ranked[:-1] would silently show almost every paper.
        raise ValueError("top must be an integer >= 0, got %r" % (top,))
    output_dir.mkdir(parents=True, exist_ok=True)
    md_path = output_dir / f"{date}.md"
    with open(md_path, "w", encoding="utf-8") as f:
        noun = "category" if len(categories) == 1 else "categories"
        f.write(f"# arXiv Paper Digest {date}\n\n"
                f"{len(ranked)} papers from {len(categories)} {noun} "
                f"({', '.join(categories)}), ranked by topic centrality. "
                f"Showing top {min(top, len(ranked))}.\n\n")
        for p in ranked[:top]:
            f.write(f"## [{p['id']}] {p['title']}\n"
                    f"- Category {p['cat']} · Keywords "
                    f"{', '.join(p['keywords'])}\n"
                    f"- Authors {', '.join(p['authors'])}\n"
                    f"- Abstract {truncate(p['summary'])}\n"
                    f"- Related {', '.join(p['related']) or 'none'}\n\n")
    json_path = output_dir / f"{date}.json"
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(ranked, f, ensure_ascii=False)
    return md_path, json_path


# --------------------------------------------------------------------------
# Optional PDF archive + full-text index
# --------------------------------------------------------------------------

def read_capped(stream, max_bytes, chunk_size=1 << 16):
    """Read a response body, returning None once it exceeds max_bytes.

    The size limit must bound memory, not just decide afterwards
    whether to keep the file: reading the whole body first would let
    one oversized (or endless) response exhaust RAM on the small
    cron host this tool targets, before --max-pdf-mb ever applies.
    Stops pulling from the stream as soon as the cap is crossed.
    """
    chunks, total = [], 0
    while True:
        chunk = stream.read(chunk_size)
        if not chunk:
            return b"".join(chunks)
        total += len(chunk)
        if total > max_bytes:
            return None
        chunks.append(chunk)


def download_pdfs(ranked, work_dir, count, user_agent, max_pdf_mb, delay):
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        # ranked[:-1] would silently download almost everything; a
        # float count crashes the slice deep in the run.
        raise ValueError("count must be an integer >= 0, got %r" % (count,))
    if isinstance(max_pdf_mb, bool) \
            or not isinstance(max_pdf_mb, (int, float)) \
            or not math.isfinite(max_pdf_mb) or max_pdf_mb <= 0:
        # A non-positive/NaN cap makes read_capped refuse every PDF
        # (or compare False against NaN) with no hint why.
        raise ValueError(
            "max_pdf_mb must be finite and > 0, got %r" % (max_pdf_mb,))
    if isinstance(delay, bool) or not isinstance(delay, (int, float)) \
            or not math.isfinite(delay) or delay < 0:
        # NaN/inf delay crashes or hangs time.sleep() after the first
        # download, mid-archive, instead of failing before any fetch.
        raise ValueError("delay must be finite and >= 0, got %r" % (delay,))
    index = []
    for paper in ranked[:count]:
        # Use the canonical id everywhere below, not just for the
        # validity check: a caller may hand in a browser URL or a
        # versioned id ("https://arxiv.org/abs/2601.00001v2"), and
        # building the PDF URL / file name from that raw string
        # fetched a nonsense URL and wrote a colon-laden file name
        # that build_fulltext_index would never look for.
        paper_id = normalize_arxiv_id(paper["id"])
        if not ARXIV_ID_RE.match(paper_id):
            # Defense in depth: never build a URL/file path from an
            # id that is not canonical arXiv shape, whatever the
            # caller put in the ranking.
            log(f"pdf {paper['id']!r}: skipped, not a canonical arXiv id")
            continue
        url = f"https://arxiv.org/pdf/{paper_id}"
        dest = work_dir / (paper_id.replace("/", "_") + ".pdf")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": user_agent})
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = read_capped(resp, max_pdf_mb * 1024 * 1024)
            if data is None:
                log(f"pdf {paper_id}: skipped, exceeds "
                    f"{max_pdf_mb}MB limit (download aborted at cap)")
                continue
            if b"%PDF-" not in data[:1024]:
                # A 200 response is not always a PDF (HTML notice /
                # interstitial pages happen); archiving one as .pdf
                # would poison the full-text index with a fake paper.
                log(f"pdf {paper_id}: skipped, response is not a PDF")
                continue
            dest.write_bytes(data)
            index.append({
                "id": paper_id,
                "title": paper["title"],
                "bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            })
            log(f"pdf {paper_id}: {len(data)//1024}KB")
        except Exception as ex:  # keep going; one bad PDF must not kill the run
            log(f"pdf {paper_id} FAILED: {ex}")
        if delay:
            time.sleep(delay)
    return index


def build_fulltext_index(index, work_dir):
    """Extract text (needs pdftotext), build inverted index + related links."""
    if shutil.which("pdftotext") is None:
        log("pdftotext not found (install poppler-utils); "
            "skipping full-text index")
        return
    inverted = {}
    doc_words = []
    bigram_df = Counter()
    for item in index:
        pdf = work_dir / (item["id"].replace("/", "_") + ".pdf")
        txt = pdf.with_suffix(".txt")
        result = subprocess.run(
            ["pdftotext", "-layout", str(pdf), str(txt)],
            capture_output=True)
        words = Counter()
        if result.returncode == 0 and txt.exists():
            toks = tokens(txt.read_text(errors="ignore"))
            words = Counter(toks)
            item["words"] = sum(words.values())
            for word, count in words.items():
                if count >= 3:
                    inverted.setdefault(word, []).append([item["id"], count])
            bigrams = Counter(zip(toks, toks[1:]))
            item["top_bigrams"] = [" ".join(b) for b, c in
                                   bigrams.most_common(50) if c >= 3]
            for bigram, count in bigrams.items():
                if count >= 3:
                    bigram_df[" ".join(bigram)] += 1
        doc_words.append(words)

    (work_dir / "inverted-index.json").write_text(json.dumps(inverted))
    (work_dir / "bigram-index.json").write_text(
        json.dumps(dict(bigram_df.most_common(20000))))
    log(f"full-text index: {len(inverted)} terms, {len(bigram_df)} bigrams "
        f"from {len(index)} PDFs")

    # Full-text TF-IDF (terms in >=2 docs, top 1000/doc) -> related papers.
    df = Counter()
    for words in doc_words:
        for word in words:
            df[word] += 1
    n = len(doc_words) or 1
    vecs = []
    for words in doc_words:
        vec = {w: (1 + math.log(c)) * math.log((n + 1) / (df[w] + 1))
               for w, c in words.items() if df[w] >= 2}
        vec = dict(sorted(vec.items(), key=lambda kv: -kv[1])[:1000])
        norm = math.sqrt(sum(x * x for x in vec.values())) or 1.0
        vecs.append({w: x / norm for w, x in vec.items()})
    related = {}
    for i, item in enumerate(index):
        sims = [(round(cosine(vecs[i], vecs[j]), 4), index[j]["id"])
                for j in range(len(index)) if j != i]
        related[item["id"]] = [pid for sim, pid in
                               sorted(sims, reverse=True)[:10] if sim > 0.1]
    (work_dir / "fulltext-related.json").write_text(json.dumps(related))
    log(f"full-text related: {len(related)} papers linked")


def archive_papers(ranked, archive_dir, date, count, user_agent,
                   max_pdf_mb, pdf_delay, keep_days):
    _check_date_stamp(date)
    if isinstance(keep_days, bool) or not isinstance(keep_days, int) \
            or keep_days < 0:
        raise ValueError(
            "keep_days must be an integer >= 0, got %r" % (keep_days,))
    archive_dir.mkdir(parents=True, exist_ok=True)
    work_dir = archive_dir / f"papers-{date}"
    work_dir.mkdir(parents=True, exist_ok=True)
    index = download_pdfs(ranked, work_dir, count, user_agent,
                          max_pdf_mb, pdf_delay)
    if not index:
        log("archive: no PDFs downloaded, skipping")
        shutil.rmtree(work_dir, ignore_errors=True)
        return None
    build_fulltext_index(index, work_dir)
    (work_dir / "index.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=1))

    archive_path = archive_dir / f"papers-{date}.tar.xz"
    with tarfile.open(archive_path, "w:xz") as tar:
        tar.add(work_dir, arcname=work_dir.name)
    shutil.rmtree(work_dir)

    digest = hashlib.sha256()
    with open(archive_path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    Path(str(archive_path) + ".sha256").write_text(
        f"{digest.hexdigest()}  {archive_path.name}\n")
    # Integrity check: the archive must list cleanly.
    with tarfile.open(archive_path, "r:xz") as tar:
        members = len(tar.getmembers())
    log(f"paper archive: {len(index)} PDFs, {members} entries -> "
        f"{archive_path} ({archive_path.stat().st_size//1024//1024}MB), "
        f"sha256 written, xz verified")

    if keep_days > 0:
        cutoff = time.time() - keep_days * 86400
        for old in archive_dir.glob("papers-*.tar.xz*"):
            if old.stat().st_mtime < cutoff:
                old.unlink()
                log(f"rotated out {old.name}")
    return archive_path


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Daily arXiv digest: TF-IDF-ranked Markdown brief, "
                    "with an optional full-text PDF archive.")
    parser.add_argument(
        "--categories",
        default=os.environ.get("ARXIV_DIGEST_CATEGORIES", DEFAULT_CATEGORIES),
        help="comma-separated arXiv categories "
             f"(default: {DEFAULT_CATEGORIES}; env: ARXIV_DIGEST_CATEGORIES)")
    parser.add_argument("--max-results", type=int, default=150,
                        help="papers fetched per category (default: 150)")
    parser.add_argument("--top", type=int, default=40,
                        help="papers listed in the Markdown digest "
                             "(default: 40)")
    parser.add_argument("--output-dir", type=Path,
                        default=Path(os.environ.get(
                            "ARXIV_DIGEST_OUTPUT_DIR", "paper-digest")),
                        help="digest output directory (default: ./paper-digest)")
    parser.add_argument("--archive-dir", type=Path,
                        default=Path(os.environ.get(
                            "ARXIV_DIGEST_ARCHIVE_DIR", "paper-archive")),
                        help="PDF archive directory (default: ./paper-archive)")
    parser.add_argument("--download-pdfs", type=int, default=0, metavar="N",
                        help="also download and archive the top N PDFs with "
                             "a full-text index (default: 0 = digest only)")
    parser.add_argument("--max-pdf-mb", type=int, default=20,
                        help="skip PDFs larger than this (default: 20)")
    parser.add_argument("--delay", type=float, default=10,
                        help="seconds between category API queries; arXiv "
                             "asks for courtesy delays (default: 10)")
    parser.add_argument("--pdf-delay", type=float, default=2,
                        help="seconds between PDF downloads (default: 2)")
    parser.add_argument("--keep-days", type=int, default=7,
                        help="delete paper archives older than N days; "
                             "0 keeps everything (default: 7)")
    parser.add_argument("--date", default=None, metavar="YYYY-MM-DD",
                        help="date stamp for output files "
                             "(default: today, UTC)")
    parser.add_argument(
        "--user-agent",
        default=os.environ.get(
            "ARXIV_DIGEST_USER_AGENT",
            "arxiv-paper-digest/1.0 (personal research)"),
        help="User-Agent sent to arXiv; put your own contact/project here "
             "if you run this regularly")
    args = parser.parse_args(argv)
    # Fail fast on nonsense values instead of silently fetching nothing
    # (or hammering arXiv) from an unattended cron run.
    categories = parse_categories(args.categories)
    if not categories:
        parser.error("--categories must name at least one category")
    invalid = [c for c in categories if not CATEGORY_RE.match(c)]
    if invalid:
        parser.error("--categories: invalid arXiv category %s "
                     "(expected forms like cs.AR, eess.SP, hep-th)"
                     % ", ".join(repr(c) for c in invalid))
    if args.max_results < 1:
        parser.error("--max-results must be >= 1")
    if args.top < 1:
        parser.error("--top must be >= 1")
    if args.download_pdfs < 0:
        parser.error("--download-pdfs must be >= 0")
    if args.max_pdf_mb < 1:
        parser.error("--max-pdf-mb must be >= 1")
    # NaN slips past a plain "< 0" check and would crash time.sleep()
    # mid-run; infinity would hang an unattended cron job forever.
    if not (math.isfinite(args.delay) and math.isfinite(args.pdf_delay)) \
            or args.delay < 0 or args.pdf_delay < 0:
        parser.error("--delay/--pdf-delay must be finite and >= 0")
    if args.keep_days < 0:
        parser.error("--keep-days must be >= 0")
    if args.date is not None:
        try:
            datetime.strptime(args.date, "%Y-%m-%d")
        except ValueError:
            parser.error("--date must be a valid YYYY-MM-DD date")
    return args


def main(argv=None):
    args = parse_args(argv)
    date = args.date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    categories = parse_categories(args.categories)
    start = time.time()
    log("=== arxiv-paper-digest start ===")

    papers = []
    for i, category in enumerate(categories):
        try:
            got = fetch_arxiv(category, args.max_results, args.user_agent)
            papers += got
            log(f"arxiv {category}: {len(got)} papers")
        except Exception as ex:
            log(f"arxiv {category} FAILED: {ex}")
        if i < len(categories) - 1 and args.delay:
            time.sleep(args.delay)

    unique = dedupe_papers(papers)
    if len(unique) < len(papers):
        log(f"digest: removed {len(papers) - len(unique)} duplicate "
            f"papers (cross-listed or new versions)")
    if not unique:
        log("digest: no papers fetched, nothing to do")
        return 1

    ranked = rank_papers(unique)
    md_path, json_path = write_digest(ranked, args.output_dir, date,
                                      args.top, categories)
    log(f"digest: {len(ranked)} papers -> {md_path} (+ {json_path.name})")

    if args.download_pdfs > 0:
        archive_papers(ranked, args.archive_dir, date, args.download_pdfs,
                       args.user_agent, args.max_pdf_mb, args.pdf_delay,
                       args.keep_days)

    log(f"=== arxiv-paper-digest done in {time.time()-start:.0f}s ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
