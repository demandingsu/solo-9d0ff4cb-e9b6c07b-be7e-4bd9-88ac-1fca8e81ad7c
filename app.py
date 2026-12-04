"""Flask app for recording pottery fragments and dry-fitting a ring of seams.

The app deliberately keeps only two kinds of persistent facts: which fragments
exist and the history of seams (candidate / excluded after a failed dry fit /
glued).  Everything about which seams are *supported* or *safe to glue* is
derived on every page load from the current records.
"""

from __future__ import annotations

import os
import sqlite3
import threading

from flask import (
    Flask,
    current_app,
    flash,
    g,
    redirect,
    render_template,
    request,
    url_for,
)

from ring_logic import analyze

MAX_FRAGMENTS = 10

SCHEMA = """
CREATE TABLE IF NOT EXISTS fragments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%S', 'now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS seams (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    left_id INTEGER NOT NULL REFERENCES fragments(id) ON DELETE CASCADE,
    right_id INTEGER NOT NULL REFERENCES fragments(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'candidate'
        CHECK (status IN ('candidate', 'excluded', 'glued')),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%S', 'now', 'localtime')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%S', 'now', 'localtime')),
    UNIQUE (left_id, right_id)
);

CREATE INDEX IF NOT EXISTS idx_seams_status ON seams(status);

-- Single-row epoch table.  Every successful demo reset starts a new round by
-- bumping this value; forms carry the round they were rendered for, and every
-- write transaction rejects forms whose round no longer matches.  The value is
-- persisted, so a server restart keeps judging against the current round.
CREATE TABLE IF NOT EXISTS rounds (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    round_id INTEGER NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%S', 'now', 'localtime'))
);
"""

STALE_ROUND_MESSAGE = (
    "这个页面属于旧一轮演示：数据已被清空并进入新一轮，本次写入已取消。"
    "请刷新页面后再操作。"
)

RESET_FAILED_MESSAGE = (
    "清空演示数据失败，写入已整体回滚；当前轮次的陶片、接缝与表单仍可正常使用。"
)


def create_app(database_path: str | None = None) -> Flask:
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=os.environ.get("SECRET_KEY", "pottery-demo-secret-key"),
        DATABASE=database_path
        or os.environ.get("DATABASE_PATH", os.path.join(app.instance_path, "pottery.db")),
        MAX_FRAGMENTS=MAX_FRAGMENTS,
        DEMO_MODE=os.environ.get("DEMO_MODE", "").lower() in {"1", "true", "yes"},
    )
    os.makedirs(os.path.dirname(os.path.abspath(app.config["DATABASE"])) or ".", exist_ok=True)

    app.teardown_appcontext(close_db)

    with app.app_context():
        init_db()

    register_routes(app)

    @app.cli.command("init-db")
    def init_db_command():
        """Create the database tables (idempotent)."""
        init_db()
        print("Initialized the database.")

    return app


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = sqlite3.connect(
            current_app_database(), timeout=15, detect_types=sqlite3.PARSE_DECLTYPES
        )
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def current_app_database() -> str:
    return current_app.config["DATABASE"]


def close_db(_error=None) -> None:
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db() -> None:
    db = get_db()
    db.executescript(SCHEMA)
    # Existing databases (created before rounds existed) keep their data and
    # simply start at round 1; a fresh database starts there too.
    db.execute(
        "INSERT OR IGNORE INTO rounds (id, round_id) VALUES (1, 1)"
    )
    db.commit()


def current_round(db: sqlite3.Connection) -> int:
    """Return the current round id, persisted in the ``rounds`` table."""
    row = db.execute("SELECT round_id FROM rounds WHERE id = 1").fetchone()
    return int(row["round_id"])


