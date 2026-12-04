"""End-to-end tests through Flask's test client (no browser required)."""

from __future__ import annotations

import os
import sqlite3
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
        self.app.config["DEMO_MODE"] = True
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmpdir.cleanup()

    def current_round(self):
        with self.app.app_context():
            db = app_module.get_db()
            return app_module.current_round(db)

    def post(self, path, data=None, follow_redirects=False):
        # Every rendered form carries the round id it was rendered for; the
        # test helper mirrors the browser by always including the current one
        # unless a test deliberately overrides it.
        payload = dict(data or {})
        payload.setdefault("round_id", str(self.current_round()))
        return self.client.post(
            path, data=payload, follow_redirects=follow_redirects
        )

    def add_fragment(self, label=""):
        self.post("/fragments", data={"label": label}, follow_redirects=False)

    def add_seam(self, left, right):
        return self.post(
            "/seams",
            data={"left_id": str(left), "right_id": str(right)},
            follow_redirects=False,
        )

    def reset(self):
        return self.post("/reset", follow_redirects=True)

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

        response = self.post("/seams/1/glue", follow_redirects=True)
        self.assertIn("已不再可粘", response.get_data(as_text=True))
        self.assertIn("已退回", response.get_data(as_text=True))
        page = self.client.get("/").get_data(as_text=True)
        self.assertNotIn("badge--glued", page)

    def test_exclude_and_undo(self):
        self.make_three_ring_set()
        self.post("/seams/3/exclude", follow_redirects=True)
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn("排不出完整整圈", page)
        self.assertIn("已排除", page)
        self.post("/seams/3/undo-exclude", follow_redirects=True)
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn("可粘", page)
        self.assertNotIn("排不出完整整圈", page)

    def test_glued_seam_cannot_be_excluded_and_stays(self):
        self.make_three_ring_set()
        self.post("/seams/1/glue", follow_redirects=True)
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn("已粘", page)
        response = self.post("/seams/1/exclude", follow_redirects=True)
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
        self.post("/seams/1/exclude", follow_redirects=True)
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn("已排除", page)
        self.assertIn("已暂停可粘建议", page)

    def test_glue_with_no_ring_is_rejected(self):
        self.add_fragment("陶片 A")
        self.add_fragment("陶片 B")
        self.add_fragment("陶片 C")
        self.add_seam(1, 2)
        self.add_seam(2, 3)
        response = self.post("/seams/1/glue", follow_redirects=True)
        self.assertIn("已退回", response.get_data(as_text=True))
        page = self.client.get("/").get_data(as_text=True)
        self.assertNotIn("已粘，不可再改", page)

    # ------------------------------------------------------------------
    # Round / epoch handling (multi-tab demo reset)
    # ------------------------------------------------------------------

    def test_reset_starts_a_new_persisted_round_and_keeps_empty_tables(self):
        self.make_three_ring_set()
        self.assertEqual(self.current_round(), 1)

        response = self.reset()
        self.assertIn("已进入第 2 轮", response.get_data(as_text=True))
        self.assertEqual(self.current_round(), 2)

        page = self.client.get("/").get_data(as_text=True)
        self.assertIn("第 2 轮", page)
        self.assertIn("还没有陶片", page)
        self.assertNotIn("陶片 A", page)

        # The round number lives in the database, so a fresh app process keeps
        # judging against the current round instead of reverting to round 1.
        restarted = create_app(self.db_path)
        restarted.config["TESTING"] = True
        with restarted.app_context():
            self.assertEqual(app_module.current_round(app_module.get_db()), 2)

    def test_stale_form_from_previous_round_is_rejected_for_every_write(self):
        self.make_three_ring_set()
        old_round = self.current_round()
        self.reset()
        self.assertEqual(self.current_round(), old_round + 1)

        stale = {"round_id": str(old_round)}
        stale_targets = [
            ("/fragments", {"label": "旧轮陶片"}),
            ("/seams", {"left_id": "1", "right_id": "2"}),
            ("/seams/1/glue", {}),
            ("/seams/1/exclude", {}),
            ("/seams/1/undo-exclude", {}),
            ("/reset", {}),
        ]
        for path, extra in stale_targets:
            response = self.client.post(
                path, data={**stale, **extra}, follow_redirects=True
            )
            page = response.get_data(as_text=True)
            self.assertIn("旧一轮演示", page, path)
            self.assertIn("请刷新页面", page, path)

        # Nothing leaked into the new round: it is still empty and on round 2.
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn("第 2 轮", page)
        self.assertIn("还没有陶片", page)
        self.assertEqual(self.current_round(), 2)

    def test_form_without_round_token_is_rejected(self):
        self.make_three_ring_set()
        response = self.client.post(
            "/fragments", data={"label": "无轮次令牌"}, follow_redirects=True
        )
        self.assertIn("旧一轮演示", response.get_data(as_text=True))
        page = self.client.get("/").get_data(as_text=True)
        self.assertNotIn("无轮次令牌", page)

    def test_two_tabs_can_record_and_fit_within_the_same_round(self):
        tab_a = self.app.test_client()
        tab_b = self.app.test_client()
        round_token = {"round_id": str(self.current_round())}

        # Two tabs interleave fragment and seam writes; every form carries the
        # same current round token, so all writes land in the same round.
        tab_a.post("/fragments", data={**round_token, "label": "陶片 A"})
        tab_b.post("/fragments", data={**round_token, "label": "陶片 B"})
        tab_a.post("/fragments", data={**round_token, "label": "陶片 C"})
        tab_a.post("/seams", data={**round_token, "left_id": "1", "right_id": "2"})
        tab_b.post("/seams", data={**round_token, "left_id": "2", "right_id": "3"})
        tab_a.post("/seams", data={**round_token, "left_id": "3", "right_id": "1"})

        page = self.client.get("/").get_data(as_text=True)
        self.assertIn("陶片 A", page)
        self.assertIn("陶片 B", page)
        self.assertIn("陶片 C", page)
        self.assertIn("1 / 1 种拼法", page)
        self.assertEqual(self.current_round(), 1)

        # A tab that later refreshes picks up the same round and can keep going.
        refreshed = tab_b.get("/").get_data(as_text=True)
        self.assertIn('name="round_id" value="1"', refreshed)
        response = tab_b.post(
            "/seams/1/exclude",
            data={**round_token},
            follow_redirects=True,
        )
        self.assertIn("已排除", response.get_data(as_text=True))

    def test_index_always_shows_one_consistent_round_snapshot(self):
        self.make_three_ring_set()

        # Hold an uncommitted wipe transaction open, exactly like a reset that
        # is interleaved with another tab's page load.  Readers keep their own
        # snapshot, so the page must render the complete old round.
        writer = sqlite3.connect(self.db_path)
        writer.execute("PRAGMA foreign_keys = ON")
        writer.isolation_level = None
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("DELETE FROM seams")
        writer.execute("DELETE FROM fragments")
        writer.execute("UPDATE rounds SET round_id = round_id + 1 WHERE id = 1")
        try:
            old_page = self.client.get("/").get_data(as_text=True)
            self.assertIn("第 1 轮", old_page)
            self.assertIn("陶片 A", old_page)
            self.assertIn("陶片 B", old_page)
            self.assertIn("陶片 C", old_page)
            # Seams and ring advice on the page come from the same old snapshot.
            self.assertIn("1 / 1 种拼法", old_page)
            self.assertIn("可以先粘的缝", old_page)
        finally:
            writer.rollback()
            writer.close()

        # After the rollback the round is unchanged and the page still renders
        # the complete old round; after a real commit it renders the new round.
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn("第 1 轮", page)
        self.assertIn("陶片 A", page)

        self.reset()
        new_page = self.client.get("/").get_data(as_text=True)
        self.assertIn("第 2 轮", new_page)
        self.assertIn("还没有陶片", new_page)
        self.assertNotIn("陶片 A", new_page)
        self.assertNotIn("可以先粘的缝", new_page)

    def test_failed_reset_rolls_back_and_current_round_stays_usable(self):
        self.make_three_ring_set()

        # A trigger makes the second statement of the reset transaction fail,
        # so the whole wipe + round bump must roll back.
        saboteur = sqlite3.connect(self.db_path)
        saboteur.execute(
            "CREATE TRIGGER fail_fragment_wipe BEFORE DELETE ON fragments "
            "BEGIN SELECT RAISE(ABORT, 'injected reset failure'); END"
        )
        saboteur.commit()
        saboteur.close()
        try:
            # TESTING would turn the exception into a 500; the production error
            # path catches it, rolls back and flashes instead.
            self.app.config["TESTING"] = False
            response = self.reset()
            page = response.get_data(as_text=True)
            self.assertIn("清空演示数据失败", page)
            self.assertIn("整体回滚", page)
        finally:
            self.app.config["TESTING"] = True
            cleaner = sqlite3.connect(self.db_path)
            cleaner.execute("DROP TRIGGER fail_fragment_wipe")
            cleaner.commit()
            cleaner.close()

        # Round unchanged, records intact, and the form round token still works.
        self.assertEqual(self.current_round(), 1)
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn("陶片 A", page)
        self.assertIn("1 / 1 种拼法", page)

        follow_up = self.post("/fragments", data={"label": "回滚后新片"})
        self.assertEqual(follow_up.status_code, 302)
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn("回滚后新片", page)

        # A later, healthy reset still succeeds and advances the round.
        response = self.reset()
        self.assertIn("已进入第 2 轮", response.get_data(as_text=True))
        self.assertEqual(self.current_round(), 2)


if __name__ == "__main__":
    unittest.main()
