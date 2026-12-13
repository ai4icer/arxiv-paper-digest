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


if __name__ == "__main__":
    unittest.main()
