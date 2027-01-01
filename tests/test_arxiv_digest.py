#!/usr/bin/env python3
"""Offline tests for arxiv_digest: tokenizing, TF-IDF ranking, digest
output, and CLI validation. No network access.

Run from the repository root:
    python3 -m unittest discover -s tests -v
"""
import os
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                ".."))

import arxiv_digest as ad


def paper(pid, title, summary, cat="cs.AR"):
    return {"id": pid, "cat": cat, "title": title, "summary": summary,
            "authors": ["A. Author"]}


class TestTokens(unittest.TestCase):
    def test_stopwords_and_short_words_removed(self):
        toks = ad.tokens("The phase-locked loop uses a digital oscillator")
        self.assertIn("phase-locked", toks)
        self.assertIn("oscillator", toks)
        self.assertNotIn("the", toks)
        self.assertNotIn("a", toks)


ATOM = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>http://arxiv.org/abs/2601.00001v2</id>
    <title>A  New   Paper</title>
    <summary>Some   abstract text.</summary>
    <author><name>A. Author</name></author>
  </entry>
  <entry>
    <id>http://arxiv.org/abs/hep-th/9901001v1</id>
    <title>An Old-Style Paper</title>
    <summary>Legacy identifier.</summary>
    <author><name>B. Author</name></author>
  </entry>
