import hashlib
import io
import json
import os
import secrets
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel, BeforeValidator, Field, ValidationError
from psycopg.types.json import Jsonb
from starlette.formparsers import MultiPartException

from local_runtime import ROOT
from .comparison import ROLES, RULES, compare, score_label
from .db import connect, record_comparison_event, worker_status
from .model_views import input_image, saved_input_spec

MAX_FILES = 24
MAX_FILE = 10 * 1024 * 1024
MAX_BODY = 48 * 1024 * 1024
CAM_METHOD = "layer4-ensemble-v1"
BASE = "/api/image-comparisons"
VISIBLE = "(pinned OR driver_name <> '' OR expires>now())"
READABLE = VISIBLE + " AND (%s OR pinned OR browser_key=%s)"
EDITABLE = VISIBLE + " AND (%s OR browser_key=%s)"
COOKIE = "driver_photos"
LOOPBACK = {"localhost", "127.0.0.1", "::1"}

app = FastAPI(title="Driver Rating")
app.mount("/assets", StaticFiles(directory=ROOT / "web"), name="assets")


def browser_key(request: Request, response: Response | None = None):
    """Remember an uploader without a login. Only a digest is kept in PostgreSQL."""
    token = request.cookies.get(COOKIE, "")
    valid = len(token) == 64 and all(c in "0123456789abcdef" for c in token)
    if not valid:
        if response is None:
            return None
        token = secrets.token_hex(32)
        response.set_cookie(COOKIE, token, max_age=365 * 86400, httponly=True, samesite="lax",
                            secure=os.getenv("DRIVER_PUBLIC_SESSION") == "1" or request.url.scheme == "https")
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def access(request: Request):
    # The receiving socket is assigned by the launcher; it is independent of forwarded headers.
    server = request.scope.get("server")
    host_socket = server and str(server[1]) == os.getenv("DRIVER_LOCAL_PORT")
    local = bool((os.getenv("DRIVER_PUBLIC_SESSION") != "1" or host_socket)
                 and request.url.hostname in LOOPBACK and request.client and request.client.host in LOOPBACK
                 and not any(k in request.headers for k in ("forwarded", "x-forwarded-for", "x-forwarded-host")))
    return local, browser_key(request)


class RequestGuard:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith("/api/"):
            return await self.app(scope, receive, send)
        request = Request(scope)
        if request.headers.get("sec-fetch-site") == "cross-site" and request.method != "GET":
            return await JSONResponse({"detail": "동일 사이트에서 요청해 주세요."}, 403)(scope, receive, send)
        size = request.headers.get("content-length", "0")
        if not size.isdigit() or int(size) > MAX_BODY:
            return await JSONResponse({"detail": "묶음은 전송 크기 48 MiB 이하여야 합니다."}, 413)(scope, receive, send)
        consumed = 0

        async def limited():
            nonlocal consumed
            message = await receive()
            consumed += len(message.get("body", b""))
            if consumed > MAX_BODY:
                raise MultiPartException("묶음의 전송 한도 48 MiB를 초과했습니다.")
            return message

        async def private(message):
            if message["type"] == "http.response.start":
                message["headers"].append((b"cache-control", b"no-store"))
            await send(message)

        await self.app(scope, limited, private)


app.add_middleware(RequestGuard)


@app.get("/", include_in_schema=False)
def home(request: Request):
    page = FileResponse(ROOT / "web" / "index.html", headers={"Cache-Control": "no-store"})
    browser_key(request, page)
    return page


@app.get("/health")
def health():
    status = worker_status()
    return {"state": status["state"]}


@app.get("/api/admin/status")
def admin_status():
    return worker_status()


def camera_view(value):
    return "측면" if value == "새 측면" else value


class PhotoMeta(BaseModel):
    id: UUID
    name: str = Field(min_length=1, max_length=240)
    view: Annotated[Literal["미지정", "기존 옆 시점", "측면", "정면"], BeforeValidator(camera_view)] = "미지정"
    source: str = Field(default="", max_length=500)
    truth: int | None = Field(default=None, ge=0, le=9)


def encode(image, kind, **kwargs):
    out = io.BytesIO()
    image.save(out, format=kind, **kwargs)
    return out.getvalue()


