import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend import db, main


class LostFoundFlow(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(engine.dispose)
        db.Base.metadata.create_all(engine)
        sessions = sessionmaker(bind=engine, expire_on_commit=False)
        self.enterContext(patch.object(main, "SessionLocal", sessions))
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(main, "UPLOAD_DIR", Path(folder)))
        self.client = TestClient(main.app, base_url="https://test.local")
        self.addCleanup(self.client.close)
        with sessions() as session:
            for name in ("finder", "owner", "other"):
                session.add(db.User(id=name, nickname=name, password_hash="unused"))
                session.flush()
                session.add(db.SessionToken(token=name, user_id=name))
            session.commit()
        photo = io.BytesIO()
        Image.new("RGB", (20, 20)).save(photo, "PNG")
        self.photo = photo.getvalue()

    def call(self, method, path, user, **kwargs):
        return self.client.request(method, "/api/" + path, headers={"Authorization": "Bearer " + user}, **kwargs)

    def post_item(self, kind, user, place="", photo=None, desc="黑色折叠雨伞"):
        files = {"image": ("umbrella.png", photo, "image/png")} if photo is not None else None
        return self.call("POST", "items", user, data=dict(kind=kind, place=place, category="umbrella",
                         color="黑色", desc=desc), files=files)

    def test_required_fields(self):
        for place, photo, desc in [("", self.photo, "雨伞"), ("图书馆", None, "雨伞"),
                                   ("图书馆", b"invalid", "雨伞"), ("图书馆", self.photo, " ")]:
            self.assertEqual(self.post_item("found", "finder", place, photo, desc).status_code, 400)
        self.assertEqual(self.post_item("lost", "owner", desc=" ").status_code, 400)
        self.assertEqual(self.post_item("lost", "owner").status_code, 200)

    def test_found_first_and_manual_chat(self):
        found = self.post_item("found", "finder", "图书馆", self.photo).json()["item"]
        self.assertTrue(found["image"])
        self.assertIn(found["id"], [r["id"] for r in self.client.get("/api/items").json()["items"]])
        self.assertEqual(self.call("GET", "connections", "owner").json(), [])
        req = self.call("POST", f"items/{found['id']}/connect", "owner").json()
        key = req["id"]
        self.assertEqual(self.call("POST", f"items/{found['id']}/connect", "owner").json()["id"], key)
        path = f"connections/{key}"
        self.assertEqual(self.call("POST", path + "/messages", "owner", json={"content":"hello"}).status_code, 404)
        self.assertEqual(self.call("POST", path + "/review", "owner", json={"action":"accept"}).status_code, 409)
        self.assertEqual(self.call("POST", path + "/review", "finder", json={"action":"accept"}).status_code, 200)
        self.assertEqual(self.call("POST", path + "/messages", "owner", json={"content":"伞柄是什么颜色？"}).status_code, 200)
        result = self.call("GET", path + "/messages", "finder").json()
        self.assertEqual(result["messages"][0]["content"], "伞柄是什么颜色？")
        self.assertFalse(result["messages"][0]["mine"])
        self.assertEqual(self.call("GET", path + "/messages", "other").status_code, 404)
        self.post_item("lost", "owner", "图书馆")
        self.check_recommendation(found["id"])

    def check_recommendation(self, found_id):
        notes = self.call("GET", "notifications", "owner").json()["notifications"]
        self.assertEqual([n["match_item_id"] for n in notes], [found_id])
        self.assertEqual(self.call("GET", "notifications", "finder").json()["notifications"], [])

    def test_lost_first_and_decline(self):
        self.post_item("lost", "owner", "图书馆")
        found = self.post_item("found", "finder", "图书馆", self.photo).json()["item"]
        self.check_recommendation(found["id"])
        self.assertEqual(self.call("GET", "connections", "owner").json(), [])
        req = self.call("POST", f"items/{found['id']}/connect", "owner").json()
        path = f"connections/{req['id']}"
        self.assertEqual(self.call("POST", path + "/review", "finder", json={"action":"reject"}).status_code, 200)
        self.assertEqual(self.call("GET", path + "/messages", "owner").status_code, 404)
