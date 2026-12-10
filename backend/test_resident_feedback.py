import datetime
import unittest
from unittest.mock import patch

from flask import Flask
from flask_jwt_extended import JWTManager, create_access_token
from sqlalchemy import event, text

from models import (
    EvacuationAssignment,
    EvacuationCenterRoom,
    Family,
    Resident,
    ResidentAccount,
    ResidentFeedback,
    StaffNotification,
    SystemLog,
    User,
    db,
)
from routes.notifications import notifications_bp
from routes.resident_feedback import resident_feedback_bp


class ResidentFeedbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = Flask(__name__)
        cls.app.config.update(
            TESTING=True,
            SQLALCHEMY_DATABASE_URI="sqlite://",
            SQLALCHEMY_TRACK_MODIFICATIONS=False,
            JWT_SECRET_KEY="resident-feedback-test-secret-long-enough",
            JWT_ACCESS_TOKEN_EXPIRES=3600,
        )
        db.init_app(cls.app)
        JWTManager(cls.app)
        cls.app.register_blueprint(resident_feedback_bp)
        cls.app.register_blueprint(notifications_bp)
        cls.context = cls.app.app_context()
        cls.context.push()

        @event.listens_for(db.engine, "connect")
        def _register_spatialite_shims(dbapi_connection, _record):
            dbapi_connection.create_function("AsEWKB", 1, lambda x: x)
            dbapi_connection.create_function("GeomFromEWKT", 1, lambda x: x)
            dbapi_connection.create_function("ST_AsEWKB", 1, lambda x: x)
            dbapi_connection.create_function("ST_GeomFromEWKT", 1, lambda x: x)

        with db.engine.begin() as conn:
            conn.execute(text("CREATE TABLE roster_years (id INTEGER PRIMARY KEY, year INTEGER, is_active BOOLEAN DEFAULT 1)"))
            conn.execute(text(
                "CREATE TABLE barangays (id INTEGER PRIMARY KEY, name VARCHAR(100), population INTEGER DEFAULT 0, geom BLOB)"
            ))
            conn.execute(text(
                "CREATE TABLE evacuation_centers ("
                "id INTEGER PRIMARY KEY, name VARCHAR(150), center_type VARCHAR(50), "
                "owner_name VARCHAR(150), is_active BOOLEAN DEFAULT 1, geom BLOB)"
            ))
            conn.execute(text(
                "CREATE TABLE evacuation_center_buildings ("
                "id INTEGER PRIMARY KEY, evacuation_center_id INTEGER, name VARCHAR(150), "
                "description TEXT, floor_count INTEGER DEFAULT 1, total_capacity INTEGER DEFAULT 0, "
                "geom BLOB, created_at DATETIME, updated_at DATETIME)"
            ))
        db.metadata.create_all(
            bind=db.engine,
            tables=[
                User.__table__,
                EvacuationCenterRoom.__table__,
                Family.__table__,
                Resident.__table__,
                ResidentAccount.__table__,
                EvacuationAssignment.__table__,
                ResidentFeedback.__table__,
                StaffNotification.__table__,
                SystemLog.__table__,
            ],
        )
        cls.client = cls.app.test_client()

    @classmethod
    def tearDownClass(cls):
        db.session.remove()
        cls.context.pop()

    def setUp(self):
        db.session.remove()
        with db.engine.begin() as conn:
            for table_name in (
                "resident_feedback",
                "staff_notifications",
                "system_logs",
                "evacuation_assignments",
                "resident_accounts",
                "residents",
                "families",
                "evacuation_center_rooms",
                "evacuation_center_buildings",
                "evacuation_centers",
                "barangays",
                "roster_years",
                "users",
            ):
                conn.execute(text(f"DELETE FROM {table_name}"))

        with db.engine.begin() as conn:
            conn.execute(text("INSERT INTO roster_years (id, year, is_active) VALUES (1, 2026, 1)"))
            conn.execute(text("INSERT INTO barangays (id, name, population) VALUES (1, 'Zone I', 500)"))
            conn.execute(text(
                "INSERT INTO evacuation_centers (id, name, center_type, is_active) "
                "VALUES (10, 'Sogod National High School', 'school', 1)"
            ))
            conn.execute(text(
                "INSERT INTO evacuation_centers (id, name, center_type, is_active) "
                "VALUES (20, 'Sogod Gymnasium', 'gym', 1)"
            ))
            conn.execute(text(
                "INSERT INTO evacuation_center_buildings (id, evacuation_center_id, name) "
                "VALUES (101, 10, 'Building A - Science Wing')"
            ))
            conn.execute(text(
                "INSERT INTO evacuation_center_buildings (id, evacuation_center_id, name) "
                "VALUES (201, 20, 'Main Court Annex')"
            ))
            conn.execute(text(
                "INSERT INTO evacuation_center_rooms (id, evacuation_center_id, building_id, room_number, capacity, is_active) "
                "VALUES (1001, 10, 101, '104', 20, 1)"
            ))

        self.admin = User(
            id=1,
            name="Admin User",
            email="admin@evacway.local",
            password_hash="hash",
            role="admin",
            is_active=True,
            mfa_version=0,
        )
        self.lgu = User(
            id=2,
            name="LGU Staff",
            email="lgu@evacway.local",
            password_hash="hash",
            role="lgu_personnel",
            is_active=True,
            mfa_version=0,
        )
        db.session.add_all([self.admin, self.lgu])

        family = Family(
            id=1,
            roster_year_id=1,
            barangay_id=1,
            family_code="FAM-001",
            head_name="Maria Santos",
            member_count=3,
        )
        db.session.add(family)
        db.session.flush()

        res1 = Resident(
            id=1,
            family_id=1,
            first_name="Maria",
            last_name="Santos",
            date_of_birth=datetime.date(1992, 5, 10),
        )
        res2 = Resident(
            id=2,
            family_id=1,
            first_name="Juan",
            last_name="Dela Cruz",
            date_of_birth=datetime.date(1990, 2, 1),
        )
        db.session.add_all([res1, res2])
        db.session.flush()

        self.acc1 = ResidentAccount(
            id=11,
            resident_id=1,
            display_name="Maria Santos",
            contact_number="09171234567",
            email="maria@example.com",
            password_hash="hash",
            is_active=True,
        )
        self.acc2 = ResidentAccount(
            id=12,
            resident_id=2,
            display_name="Juan Dela Cruz",
            email="juan@example.com",
            password_hash="hash",
            is_active=True,
        )
        db.session.add_all([self.acc1, self.acc2])

        assignment = EvacuationAssignment(
            resident_id=1,
            evacuation_center_id=10,
            room_id=1001,
        )
        db.session.add(assignment)
        db.session.commit()

    def _auth_header(self, identity, role):
        if role == "resident":
            claims = {
                "account_type": "resident_account",
                "role": "resident",
                "email": "resident@test.local",
            }
        else:
            claims = {
                "account_type": "user",
                "role": role,
                "email": f"{role}@test.local",
                "mfa_verified": True,
                "mfa_version": 0,
            }
        token = create_access_token(identity=str(identity), additional_claims=claims)
        return {"Authorization": f"Bearer {token}"}

    def test_guest_and_staff_cannot_submit_resident_feedback(self):
        res_guest = self.client.post(
            "/api/resident-feedback",
            json={"category": "need_request", "message": "We need drinking water here."},
        )
        self.assertEqual(res_guest.status_code, 401)

        res_staff = self.client.post(
            "/api/resident-feedback",
            headers=self._auth_header(1, "admin"),
            json={"category": "need_request", "message": "Staff trying to submit."},
        )
        self.assertEqual(res_staff.status_code, 403)

    @patch("routes.resident_feedback.send_staff_push_notifications")
    def test_resident_submit_auto_attaches_center_building_room_and_notifies_staff(self, mock_push):
        res = self.client.post(
            "/api/resident-feedback",
            headers=self._auth_header(11, "resident"),
            json={
                "category": "need_request",
                "needs": ["water", "medicine", "water"],
                "rating": 4,
                "message": "Drinking water is running low in our classroom.",
            },
        )
        self.assertEqual(res.status_code, 201)
        fb = res.get_json()
        self.assertEqual(fb["evacuation_center_id"], 10)
        self.assertEqual(fb["center_name"], "Sogod National High School")
        self.assertEqual(fb["building_id"], 101)
        self.assertEqual(fb["building_name"], "Building A - Science Wing")
        self.assertEqual(fb["room_id"], 1001)
        self.assertEqual(fb["room_number"], "104")
        self.assertEqual(fb["needs"], ["water", "medicine"])
        self.assertEqual(fb["rating"], 4)
        self.assertEqual(fb["status"], "new")

        staff_notifs = StaffNotification.query.filter_by(resource_type="resident_feedback").all()
        self.assertEqual(len(staff_notifs), 2)
        self.assertTrue(all(n.user_id in (1, 2) for n in staff_notifs))
        mock_push.assert_called_once()

        logs = SystemLog.query.all()
        self.assertTrue(any("Resident feedback" in log.action for log in logs))

    def test_building_validation_rejects_mismatched_or_orphan_building(self):
        # Building 201 belongs to center 20, not center 10
        res_mismatch = self.client.post(
            "/api/resident-feedback",
            headers=self._auth_header(11, "resident"),
            json={
                "category": "facility_condition",
                "evacuation_center_id": 10,
                "building_id": 201,
                "message": "Roof leak near the entrance hallway.",
            },
        )
        self.assertEqual(res_mismatch.status_code, 400)
        self.assertIn("does not belong", res_mismatch.get_json()["error"])

        # Building without center
        res_orphan = self.client.post(
            "/api/resident-feedback",
            headers=self._auth_header(11, "resident"),
            json={
                "category": "facility_condition",
                "evacuation_center_id": None,
                "building_id": 101,
                "message": "Roof leak near the entrance hallway.",
            },
        )
        self.assertEqual(res_orphan.status_code, 400)

    def test_validation_rejects_bad_inputs(self):
        headers = self._auth_header(11, "resident")
        for payload in (
            {"category": "bad_cat", "message": "Valid length message here."},
            {"category": "experience", "message": "Hi"},
            {"category": "experience", "rating": 6, "message": "Valid length message here."},
            {"category": "experience", "rating": 0, "message": "Valid length message here."},
            {"category": "need_request", "needs": ["invalid_need"], "message": "Valid length message here."},
        ):
            res = self.client.post("/api/resident-feedback", headers=headers, json=payload)
            self.assertEqual(res.status_code, 400, f"Expected 400 for {payload}")

    @patch("routes.resident_feedback.send_staff_push_notifications")
    def test_full_loop_mine_staff_filter_patch_resident_notification_and_export(self, _mock_push):
        submit_res = self.client.post(
            "/api/resident-feedback",
            headers=self._auth_header(11, "resident"),
            json={
                "category": "need_request",
                "needs": ["food", "blankets"],
                "message": "=CMD|' /C calc'!A0 We also need blankets for kids.",
            },
        )
        self.assertEqual(submit_res.status_code, 201)
        fb_id = submit_res.get_json()["id"]

        # Resident 2 cannot see Resident 1's submission
        mine_res2 = self.client.get(
            "/api/resident-feedback/mine",
            headers=self._auth_header(12, "resident"),
        )
        self.assertEqual(mine_res2.status_code, 200)
        self.assertEqual(mine_res2.get_json()["count"], 0)

        # Resident 1 sees their submission
        mine_res1 = self.client.get(
            "/api/resident-feedback/mine",
            headers=self._auth_header(11, "resident"),
        )
        self.assertEqual(mine_res1.status_code, 200)
        self.assertEqual(mine_res1.get_json()["count"], 1)

        # Staff lists and filters (including searching by building name)
        list_res = self.client.get(
            "/api/resident-feedback?status=new&search=Science",
            headers=self._auth_header(2, "lgu_personnel"),
        )
        self.assertEqual(list_res.status_code, 200)
        body = list_res.get_json()
        self.assertEqual(len(body["feedback"]), 1)
        self.assertEqual(body["counts"]["new"], 1)
        self.assertEqual(body["counts"]["open_needs"], 1)

        # Staff updates status & writes response
        patch_res = self.client.patch(
            f"/api/resident-feedback/{fb_id}",
            headers=self._auth_header(2, "lgu_personnel"),
            json={
                "status": "addressed",
                "staff_response": "Food packs and blankets delivered to Building A Room 104.",
            },
        )
        self.assertEqual(patch_res.status_code, 200)
        updated = patch_res.get_json()
        self.assertEqual(updated["status"], "addressed")
        self.assertEqual(updated["handled_by_name"], "LGU Staff")
        self.assertIsNotNone(updated["handled_at"])

        # Resident receives in-app notification via /api/notifications
        notif_res = self.client.get(
            "/api/notifications",
            headers=self._auth_header(11, "resident"),
        )
        self.assertEqual(notif_res.status_code, 200)
        notifs = notif_res.get_json()["notifications"]
        self.assertEqual(len(notifs), 1)
        self.assertEqual(notifs[0]["resource_type"], "resident_feedback")
        self.assertEqual(notifs[0]["event_type"], "feedback_updated")
        self.assertIn("Food packs and blankets", notifs[0]["message"])

        # Export CSV works for staff and neutralizes formula injection
        export_res = self.client.get(
            "/api/resident-feedback/export",
            headers=self._auth_header(1, "admin"),
        )
        self.assertEqual(export_res.status_code, 200)
        csv_text = export_res.data.decode("utf-8")
        self.assertIn("Building", csv_text)
        self.assertIn("Building A - Science Wing", csv_text)
        self.assertIn("'=CMD|", csv_text)

        # Export blocked for residents
        export_resident = self.client.get(
            "/api/resident-feedback/export",
            headers=self._auth_header(11, "resident"),
        )
        self.assertEqual(export_resident.status_code, 403)

        # DELETE route must not exist (audit integrity)
        del_res = self.client.delete(
            f"/api/resident-feedback/{fb_id}",
            headers=self._auth_header(1, "admin"),
        )
        self.assertEqual(del_res.status_code, 405)

    def test_staff_list_orders_new_then_reviewed_then_addressed(self):
        now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        db.session.add_all([
            ResidentFeedback(
                resident_account_id=11,
                resident_id=1,
                category="experience",
                message="Oldest addressed item",
                status="addressed",
                created_at=now,
            ),
            ResidentFeedback(
                resident_account_id=11,
                resident_id=1,
                category="facility_condition",
                message="Reviewed item",
                status="reviewed",
                created_at=now - datetime.timedelta(minutes=5),
            ),
            ResidentFeedback(
                resident_account_id=11,
                resident_id=1,
                category="need_request",
                message="New item should appear first",
                status="new",
                created_at=now - datetime.timedelta(minutes=10),
            ),
        ])
        db.session.commit()

        res = self.client.get(
            "/api/resident-feedback",
            headers=self._auth_header(1, "admin"),
        )
        self.assertEqual(res.status_code, 200)
        statuses = [item["status"] for item in res.get_json()["feedback"]]
        self.assertEqual(statuses, ["new", "reviewed", "addressed"])


if __name__ == "__main__":
    unittest.main()