def read_image(upload, index):
    stream = upload.file
    if stream.seek(0, 2) > MAX_FILE:
        raise HTTPException(413, f"{index}번 사진이 10 MiB를 초과합니다.")
    stream.seek(0)
    try:
        with Image.open(stream) as source:
            if source.format not in ("JPEG", "PNG") or getattr(source, "n_frames", 1) != 1:
                raise ValueError
            if source.width * source.height > 20_000_000:
                raise HTTPException(413, f"{index}번 사진이 2,000만 픽셀을 초과합니다.")
            rgb = ImageOps.exif_transpose(source).convert("RGB")
            rgb.info.clear()
            pixels = encode(rgb, "PNG", compress_level=2)
            rgb.thumbnail((320, 240))
            return pixels, encode(rgb, "JPEG", quality=82)
    except (OSError, ValueError, Image.DecompressionBombError, UnidentifiedImageError) as exc:
        raise HTTPException(422, f"{index}번 사진을 읽을 수 없습니다. JPG·PNG 파일을 확인하세요.") from exc


def ordered_uploads(files, order):
    try:
        raw = json.loads(order)
        if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_FILES:
            raise ValueError
        items = [PhotoMeta.model_validate(x) for x in raw]
    except (ValueError, TypeError, ValidationError) as exc:
        raise HTTPException(422, "1~24장의 사진과 올바른 순서가 필요합니다.") from exc
    uploads = {f.filename: f for f in files}
    ids = {str(m.id) for m in items}
    if len(files) != len(items) or len(ids) != len(items) or ids != set(uploads):
        raise HTTPException(422, "사진과 순서 목록이 일치하지 않습니다.")
    return items, uploads


def ready_models():
    ready = worker_status()
    if ready["state"] != "ready" or not any("version" in model for model in ready["model"].values()):
        raise HTTPException(503, "사용 가능한 모델이 없습니다. 잠시 후 다시 시도하세요.")
    return ready["model"]


def insert_photos(db, ident, items, uploads, previous_count):
    for pos, item in enumerate(items, previous_count + 1):
        pixels, thumbnail = read_image(uploads[str(item.id)], pos)
        db.execute("""INSERT INTO comparison_photos(id,comparison_id,position,name,metadata,pixels,thumbnail)
                      VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                   (uuid4(), ident, pos, item.name, Jsonb(item.model_dump(exclude={"id", "name"})), pixels, thumbnail))


@app.post(BASE, status_code=202)
def create(request: Request, response: Response, files: list[UploadFile] = File(), order: str = Form(),
           title: str = Form(max_length=120), driver_name: str = Form("", max_length=80)):
    items, uploads = ordered_uploads(files, order)
    models = ready_models()
    ident = uuid4()
    with connect() as db:
        db.execute("""INSERT INTO image_comparisons(id,title,driver_name,models,rules,photo_count,browser_key)
                      VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                   (ident, title.strip() or "사진 묶음", driver_name.strip(), Jsonb(models),
                    Jsonb(dict(RULES, cam_method=CAM_METHOD)), len(items), browser_key(request, response)))
        insert_photos(db, ident, items, uploads, 0)
        record_comparison_event(db, ident, "submitted", photo_count=len(items), rules=RULES)
    return {"id": ident}


