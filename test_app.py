"""End-to-end tests through Flask's test client (no browser required)."""

from __future__ import annotations

import os
import tempfile
import unittest

import app as app_module
from app import create_app


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test.db")
        self.app = create_app(self.db_path)
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmpdir.cleanup()

    def add_fragment(self, label=""):
        self.client.post("/fragments", data={"label": label}, follow_redirects=False)

    def add_seam(self, left, right):
        response = self.client.post(
            "/seams",
            data={"left_id": str(left), "right_id": str(right)},
            follow_redirects=False,
        )
        return response

    def status_of(self, page, label_left, label_right):
        """Read a seam row out of the rendered page."""
        marker = f"<strong>{label_left}</strong>"
        chunk = page.split(marker, 1)[1][:600]
        for badge in ("已粘", "已排除", "可粘", "有拼法用到，但并非每种", "没有拼法用到"):
            if badge in chunk:
                return badge
        return None

    def make_three_ring_set(self):
        self.add_fragment("陶片 A")
        self.add_fragment("陶片 B")
        self.add_fragment("陶片 C")
        self.add_seam(1, 2)
        self.add_seam(2, 3)
        self.add_seam(3, 1)

    def test_max_ten_fragments_enforced(self):
        for i in range(11):
            self.add_fragment(f"陶片 {i}")
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn("已达到 10 片上", page)

    def test_candidate_seams_are_safe_only_when_every_ring_uses_them(self):
        self.make_three_ring_set()
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn("可粘", page)
        self.assertIn("1 / 1 种拼法".replace("1 / 1", "1 / 1"), page)

    def test_glue_downgrade_is_rejected_and_status_kept(self):
        # A seam that was safe when the page was rendered can stop being safe
        # if another session registers extra seams meanwhile.  The server must
        # re-check on submit and roll the glue request back.
        self.make_three_ring_set()
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn("可粘", page)

        # Another session adds the reverse ring A -> C -> B -> A.
        self.add_seam(1, 3)
        self.add_seam(3, 2)
        self.add_seam(2, 1)
        page = self.client.get("/").get_data(as_text=True)
        self.assertNotIn("badge--safe", page)

        response = self.client.post("/seams/1/glue", follow_redirects=True)
        self.assertIn("已不再可粘", response.get_data(as_text=True))
        self.assertIn("已退回", response.get_data(as_text=True))
        page = self.client.get("/").get_data(as_text=True)
        self.assertNotIn("badge--glued", page)

    def test_exclude_and_undo(self):
        self.make_three_ring_set()
        self.client.post("/seams/3/exclude", follow_redirects=True)
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn("排不出完整整圈", page)
        self.assertIn("已排除", page)
        self.client.post("/seams/3/undo-exclude", follow_redirects=True)
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn("可粘", page)
        self.assertNotIn("排不出完整整圈", page)

    def test_glued_seam_cannot_be_excluded_and_stays(self):
        self.make_three_ring_set()
        self.client.post("/seams/1/glue", follow_redirects=True)
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn("已粘", page)
        response = self.client.post("/seams/1/exclude", follow_redirects=True)
        self.assertIn("已粘的接缝不能排除", response.get_data(as_text=True))
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn("已粘", page)

    def test_no_ring_pauses_advice_but_keeps_records(self):
        self.add_fragment("陶片 A")
        self.add_fragment("陶片 B")
        self.add_fragment("陶片 C")
        self.add_seam(1, 2)
        self.add_seam(2, 3)
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn("已暂停可粘建议", page)
        self.assertIn("没有拼法用到", page)

        # Exclusion still recorded while no ring exists.
        self.client.post("/seams/1/exclude", follow_redirects=True)
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn("已排除", page)
        self.assertIn("已暂停可粘建议", page)

    def test_glue_with_no_ring_is_rejected(self):
        self.add_fragment("陶片 A")
        self.add_fragment("陶片 B")
        self.add_fragment("陶片 C")
        self.add_seam(1, 2)
        self.add_seam(2, 3)
        response = self.client.post("/seams/1/glue", follow_redirects=True)
        self.assertIn("已退回", response.get_data(as_text=True))
        page = self.client.get("/").get_data(as_text=True)
        self.assertNotIn("已粘，不可再改", page)


if __name__ == "__main__":
    unittest.main()
