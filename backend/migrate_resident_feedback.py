"""Ensure resident_feedback table and columns exist.

Additive and idempotent. Run from backend/ with the project virtualenv active:
    python migrate_resident_feedback.py
"""

from sqlalchemy import inspect, text


def ensure_resident_feedback_table(db_instance):
    """Create the `resident_feedback` table if missing and ensure `building_id` exists."""
    from models import ResidentFeedback

    engine = db_instance.engine
    inspector = inspect(engine)
    if not inspector.has_table("resident_feedback"):
        ResidentFeedback.__table__.create(bind=engine, checkfirst=True)
        return

    cols = {col["name"] for col in inspector.get_columns("resident_feedback")}
    if "building_id" not in cols:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "ALTER TABLE resident_feedback "
                    "ADD COLUMN building_id INTEGER REFERENCES evacuation_center_buildings(id) ON DELETE SET NULL"
                )
            )


if __name__ == "__main__":
    from app import app
    from models import db

    with app.app_context():
        ensure_resident_feedback_table(db)
        cols = sorted(col["name"] for col in inspect(db.engine).get_columns("resident_feedback"))
        print("resident_feedback columns:", cols)
