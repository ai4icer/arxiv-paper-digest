# arxiv-paper-digest

English | [简体中文](README.zh-CN.md)

**Project homepage:** https://ai4icer.github.io/arxiv-paper-digest/

A small, dependency-free tool that turns the daily arXiv firehose into a
ranked reading list — and, optionally, a searchable full-text archive of
the papers that matter.

Every run it:

1. Fetches the latest papers from the [arXiv API](https://info.arxiv.org/help/api/index.html)
   for the categories you choose.
2. Ranks them by **TF-IDF centrality** — how strongly each abstract
   relates to the rest of the day's batch — extracts keywords and
   related papers, and writes a Markdown digest (`YYYY-MM-DD.md`, top 40
   by default) plus a JSON dump of the full ranking.
3. Optionally downloads the top-N PDFs, extracts full text with
   `pdftotext`, and builds an **inverted index**, **bigram statistics**
   and **full-text TF-IDF related-paper links**, then packs everything
   into a sha256-verified `.tar.xz` archive with automatic rotation.

Cross-listed papers (and new versions of a paper already fetched)
are deduplicated by canonical arXiv id — including old-style ids such
as `hep-th/9901001` — and the digest shows every category a paper
appeared in.

Unattended-run hardening: category names are validated before they
reach the API query (a stray `cs.AR OR cat:cs.AI` is rejected, not
silently broadened), Atom responses are size-capped like PDF
downloads, feed entries without an id are skipped instead of merging
into one ghost paper, entries whose id is not canonical arXiv shape
(`YYMM.NNNNN` or `archive[.XX]/YYMMNNN`) are skipped so a malformed
id never reaches a PDF URL or archive file name, and a 200 response
that is not actually a PDF (HTML notice pages happen) is not
archived as one. Ranking inputs are validated too: a NaN similarity
threshold (which silently dropped every related-paper link), a
negative digest `top` and a negative abstract-truncation limit fail
fast instead of producing a quietly wrong digest.

Pure Python standard library. No API key. Built to run unattended from
cron on a small machine.

## Install

```bash
git clone https://github.com/ai4icer/arxiv-paper-digest.git
cd arxiv-paper-digest
python3 arxiv_digest.py --help
python3 -m unittest discover -s tests -v   # offline tests, no network
```

Requirements: Python 3.8+. For the optional full-text index, install
poppler (`pdftotext`): `sudo apt install poppler-utils` (Debian/Ubuntu)
or `brew install poppler` (macOS). Without it, PDF archiving still
works; only text extraction is skipped.

## Usage

```bash
# Digest only, default categories (cs.AR, cs.AI, eess.SP) -> ./paper-digest/
python3 arxiv_digest.py

# Your own categories, list top 20
python3 arxiv_digest.py --categories cs.LG,cs.CL,stat.ML --top 20

# Also archive the top 30 PDFs with a full-text index -> ./paper-archive/
python3 arxiv_digest.py --categories cs.AR,cs.AI --download-pdfs 30

# Small test run
python3 arxiv_digest.py --categories cs.AR --max-results 5 --top 5 --delay 0
```

### Options

| Flag | Default | Meaning |
|---|---|---|
| `--categories` | `cs.AR,cs.AI,eess.SP` | Comma-separated arXiv categories (duplicates are fetched once) |
| `--max-results` | `150` | Papers fetched per category |
| `--top` | `40` | Papers listed in the Markdown digest |
| `--output-dir` | `./paper-digest` | Where `YYYY-MM-DD.md/.json` go |
| `--archive-dir` | `./paper-archive` | Where `papers-YYYY-MM-DD.tar.xz` goes |
| `--download-pdfs N` | `0` | Archive top-N PDFs + full-text index (`0` = digest only) |
| `--max-pdf-mb` | `20` | Skip PDFs larger than this (download aborts at the cap, so the limit also bounds memory) |
| `--delay` | `10` | Seconds between category API queries |
| `--pdf-delay` | `2` | Seconds between PDF downloads |
| `--keep-days` | `7` | Delete paper archives older than N days (`0` = keep all) |
| `--date` | today (UTC) | Date stamp for output files |
| `--user-agent` | `arxiv-paper-digest/1.0 (personal research)` | User-Agent sent to arXiv |

Environment variables mirror the main settings:
`ARXIV_DIGEST_CATEGORIES`, `ARXIV_DIGEST_OUTPUT_DIR`,
`ARXIV_DIGEST_ARCHIVE_DIR`, `ARXIV_DIGEST_USER_AGENT`.

## Output

```
paper-digest/
  2026-12-14.md      # ranked digest: title, category, keywords,
                     # authors, abstract excerpt, related papers
  2026-12-14.json    # full ranking with scores, keywords, related ids
paper-archive/
  papers-2026-12-14.tar.xz          # PDFs + extracted text + indexes
  papers-2026-12-14.tar.xz.sha256   # checksum
```

Inside the archive: the PDFs, one `.txt` per paper, `index.json`
(id, title, size, sha256, word count, top bigrams),
`inverted-index.json` (term → papers), `bigram-index.json`, and
`fulltext-related.json` (paper → most similar papers by full text).

## How ranking works

Abstracts are tokenized, stop-words removed, and turned into
L2-normalized TF-IDF vectors. A paper's score is the sum of its cosine
similarities (above 0.25) to every other paper in the batch — papers
sitting at the center of the day's topics float to the top, one-off
outliers sink. Keywords are each paper's highest-weight TF-IDF terms;
"related" links are its nearest neighbors. It is a deliberately simple,
transparent heuristic: no embeddings, no LLM, nothing to configure.

## Run it daily with cron

```cron
# Every day at 03:00: digest + archive top 60 PDFs, log to a file
0 3 * * * cd /path/to/arxiv-paper-digest && /usr/bin/python3 arxiv_digest.py --categories cs.AR,cs.AI,cs.LG,eess.SP --download-pdfs 60 >> digest.log 2>&1
```

## Be nice to arXiv

This tool talks to the public arXiv API and `arxiv.org/pdf`. Keep the
default delays (arXiv rate-limits aggressive clients), don't crank
`--max-results`/`--download-pdfs` to bulk-mirror the archive, and set
`--user-agent` to something identifying your project if you run it
regularly. See the [arXiv API terms of use](https://info.arxiv.org/help/api/tou.html).

## License

MIT — see [LICENSE](LICENSE).

## Star History

[![Star History Chart](https://api.star-history.com/svg?repos=ai4icer/arxiv-paper-digest&type=Date)](https://star-history.com/#ai4icer/arxiv-paper-digest&Date)
