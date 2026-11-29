import pathlib

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse

from core.books import book_of
from core.deps import get_db, require_login, templates
from core.settings import get_setting, is_enabled
from core.tz import now_kst
from routers._helpers import save_upload

router = APIRouter()

CHAT_UPLOAD_DIR = pathlib.Path("var/uploads/chat")
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif"}

# 스태프 외에는 같은 장부(회사) 사용자와 스태프만 대화 가능
SAME_BOOK = """(role='platform_staff' OR id IN (
    SELECT user_id FROM client_users WHERE company_id=?
    UNION SELECT user_id FROM employees WHERE company_id=?))"""


def _now_str():
    return now_kst().strftime("%Y-%m-%d %H:%M:%S")


def _eligible_users_query(conn, u, search: str = ""):
    sql = "SELECT id, name, dept, position, role FROM users WHERE id <> ?"
    args = [u["id"]]
    if u["role"] != "platform_staff":
        book = book_of(conn, u)
        if book is None:
            sql += " AND role='platform_staff'"
        else:
            sql += " AND " + SAME_BOOK
            args += [book, book]
    if search:
        sql += " AND (name LIKE ? OR dept LIKE ? OR position LIKE ?)"
        like = f"%{search}%"
        args += [like, like, like]
    sql += " ORDER BY dept, name, id"
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def _is_eligible_target(conn, u, target_id: int) -> bool:
    if target_id == u["id"]:
        return False
    sql = "SELECT id FROM users WHERE id=?"
    args = [target_id]
    if u["role"] != "platform_staff":
        book = book_of(conn, u)
        if book is None:
            sql += " AND role='platform_staff'"
        else:
            sql += " AND " + SAME_BOOK
            args += [book, book]
    return conn.execute(sql, args).fetchone() is not None


def _require_room_member(conn, room_id: int, uid: int):
    row = conn.execute(
        "SELECT room_id, user_id, last_read_id, is_hidden, cleared_before_id FROM chat_members WHERE room_id=? AND user_id=?",
        (room_id, uid),
    ).fetchone()
    if not row:
        raise HTTPException(status_code=403, detail="채팅방에 참여하고 있지 않습니다.")
    return dict(row)


