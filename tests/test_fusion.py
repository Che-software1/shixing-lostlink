"""分类发布、资料补全和查看 QQ 的限流。"""
import json
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend import db, main


class FusionTest(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(engine.dispose)
        db.Base.metadata.create_all(engine)
        self.sessions = sessionmaker(bind=engine, expire_on_commit=False)
        self.enterContext(patch.object(main, "SessionLocal", self.sessions))
        self.client = TestClient(main.app, base_url="https://example.test")
        self.addCleanup(self.client.close)

    def register(self, student_id="demo-100", qq="10001", name="测试学生"):
        phone = "+1202555" + str(int(student_id[-1], 36) + 1000)
        payload = {
            "real_name": name,
            "student_id": student_id,
            "phone": phone,
            "qq": qq,
            "password": "Example123",
        }
        response = self.client.post("/api/auth/register", json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body["user"]["profile_complete"])
        self.assertNotIn("qq", body["user"])
        body["phone"] = phone
        return body

    def auth(self, token):
        return {"Authorization": "Bearer " + token}

    def publish(self, token, **fields):
        data = {
            "kind": "found",
            "category": "scarf",
            "place": "教学东楼",
            "spot": "教东B1-301",
            "desc": "格子围巾",
            "color": "蓝色",
        }
        data.update(fields)
        files = {"image": ("found.png", b"found-test-photo", "image/png")} if data.get("kind") == "found" else None
        return self.client.post("/api/items", data=data, files=files, headers=self.auth(token))

    def test_register_requires_five_fields(self):
        base = {
            "real_name": "合成同学",
            "student_id": "demo-101",
            "phone": "+12025551001",
            "qq": "10086001",
            "password": "Example123",
        }
        for missing in ("real_name", "phone", "student_id", "qq", "password"):
            payload = dict(base)
            payload.pop(missing)
            response = self.client.post("/api/auth/register", json=payload)
            self.assertEqual(response.status_code, 422, missing)
            self.assertNotIn("10086001", response.text)
        for field, value in {"student_id": "a!", "qq": "0123", "password": "onlyletters"}.items():
            response = self.client.post("/api/auth/register", json={**base, field: value})
            self.assertEqual(response.status_code, 400, field)
        created = self.register("demo-101", "10086001")
        me = self.client.get("/api/me", headers=self.auth(created["token"]))
        self.assertEqual(me.status_code, 200)
        self.assertNotIn("qq", me.json())
        self.assertTrue(me.json()["profile_complete"])
        phone_login = self.client.post("/api/auth/login", json={
            "phone": created["phone"], "password": "Example123",
        })
        self.assertEqual(phone_login.status_code, 200, phone_login.text)
        self.assertEqual(phone_login.json()["user"]["id"], created["user"]["id"])
        self.assertEqual(
            self.client.post("/api/auth/login", json={"phone": created["phone"]}).status_code,
            422,
        )

    def test_old_user_completes_profile_and_publish_rules_differ(self):
        with self.sessions.begin() as session:
            session.add(db.User(id="old", nickname="旧同学", password_hash=main.hash_password("legacy"), contact=""))
        login = self.client.post("/api/auth/login", json={"nickname": "旧同学", "password": "legacy"})
        self.assertEqual(login.status_code, 200, login.text)
        token = login.json()["token"]
        self.assertFalse(login.json()["user"]["profile_complete"])
        blocked = self.publish(token, kind="lost", place="")
        self.assertEqual(blocked.status_code, 403, blocked.text)

        incomplete = self.client.post("/api/me/profile", headers=self.auth(token), json={
            "student_id": "old-01", "phone": "+12025550102", "qq": "",
        })
        self.assertEqual(incomplete.status_code, 400)

        saved = self.client.post("/api/me/profile", headers=self.auth(token), json={
            "student_id": "old-01", "phone": "+12025550102", "qq": "556677",
        })
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertTrue(saved.json()["user"]["profile_complete"])
        self.assertNotIn("556677", saved.text)
        nickname_login = self.client.post("/api/auth/login", json={"nickname": "旧同学", "password": "legacy"})
        self.assertEqual(nickname_login.status_code, 200)
        phone_login = self.client.post("/api/auth/login", json={"phone": "+12025550102", "password": "legacy"})
        self.assertEqual(phone_login.status_code, 200, phone_login.text)
        token = phone_login.json()["token"]

        lost = self.publish(token, kind="lost", place="", category="umbrella", desc="黑色折叠伞，伞柄有划痕", color="黑色")
        self.assertEqual(lost.status_code, 200, lost.text)
        self.assertEqual(lost.json()["item"]["place"], "")
        self.assertNotIn("qq", lost.json()["item"])
        missing_place = self.publish(token, kind="found", place="", category="umbrella")
        self.assertEqual(missing_place.status_code, 400, missing_place.text)
        other_place = self.publish(token, kind="found", place="其他", place_text="", category="card")
        self.assertEqual(other_place.status_code, 400)
        finder = self.register("demo-109", "778899", "捡到的人")
        found = self.publish(
            finder["token"], kind="found", category="umbrella", place="教学西楼", spot="A座门口",
            desc="黑色折叠伞，伞柄有划痕", color="黑色", when_label="近1天",
        )
        self.assertEqual(found.status_code, 200, found.text)
        self.assertTrue(found.json()["notifications"])
        self.assertGreaterEqual(found.json()["matches"][0]["score"], 0.55)

        listing = self.client.get("/api/items")
        blob = json.dumps(listing.json(), ensure_ascii=False)
        self.assertNotIn("556677", blob)
        for item in listing.json()["items"]:
            self.assertNotIn("qq", item)
            self.assertNotIn("real_name", item)
            self.assertNotIn("student_id", item)
        detail = self.client.get("/api/items/" + found.json()["item"]["id"])
        self.assertNotIn("556677", detail.text)
        self.assertTrue(detail.json()["contact_path"]["available"])

    def test_reveal_qq_is_rate_limited_and_absent_from_hall(self):
        owner = self.register("demo-201", "22223333", "发布者")
        viewer = self.register("demo-202", "33334444", "查看者")
        ids = []
        for key in ("card", "phone", "umbrella", "keys"):
            created = self.publish(owner["token"], category=key, desc=key, place="海天苑食堂")
            self.assertEqual(created.status_code, 200, created.text)
            ids.append(created.json()["item"]["id"])
        hall = self.client.get("/api/items?kind=found&place=海天苑食堂&category=certs")
        self.assertEqual(hall.status_code, 200, hall.text)
        self.assertEqual([item["category"] for item in hall.json()["items"]], ["card"])
        self.assertNotIn("22223333", hall.text)

        seen = []
        for item_id in ids[:3]:
            revealed = self.client.post("/api/items/" + item_id + "/reveal-qq", headers=self.auth(viewer["token"]))
            self.assertEqual(revealed.status_code, 200, revealed.text)
            self.assertEqual(revealed.json()["qq"], "22223333")
            seen.append(revealed.json()["remaining"])
        self.assertEqual(seen, [2, 1, 0])
        blocked = self.client.post("/api/items/" + ids[3] + "/reveal-qq", headers=self.auth(viewer["token"]))
        self.assertEqual(blocked.status_code, 429, blocked.text)
        self.assertNotIn("22223333", blocked.text)
        again = self.client.post("/api/items/" + ids[0] + "/reveal-qq", headers=self.auth(viewer["token"]))
        self.assertEqual(again.status_code, 200, again.text)
        self.assertEqual(again.json()["qq"], "22223333")

        own = self.client.post("/api/items/" + ids[0] + "/reveal-qq", headers=self.auth(owner["token"]))
        self.assertEqual(own.status_code, 200, own.text)
        self.assertTrue(own.json()["self"])

        with self.sessions.begin() as session:
            row = session.query(db.QqReveal).filter(db.QqReveal.item_id == ids[0]).one()
            row.created_at = datetime.now() - timedelta(hours=2)
        opened = self.client.post("/api/items/" + ids[3] + "/reveal-qq", headers=self.auth(viewer["token"]))
        self.assertEqual(opened.status_code, 200, opened.text)
        self.assertEqual(opened.json()["qq"], "22223333")

    def test_hall_time_filter(self):
        owner = self.register("demo-301", "44445555")
        now = datetime.now()
        recent = self.publish(
            owner["token"], category="bottle",
            time=now.strftime("%Y-%m-%d %H:%M"), place="云天苑食堂",
        )
        old_day = now - timedelta(days=40)
        old = self.publish(
            owner["token"], category="bottle",
            time=old_day.strftime("%Y-%m-%d %H:%M"), place="云天苑食堂",
        )
        self.assertEqual(recent.status_code, 200, recent.text)
        self.assertEqual(old.status_code, 200, old.text)
        week = self.client.get("/api/items?days=7&category=bottle")
        self.assertEqual(week.status_code, 200, week.text)
        self.assertEqual([item["id"] for item in week.json()["items"]], [recent.json()["item"]["id"]])
        day = old_day.strftime("%Y-%m-%d")
        ranged = self.client.get(f"/api/items?date_from={day}&date_to={day}&category=bottle")
        self.assertEqual([item["id"] for item in ranged.json()["items"]], [old.json()["item"]["id"]])
        lost = self.publish(owner["token"], kind="lost", category="pen", place="")
        self.assertEqual(lost.status_code, 200, lost.text)
        counts = self.client.get("/api/items?category=stationery").json()["counts"]
        self.assertEqual(counts["lost"], 1)
        self.assertEqual(counts["found"], 0)
