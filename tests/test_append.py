"""Real PostgreSQL checks. Each test uses a private schema rolled back at teardown."""
import io
import json
import os
import unittest
from contextlib import ExitStack, contextmanager
from unittest.mock import patch
from uuid import uuid4

from local_runtime import environment

environment()
import psycopg
from fastapi import HTTPException
from PIL import Image
from psycopg import sql
from psycopg.rows import dict_row
from starlette.datastructures import UploadFile
from starlette.requests import Request
from starlette.responses import Response

from driver import db, web


@unittest.skipUnless(os.getenv("DRIVER_TEST_DATABASE_URL"), "requires DRIVER_TEST_DATABASE_URL")
class AppendTests(unittest.TestCase):
    def setUp(self):
        self.conn = psycopg.connect(os.environ["DRIVER_TEST_DATABASE_URL"], row_factory=dict_row)
        self.addCleanup(self.conn.close)
        self.addCleanup(self.conn.rollback)
        schema = sql.Identifier("test_append_" + uuid4().hex)
        self.conn.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
        self.conn.execute(sql.SQL("SET LOCAL search_path TO {}").format(schema))

        @contextmanager
        def connection():
            with self.conn.transaction():
                yield self.conn

        stack = self.enterContext(ExitStack())
        stack.enter_context(patch.object(db, "connect", connection))
        stack.enter_context(patch.object(web, "connect", connection))
        self.models = {r: {"version": r + "1"} for r in ("A", "B")}
        stack.enter_context(patch.object(web, "ready_models", return_value=self.models))
        db.initialize()
        self.request = Request({"type": "http", "scheme": "https", "server": ("127.0.0.1", 50801),
                                "client": ("127.0.0.1", 43000), "path": "/", "query_string": b"",
                                "headers": [(b"host", b"demo.example"), (b"cookie", b"driver_photos=" + b"a"*64)]})
        out = io.BytesIO()
        Image.new("RGB", (10, 10)).save(out, "PNG")
        self.image = out.getvalue()

    def uploads(self, count, invalid_last=False):
        ids = [str(uuid4()) for _ in range(count)]
        order = json.dumps([{"id": ident, "name": f"{i}.png"} for i, ident in enumerate(ids)])
        files = [UploadFile(io.BytesIO(self.image), filename=ident) for ident in ids]
        if invalid_last:
            files[-1] = UploadFile(io.BytesIO(b"invalid"), filename=ids[-1])
        return files, order

    def new_case(self, count, driver="운전자 01"):
        files, order = self.uploads(count)
        ident = web.create(self.request, Response(), files, order, "관찰", driver)["id"]
        self.conn.execute("UPDATE image_comparisons SET state='completed',processed=%s WHERE id=%s", (count, ident))
        self.conn.execute("""UPDATE comparison_photos SET results='{"A":{"score":100},"B":{"score":100}}'
                             WHERE comparison_id=%s""", (ident,))
        return ident

    def test_old_confidence_holds_update_scores_and_ema_once(self):
        ident = self.new_case(2)
        rules = dict(web.RULES, version="image-ema-v1", confidence=.7)
        self.conn.execute("UPDATE image_comparisons SET rules=%s WHERE id=%s", (web.Jsonb(rules), ident))
        low = {"score": None, "reason": "신뢰도 기준 미달", "probabilities": [.4, .6] + [0.] * 8}
        excluded = {"score": None, "reason": "운전자 없음"}
        safe = {"label": 0, "score": 100}
        for pos, results in enumerate([{"A": safe, "B": safe}, {"A": low, "B": excluded}], 1):
            self.conn.execute("UPDATE comparison_photos SET results=%s WHERE comparison_id=%s AND position=%s",
                              (web.Jsonb(results), ident, pos))
        db.upgrade_photo_scores(self.conn)
        updated = web.detail(ident, self.request)
        self.assertEqual(updated["rules"]["version"], web.RULES["version"])
        second = updated["photos"][1]["results"]
        self.assertEqual((second["A"]["score"], second["A"]["confidence"]), (0, .6))
        self.assertEqual(second["B"], excluded)
        self.assertEqual(updated["summary"]["models"]["A"]["valid"], 2)
        self.assertAlmostEqual(updated["summary"]["models"]["A"]["ema"], 100 * .7 / 1.7)
        self.assertEqual(updated["summary"]["models"]["B"]["ema"], 100)
        self.assertEqual(updated["summary"]["common"]["count"], 1)
        db.upgrade_photo_scores(self.conn)
        self.assertEqual(web.detail(ident, self.request), updated)

    def test_rescore_updates_only_selected_bundle_and_keeps_predictions(self):
        from driver.comparison import compare, decision

        selected = self.new_case(3)
        other = self.new_case(3)
        old = dict(web.RULES, safe=70, ordinary=45, alpha=.5, risks=[30] * 10, cam_method="saved-cam")
        def probs(label):
            return [float(i == label) for i in range(10)]

        held = {"score": None, "reason": "모델 추론 오류"}
        before = [{"results": {"A": decision(probs(a), old), "B": held if b is None else decision(probs(b), old)}}
                  for a, b in [(0, 1), (6, None), (1, 0)]]
        for ident in (selected, other):
            self.conn.execute("UPDATE image_comparisons SET rules=%s,summary=%s WHERE id=%s",
                              (web.Jsonb(old), web.Jsonb(compare(before, old)), ident))
            for pos, photo in enumerate(before, 1):
                self.conn.execute("UPDATE comparison_photos SET results=%s WHERE comparison_id=%s AND position=%s",
                                  (web.Jsonb(photo["results"]), ident, pos))
        web.pin(selected, True, self.request)
        visitor = Request({**self.request.scope, "headers": [(b"host", b"demo.example")]})
        self.assertTrue(web.detail(selected, visitor)["rules_changed"])
        self.assertTrue(web.detail(selected, visitor)["can_manage"])
        with self.assertRaises(HTTPException) as stale_count:
            web.rescore(selected, self.request, 2)
        self.assertEqual(stale_count.exception.status_code, 409)
        untouched = web.detail(other, self.request)
        self.assertEqual(web.rescore(selected, visitor, 3), {"changed": True})
        updated = web.detail(selected, self.request)
        self.assertFalse(updated["rules_changed"])
        event = updated["events"][0]
        self.assertEqual(event["kind"], "rescored")
        self.assertEqual(event["details"]["previous_rules"], old)
        self.assertEqual(event["details"]["rules"], updated["rules"])
        self.assertEqual(event["details"]["photo_count"], 3)
        self.assertIsNotNone(event["occurred_at"].tzinfo)
        self.assertEqual(updated["rules"]["cam_method"], "saved-cam")
        expected = [{"results": {"A": decision(probs(a), web.RULES),
                                 "B": held if b is None else decision(probs(b), web.RULES)}}
                    for a, b in [(0, 1), (6, None), (1, 0)]]
        self.assertEqual([p["results"] for p in updated["photos"]], [p["results"] for p in expected])
        self.assertEqual(updated["summary"], json.loads(json.dumps(compare(expected, web.RULES))))
        self.assertLess(updated["summary"]["models"]["A"]["change"], 0)
        self.assertGreater(updated["summary"]["models"]["B"]["change"], 0)
        self.assertEqual(web.rescore(selected, self.request, 3), {"changed": False})
        self.assertEqual(web.detail(selected, self.request)["events"], updated["events"])
        self.assertEqual(web.detail(other, self.request), untouched)

    def test_rescore_rolls_back_if_a_later_prediction_is_missing(self):
        ident = self.new_case(2)
        self.conn.execute("UPDATE image_comparisons SET rules=%s WHERE id=%s",
                          (web.Jsonb(dict(web.RULES, safe=web.RULES["safe"] - 1)), ident))
        result = {"label": 0, "score": 1}
        self.conn.execute("UPDATE comparison_photos SET results=%s WHERE comparison_id=%s AND position=1",
                          (web.Jsonb({"A": result, "B": result}), ident))
        before = web.detail(ident, self.request)
        with self.assertRaises(HTTPException) as invalid:
            web.rescore(ident, self.request, 2)
        self.assertEqual(invalid.exception.status_code, 409)
        self.assertEqual(web.detail(ident, self.request), before)

    def test_test_log_covers_creation_append_completion_and_replays(self):
        from unittest.mock import Mock
        from driver.image_worker import process_comparison

        files, order = self.uploads(1)
        ident = web.create(self.request, Response(), files, order, "로그 확인", "")["id"]
        predictors = {role: Mock() for role in ("A", "B")}
        for predictor in predictors.values():
            predictor.predict_batch.return_value = [[1.0] + [0.0] * 9]
        job = web.detail(ident, self.request)
        process_comparison(self.conn, job, predictors, self.models, lambda: None)
        first = web.detail(ident, self.request)
        self.assertEqual([e["kind"] for e in first["events"]], ["completed", "submitted"])
        self.assertGreaterEqual(first["events"][0]["occurred_at"], first["events"][1]["occurred_at"])
        process_comparison(self.conn, job, predictors, self.models, lambda: None)
        self.assertEqual(web.detail(ident, self.request)["events"], first["events"])
        files, order = self.uploads(1)
        batch = uuid4()
        web.append_photos(ident, self.request, files, order, batch, 1, "")
        web.append_photos(ident, self.request, files, order, batch, 1, "")
        job = web.detail(ident, self.request)
        process_comparison(self.conn, job, predictors, self.models, lambda: None)
        events = web.detail(ident, self.request)["events"]
        self.assertEqual([e["kind"] for e in events], ["completed", "photos_added", "completed", "submitted"])
        self.assertEqual((events[1]["details"]["added_count"], events[1]["details"]["photo_count"]), (1, 2))
        visitor = Request({**self.request.scope, "headers": [(b"host", b"demo.example")]})
        self.assertEqual(web.detail(ident, visitor)["events"], events)
        self.assertTrue(web.detail(ident, visitor)["can_manage"])
        web.delete_case(ident, self.request)
        self.assertEqual(self.conn.execute("SELECT count(*) AS n FROM comparison_events").fetchone()["n"], 0)

    def test_old_test_log_migrates_known_times_once(self):
        ident = self.new_case(1)
        self.conn.execute("DELETE FROM comparison_events WHERE comparison_id=%s", (ident,))
        self.conn.execute("""UPDATE image_comparisons SET created=now()-interval '2 days',
                             last_added=now()-interval '1 day' WHERE id=%s""", (ident,))
        db.initialize()
        case = web.detail(ident, self.request)
        self.assertEqual([(e["kind"], e["occurred_at"]) for e in case["events"]],
                         [("legacy_photos_added", case["last_added"]), ("legacy_created", case["created"])])
        db.initialize()
        self.assertEqual(web.detail(ident, self.request)["events"], case["events"])

    def test_reanalysis_replaces_predictions_and_cams_with_current_models(self):
        from unittest.mock import Mock
        from driver.image_worker import process_comparison

        ident = self.new_case(2)
        other = self.new_case(1)
        before = web.detail(ident, self.request)
        untouched = web.detail(other, self.request)
        old_photo = before["photos"][0]["id"]
        self.conn.execute("""INSERT INTO comparison_heatmaps(photo_id,role,method,state,image)
                             VALUES (%s,'A',%s,'ready',%s)""", (old_photo, web.CAM_METHOD, b"old-overlay"))
        self.models["B"] = {"version": "B-new"}
        request_id = uuid4()
        self.assertEqual(web.reanalyze(ident, self.request, request_id, 2), {"id": ident})
        queued = web.detail(ident, self.request)
        self.assertEqual((queued["state"], queued["processed"], queued["summary"]), ("queued", 0, None))
        self.assertEqual(queued["models"]["B"]["version"], "B-new")
        self.assertEqual(queued["rules"], dict(web.RULES, cam_method=web.CAM_METHOD))
        self.assertEqual([p["id"] for p in before["photos"]], [p["id"] for p in queued["photos"]])
        self.assertEqual([p["metadata"] for p in before["photos"]], [p["metadata"] for p in queued["photos"]])
        self.assertTrue(all(p["results"] is None for p in queued["photos"]))
        self.assertEqual(self.conn.execute("SELECT count(*) AS n FROM comparison_heatmaps").fetchone()["n"], 0)
        event = queued["events"][0]
        self.assertEqual(event["kind"], "reanalysis_requested")
        self.assertEqual((event["details"]["previous_versions"]["B"], event["details"]["versions"]["B"]), ("B1", "B-new"))
        with self.assertRaises(HTTPException) as duplicate_job:
            web.reanalyze(ident, self.request, uuid4(), 2)
        self.assertEqual(duplicate_job.exception.status_code, 409)
        self.assertEqual(web.reanalyze(ident, self.request, request_id, 2), {"id": ident})
        self.assertEqual(web.detail(ident, self.request)["events"], queued["events"])
        predictors = {role: Mock() for role in ("A", "B")}
        for predictor in predictors.values():
            predictor.predict_batch.return_value = [[0.0, 1.0] + [0.0] * 8]
        process_comparison(self.conn, queued, predictors, self.models, lambda: None)
        complete = web.detail(ident, self.request)
        for role, predictor in predictors.items():
            self.assertEqual(predictor.predict_batch.call_count, 2)
            self.assertEqual(complete["summary"]["models"][role]["ema"], 0)
        self.assertEqual(web.reanalyze(ident, self.request, request_id, 2), {"id": ident})
        self.assertEqual(web.detail(ident, self.request), complete)
        self.assertEqual(web.detail(other, self.request), untouched)
        # A fresh request can rerun even when model versions and score rules match.
        web.reanalyze(ident, self.request, uuid4(), 2)
        self.assertEqual(web.detail(ident, self.request)["state"], "queued")

    def test_shared_reanalysis_readiness_photo_count_and_active_cam_guards(self):
        ident = self.new_case(1)
        web.pin(ident, True, self.request)
        before = web.detail(ident, self.request)
        visitor = Request({**self.request.scope, "headers": [(b"host", b"demo.example")]})
        self.assertTrue(web.detail(ident, visitor)["can_manage"])
        with self.assertRaises(HTTPException) as stale:
            web.reanalyze(ident, visitor, uuid4(), 2)
        self.assertEqual(stale.exception.status_code, 409)
        with patch.object(web, "ready_models", return_value={"A":{"version":"A1"},"B":{"error":"loading"}}):
            with self.assertRaises(HTTPException) as starting:
                web.reanalyze(ident, visitor, uuid4(), 1)
        self.assertEqual(starting.exception.status_code, 503)
        self.assertEqual(web.detail(ident, self.request), before)
        photo = before["photos"][0]["id"]
        self.conn.execute("INSERT INTO comparison_heatmaps(photo_id,role,method) VALUES (%s,'A',%s)",
                          (photo, web.CAM_METHOD))
        with self.assertRaises(HTTPException) as active_cam:
            web.reanalyze(ident, visitor, uuid4(), 1)
        self.assertEqual(active_cam.exception.status_code, 409)
        self.assertEqual(web.detail(ident, self.request), before)
        self.conn.execute("UPDATE comparison_heatmaps SET state='failed' WHERE photo_id=%s", (photo,))
        self.conn.execute("UPDATE image_comparisons SET state='failed' WHERE id=%s", (ident,))
        web.reanalyze(ident, visitor, uuid4(), 1)
        self.assertEqual(web.detail(ident, self.request)["state"], "queued")
        with self.assertRaises(HTTPException) as premature_cam:
            web.cam(ident, photo, "A", self.request)
        self.assertEqual(premature_cam.exception.status_code, 409)

    def test_preview_matches_inference_geometry_and_access(self):
        from torchvision import transforms
        image = Image.linear_gradient("L").resize((137, 95)).convert("RGB")
        self.image = web.encode(image, "PNG")
        self.models["A"]["input_spec"] = {"size": 384, "zoom": 415}
        self.models["B"]["input_spec"] = {"size": 224, "zoom": 224}
        ident = self.new_case(1)
        photo = web.detail(ident, self.request)["photos"][0]["id"]
        self.conn.execute("UPDATE comparison_photos SET results=%s WHERE id=%s",
                          (web.Jsonb({"A": {"label": 0}, "B": {"label": 1}}), photo))
        for view, scale in [("full", 384), ("zoom", 415)]:
            response = web.photo_input(ident, photo, "A", view, self.request)
            expected = transforms.CenterCrop(384)(transforms.Resize((scale, scale))(image))
            with Image.open(io.BytesIO(response.body)) as preview:
                self.assertEqual(preview.size, expected.size)
                self.assertEqual(preview.tobytes(), expected.tobytes())
        with self.assertRaises(HTTPException) as no_zoom:
            web.photo_input(ident, photo, "B", "zoom", self.request)
        self.assertEqual(no_zoom.exception.status_code, 404)
        visitor = Request({**self.request.scope, "headers": [(b"host", b"demo.example")]})
        response = web.photo_input(ident, photo, "A", "full", visitor)
        self.assertEqual(response.body, web.photo_input(ident, photo, "A", "full", self.request).body)
        other_case = self.new_case(1)
        with self.assertRaises(HTTPException) as mismatched:
            web.photo_input(other_case, photo, "A", "full", visitor)
        self.assertEqual(mismatched.exception.status_code, 404)

    def test_removed_quality_filter_retries_dark_photo_and_preserves_manual_exclusion(self):
        from unittest.mock import Mock
        from driver.image_worker import process_comparison

        ident = self.new_case(2)
        photos = web.detail(ident, self.request)["photos"]
        legacy = dict(web.RULES, version="image-ema-v2", quality={"min_brightness": 16}, safe=79)
        self.conn.execute("UPDATE image_comparisons SET rules=%s WHERE id=%s", (web.Jsonb(legacy), ident))
        for photo, reason, excluded in zip(photos, ["어둡거나 불분명한 사진", "운전자 없음"], ["", "운전자 없음"]):
            results = {role: {"score": None, "reason": reason} for role in ("A", "B")}
            self.conn.execute("UPDATE comparison_photos SET results=%s,metadata=metadata || %s WHERE id=%s",
                              (web.Jsonb(results), web.Jsonb({"exclude": excluded}), photo["id"]))
        db.upgrade_photo_scores(self.conn)
        case = web.detail(ident, self.request)
        self.assertEqual((case["state"], case["rules"]["safe"]), ("queued", 79))
        self.assertNotIn("quality", case["rules"])
        self.assertIsNone(case["photos"][0]["results"])
        self.assertEqual(case["photos"][1]["results"]["A"]["reason"], "운전자 없음")
        predictors = {role: Mock() for role in ("A", "B")}
        for model in predictors.values():
            model.predict_batch.return_value = [[1.0] + [0.0]*9]
        process_comparison(self.conn, case, predictors, self.models, lambda: None)
        result = web.detail(ident, self.request)
        for role in predictors:
            predictors[role].predict_batch.assert_called_once()
            self.assertEqual(result["photos"][0]["results"][role]["score"], 100)
            self.assertEqual(result["summary"]["models"][role]["valid"], 1)
        self.assertFalse(any(route.path.endswith("/quality") for route in web.app.routes))

    def test_all_submitted_photos_are_analyzed_including_old_upload_payloads(self):
        from unittest.mock import Mock
        from driver.image_worker import process_comparison

        files, order = self.uploads(2)
        items = json.loads(order)
        items[1]["exclude"] = "운전자 없음"
        ident = web.create(self.request, Response(), files, json.dumps(items), "전체 분석", "")["id"]
        initial = web.detail(ident, self.request)
        self.assertTrue(all("exclude" not in p["metadata"] for p in initial["photos"]))
        predictors = {role: Mock() for role in ("A", "B")}
        for predictor in predictors.values():
            predictor.predict_batch.return_value = [[1.0] + [0.0]*9]
        process_comparison(self.conn, initial, predictors, self.models, lambda: None)
        scored = web.detail(ident, self.request)["summary"]["models"]
        for role in predictors:
            self.assertEqual(predictors[role].predict_batch.call_count, 2)
            self.assertEqual((scored[role]["valid"], scored[role]["last"]), (2, 2))

    def test_side_view_for_new_uploads_and_saved_photos(self):
        files, order = self.uploads(2)
        items = json.loads(order)
        items[0]["view"], items[1]["view"] = "측면", "새 측면"
        ident = web.create(self.request, Response(), files, json.dumps(items), "시점", "")["id"]
        photos = web.detail(ident, self.request)["photos"]
        self.assertEqual([p["metadata"]["view"] for p in photos], ["측면", "측면"])
        stored = self.conn.execute("SELECT metadata FROM comparison_photos WHERE id=%s", (photos[1]["id"],)).fetchone()
        self.assertEqual(stored["metadata"]["view"], "측면")
        self.conn.execute("UPDATE comparison_photos SET metadata=metadata || %s WHERE id=%s",
                          (web.Jsonb({"view": "새 측면"}), photos[1]["id"]))
        reopened = web.detail(ident, self.request)["photos"]
        self.assertEqual(reopened[1]["metadata"]["view"], "측면")

    def test_append_after_24_and_replay(self):
        ident = self.new_case(24)
        before = web.detail(ident, self.request)
        files, order = self.uploads(1)
        batch = uuid4()
        def send():
            return web.append_photos(ident, self.request, files, order, batch, 24, "")
        self.assertEqual(send(), {"id": ident})
        self.assertEqual(send(), {"id": ident})
        result = web.detail(ident, self.request)
        self.assertEqual(result["photos"][:-1], before["photos"])
        self.assertIsNone(result["photos"][-1]["results"])
        self.assertEqual((result["photo_count"], result["photos"][-1]["position"]), (25, 25))
        with self.assertRaises(HTTPException) as changed:
            web.append_photos(ident, self.request, files, order, uuid4(), 24, "")
        self.assertEqual(changed.exception.status_code, 409)

    def test_damaged_batch_rolls_back(self):
        ident = self.new_case(1, driver="")
        files, order = self.uploads(2, invalid_last=True)
        with self.assertRaises(HTTPException):
            web.append_photos(ident, self.request, files, order, uuid4(), 1, "운전자 02")
        record = web.detail(ident, self.request)
        self.assertEqual((record["driver_name"], record["state"], len(record["photos"])), ("", "completed", 1))

    def test_old_model_continues_in_shared_copy(self):
        original = self.new_case(1, driver="")
        web.pin(original, True, self.request)
        before = web.detail(original, self.request)
        self.models["B"] = {"version": "B2"}
        files, order = self.uploads(1)
        batch = uuid4()
        params = (original, self.request, files, order, batch, 1, "운전자 02")
        target = web.append_photos(*params)["id"]
        self.assertNotEqual(target, original)
        self.assertEqual(web.append_photos(*params)["id"], target)
        self.assertEqual(web.detail(original, self.request), before)
        row = web.detail(target, self.request)
        self.assertEqual((row["driver_name"], row["photo_count"], row["pinned"]), ("운전자 02", 2, False))
        self.assertEqual(row["models"]["B"]["version"], "B2")
        self.assertTrue(all(p["results"] is None for p in row["photos"]))
        self.conn.execute("UPDATE image_comparisons SET expires=now()-interval '1 day' WHERE id=%s", (target,))
        self.assertEqual([r["id"] for r in web.history(self.request, offset=0, driver="02")], [target])
        web.delete_case(target, self.request)
        self.assertEqual(self.conn.execute("SELECT count(*) AS n FROM comparison_appends").fetchone()["n"], 0)

    def test_all_visitors_share_results_and_management(self):
        visitor = Request({**self.request.scope, "headers": [
            (b"host", b"demo.example"), (b"cookie", b"driver_photos=" + b"b"*64)]})
        anonymous = Request({**self.request.scope, "headers": [(b"host", b"demo.example")]})
        host = Request({**self.request.scope, "headers": [(b"host", b"localhost")]})
        featured = self.new_case(1)
        web.pin(featured, True, self.request)
        files, order = self.uploads(1)
        newer = web.create(visitor, Response(), files, order, "다른 방문자의 분석", "")["id"]
        self.conn.execute("INSERT INTO comparison_dismissals(browser_key,comparison_id) VALUES (%s,%s)",
                          (web.browser_key(visitor), featured))
        expected = [featured, newer]
        for request in (self.request, visitor, anonymous, host):
            for shared in (False, True):
                rows = web.history(request, offset=0, driver="", shared=shared)
                self.assertEqual([r["id"] for r in rows], expected)
                self.assertTrue(rows[0]["showcase"])
                self.assertTrue(all(r["can_manage"] and not r["can_dismiss"] and "browser_key" not in r for r in rows))
            for ident in expected:
                self.assertEqual(web.detail(ident, request)["id"], ident)
        self.assertTrue(web.detail(newer, visitor)["can_manage"])
        self.assertTrue(web.detail(newer, self.request)["can_manage"])
        self.assertTrue(web.detail(featured, visitor)["can_manage"])
        self.assertEqual(web.pin(featured, False, visitor), {"pinned": False, "showcase": False})
        self.assertEqual(web.pin(featured, True, anonymous), {"pinned": True, "showcase": True})
        with self.assertRaises(HTTPException) as no_private_hiding:
            web.dismiss_example(featured, visitor, Response())
        self.assertEqual(no_private_hiding.exception.status_code, 409)
        self.assertEqual([r["id"] for r in web.history(visitor, offset=0, driver="")], expected)
        self.assertEqual([r["id"] for r in web.history(anonymous, offset=0, driver="운전자")], [featured])
        self.assertEqual([r["id"] for r in web.history(anonymous, offset=1, driver="")], [newer])
        # Unpinning changes ordering and retention, never the audience.
        web.pin(featured, False, self.request)
        self.assertIn(featured, [r["id"] for r in web.history(anonymous, offset=0, driver="")])
        self.assertEqual(web.delete_case(featured, anonymous), {"deleted": True})
        self.assertEqual([r["id"] for r in web.history(anonymous, offset=0, driver="")], [newer])
        # Existing unnamed-test retention still applies to everyone.
        self.conn.execute("UPDATE image_comparisons SET expires=now()-interval '1 day' WHERE id=%s", (newer,))
        self.assertEqual(web.history(anonymous, offset=0, driver=""), [])
        with self.assertRaises(HTTPException):
            web.detail(newer, anonymous)

    def test_anonymous_visitors_can_read_shared_photos_and_cached_explanations(self):
        anonymous = Request({**self.request.scope, "headers": [(b"host", b"demo.example")]})
        ident = self.new_case(1)
        photo = web.detail(ident, self.request)["photos"][0]["id"]
        predictions = {r: {"label": 0, "score": 100} for r in ("A", "B")}
        self.conn.execute("UPDATE comparison_photos SET results=%s WHERE id=%s", (web.Jsonb(predictions), photo))
        self.assertEqual(web.photo_image(ident, photo, anonymous).body, web.photo_image(ident, photo, self.request).body)
        self.assertEqual(web.photo_image(ident, photo, anonymous, True).body, web.photo_image(ident, photo, self.request, True).body)
        jpeg = web.encode(Image.open(io.BytesIO(self.image)).convert("RGB"), "JPEG")
        self.conn.execute("""INSERT INTO comparison_heatmaps(photo_id,role,method,state,image)
                             VALUES (%s,'A',%s,'ready',%s)""", (photo, web.CAM_METHOD, jpeg))
        self.assertEqual(web.cam(ident, photo, "A", anonymous).body, jpeg)
        self.assertEqual(web.detail(ident, anonymous)["photos"][0]["results"], predictions)
        other = self.new_case(1)
        with self.assertRaises(HTTPException):
            web.photo_image(other, photo, anonymous)


    def test_different_visitors_append_with_shared_replay_and_stale_count_guard(self):
        from unittest.mock import Mock
        from driver.image_worker import process_comparison

        visitor = Request({**self.request.scope, "headers": [
            (b"host", b"demo.example"), (b"cookie", b"driver_photos=" + b"b"*64)]})
        anonymous = Request({**self.request.scope, "headers": [(b"host", b"demo.example")]})
        ident = self.new_case(1)
        self.conn.execute("UPDATE comparison_photos SET results=%s WHERE comparison_id=%s",
                          (web.Jsonb({r: {"label": 0, "score": 100} for r in ("A", "B")}), ident))
        files, order = self.uploads(1)
        batch = uuid4()
        self.assertEqual(web.append_photos(ident, visitor, files, order, batch, 1, ""), {"id": ident})
        self.assertEqual(web.append_photos(ident, anonymous, files, order, batch, 1, ""), {"id": ident})
        self.assertEqual(web.detail(ident, anonymous)["photo_count"], 2)
        next_files, next_order = self.uploads(1)
        with self.assertRaises(HTTPException) as stale:
            web.append_photos(ident, self.request, next_files, next_order, uuid4(), 1, "")
        self.assertEqual(stale.exception.status_code, 409)
        self.assertEqual(web.detail(ident, anonymous)["photo_count"], 2)
        predictors = {role: Mock() for role in ("A", "B")}
        for predictor in predictors.values():
            predictor.predict_batch.return_value = [[1.0] + [0.0] * 9]
        process_comparison(self.conn, web.detail(ident, anonymous), predictors, self.models, lambda: None)
        # Even after completion an outdated count must not append to a changed bundle.
        with self.assertRaises(HTTPException) as stale_after_completion:
            web.append_photos(ident, self.request, next_files, next_order, uuid4(), 1, "")
        self.assertEqual(stale_after_completion.exception.status_code, 409)
        fresh_batch = uuid4()
        self.assertEqual(web.append_photos(ident, anonymous, next_files, next_order, fresh_batch, 2, ""), {"id": ident})
        self.assertEqual(web.detail(ident, visitor)["photo_count"], 3)