def _room_members(conn, room_id: int):
    rows = conn.execute(
        """SELECT u.id, u.name, u.dept, u.position, u.role
           FROM chat_members m
           JOIN users u ON u.id = m.user_id
           WHERE m.room_id = ?
           ORDER BY u.name, u.id""",
        (room_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def _format_preview(msg):
    if not msg:
        return ""
    if msg["file_kind"] == "image":
        return f"[이미지] {msg['file_name']}"
    if msg["file_name"]:
        return f"[파일] {msg['file_name']}"
    return msg["body"]


def _get_user_rooms(conn, uid: int):
    rooms = conn.execute(
        """SELECT r.id, r.name, r.room_type, r.dm_key, r.created_by, r.updated_at,
                  m.last_read_id, m.cleared_before_id
           FROM chat_members m
           JOIN chat_rooms r ON r.id = m.room_id
           WHERE m.user_id = ? AND m.is_hidden = 0
           ORDER BY r.updated_at DESC, r.id DESC""",
        (uid,),
    ).fetchall()

    result = []
    for r in rooms:
        rd = dict(r)
        rid = rd["id"]
        cleared = int(rd.get("cleared_before_id") or 0)

        members = _room_members(conn, rid)
        rd["member_count"] = len(members)
        rd["is_owner"] = (rd.get("created_by") == uid)

        if rd["room_type"] == "dm":
            peer = next((m for m in members if m["id"] != uid), None)
            if peer:
                rd["display_name"] = peer["name"]
                rd["peer_dept"] = peer["dept"] or ""
                rd["peer_position"] = peer["position"] or ""
                rd["peer_id"] = peer["id"]
            else:
                rd["display_name"] = rd["name"] or "알 수 없음"
                rd["peer_dept"] = ""
                rd["peer_position"] = ""
                rd["peer_id"] = None
        else:
            rd["display_name"] = rd["name"] or "그룹 채팅"
            rd["peer_dept"] = ""
            rd["peer_position"] = ""
            rd["peer_id"] = None

        last_msg = conn.execute(
            """SELECT id, sender_id, sender_name, msg_type, body, file_name, file_kind, created_at
               FROM chat_messages
               WHERE room_id = ? AND id > ?
               ORDER BY id DESC LIMIT 1""",
            (rid, cleared),
        ).fetchone()
        if last_msg:
            rd["last_message"] = _format_preview(last_msg)
            rd["last_message_at"] = last_msg["created_at"]
            rd["last_sender_name"] = last_msg["sender_name"]
        else:
            rd["last_message"] = ""
            rd["last_message_at"] = rd["updated_at"]
            rd["last_sender_name"] = ""

        read_floor = max(int(rd["last_read_id"] or 0), cleared)
        unread = conn.execute(
            """SELECT COUNT(*) FROM chat_messages
               WHERE room_id = ? AND id > ? AND sender_id <> ?""",
            (rid, read_floor, uid),
        ).fetchone()[0]
        rd["unread_count"] = unread
        result.append(rd)
    return result


def get_total_chat_unread(conn, uid: int) -> int:
    try:
        row = conn.execute(
            """SELECT COUNT(*)
               FROM chat_messages msg
               JOIN chat_members mem ON mem.room_id = msg.room_id AND mem.user_id = ?
               WHERE mem.is_hidden = 0
                 AND msg.id > mem.last_read_id
                 AND msg.id > mem.cleared_before_id
                 AND msg.sender_id <> ?""",
            (uid, uid),
        ).fetchone()
        return int(row[0]) if row else 0
    except Exception:
        return 0


def _mark_room_read(conn, room_id: int, uid: int):
    max_row = conn.execute(
        "SELECT COALESCE(MAX(id), 0) FROM chat_messages WHERE room_id=?",
        (room_id,),
    ).fetchone()
    max_id = int(max_row[0]) if max_row else 0
    if max_id > 0:
        conn.execute(
            """UPDATE chat_members
               SET last_read_id = ?
               WHERE room_id = ? AND user_id = ? AND last_read_id < ?""",
            (max_id, room_id, uid, max_id),
        )
        conn.commit()


def _delete_room_files(conn, room_id: int):
    rows = conn.execute(
        "SELECT file_path FROM chat_messages WHERE room_id=? AND file_path <> ''",
        (room_id,),
    ).fetchall()
    for r in rows:
        fname = r["file_path"]
        if fname:
            (CHAT_UPLOAD_DIR / fname).unlink(missing_ok=True)


@router.get("/chat", response_class=HTMLResponse)
async def chat_page(request: Request, room_id: int = 0, u: dict = Depends(require_login), conn=Depends(get_db)):
    book = book_of(conn, u) or 0
    if not is_enabled(conn, book, "chat_enabled"):
        return templates.TemplateResponse(
            request=request,
            name="error.html",
            context={
                "request": request,
                "page_title": "팀 채팅 비활성화",
                "code": 403,
                "title": "팀 채팅 기능이 비활성화되어 있습니다",
                "message": "관리자 프로그램 설정에서 팀 채팅 기능이 비활성화되어 있습니다.",
            },
            status_code=403,
        )
    uid = u["id"]
    rooms = _get_user_rooms(conn, uid)
    members = _eligible_users_query(conn, u)
    return templates.TemplateResponse(
        request=request,
        name="chat/index.html",
        context={
            "request": request,
            "page_title": "팀 채팅",
            "user_name": u.get("name", ""),
            "current_user_id": uid,
            "initial_room_id": room_id,
            "rooms": rooms,
            "members": members,
        },
    )


@router.get("/chat/api/members")
async def list_chat_members(q: str = "", u: dict = Depends(require_login), conn=Depends(get_db)):
    return JSONResponse({"ok": True, "members": _eligible_users_query(conn, u, q.strip())})


@router.get("/chat/api/rooms")
async def list_chat_rooms(u: dict = Depends(require_login), conn=Depends(get_db)):
    return JSONResponse({"ok": True, "rooms": _get_user_rooms(conn, u["id"])})


@router.post("/chat/api/rooms/dm")
async def open_dm_room(request: Request, u: dict = Depends(require_login), conn=Depends(get_db)):
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="유효하지 않은 요청입니다.")

    try:
        target_id = int(data.get("target_user_id") or 0)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="대상 사용자를 선택해 주세요.")

    if not _is_eligible_target(conn, u, target_id):
        raise HTTPException(status_code=403, detail="대화할 수 없는 사용자입니다.")

    uid = u["id"]
    lo, hi = (uid, target_id) if uid < target_id else (target_id, uid)
    dm_key = f"{lo}:{hi}"

    existing = conn.execute(
        "SELECT id FROM chat_rooms WHERE dm_key=?", (dm_key,)
    ).fetchone()
    if existing:
        rid = existing["id"]
        now_str = _now_str()
        conn.execute(
            "INSERT OR IGNORE INTO chat_members (room_id, user_id, last_read_id, is_hidden, cleared_before_id, joined_at) VALUES (?, ?, 0, 0, 0, ?)",
            (rid, uid, now_str),
        )
        conn.execute(
            "INSERT OR IGNORE INTO chat_members (room_id, user_id, last_read_id, is_hidden, cleared_before_id, joined_at) VALUES (?, ?, 0, 0, 0, ?)",
            (rid, target_id, now_str),
        )
        conn.execute(
            "UPDATE chat_members SET is_hidden=0 WHERE room_id=? AND user_id=?",
            (rid, uid),
        )
        conn.commit()
        return JSONResponse({"ok": True, "room_id": rid})

    now_str = _now_str()
    cur = conn.execute(
        """INSERT INTO chat_rooms (name, room_type, dm_key, created_by, created_at, updated_at)
           VALUES ('', 'dm', ?, ?, ?, ?)""",
        (dm_key, uid, now_str, now_str),
    )
    rid = cur.lastrowid
    conn.execute(
        "INSERT INTO chat_members (room_id, user_id, last_read_id, is_hidden, cleared_before_id, joined_at) VALUES (?, ?, 0, 0, 0, ?)",
        (rid, uid, now_str),
    )
    conn.execute(
        "INSERT INTO chat_members (room_id, user_id, last_read_id, is_hidden, cleared_before_id, joined_at) VALUES (?, ?, 0, 0, 0, ?)",
        (rid, target_id, now_str),
    )
    conn.commit()
    return JSONResponse({"ok": True, "room_id": rid})


