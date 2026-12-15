"""Only the two people in an approved claim can see resolved posts."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend import db, main


class ClaimVisibilityTest(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(engine.dispose)
        db.Base.metadata.create_all(engine)
        self.sessions = sessionmaker(bind=engine, expire_on_commit=False)
        self.enterContext(patch.object(main, "SessionLocal", self.sessions))
        self.temp_uploads = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_uploads.cleanup)
        self.enterContext(patch.object(main, "UPLOAD_DIR", Path(self.temp_uploads.name)))
        self.client = TestClient(main.app, base_url="https://example.test")
        self.addCleanup(self.client.close)

        with self.sessions.begin() as session:
            session.add_all([
                db.User(id="finder", nickname="捡到的人", password_hash="x", contact="finder-contact", qq="10001"),
                db.User(id="claimer", nickname="失主", password_hash="x", contact="claimer-contact", qq="10002"),
                db.User(id="outsider", nickname="其他同学", password_hash="x", contact="other-contact", qq="10003"),
            ])
            session.flush()
            session.add_all([
                db.SessionToken(token="finder-token", user_id="finder"),
                db.SessionToken(token="claimer-token", user_id="claimer"),
                db.SessionToken(token="outsider-token", user_id="outsider"),
            ])
            session.add_all([
                db.Item(
                    id="found-private", owner_id="finder", kind="found", category="bottle",
                    category_cn="水杯", title="蓝色水杯", desc="杯盖有贴纸", image="data/uploads/found-private.png",
                    status="claimed", synthetic=False, demo=False, display_name="捡到的人",
                ),
                db.Item(
                    id="lost-private", owner_id="claimer", kind="lost", category="bottle",
                    category_cn="水杯", title="丢失的蓝色水杯", desc="杯盖有贴纸", status="claimed",
                    synthetic=False, demo=False, display_name="失主",
                ),
                db.Item(
                    id="public-post", owner_id="outsider", kind="lost", category="keys",
                    category_cn="钥匙", title="钥匙串", desc="黑色钥匙扣", status="open",
                    synthetic=False, demo=False, display_name="其他同学",
                ),
            ])
            session.add(db.Claim(
                id="approved-claim", item_id="found-private", claimer_id="claimer",
                match_item_id="lost-private", answer="杯底有名字", score=0.9, status="approved",
            ))
            session.add_all([
                db.Notification(
                    id="allowed-note", user_id="claimer", item_id="found-private",
                    match_item_id="lost-private", title="认领通过", body="已经通过", score=1,
                ),
                db.Notification(
                    id="hidden-note", user_id="outsider", item_id="found-private",
                    match_item_id="public-post", title="旧匹配提醒", body="不应再看到", score=0.8,
                ),
            ])
        Path(self.temp_uploads.name, "found-private.png").write_bytes(b"private-photo-bytes")

    def headers(self, token):
        return {"Authorization": f"Bearer {token}"}

    def test_only_approved_pair_sees_claimed_items_in_plaza(self):
        anonymous = self.client.get("/api/items").json()
        outsider = self.client.get("/api/items", headers=self.headers("outsider-token")).json()
        finder = self.client.get("/api/items", headers=self.headers("finder-token")).json()
        claimer = self.client.get("/api/items", headers=self.headers("claimer-token")).json()

        self.assertEqual({item["id"] for item in anonymous["items"]}, {"public-post"})
        self.assertEqual({item["id"] for item in outsider["items"]}, {"public-post"})
        expected = {"found-private", "lost-private", "public-post"}
        self.assertEqual({item["id"] for item in finder["items"]}, expected)
        self.assertEqual({item["id"] for item in claimer["items"]}, expected)
        photo = next(item["image"] for item in finder["items"] if item["id"] == "found-private")
        self.assertTrue(photo.startswith("data:image/png;base64,"))

    def test_item_details_qq_and_photo_are_hidden_from_everyone_else(self):
        for headers in (None, self.headers("outsider-token")):
            response = self.client.get("/api/items/found-private", headers=headers)
            self.assertEqual(response.status_code, 404)
            matches = self.client.get("/api/items/found-private/matches", headers=headers)
            self.assertEqual(matches.status_code, 404)
            photo = self.client.get("/media/uploads/found-private.png", headers=headers)
            self.assertEqual(photo.status_code, 404)
        reveal = self.client.post("/api/items/found-private/reveal-qq", headers=self.headers("outsider-token"))
        self.assertEqual(reveal.status_code, 404)

        detail = self.client.get("/api/items/found-private", headers=self.headers("claimer-token"))
        self.assertEqual(detail.status_code, 200)
        self.assertTrue(detail.json()["item"]["image"].startswith("data:image/png;base64,"))
        photo = self.client.get("/media/uploads/found-private.png", headers=self.headers("claimer-token"))
        self.assertEqual(photo.status_code, 200)
        self.assertEqual(photo.content, b"private-photo-bytes")
        reveal = self.client.post("/api/items/found-private/reveal-qq", headers=self.headers("claimer-token"))
        self.assertEqual(reveal.status_code, 200)
        self.assertEqual(reveal.json()["qq"], "10001")

    def test_notifications_pointing_to_claimed_posts_are_pair_only(self):
        allowed = self.client.get("/api/notifications", headers=self.headers("claimer-token")).json()
        hidden = self.client.get("/api/notifications", headers=self.headers("outsider-token")).json()
        self.assertEqual([note["id"] for note in allowed["notifications"]], ["allowed-note"])
        self.assertEqual(hidden["notifications"], [])


if __name__ == "__main__":
    unittest.main()