def submitted_round() -> int | None:
    """Parse the round id embedded in a rendered form (or ``None`` if missing)."""
    raw = (request.form.get("round_id") or "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def round_mismatches(db: sqlite3.Connection) -> bool:
    """True when the submitted form belongs to a different round than the DB."""
    return submitted_round() != current_round(db)


def load_records(db: sqlite3.Connection) -> tuple[int, list[dict], list[dict]]:
    """Load round id, fragments and seams from one consistent read snapshot.

    The caller must already own a read transaction; all three reads then see
    the same committed state, so a reset interleaved with a page load can never
    produce a page mixing old fragments with new seams.
    """
    round_id = current_round(db)
    fragments = [
        dict(row)
        for row in db.execute("SELECT id, label FROM fragments ORDER BY id").fetchall()
    ]
    seams = [
        dict(row)
        for row in db.execute(
            "SELECT id, left_id, right_id, status, created_at, updated_at "
            "FROM seams ORDER BY id"
        ).fetchall()
    ]
    return round_id, fragments, seams


def validate_label(raw: str | None) -> str:
    label = (raw or "").strip()
    if len(label) > 80:
        raise ValueError("陶片名称最多 80 个字符。")
    return label


def register_routes(app: Flask) -> None:
    mutation_lock = threading.Lock()

    @app.get("/")
    def index():
        db = get_db()
        # One read transaction covers the round id and every record on the
        # page, so fragments, seams and ring advice always come from the same
        # round even when a reset or another write commits concurrently.
        db.execute("BEGIN")
        try:
            round_id, fragments, seams = load_records(db)

            analysis = analyze(fragments, seams)
            safe_ids = set(analysis["safe_ids"])
            labels = {f["id"]: f["label"] for f in fragments}

            seam_views = []
            status_counts = {"candidate": 0, "excluded": 0, "glued": 0}
            for seam in seams:
                status_counts[seam["status"]] += 1
                usage = analysis["usage"].get(seam["id"], 0)
                seam_views.append(
                    {
                        "id": seam["id"],
                        "left_id": seam["left_id"],
                        "right_id": seam["right_id"],
                        "left_label": labels.get(seam["left_id"], "?"),
                        "right_label": labels.get(seam["right_id"], "?"),
                        "status": seam["status"],
                        "usage": usage,
                        "supported": usage > 0,
                        "safe": seam["id"] in safe_ids,
                        "updated_at": seam["updated_at"],
                    }
                )

            ring_views = []
            for sample in analysis["samples"]:
                ring_views.append(
                    {
                        "fragments": [labels.get(fid, "?") for fid in sample["fragments"]],
                        "seams": sample["seams"],
                    }
                )

            recommendation_views = sorted(
                (
                    view
                    for view in seam_views
                    if view["status"] != "excluded" and view["usage"] > 0
                ),
                key=lambda view: (not view["safe"], view["id"]),
            )
        except Exception:
            db.rollback()
            raise
        else:
            db.commit()

        return render_template(
            "index.html",
            round_id=round_id,
            fragments=fragments,
            seams=seams,
            seam_views=seam_views,
            recommendation_views=recommendation_views,
            analysis=analysis,
            ring_views=ring_views,
            status_counts=status_counts,
            max_fragments=app.config["MAX_FRAGMENTS"],
        )

    @app.get("/healthz")
    def healthz():
        return {"status": "ok"}

    @app.post("/reset")
    def reset_records():
        # Demo convenience: clears fragments and seams only.  Gated by
        # DEMO_MODE so a real deployment starts without a data-wiping route.
        if not app.config.get("DEMO_MODE"):
            flash("演示模式未开启，不能清空数据。", "error")
            return redirect(url_for("index"))
        db = get_db()
        with mutation_lock:
            # The wipe and the round bump are one atomic transaction.  Any
            # failure rolls both back, leaving the current round's records and
            # forms fully usable.
            db.execute("BEGIN IMMEDIATE")
            try:
                if round_mismatches(db):
                    db.rollback()
                    flash(STALE_ROUND_MESSAGE, "error")
                    return redirect(url_for("index"))
                db.execute("DELETE FROM seams")
                db.execute("DELETE FROM fragments")
                db.execute(
                    "UPDATE rounds SET round_id = round_id + 1, "
                    "updated_at = strftime('%Y-%m-%d %H:%M:%S', 'now', 'localtime') "
                    "WHERE id = 1"
                )
                db.commit()
            except Exception:
                db.rollback()
                app.logger.exception("Demo reset failed; transaction rolled back")
                flash(RESET_FAILED_MESSAGE, "error")
                return redirect(url_for("index"))
        new_round = current_round(get_db())
        flash(f"演示数据已清空，已进入第 {new_round} 轮。", "success")
        return redirect(url_for("index"))

    @app.post("/fragments")
    def add_fragment():
        db = get_db()
        try:
            label = validate_label(request.form.get("label"))
        except ValueError as exc:
            flash(str(exc), "error")
            return redirect(url_for("index") + "#fragments")
        with mutation_lock:
            db.execute("BEGIN IMMEDIATE")
            try:
                if round_mismatches(db):
                    db.rollback()
                    flash(STALE_ROUND_MESSAGE, "error")
                    return redirect(url_for("index"))
                count = db.execute("SELECT COUNT(*) FROM fragments").fetchone()[0]
                if count >= app.config["MAX_FRAGMENTS"]:
                    db.rollback()
                    flash(f"最多只能录入 {app.config['MAX_FRAGMENTS']} 片陶片。", "error")
                    return redirect(url_for("index") + "#fragments")

                if not label:
                    label = f"陶片 {count + 1}"
                db.execute("INSERT INTO fragments (label) VALUES (?)", (label,))
                db.commit()
            except Exception:
                db.rollback()
                raise
        flash(f"已录入「{label}」。", "success")
        return redirect(url_for("index") + "#fragments")

    @app.post("/seams")
    def add_seam():
        db = get_db()
        left_raw = request.form.get("left_id", "").strip()
        right_raw = request.form.get("right_id", "").strip()
        try:
            left_id, right_id = int(left_raw), int(right_raw)
        except ValueError:
            flash("请选择左片和右片。", "error")
            return redirect(url_for("index") + "#seams")

        with mutation_lock:
            db.execute("BEGIN IMMEDIATE")
            try:
                if round_mismatches(db):
                    db.rollback()
                    flash(STALE_ROUND_MESSAGE, "error")
                    return redirect(url_for("index"))
                left = db.execute(
                    "SELECT id FROM fragments WHERE id = ?", (left_id,)
                ).fetchone()
                right = db.execute(
                    "SELECT id FROM fragments WHERE id = ?", (right_id,)
                ).fetchone()
                if left is None or right is None:
                    db.rollback()
                    flash("所选陶片不存在。", "error")
                    return redirect(url_for("index") + "#seams")
                if left_id == right_id:
                    db.rollback()
                    flash("接缝必须连接两片不同的陶片。", "error")
                    return redirect(url_for("index") + "#seams")

                duplicate = db.execute(
                    "SELECT id FROM seams WHERE left_id = ? AND right_id = ?",
                    (left_id, right_id),
                ).fetchone()
                if duplicate is not None:
                    db.rollback()
                    flash("这条候选接缝已经登记过了。", "error")
                    return redirect(url_for("index") + "#seams")

                db.execute(
                    "INSERT INTO seams (left_id, right_id, status) VALUES (?, ?, 'candidate')",
                    (left_id, right_id),
                )
                db.commit()
            except Exception:
                db.rollback()
                raise
        flash("已登记候选接缝。", "success")
        return redirect(url_for("index") + "#seams")

    @app.post("/seams/<int:seam_id>/glue")
    def glue_seam(seam_id: int):
        db = get_db()
        with mutation_lock:
            # Serialize the check-and-update: the safety verdict is computed
            # from the same snapshot that we are about to modify.
            db.execute("BEGIN IMMEDIATE")
            try:
                if round_mismatches(db):
                    db.rollback()
                    flash(STALE_ROUND_MESSAGE, "error")
                    return redirect(url_for("index"))
                seam = db.execute(
                    "SELECT id, left_id, right_id, status FROM seams WHERE id = ?",
                    (seam_id,),
                ).fetchone()
                if seam is None:
                    db.rollback()
                    flash("接缝不存在。", "error")
                    return redirect(url_for("index") + "#seams")
                if seam["status"] == "glued":
                    db.rollback()
                    flash("这条接缝已经登记为已粘。", "error")
                    return redirect(url_for("index") + "#seams")
                if seam["status"] == "excluded":
                    db.rollback()
                    flash("这条接缝已排除，不能登记为已粘；请先撤销排除。", "error")
                    return redirect(url_for("index") + "#seams")

                _round_id, fragments, seams = load_records(db)
                verdict = analyze(fragments, seams)
                if verdict["total"] == 0:
                    db.rollback()
                    flash(
                        "目前排不出完整整圈，可粘建议已暂停；这条接缝已退回，未登记为已粘。",
                        "error",
                    )
                    return redirect(url_for("index") + "#seams")
                if seam_id not in verdict["safe_ids"]:
                    db.rollback()
                    flash(
                        "这条接缝已不再可粘（不是每一种整圈拼法都会用到它），已退回，未登记为已粘。",
                        "error",
                    )
                    return redirect(url_for("index") + "#seams")

                db.execute(
                    "UPDATE seams SET status = 'glued', "
                    "updated_at = strftime('%Y-%m-%d %H:%M:%S', 'now', 'localtime') "
                    "WHERE id = ?",
                    (seam_id,),
                )
                db.commit()
            except Exception:
                db.rollback()
                raise
        flash(f"接缝 #{seam_id} 已登记为已粘；所有整圈拼法仍保持成立。", "success")
        return redirect(url_for("index") + "#seams")

    @app.post("/seams/<int:seam_id>/exclude")
    def exclude_seam(seam_id: int):
        db = get_db()
        with mutation_lock:
            db.execute("BEGIN IMMEDIATE")
            try:
                if round_mismatches(db):
                    db.rollback()
                    flash(STALE_ROUND_MESSAGE, "error")
                    return redirect(url_for("index"))
                seam = db.execute(
                    "SELECT id, status FROM seams WHERE id = ?", (seam_id,)
                ).fetchone()
                if seam is None:
                    db.rollback()
                    flash("接缝不存在。", "error")
                elif seam["status"] == "glued":
                    db.rollback()
                    flash("已粘的接缝不能排除。", "error")
                elif seam["status"] == "excluded":
                    db.rollback()
                    flash("这条接缝已经处于排除状态。", "error")
                else:
                    db.execute(
                        "UPDATE seams SET status = 'excluded', "
                        "updated_at = strftime('%Y-%m-%d %H:%M:%S', 'now', 'localtime') "
                        "WHERE id = ?",
                        (seam_id,),
                    )
                    db.commit()
                    flash(f"接缝 #{seam_id} 已排除（试合失败）。", "success")
            except Exception:
                db.rollback()
                raise
        return redirect(url_for("index") + "#seams")

    @app.post("/seams/<int:seam_id>/undo-exclude")
    def undo_exclude_seam(seam_id: int):
        db = get_db()
        with mutation_lock:
            db.execute("BEGIN IMMEDIATE")
            try:
                if round_mismatches(db):
                    db.rollback()
                    flash(STALE_ROUND_MESSAGE, "error")
                    return redirect(url_for("index"))
                seam = db.execute(
                    "SELECT id, status FROM seams WHERE id = ?", (seam_id,)
                ).fetchone()
                if seam is None:
                    db.rollback()
                    flash("接缝不存在。", "error")
                elif seam["status"] != "excluded":
                    db.rollback()
                    flash("只有已排除的接缝可以撤销排除。", "error")
                else:
                    db.execute(
                        "UPDATE seams SET status = 'candidate', "
                        "updated_at = strftime('%Y-%m-%d %H:%M:%S', 'now', 'localtime') "
                        "WHERE id = ?",
                        (seam_id,),
                    )
                    db.commit()
                    flash(f"接缝 #{seam_id} 已撤销排除，重新成为候选接缝。", "success")
            except Exception:
                db.rollback()
                raise
        return redirect(url_for("index") + "#seams")


app = create_app()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8080")), debug=False)