@router.post("/chat/api/rooms/group")
async def create_group_room(request: Request, u: dict = Depends(require_login), conn=Depends(get_db)):
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="유효하지 않은 요청입니다.")

    name = (data.get("name") or "").strip()
    if not name:
        return JSONResponse({"ok": False, "message": "채팅방 이름을 입력해 주세요."}, status_code=400)
    if len(name) > 80:
        return JSONResponse({"ok": False, "message": "채팅방 이름은 80자 이내로 입력해 주세요."}, status_code=400)

    raw_ids = data.get("member_ids") or []
    member_ids = []
    for x in raw_ids:
        try:
            mid = int(x)
        except (TypeError, ValueError):
            continue
        if mid != u["id"] and mid not in member_ids:
            if not _is_eligible_target(conn, u, mid):
                raise HTTPException(status_code=403, detail="초대할 수 없는 사용자가 포함되어 있습니다.")
            member_ids.append(mid)

    if not member_ids:
        return JSONResponse({"ok": False, "message": "최소 1명 이상의 구성원을 선택해 주세요."}, status_code=400)

    uid = u["id"]
    now_str = _now_str()
    cur = conn.execute(
        """INSERT INTO chat_rooms (name, room_type, dm_key, created_by, created_at, updated_at)
           VALUES (?, 'group', NULL, ?, ?, ?)""",
        (name, uid, now_str, now_str),
    )
    rid = cur.lastrowid

    all_ids = [uid] + member_ids
    for mid in all_ids:
        conn.execute(
            "INSERT INTO chat_members (room_id, user_id, last_read_id, is_hidden, cleared_before_id, joined_at) VALUES (?, ?, 0, 0, 0, ?)",
            (rid, mid, now_str),
        )

    sys_cur = conn.execute(
        """INSERT INTO chat_messages (room_id, sender_id, sender_name, msg_type, body, created_at)
           VALUES (?, ?, ?, 'system', ?, ?)""",
        (rid, uid, u["name"], f"{u['name']}님이 그룹 채팅방을 만들었습니다.", now_str),
    )
    conn.execute(
        "UPDATE chat_members SET last_read_id=? WHERE room_id=? AND user_id=?",
        (sys_cur.lastrowid, rid, uid),
    )
    conn.commit()
    return JSONResponse({"ok": True, "room_id": rid})