@app.post(BASE + "/{ident}/photos", status_code=202)
def append_photos(ident: UUID, request: Request, files: list[UploadFile] = File(), order: str = Form(),
                  batch_id: UUID = Form(), base_count: int = Form(ge=1), driver_name: str = Form("", max_length=80)):
    items, uploads = ordered_uploads(files, order)
    with connect() as db:
        case = db.execute(f"SELECT * FROM image_comparisons WHERE id=%s AND {EDITABLE} FOR UPDATE",
                          (ident, *access(request))).fetchone()
        if not case:
            raise HTTPException(404, "사진을 추가할 수 있는 묶음을 찾을 수 없습니다.")
        prior = db.execute("SELECT result_id FROM comparison_appends WHERE source_id=%s AND batch_id=%s",
                           (ident, batch_id)).fetchone()
        if prior:
            return {"id": prior["result_id"]}
        if case["state"] != "completed" or case["photo_count"] != base_count:
            raise HTTPException(409, "묶음이 변경되었거나 분석 중입니다. 결과를 다시 열고 추가하세요.")
        models = ready_models()
        if any(case["models"][r].get("version") and not models[r].get("version") for r in ROLES):
            raise HTTPException(503, "두 모델이 준비되면 사진을 추가할 수 있습니다.")
        driver = case["driver_name"] or driver_name.strip()
        same_models = all(case["models"][r].get("version") == models[r].get("version") for r in ROLES)
        target = ident
        if same_models:
            # The worker reuses completed predictions, then computes the series in position order.
            db.execute("""UPDATE image_comparisons SET state='queued',attempts=0,error=NULL,
                          photo_count=%s,driver_name=%s,last_added=now(),expires=now()+interval '7 days'
                          WHERE id=%s""", (base_count + len(items), driver, ident))
        else:
            # Historical results keep their model versions and cached explanations.
            target = uuid4()
            db.execute("""INSERT INTO image_comparisons(id,title,driver_name,models,rules,photo_count,browser_key)
                          VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                       (target, case["title"][:108] + " · 현재 모델", driver, Jsonb(models),
                        Jsonb(dict(RULES, cam_method=CAM_METHOD)), base_count + len(items), case["browser_key"]))
            db.execute("""INSERT INTO comparison_photos(id,comparison_id,position,name,metadata,pixels,thumbnail)
                          SELECT gen_random_uuid(),%s,position,name,metadata,pixels,thumbnail
                          FROM comparison_photos WHERE comparison_id=%s""", (target, ident))
        insert_photos(db, target, items, uploads, base_count)
        record_comparison_event(db, target, "photos_added" if same_models else "submitted",
                                photo_count=base_count + len(items), added_count=len(items),
                                rules=case["rules"] if same_models else RULES)
        db.execute("INSERT INTO comparison_appends(source_id,batch_id,result_id) VALUES (%s,%s,%s)",
                   (ident, batch_id, target))
    return {"id": target}


def with_permissions(row, local, owner):
    saved_owner = row.pop("browser_key")
    row["can_manage"] = local or (owner is not None and owner == saved_owner)
    row["can_dismiss"] = row["pinned"] and not row["can_manage"]
    return row


@app.get(BASE)
def history(request: Request, offset: int = Query(default=0, ge=0), driver: str = Query("", max_length=80)):
    local, owner = access(request)
    with connect() as db:
        rows = db.execute(f"""SELECT id,title,driver_name,created,COALESCE(last_added,created) AS updated,
            pinned,browser_key,state,photo_count,summary,
            (SELECT id FROM comparison_photos WHERE comparison_id=c.id ORDER BY position LIMIT 1) AS cover
            FROM image_comparisons c WHERE {READABLE} AND strpos(lower(driver_name),lower(%s))>0
            AND (%s OR NOT EXISTS (SELECT 1 FROM comparison_dismissals d
                                   WHERE d.comparison_id=c.id AND d.browser_key=%s))
            ORDER BY pinned DESC,updated DESC,id LIMIT 25 OFFSET %s""",
            (local, owner, driver.strip(), local, owner, offset)).fetchall()
    return [with_permissions(row, local, owner) for row in rows]


def require_case(db, ident, request):
    local, owner = access(request)
    row = db.execute(f"SELECT * FROM image_comparisons WHERE id=%s AND {READABLE} FOR SHARE",
                     (ident, local, owner)).fetchone()
    if not row:
        raise HTTPException(404, "묶음을 찾을 수 없습니다.")
    return with_permissions(row, local, owner)


def score_rules_changed(saved):
    return any(saved.get(key) != value for key, value in RULES.items())


@app.get(BASE + "/{ident}")
def detail(ident: UUID, request: Request):
    with connect() as db:
        row = require_case(db, ident, request)
        row["rules_changed"] = score_rules_changed(row["rules"])
        row["current_thresholds"] = {"safe": RULES["safe"], "ordinary": RULES["ordinary"]}
        row["current_rules"] = RULES
        row["events"] = db.execute("""SELECT kind,occurred_at,details FROM comparison_events
                                     WHERE comparison_id=%s ORDER BY occurred_at DESC,id DESC""", (ident,)).fetchall()
        for model in row["models"].values():
            model["input_spec"] = saved_input_spec(model)
        row["photos"] = db.execute("""SELECT id,position,name,metadata,results FROM comparison_photos
            WHERE comparison_id=%s ORDER BY position""", (ident,)).fetchall()
        for photo in row["photos"]:
            metadata = photo["metadata"]
            metadata["view"] = camera_view(metadata.get("view", "미지정"))
        return row


@app.post(BASE + "/{ident}/reanalyze", status_code=202)
def reanalyze(ident: UUID, request: Request, request_id: UUID, photo_count: Annotated[int, Query(ge=1)]):
    with connect() as db:
        case = db.execute(f"SELECT * FROM image_comparisons WHERE id=%s AND {EDITABLE} FOR UPDATE",
                          (ident, *access(request))).fetchone()
        if not case:
            raise HTTPException(404, "재분석할 수 있는 묶음을 찾을 수 없습니다.")
        prior = db.execute("SELECT 1 FROM comparison_reanalyses WHERE comparison_id=%s AND request_id=%s",
                           (ident, request_id)).fetchone()
        if prior:
            return {"id": ident}
        if case["state"] not in ("completed", "failed") or case["photo_count"] != photo_count:
            raise HTTPException(409, "사진 묶음이 변경되었거나 분석 중입니다. 다시 열어 확인해 주세요.")
        models = ready_models()
        if any(not models[role].get("version") for role in ROLES):
            raise HTTPException(503, "A·B 모델이 모두 준비되면 다시 분석할 수 있습니다.")
        pending_cam = db.execute("""SELECT 1 FROM comparison_heatmaps h JOIN comparison_photos p
                                   ON p.id=h.photo_id WHERE p.comparison_id=%s
                                   AND h.state IN ('queued','running') LIMIT 1""", (ident,)).fetchone()
        if pending_cam:
            raise HTTPException(409, "이 묶음의 Grad-CAM 생성이 진행 중입니다. 완료 후 재분석해 주세요.")
        rules = dict(RULES, cam_method=CAM_METHOD)
        db.execute("""DELETE FROM comparison_heatmaps WHERE photo_id IN
                      (SELECT id FROM comparison_photos WHERE comparison_id=%s)""", (ident,))
        db.execute("UPDATE comparison_photos SET results=NULL WHERE comparison_id=%s", (ident,))
        db.execute("""UPDATE image_comparisons SET models=%s,rules=%s,state='queued',summary=NULL,
                      processed=0,attempts=0,error=NULL,expires=now()+interval '7 days' WHERE id=%s""",
                   (Jsonb(models), Jsonb(rules), ident))
        db.execute("INSERT INTO comparison_reanalyses(comparison_id,request_id) VALUES (%s,%s)",
                   (ident, request_id))
        record_comparison_event(db, ident, "reanalysis_requested", photo_count=photo_count,
                                previous_rules=case["rules"], rules=rules,
                                previous_versions={r: case["models"][r].get("version") for r in ROLES},
                                versions={r: models[r]["version"] for r in ROLES})
    return {"id": ident}


@app.post(BASE + "/{ident}/rescore")
def rescore(ident: UUID, request: Request, photo_count: Annotated[int, Query(ge=1)]):
    with connect() as db:
        case = db.execute(f"""SELECT rules,state,photo_count FROM image_comparisons
                              WHERE id=%s AND {EDITABLE} FOR UPDATE""", (ident, *access(request))).fetchone()
        if not case:
            raise HTTPException(404, "재판정할 수 있는 묶음을 찾을 수 없습니다.")
        if case["state"] != "completed" or case["photo_count"] != photo_count:
            raise HTTPException(409, "사진 묶음이 변경되었거나 분석 중입니다. 다시 열어 확인해 주세요.")
        if not score_rules_changed(case["rules"]):
            return {"changed": False}
        rules = {**case["rules"], **RULES}
        photos = db.execute("""SELECT id,results FROM comparison_photos
                               WHERE comparison_id=%s ORDER BY position""", (ident,)).fetchall()
        for photo in photos:
            results = photo["results"] or {}
            for role in ROLES:
                result = results.get(role)
                if result and result.get("label") is None and result.get("score") is None and result.get("reason"):
                    continue
                label = result.get("label") if result else None
                if type(label) is not int or not 0 <= label < len(rules["risks"]):
                    raise HTTPException(409, "저장된 자세 예측이 불완전해 재판정할 수 없습니다.")
                result.update(score_label(label, rules))
            db.execute("UPDATE comparison_photos SET results=%s WHERE id=%s", (Jsonb(results), photo["id"]))
        db.execute("UPDATE image_comparisons SET rules=%s,summary=%s WHERE id=%s",
                   (Jsonb(rules), Jsonb(compare(photos, rules)), ident))
        record_comparison_event(db, ident, "rescored", photo_count=len(photos),
                                previous_rules=case["rules"], rules=rules)
    return {"changed": True}


@app.put(BASE + "/{ident}/pin")
def pin(ident: UUID, pinned: bool, request: Request):
    with connect() as db:
        row = db.execute(f"""UPDATE image_comparisons SET pinned=%s,expires=CASE WHEN pinned AND NOT %s
            THEN now()+interval '7 days' ELSE expires END WHERE id=%s AND {EDITABLE} RETURNING pinned""",
            (pinned, pinned, ident, *access(request))).fetchone()
        if not row:
            raise HTTPException(404, "묶음을 찾을 수 없습니다.")
        return row


@app.delete(BASE + "/{ident}/listing")
def dismiss_example(ident: UUID, request: Request, response: Response):
    with connect() as db:
        case = require_case(db, ident, request)
        if not case["can_dismiss"]:
            raise HTTPException(404, "목록에서 삭제할 시연 예시를 찾을 수 없습니다.")
        db.execute("""INSERT INTO comparison_dismissals(browser_key,comparison_id) VALUES (%s,%s)
                      ON CONFLICT DO NOTHING""", (browser_key(request, response), ident))
    return {"dismissed": True}


@app.delete(BASE + "/{ident}")
def delete_case(ident: UUID, request: Request):
    with connect() as db:
        deleted = db.execute(f"DELETE FROM image_comparisons WHERE id=%s AND {EDITABLE} RETURNING id",
                             (ident, *access(request))).fetchone()
        if not deleted:
            raise HTTPException(404, "관리할 수 있는 묶음을 찾을 수 없습니다.")
    return {"deleted": True}


@app.get(BASE + "/{ident}/photos/{photo}")
def photo_image(ident: UUID, photo: UUID, request: Request, thumb: bool = False):
    col = "thumbnail" if thumb else "pixels"
    with connect() as db:
        row = db.execute(f"""SELECT {col} AS data FROM comparison_photos p JOIN image_comparisons c
            ON c.id=p.comparison_id WHERE c.id=%s AND p.id=%s AND {READABLE}""", (ident, photo, *access(request))).fetchone()
        if not row:
            raise HTTPException(404, "사진을 찾을 수 없습니다.")
        return Response(row["data"], media_type="image/jpeg" if thumb else "image/png")


@app.get(BASE + "/{ident}/photos/{photo}/input/{role}/{view}")
def photo_input(ident: UUID, photo: UUID, role: Literal["A", "B"], view: Literal["full", "zoom"], request: Request):
    with connect() as db:
        row = db.execute(f"""SELECT p.pixels,p.results,c.models FROM comparison_photos p
            JOIN image_comparisons c ON c.id=p.comparison_id
            WHERE c.id=%s AND p.id=%s AND {READABLE}""", (ident, photo, *access(request))).fetchone()
    if not row:
        raise HTTPException(404, "사진을 찾을 수 없습니다.")
    spec = saved_input_spec(row["models"][role])
    if not spec or (row["results"] or {}).get(role, {}).get("label") is None:
        raise HTTPException(409, "이 예측에 사용한 입력을 확인할 수 없습니다.")
    if view == "zoom" and spec["zoom"] == spec["size"]:
        raise HTTPException(404, "이 모델은 전체 사진만 사용했습니다.")
    scale = spec["zoom"] if view == "zoom" else spec["size"]
    with Image.open(io.BytesIO(row["pixels"])) as stored:
        pixels = input_image(stored.convert("RGB"), spec["size"], scale)
    return Response(encode(pixels, "PNG"), media_type="image/png")


@app.api_route(BASE + "/{ident}/photos/{photo}/cam/{role}", methods=["GET", "POST"])
def cam(ident: UUID, photo: UUID, role: Literal["A", "B"], request: Request):
    with connect() as db:
        case = require_case(db, ident, request)
        if case["state"] != "completed":
            raise HTTPException(409, "사진 묶음의 분석이 완료되면 Grad-CAM을 확인할 수 있습니다.")
        row = db.execute(f"""SELECT p.results,c.rules,c.models FROM comparison_photos p JOIN image_comparisons c
            ON c.id=p.comparison_id WHERE c.id=%s AND p.id=%s AND {READABLE}""", (ident, photo, *access(request))).fetchone()
        if not row or "label" not in ((row["results"] or {}).get(role) or {}):
            raise HTTPException(409, "설명할 사진별 예측이 없습니다.")
        method = row["rules"]["cam_method"]
        params = (photo, role, method)
        record = db.execute("SELECT state,error,image FROM comparison_heatmaps WHERE photo_id=%s AND role=%s AND method=%s",
                            params).fetchone()
        if record and record["state"] == "ready":
            return Response(record["image"], media_type="image/jpeg")
        if request.method == "POST":
            status = worker_status()
            if (status["state"] != "ready" or status["model"][role].get("version") != row["models"][role].get("version")
                    or method != CAM_METHOD):
                raise HTTPException(409, "저장된 히트맵이 없습니다. 당시 모델과 설명 버전이 필요합니다.")
            db.execute("""INSERT INTO comparison_heatmaps(photo_id,role,method) VALUES (%s,%s,%s)
                ON CONFLICT(photo_id,role,method) DO UPDATE SET state='queued',attempts=0,error=NULL
                WHERE comparison_heatmaps.state='failed'""", params)
            return JSONResponse({"state": "queued"}, 202)
        if record and record["state"] == "failed":
            raise HTTPException(409, record["error"])
        return JSONResponse({"state": record["state"] if record else "absent"}, 202)