</feed>"""


class TestIdsAndDedupe(unittest.TestCase):
    def test_normalize_arxiv_id(self):
        self.assertEqual(
            ad.normalize_arxiv_id("http://arxiv.org/abs/2601.00001v2"),
            "2601.00001")
        # Old-style ids keep their archive prefix.
        self.assertEqual(
            ad.normalize_arxiv_id("http://arxiv.org/abs/hep-th/9901001v1"),
            "hep-th/9901001")
        self.assertEqual(ad.normalize_arxiv_id("2601.00001"), "2601.00001")

    def test_parse_atom_feed(self):
        papers = ad.parse_atom_feed(ATOM, "cs.AR")
        self.assertEqual([p["id"] for p in papers],
                         ["2601.00001", "hep-th/9901001"])
        self.assertEqual(papers[0]["title"], "A New Paper")
        self.assertEqual(papers[0]["cats"], ["cs.AR"])

    def test_dedupe_merges_cross_listed_categories(self):
        papers = [
            dict(paper("2601.00001v1", "T", "s", cat="cs.AR"),
                 cats=["cs.AR"]),
            dict(paper("2601.00001v2", "T", "s", cat="cs.AI"),
                 cats=["cs.AI"]),
            dict(paper("2601.00002", "U", "s", cat="cs.AI"),
                 cats=["cs.AI"]),
        ]
        unique = ad.dedupe_papers(papers)
        self.assertEqual([p["id"] for p in unique],
                         ["2601.00001", "2601.00002"])
        self.assertEqual(unique[0]["cat"], "cs.AR, cs.AI")
        self.assertEqual(unique[0]["cats"], ["cs.AR", "cs.AI"])


class TestRanking(unittest.TestCase):
    def test_central_paper_outranks_outlier(self):
        papers = [
            paper("1", "Digital phase locked loop",
                  "phase locked loop oscillator jitter phase noise"),
            paper("2", "Phase noise in oscillators",
                  "oscillator phase noise jitter loop bandwidth"),
            paper("3", "Loop bandwidth and jitter",
                  "loop bandwidth jitter oscillator phase noise"),
            paper("4", "Cooking recipes",
                  "tomato basil pasta garlic olive simmer"),
        ]
        ranked = ad.rank_papers(papers, similarity_threshold=0.05)
        self.assertEqual(ranked[-1]["id"], "4")
        self.assertGreater(ranked[0]["score"], ranked[-1]["score"])
        for p in ranked:
            self.assertTrue(p["keywords"])
            self.assertIn("related", p)

    def test_tfidf_vectors_are_normalized(self):
        docs = [Counter(["alpha", "beta", "beta"]),
                Counter(["beta", "gamma"])]
        for vec in ad.tfidf_vectors(docs):
            norm = sum(v * v for v in vec.values()) ** 0.5
            self.assertAlmostEqual(norm, 1.0, delta=1e-9)


class TestDigestOutput(unittest.TestCase):
    def test_write_digest_creates_md_and_json(self):
        ranked = ad.rank_papers([
            paper("2601.00001", "Digital oscillator",
                  "digital oscillator phase noise jitter"),
            paper("2601.00002", "Oscillator jitter",
                  "oscillator jitter phase noise loop"),
        ], similarity_threshold=0.01)
        with tempfile.TemporaryDirectory() as tmp:
            md, js = ad.write_digest(ranked, Path(tmp), "2026-01-01", 2,
                                     ["cs.AR"])
            self.assertTrue(md.exists() and js.exists())
            self.assertIn("2601.00001", md.read_text())


class TestTruncate(unittest.TestCase):
    def test_short_text_gets_no_ellipsis(self):
        self.assertEqual(ad.truncate("  short\n abstract. "),
                         "short abstract.")

    def test_long_text_cut_with_ellipsis(self):
        out = ad.truncate("word " * 200, limit=50)
        self.assertTrue(out.endswith("..."))
        self.assertLessEqual(len(out), 53)


class TestCliValidation(unittest.TestCase):
    def test_defaults_parse(self):
        args = ad.parse_args([])
        self.assertEqual(args.top, 40)
        self.assertGreaterEqual(args.delay, 0)

    def test_invalid_values_rejected(self):
        for argv in (["--top", "0"], ["--max-results", "0"],
                     ["--download-pdfs", "-1"], ["--delay", "-1"],
                     ["--keep-days", "-1"], ["--categories", " , "],
                     ["--date", "2026-13-40"], ["--date", "tomorrow"]):
            with self.assertRaises(SystemExit, msg=str(argv)):
                ad.parse_args(argv)


class TestParseCategories(unittest.TestCase):
    def test_trims_blanks_and_drops_duplicates(self):
        self.assertEqual(
            ad.parse_categories(" cs.AR, cs.AI ,cs.AR,, eess.SP "),
            ["cs.AR", "cs.AI", "eess.SP"])
        self.assertEqual(ad.parse_categories(" , "), [])


class TestFiniteDelays(unittest.TestCase):
    def test_nan_and_inf_delays_rejected(self):
        for argv in (["--delay", "nan"], ["--delay", "inf"],
                     ["--pdf-delay", "nan"], ["--pdf-delay", "inf"]):
            with self.assertRaises(SystemExit, msg=str(argv)):
                ad.parse_args(argv)


if __name__ == "__main__":
    unittest.main()


class _ChunkStream:
    """Fake response body serving fixed chunks; counts reads."""

    def __init__(self, chunks):
        self.chunks = list(chunks)
        self.reads = 0

    def read(self, _size=-1):
        self.reads += 1
        return self.chunks.pop(0) if self.chunks else b""


class TestReadCapped(unittest.TestCase):
    def test_under_cap_returns_full_body(self):
        stream = _ChunkStream([b"abc", b"def"])
        self.assertEqual(ad.read_capped(stream, 6), b"abcdef")

    def test_exactly_at_cap_is_kept(self):
        stream = _ChunkStream([b"abcd"])
        self.assertEqual(ad.read_capped(stream, 4), b"abcd")

    def test_over_cap_returns_none_and_stops_reading(self):
        # The cap must bound memory: once crossed, no further chunks
        # may be pulled from the stream.
        stream = _ChunkStream([b"abcd", b"efgh", b"ijkl"])
        self.assertIsNone(ad.read_capped(stream, 5))
        self.assertEqual(stream.reads, 2)

    def test_empty_body(self):
        self.assertEqual(ad.read_capped(_ChunkStream([]), 10), b"")


class TestCategoryValidation(unittest.TestCase):
    def test_query_injection_categories_rejected(self):
        # Spaces/operators in a category would broaden the API
        # search_query beyond what was asked for.
        for argv in (["--categories", "cs.AR OR cat:cs.AI"],
                     ["--categories", "cs.AR,cs.AI;rm"],
                     ["--categories", "cs..AR"],
                     ["--categories", "../cs.AR"]):
            with self.assertRaises(SystemExit, msg=str(argv)):
                ad.parse_args(argv)

    def test_real_category_forms_accepted(self):
        args = ad.parse_args(
            ["--categories", "cs.AR,eess.SP,hep-th,cond-mat.mes-hall,"
                             "physics.acc-ph,stat.ML"])
        self.assertEqual(len(ad.parse_categories(args.categories)), 6)

    def test_fetch_rejects_invalid_category_before_network(self):
        with self.assertRaises(ValueError):
            ad.fetch_arxiv("cs.AR OR cat:cs.AI", 5, "test-agent")


class TestMalformedFeedEntries(unittest.TestCase):
    def test_idless_entries_skipped_not_merged(self):
        xml = b"""<feed xmlns="http://www.w3.org/2005/Atom">
          <entry><id></id><title>Ghost one</title></entry>
          <entry><title>Ghost two, no id element</title></entry>
          <entry>
            <id>http://arxiv.org/abs/2601.00001v1</id>
            <title>Real Paper</title><summary>Abstract.</summary>
            <author><name></name></author>
            <author><name>  A.   Author </name></author>
          </entry>
        </feed>"""
        papers = ad.parse_atom_feed(xml, "cs.AR")
        self.assertEqual([p["id"] for p in papers], ["2601.00001"])
        self.assertEqual(papers[0]["authors"], ["A. Author"])

    def test_pdf_url_id_normalized(self):
        self.assertEqual(
            ad.normalize_arxiv_id(
                "https://arxiv.org/pdf/2601.00001v2.pdf"),
            "2601.00001")
        self.assertEqual(
            ad.normalize_arxiv_id(
                "https://arxiv.org/abs/hep-th/9901001v1/"),
            "hep-th/9901001")


class _FakeResponse:
    """Context-manager response serving a fixed body in chunks."""

    def __init__(self, body):
        self._stream = _ChunkStream(
            [body[i:i + 8] for i in range(0, len(body), 8)] or [b""])

    def read(self, size=-1):
        return self._stream.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class TestBoundedFeedAndPdfMagic(unittest.TestCase):
    def test_oversized_feed_refused(self):
        from unittest import mock
        with mock.patch.object(ad, "MAX_FEED_BYTES", 16), \
                mock.patch.object(
                    ad.urllib.request, "urlopen",
                    return_value=_FakeResponse(ATOM)):
            with self.assertRaises(ValueError):
                ad.fetch_arxiv("cs.AR", 5, "test-agent")

    def test_non_pdf_response_not_archived(self):
        from unittest import mock
        ranked = [paper("2601.00001", "T", "s"),
                  paper("2601.00002", "U", "s")]
        bodies = [_FakeResponse(b"<html>notice</html>"),
                  _FakeResponse(b"%PDF-1.7 fake body")]
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(ad.urllib.request, "urlopen",
                                  side_effect=bodies):
            index = ad.download_pdfs(ranked, Path(tmp), 2,
                                     "test-agent", 20, 0)
            self.assertEqual([i["id"] for i in index], ["2601.00002"])
            self.assertFalse((Path(tmp) / "2601.00001.pdf").exists())
            self.assertTrue((Path(tmp) / "2601.00002.pdf").exists())


class TestCanonicalIdValidation(unittest.TestCase):
    def test_malformed_id_entries_skipped(self):
        xml = b"""<feed xmlns="http://www.w3.org/2005/Atom">
          <entry><id>http://arxiv.org/abs/../../etc/passwd</id>
            <title>Traversal</title></entry>
          <entry><id>http://arxiv.org/abs/not-a-paper</id>
            <title>Bogus</title></entry>
          <entry><id>http://arxiv.org/abs/math.GT/0309136v1</id>
            <title>Old style with subject class</title></entry>
          <entry><id>http://arxiv.org/abs/2601.00001v1</id>
            <title>Real</title></entry>
        </feed>"""
        papers = ad.parse_atom_feed(xml, "cs.AR")
        self.assertEqual([p["id"] for p in papers],
                         ["math.GT/0309136", "2601.00001"])

    def test_download_skips_noncanonical_id_without_network(self):
        from unittest import mock
        ranked = [paper("../../etc/passwd", "T", "s"),
                  paper("2601.00001", "U", "s")]
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(
                    ad.urllib.request, "urlopen",
                    return_value=_FakeResponse(b"%PDF-1.7 fake")) as opened:
            index = ad.download_pdfs(ranked, Path(tmp), 2,
                                     "test-agent", 20, 0)
            self.assertEqual([i["id"] for i in index], ["2601.00001"])
            self.assertEqual(opened.call_count, 1)

    def test_negative_download_count_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                ad.download_pdfs([], Path(tmp), -1, "test-agent", 20, 0)


class TestRankingInputGuards(unittest.TestCase):
    def test_bad_similarity_threshold_rejected(self):
        import math
        papers = [paper("2601.00001", "Alpha beta", "gamma delta")]
        for bad in (math.nan, math.inf, -0.1, 1.5):
            with self.assertRaises(ValueError):
                ad.rank_papers([dict(p) for p in papers],
                               similarity_threshold=bad)

    def test_negative_truncate_limit_rejected(self):
        with self.assertRaises(ValueError):
            ad.truncate("hello world", limit=-1)
        self.assertEqual(ad.truncate("hello world", limit=5), "hello...")

    def test_negative_top_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                ad.write_digest([], Path(tmp), "2026-01-01", -1, ["cs.AR"])


class TestDateAndDownloadGuards(unittest.TestCase):
    def test_traversal_date_rejected_before_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            for bad in ("../../x", "2026/01/01", "2026-1-1", "2026-02-30",
                        "", None, 20260101):
                with self.assertRaises(ValueError):
                    ad.write_digest([], Path(tmp), bad, 1, ["cs.AR"])
                with self.assertRaises(ValueError):
                    ad.archive_papers([], Path(tmp), bad, 0, "ua", 20, 0, 7)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_download_parameter_guards(self):
        import math
        with tempfile.TemporaryDirectory() as tmp:
            for count, mb, delay in ((1.5, 20, 0), (True, 20, 0),
                                     (1, 0, 0), (1, -5, 0),
                                     (1, math.nan, 0), (1, 20, math.nan),
                                     (1, 20, math.inf), (1, 20, -1)):
                with self.assertRaises(ValueError):
                    ad.download_pdfs([], Path(tmp), count, "ua", mb, delay)

    def test_download_canonicalizes_url_and_versioned_ids(self):
        # The validity check normalized the id but the URL/file name
        # used the raw string: a browser URL fetched
        # /pdf/https://arxiv.org/abs/... and wrote a colon-laden
        # file the full-text index never finds.
        from unittest import mock
        ranked = [paper("https://arxiv.org/abs/2601.00001v2", "T", "s"),
                  paper("hep-th/9901001v1", "U", "s")]
        urls = []

        def fake_open(req, timeout=None):
            urls.append(req.full_url)
            return _FakeResponse(b"%PDF-1.7 fake")

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(ad.urllib.request, "urlopen",
                                  side_effect=fake_open):
            index = ad.download_pdfs(ranked, Path(tmp), 2,
                                     "test-agent", 20, 0)
            self.assertEqual(urls, ["https://arxiv.org/pdf/2601.00001",
                                    "https://arxiv.org/pdf/hep-th/9901001"])
            self.assertEqual([i["id"] for i in index],
                             ["2601.00001", "hep-th/9901001"])
            self.assertTrue((Path(tmp) / "2601.00001.pdf").exists())
            self.assertTrue((Path(tmp) / "hep-th_9901001.pdf").exists())

    def test_negative_keep_days_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                ad.archive_papers([], Path(tmp), "2026-01-01", 0, "ua",
                                  20, 0, -1)