@router.get("/chat/api/rooms/{room_id}/messages")
async def get_room_messages(
    room_id: int,
    after_id: int = 0,
    before_id: int = 0,
    limit: int = 60,
    u: dict = Depends(require_login),
    conn=Depends(get_db),
):
    uid = u["id"]
    member = _require_room_member(conn, room_id, uid)
    cleared = int(member.get("cleared_before_id") or 0)
    limit = max(1, min(limit, 100))

    if member.get("is_hidden"):
        conn.execute("UPDATE chat_members SET is_hidden=0 WHERE room_id=? AND user_id=?", (room_id, uid))
        conn.commit()

    room_row = conn.execute(
        "SELECT id, name, room_type, created_by, updated_at FROM chat_rooms WHERE id=?",
        (room_id,),
    ).fetchone()
    if not room_row:
        raise HTTPException(status_code=404, detail="채팅방을 찾을 수 없습니다.")
    room = dict(room_row)
    room["is_owner"] = (room.get("created_by") == uid)
    members = _room_members(conn, room_id)

    if room["room_type"] == "dm":
        peer = next((m for m in members if m["id"] != uid), None)
        room["display_name"] = peer["name"] if peer else (room["name"] or "알 수 없음")
        room["peer_dept"] = peer["dept"] if peer else ""
        room["peer_position"] = peer["position"] if peer else ""
    else:
        room["display_name"] = room["name"] or "그룹 채팅"
        room["peer_dept"] = ""
        room["peer_position"] = ""

    cols = "id, room_id, sender_id, sender_name, msg_type, body, file_name, file_path, file_size, file_kind, created_at"
    if after_id > 0:
        floor = max(after_id, cleared)
        rows = conn.execute(
            f"""SELECT {cols}
                FROM chat_messages
                WHERE room_id = ? AND id > ?
                ORDER BY id ASC LIMIT ?""",
            (room_id, floor, limit),
        ).fetchall()
        messages = [dict(r) for r in rows]
        has_more = False
    elif before_id > 0:
        rows = conn.execute(
            f"""SELECT {cols}
                FROM chat_messages
                WHERE room_id = ? AND id < ? AND id > ?
                ORDER BY id DESC LIMIT ?""",
            (room_id, before_id, cleared, limit + 1),
        ).fetchall()
        has_more = len(rows) > limit
        messages = [dict(r) for r in reversed(rows[:limit])]
    else:
        rows = conn.execute(
            f"""SELECT {cols}
                FROM chat_messages
                WHERE room_id = ? AND id > ?
                ORDER BY id DESC LIMIT ?""",
            (room_id, cleared, limit + 1),
        ).fetchall()
        has_more = len(rows) > limit
        messages = [dict(r) for r in reversed(rows[:limit])]

    _mark_room_read(conn, room_id, uid)
    return JSONResponse({
        "ok": True,
        "room": room,
        "members": members,
        "messages": messages,
        "has_more": has_more,
    })


