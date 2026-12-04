"""Small unit tests for the ring analysis.  Run with ``python3 -m unittest``."""

from __future__ import annotations

import unittest

from ring_logic import analyze


def frag(n):
    return [{"id": i, "label": f"陶片 {i}"} for i in range(1, n + 1)]


def seam(sid, left, right, status="candidate"):
    return {
        "id": sid,
        "left_id": left,
        "right_id": right,
        "status": status,
    }


class AnalyzeTests(unittest.TestCase):
    def test_single_ring_of_three(self):
        result = analyze(
            frag(3),
            [seam(1, 1, 2), seam(2, 2, 3), seam(3, 3, 1)],
        )
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["safe_ids"], [1, 2, 3])
        self.assertEqual(result["samples"][0]["fragments"], [1, 2, 3, 1])

    def test_two_rings_share_no_safe_seam(self):
        # Two disjoint-in-edges rings over five fragments:
        # 1-2-3-4-5-1 and 1-3-5-2-4-1.  Each seam is used once, so none is safe.
        result = analyze(
            frag(5),
            [
                seam(1, 1, 2),
                seam(2, 2, 3),
                seam(3, 3, 4),
                seam(4, 4, 5),
                seam(5, 5, 1),
                seam(6, 1, 3),
                seam(7, 3, 5),
                seam(8, 5, 2),
                seam(9, 2, 4),
                seam(10, 4, 1),
            ],
        )
        self.assertEqual(result["total"], 2)
        self.assertEqual(result["safe_ids"], [])
        self.assertEqual(sorted(result["supported_ids"]), list(range(1, 11)))

    def test_excluded_seam_is_ignored(self):
        result = analyze(
            frag(3),
            [
                seam(1, 1, 2),
                seam(2, 2, 3),
                seam(3, 3, 1),
                seam(4, 1, 3, "excluded"),
            ],
        )
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["safe_ids"], [1, 2, 3])

    def test_glued_seam_must_be_in_every_ring(self):
        result = analyze(
            frag(3),
            [seam(1, 1, 2, "glued"), seam(2, 2, 3), seam(3, 3, 1)],
        )
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["safe_ids"], [1, 2, 3])

    def test_glued_seam_outside_ring_means_no_ring(self):
        result = analyze(
            frag(3),
            [seam(1, 1, 2, "glued"), seam(2, 2, 3), seam(3, 3, 4)],
        )
        # Fragment 4 does not exist; broken data must not crash.
        self.assertEqual(result["total"], 0)

    def test_glued_edges_forming_the_whole_ring(self):
        # Every edge of the only ring is already glued: still exactly one ring.
        result = analyze(
            frag(3),
            [
                seam(1, 1, 2, "glued"),
                seam(2, 2, 3, "glued"),
                seam(3, 3, 1, "glued"),
            ],
        )
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["safe_ids"], [1, 2, 3])
        self.assertEqual(result["samples"][0]["seams"], [1, 2, 3])
        self.assertEqual(result["samples"][0]["fragments"], [1, 2, 3, 1])

    def test_two_disjoint_glued_seams_are_impossible(self):
        result = analyze(
            frag(4),
            [seam(1, 1, 2, "glued"), seam(2, 3, 4, "glued")],
        )
        self.assertEqual(result["total"], 0)

    def test_no_ring(self):
        result = analyze(frag(3), [seam(1, 1, 2), seam(2, 2, 3)])
        self.assertEqual(result["total"], 0)
        self.assertEqual(result["safe_ids"], [])

    def test_single_fragment_has_no_ring(self):
        result = analyze(frag(1), [])
        self.assertEqual(result["total"], 0)

    def test_all_edges_of_complete_directed_graph(self):
        # With every directed pair present, each ring corresponds to a cyclic
        # ordering: (n-1)! rings.
        n = 6
        edges = []
        sid = 1
        for a in range(1, n + 1):
            for b in range(1, n + 1):
                if a != b:
                    edges.append(seam(sid, a, b))
                    sid += 1
        result = analyze(frag(n), edges)
        self.assertEqual(result["total"], 120)
        self.assertEqual(result["safe_ids"], [])


if __name__ == "__main__":
    unittest.main()
