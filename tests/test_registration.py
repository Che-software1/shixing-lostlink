"""Run with: python -m unittest discover -s tests (requires httpx)."""
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend import db, main


class RegistrationTest(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(engine.dispose)
        db.Base.metadata.create_all(engine)
        self.sessions = sessionmaker(bind=engine, expire_on_commit=False)
        self.enterContext(patch.object(main, "SessionLocal", self.sessions))
        self.client = TestClient(main.app, base_url="https://example.test")
        self.addCleanup(self.client.close)
        self.payload = dict(real_name="  合成同学  ", student_id="demo-042", phone="+12025550101",
                            qq="123456789", password="Example123")

    def test_register_and_use_student_login_without_exposing_private_fields(self):
        response = self.client.post("/api/auth/register", json=self.payload)
        self.assertEqual(response.status_code, 200)
        account = response.json()
        self.assertTrue(account["user"]["nickname"].startswith("拾星同学·"))
        with self.sessions() as session:
            student = session.get(db.User, account["user"]["id"])
            self.assertEqual((student.real_name, student.student_id, student.phone, student.qq),
                             ("合成同学", "DEMO-042", "+12025550101", "123456789"))
            self.assertTrue(main.check_password(self.payload["password"], student.password_hash))
            self.assertEqual(student.contact, "")
        profile = self.client.get("/api/me", headers={"Authorization": "Bearer " + account["token"]}).json()
        for field in ("real_name", "student_id", "phone", "qq", "password", "password_hash"):
            self.assertNotIn(field, account["user"])
            self.assertNotIn(field, profile)
        self.assertEqual(self.client.post("/api/auth/login", json={
            "phone": self.payload["phone"], "password": self.payload["password"]
        }).status_code, 200)
        auth = {"student_id": "DEMO-042", "password": "Example123"}
        self.assertEqual(self.client.post("/api/auth/student-login", json=auth).status_code, 200)
        self.assertEqual(self.client.post("/api/auth/login", json={
            "nickname": account["user"]["nickname"], "password": auth["password"]
        }).status_code, 200)
        self.assertEqual(self.client.post("/api/auth/register", json={
            **self.payload, "student_id": "DEMO-042"
        }).status_code, 409)

    def test_missing_or_blank_name_does_not_create_an_account(self):
        missing = {key: value for key, value in self.payload.items() if key != "real_name"}
        for payload, status in ((missing, 422), ({**self.payload, "real_name": " \t　"}, 400),
                                ({**self.payload, "real_name": "测" * 51}, 400),
                                ({**self.payload, "real_name": "测\n试"}, 400)):
            with self.subTest(status=status):
                response = self.client.post("/api/auth/register", json=payload)
                self.assertEqual(response.status_code, status)
        with self.sessions() as session:
            self.assertEqual(session.query(db.User).count(), 0)

    def test_validation_redacts_values_and_legacy_login_still_works(self):
        bad = self.client.post("/api/auth/register", json={**self.payload, "phone": 12345678})
        self.assertEqual(bad.status_code, 422)
        self.assertNotIn("12345678", bad.text)
        for index, (attr, value) in enumerate({
            "student_id": "a!", "phone": "+86123", "qq": "012345", "password": "short",
        }.items(), start=1):
            with self.subTest(attr=attr):
                payload = {
                    **self.payload,
                    "student_id": f"demo-{100 + index}",
                    "phone": f"+120255502{index:02d}",
                    "qq": str(200000 + index),
                }
                payload[attr] = value
                self.assertEqual(self.client.post("/api/auth/register", json=payload).status_code, 400)
        with self.sessions.begin() as session:
            session.add(db.User(id="old", nickname="旧同学", password_hash=main.hash_password("legacy"), contact=""))
        self.assertEqual(self.client.post("/api/auth/login", json={
            "nickname": "旧同学", "password": "legacy"
        }).status_code, 200)

    def test_remote_http_does_not_accept_student_credentials(self):
        client = TestClient(main.app, base_url="http://example.test")
        self.addCleanup(client.close)
        self.assertEqual(client.post("/api/auth/register", json=self.payload).status_code, 403)
        self.assertEqual(client.post("/api/auth/student-login", json=self.payload).status_code, 403)