@router.post("/chat/api/rooms/{room_id}/messages")
async def send_chat_message(
    room_id: int,
    request: Request,
    u: dict = Depends(require_login),
    conn=Depends(get_db),
):
    uid = u["id"]
    _require_room_member(conn, room_id, uid)

    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="유효하지 않은 요청입니다.")

    body = (data.get("body") or "").strip()
    if not body:
        return JSONResponse({"ok": False, "message": "메시지를 입력해 주세요."}, status_code=400)
    if len(body) > 4000:
        return JSONResponse({"ok": False, "message": "메시지는 4000자 이내로 입력해 주세요."}, status_code=400)

    now_str = _now_str()
    cur = conn.execute(
        """INSERT INTO chat_messages (room_id, sender_id, sender_name, msg_type, body, created_at)
           VALUES (?, ?, ?, 'text', ?, ?)""",
        (room_id, uid, u["name"], body, now_str),
    )
    msg_id = cur.lastrowid

    conn.execute("UPDATE chat_rooms SET updated_at=? WHERE id=?", (now_str, room_id))
    conn.execute("UPDATE chat_members SET is_hidden=0 WHERE room_id=?", (room_id,))
    conn.execute(
        "UPDATE chat_members SET last_read_id=? WHERE room_id=? AND user_id=? AND last_read_id < ?",
        (msg_id, room_id, uid, msg_id),
    )
    conn.commit()

    return JSONResponse({
        "ok": True,
        "message": {
            "id": msg_id,
            "room_id": room_id,
            "sender_id": uid,
            "sender_name": u["name"],
            "msg_type": "text",
            "body": body,
            "file_name": "",
            "file_path": "",
            "file_size": 0,
            "file_kind": "",
            "created_at": now_str,
        },
    })


