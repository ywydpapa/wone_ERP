import json
import pathlib
import re

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse

from core import audit, backup, books
from core import db as core_db
from core.deps import get_db, require_login, templates
from core.settings import ALLOWED_KEYS, get_settings, save_settings
from routers.erp_doc import _preset_forms

router = APIRouter()

# DB 파일 전체가 전 고객사 데이터라 platform_staff만 허용
BACKUP_DIR = pathlib.Path(core_db.DB_PATH).parent / "var" / "backups"
BACKUP_NAME_RE = re.compile(r"^erp-\d{8}-\d{4}(-\d{2})?\.(db|sql)(\.gz)?$")


def require_backup(request: Request):
    u = require_login(request)
    if u["role"] != "platform_staff":
        raise HTTPException(status_code=403)
    return u


def require_settings_admin(request: Request, conn=Depends(get_db)):
    u = require_login(request)
    if u["role"] not in ("platform_staff", "client"):
        raise HTTPException(status_code=403, detail="관리자만 접근할 수 있습니다.")
    book = 0 if u["role"] == "platform_staff" else books.book_of(conn, u)
    if book is None:
        raise HTTPException(status_code=403, detail="no_book")
    return {**u, "book": book}


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(
    request: Request,
    tab: str = "approval",
    u: dict = Depends(require_settings_admin),
    conn=Depends(get_db),
):
    book = u["book"]
    settings = get_settings(conn, book)

    # 기본 결재선 요약
    names = {x["id"]: x["name"] for x in books.book_users(conn, book)}
    saved_presets = {
        r["form_key"]: json.loads(r["lines"])
        for r in conn.execute("SELECT form_key, lines FROM approval_presets WHERE company_id=?", (book,)).fetchall()
    }
    approval_forms = [
        {
            "key": k,
            "name": v,
            "configured": k in saved_presets and len(saved_presets[k]) > 0,
            "summary": " > ".join(f"{p['role']} {names.get(p['user'], '-')}" for p in saved_presets.get(k, [])),
        }
        for k, v in _preset_forms(conn, book).items()
    ]

    deputy_count = conn.execute(
        "SELECT COUNT(*) FROM approval_deputies WHERE company_id=?", (book,)
    ).fetchone()[0]
    book_user_count = len(names)

    return templates.TemplateResponse(
        request=request,
        name="settings/index.html",
        context={
            "request": request,
            "page_title": "프로그램 설정",
            "user_name": u["name"],
            "user_role": u["role"],
            "active_tab": tab if tab in ("approval", "messaging", "general", "security") else "approval",
            "settings": settings,
            "approval_forms": approval_forms,
            "deputy_count": deputy_count,
            "book_user_count": book_user_count,
            "book_id": book,
        },
    )


@router.post("/settings/api/save")
async def settings_save(
    request: Request,
    u: dict = Depends(require_settings_admin),
    conn=Depends(get_db),
):
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="유효하지 않은 요청입니다.")

    raw = data.get("settings") if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        raise HTTPException(status_code=400, detail="설정 데이터가 올바르지 않습니다.")

    updates = {k: v for k, v in raw.items() if k in ALLOWED_KEYS}
    if not updates:
        return JSONResponse({"ok": False, "message": "변경할 설정 항목이 없습니다."}, status_code=400)

    save_settings(conn, u["book"], updates, u["id"])
    audit.log(
        conn,
        u["id"],
        "settings_update",
        "system_settings",
        u["book"],
        f"설정 변경 ({len(updates)}개 항목)",
        company_id=u["book"] or None,
    )
    conn.commit()
    return JSONResponse({"ok": True, "message": "프로그램 설정이 저장되었습니다."})


@router.get("/settings/backup", response_class=HTMLResponse)
async def backup_list(request: Request, u: dict = Depends(require_backup)):
    rows = backup.files(BACKUP_DIR)
    for r in rows:
        mb = r["size"] / 1024 / 1024
        r["size_label"] = f"{mb:.1f}MB" if mb >= 1 else f"{r['size'] / 1024:.1f}KB"
    return templates.TemplateResponse(request=request, name="settings/backup.html", context={
        "request": request, "page_title": "DB 백업", "user_name": u["name"], "files": rows,
    })


@router.post("/settings/backup")
async def backup_create(u: dict = Depends(require_backup), conn=Depends(get_db)):
    path = backup.run(core_db.DB_PATH, BACKUP_DIR)
    audit.log(conn, u["id"], "backup", "backup", None, pathlib.Path(path).name)
    conn.commit()
    return RedirectResponse("/settings/backup", status_code=303)


@router.get("/settings/backup/{name}")
async def backup_download(name: str, u: dict = Depends(require_backup)):
    if not BACKUP_NAME_RE.match(name):
        raise HTTPException(status_code=404)
    path = pathlib.Path(BACKUP_DIR) / name
    if not path.exists():
        raise HTTPException(status_code=404)
    return FileResponse(path, filename=name)