@router.post("/chat/api/rooms/{room_id}/files")
async def upload_chat_file(
    room_id: int,
    file: UploadFile = File(...),
    body: str = Form(""),
    u: dict = Depends(require_login),
    conn=Depends(get_db),
):
    uid = u["id"]
    _require_room_member(conn, room_id, uid)
    book = book_of(conn, u) or 0
    if not is_enabled(conn, book, "chat_enabled") or not is_enabled(conn, book, "chat_file_upload"):
        return JSONResponse({"ok": False, "error": "관리자 설정에 의해 채팅 파일 전송이 제한되어 있습니다."}, status_code=403)

    saved = await save_upload(file, str(CHAT_UPLOAD_DIR))
    if isinstance(saved, JSONResponse):
        return saved
    if not saved or "|" not in saved:
        return JSONResponse({"ok": False, "error": "파일을 선택해 주세요."}, status_code=400)

    orig_name, safe_name = saved.split("|", 1)
    file_path = CHAT_UPLOAD_DIR / safe_name
    file_size = file_path.stat().st_size if file_path.exists() else 0
    try:
        max_mb = max(1, min(int(get_setting(conn, book, "chat_max_file_mb") or 10), 10))
    except ValueError:
        max_mb = 10
    if file_size > max_mb * 1024 * 1024:
        file_path.unlink(missing_ok=True)
        return JSONResponse({"ok": False, "error": f"파일 크기가 설정된 제한({max_mb}MB)을 초과합니다."}, status_code=413)
    ext = pathlib.Path(orig_name).suffix.lower()

    if ext in IMAGE_EXTS:
        file_kind = "image"
        msg_type = "image"
    elif ext == ".pdf":
        file_kind = "pdf"
        msg_type = "file"
    else:
        file_kind = "file"
        msg_type = "file"

    caption = body.strip()
    now_str = _now_str()
    cur = conn.execute(
        """INSERT INTO chat_messages
           (room_id, sender_id, sender_name, msg_type, body, file_name, file_path, file_size, file_kind, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (room_id, uid, u["name"], msg_type, caption, orig_name, safe_name, file_size, file_kind, now_str),
    )
    msg_id = cur.lastrowid

    conn.execute("UPDATE chat_rooms SET updated_at=? WHERE id=?", (now_str, room_id))
    conn.execute("UPDATE chat_members SET is_hidden=0 WHERE room_id=?", (room_id,))
    conn.execute(
        "UPDATE chat_members SET last_read_id=? WHERE room_id=? AND user_id=? AND last_read_id < ?",
        (msg_id, room_id, uid, msg_id),
    )
    conn.commit()

    return JSONResponse({
        "ok": True,
        "message": {
            "id": msg_id,
            "room_id": room_id,
            "sender_id": uid,
            "sender_name": u["name"],
            "msg_type": msg_type,
            "body": caption,
            "file_name": orig_name,
            "file_path": safe_name,
            "file_size": file_size,
            "file_kind": file_kind,
            "created_at": now_str,
        },
    })


@router.post("/chat/api/rooms/{room_id}/members")
async def invite_room_members(
    room_id: int,
    request: Request,
    u: dict = Depends(require_login),
    conn=Depends(get_db),
):
    uid = u["id"]
    _require_room_member(conn, room_id, uid)

    room = conn.execute("SELECT room_type FROM chat_rooms WHERE id=?", (room_id,)).fetchone()
    if not room or room["room_type"] != "group":
        return JSONResponse({"ok": False, "message": "그룹 채팅방에서만 구성원을 초대할 수 있습니다."}, status_code=400)

    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="유효하지 않은 요청입니다.")

    raw_ids = data.get("user_ids") or []
    existing = {r["user_id"] for r in conn.execute("SELECT user_id FROM chat_members WHERE room_id=?", (room_id,)).fetchall()}
    added_names = []
    now_str = _now_str()

    for x in raw_ids:
        try:
            mid = int(x)
        except (TypeError, ValueError):
            continue
        if mid in existing:
            continue
        if not _is_eligible_target(conn, u, mid):
            raise HTTPException(status_code=403, detail="초대할 수 없는 사용자가 포함되어 있습니다.")
        u_row = conn.execute("SELECT name FROM users WHERE id=?", (mid,)).fetchone()
        if u_row:
            conn.execute(
                "INSERT INTO chat_members (room_id, user_id, last_read_id, is_hidden, cleared_before_id, joined_at) VALUES (?, ?, 0, 0, 0, ?)",
                (room_id, mid, now_str),
            )
            existing.add(mid)
            added_names.append(u_row["name"])

    if added_names:
        msg_text = f"{u['name']}님이 {', '.join(added_names)}님을 초대했습니다."
        conn.execute(
            """INSERT INTO chat_messages (room_id, sender_id, sender_name, msg_type, body, created_at)
               VALUES (?, ?, ?, 'system', ?, ?)""",
            (room_id, uid, u["name"], msg_text, now_str),
        )
        conn.execute("UPDATE chat_rooms SET updated_at=? WHERE id=?", (now_str, room_id))
        conn.execute("UPDATE chat_members SET is_hidden=0 WHERE room_id=?", (room_id,))
        conn.commit()

    return JSONResponse({"ok": True, "added_count": len(added_names)})


@router.post("/chat/api/rooms/{room_id}/hide")
async def hide_room(room_id: int, u: dict = Depends(require_login), conn=Depends(get_db)):
    uid = u["id"]
    _require_room_member(conn, room_id, uid)
    conn.execute("UPDATE chat_members SET is_hidden=1 WHERE room_id=? AND user_id=?", (room_id, uid))
    conn.commit()
    return JSONResponse({"ok": True})


@router.post("/chat/api/rooms/{room_id}/delete")
async def delete_or_clear_room(room_id: int, u: dict = Depends(require_login), conn=Depends(get_db)):
    uid = u["id"]
    _require_room_member(conn, room_id, uid)

    room = conn.execute("SELECT room_type, created_by FROM chat_rooms WHERE id=?", (room_id,)).fetchone()
    if not room:
        raise HTTPException(status_code=404, detail="채팅방을 찾을 수 없습니다.")

    if room["room_type"] == "group" and room["created_by"] == uid:
        # 방장이 그룹 채팅방 삭제 시 전체 대화방 및 첨부파일 제거
        _delete_room_files(conn, room_id)
        conn.execute("DELETE FROM chat_messages WHERE room_id=?", (room_id,))
        conn.execute("DELETE FROM chat_members WHERE room_id=?", (room_id,))
        conn.execute("DELETE FROM chat_rooms WHERE id=?", (room_id,))
        conn.commit()
        return JSONResponse({"ok": True, "mode": "deleted"})

    if room["room_type"] == "dm":
        # 1:1 대화방은 본인 목록에서 숨기고 이전 대화 내역 비우기
        max_id = conn.execute(
            "SELECT COALESCE(MAX(id), 0) FROM chat_messages WHERE room_id=?",
            (room_id,),
        ).fetchone()[0]
        conn.execute(
            """UPDATE chat_members
               SET is_hidden = 1, cleared_before_id = ?, last_read_id = ?
               WHERE room_id = ? AND user_id = ?""",
            (max_id, max_id, room_id, uid),
        )
        conn.commit()
        return JSONResponse({"ok": True, "mode": "cleared"})

    # 일반 참여자가 그룹방 삭제 요청 시 나가기로 처리
    return await leave_room(room_id, u=u, conn=conn)


@router.post("/chat/api/rooms/{room_id}/leave")
async def leave_room(room_id: int, u: dict = Depends(require_login), conn=Depends(get_db)):
    uid = u["id"]
    _require_room_member(conn, room_id, uid)

    room = conn.execute("SELECT room_type FROM chat_rooms WHERE id=?", (room_id,)).fetchone()
    if not room or room["room_type"] != "group":
        return JSONResponse({"ok": False, "message": "1:1 대화방은 숨기기 또는 삭제를 이용해 주세요."}, status_code=400)

    now_str = _now_str()
    conn.execute("DELETE FROM chat_members WHERE room_id=? AND user_id=?", (room_id, uid))
    rem = conn.execute("SELECT COUNT(*) FROM chat_members WHERE room_id=?", (room_id,)).fetchone()[0]
    if rem == 0:
        _delete_room_files(conn, room_id)
        conn.execute("DELETE FROM chat_messages WHERE room_id=?", (room_id,))
        conn.execute("DELETE FROM chat_rooms WHERE id=?", (room_id,))
    else:
        conn.execute(
            """INSERT INTO chat_messages (room_id, sender_id, sender_name, msg_type, body, created_at)
               VALUES (?, ?, ?, 'system', ?, ?)""",
            (room_id, uid, u["name"], f"{u['name']}님이 대화방을 나갔습니다.", now_str),
        )
        conn.execute("UPDATE chat_rooms SET updated_at=? WHERE id=?", (now_str, room_id))
    conn.commit()
    return JSONResponse({"ok": True, "mode": "left"})


@router.get("/chat/api/poll")
async def poll_chat_updates(
    room_id: int = 0,
    after_id: int = 0,
    u: dict = Depends(require_login),
    conn=Depends(get_db),
):
    uid = u["id"]
    new_messages = []
    if room_id > 0:
        member = conn.execute(
            "SELECT cleared_before_id FROM chat_members WHERE room_id=? AND user_id=?",
            (room_id, uid),
        ).fetchone()
        if member:
            floor = max(after_id, int(member["cleared_before_id"] or 0))
            rows = conn.execute(
                """SELECT id, room_id, sender_id, sender_name, msg_type, body,
                          file_name, file_path, file_size, file_kind, created_at
                   FROM chat_messages
                   WHERE room_id = ? AND id > ?
                   ORDER BY id ASC LIMIT 50""",
                (room_id, floor),
            ).fetchall()
            new_messages = [dict(r) for r in rows]
            if new_messages:
                _mark_room_read(conn, room_id, uid)

    rooms = _get_user_rooms(conn, uid)
    total_unread = sum(r["unread_count"] for r in rooms)
    return JSONResponse({
        "ok": True,
        "total_unread": total_unread,
        "rooms": rooms,
        "new_messages": new_messages,
    })
