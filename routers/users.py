import re

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from core import audit, perms
from core.auth import hash_pw
from core.books import book_of
from core.deps import bump_sess_ver, get_db, require_login, templates
from core.export import csv_response
from core.tz import now_kst

router = APIRouter()

USERNAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{3,32}$")

PER_PAGE = 20

ROLE_LABELS = {"platform_staff": "운영", "client": "고객사", "worker": "근로자", "employee": "직원"}
CLIENT_ROLE_LABELS = {"all": "전체", "hr": "인사", "ops": "업무"}
LEVEL_LABELS = {"none": "없음", "view": "조회", "edit": "편집"}


def require_user_admin(request: Request, conn=Depends(get_db)):
    u = require_login(request)
    if u["role"] not in ("platform_staff", "client"):
        raise HTTPException(status_code=403)
    if u["role"] == "client":
        company = book_of(conn, u)
        if company is None:
            raise HTTPException(status_code=403)
        u = {**u, "company": company}
    return u


def _scope_where(u):
    if u["role"] == "platform_staff":
        return "", []
    return (
        " AND u.id IN (SELECT user_id FROM client_users WHERE company_id=? "
        "UNION SELECT user_id FROM employees WHERE company_id=?)",
        [u["company"], u["company"]],
    )


def _in_scope(conn, u, uid):
    where, params = _scope_where(u)
    return conn.execute(f"SELECT name FROM users u WHERE u.id=? {where}", [uid] + params).fetchone()


USER_SORTS = {"name": "u.name", "username": "u.username", "role": "u.role",
              "company": "company_name", "client_role": "client_role", "last_login": "la.last_login"}


@router.get("/users", response_class=HTMLResponse)
async def user_list(request: Request, q: str = "", page: int = 1, sort: str = "", dir: str = "", export: str = "",
                    u: dict = Depends(require_user_admin), conn=Depends(get_db)):
    where = "WHERE 1=1"
    params = []
    scope_sql, scope_params = _scope_where(u)
    where += scope_sql
    params += scope_params
    if q:
        where += " AND (u.name LIKE ? OR u.username LIKE ?)"
        params += [f"%{q}%", f"%{q}%"]

    base_sql = f"""SELECT u.id, u.name, u.username, u.role, u.locked_until,
                          cu.client_role AS client_role,
                          cc.name AS company_name, la.last_login
                   FROM users u
                   LEFT JOIN client_users cu ON cu.user_id = u.id
                   LEFT JOIN employees e ON e.user_id = u.id
                   LEFT JOIN client_companies cc ON cc.id = COALESCE(cu.company_id, e.company_id)
                   LEFT JOIN (SELECT username, MAX(at) AS last_login FROM login_attempts WHERE ok=1 GROUP BY username) la
                     ON la.username = u.username
                   {where}"""
    order = USER_SORTS.get(sort)
    order_sql = f"ORDER BY {order} {'DESC' if dir == 'desc' else 'ASC'}" if order else "ORDER BY u.name"

    now = now_kst().strftime("%Y-%m-%d %H:%M:%S")

    if export == "csv":
        rows = conn.execute(f"{base_sql} {order_sql}", params).fetchall()
        data = [[r["name"], r["username"], ROLE_LABELS.get(r["role"], r["role"]), r["company_name"] or "-",
                 CLIENT_ROLE_LABELS.get(r["client_role"] or "all", "전체") if r["role"] == "client" else "-",
                 r["last_login"] or "-", "잠금" if (r["locked_until"] and r["locked_until"] > now) else "-"]
                for r in rows]
        return csv_response(["이름", "아이디", "역할", "소속", "담당구분", "마지막로그인", "잠금상태"], data, "users.csv")

    total = conn.execute(f"SELECT COUNT(*) FROM users u {where}", params).fetchone()[0]
    total_pages = max(1, (total + PER_PAGE - 1) // PER_PAGE)
    page = max(1, min(page, total_pages))
    rows = [dict(r) for r in conn.execute(
        f"{base_sql} {order_sql} LIMIT {PER_PAGE} OFFSET {(page - 1) * PER_PAGE}", params
    ).fetchall()]

    ids = [r["id"] for r in rows]
    group_levels = {}
    if ids:
        marks = ",".join("?" * len(ids))
        for r in conn.execute(
            f"SELECT user_id, group_key, level FROM user_perms WHERE user_id IN ({marks})", ids
        ).fetchall():
            group_levels.setdefault(r["user_id"], {})[r["group_key"]] = r["level"]

    for r in rows:
        r["role_label"] = ROLE_LABELS.get(r["role"], r["role"])
        r["client_role_label"] = CLIENT_ROLE_LABELS.get(r["client_role"] or "all", "전체")
        r["locked"] = bool(r["locked_until"] and r["locked_until"] > now)
        levels = group_levels.get(r["id"], {})
        r["perms"] = {g: levels.get(g, "edit") for g in perms.GROUPS}

    companies = []
    if u["role"] == "platform_staff":
        companies = [
            dict(c) for c in conn.execute(
                "SELECT id, name FROM client_companies WHERE status='active' ORDER BY name"
            ).fetchall()
        ]

    return templates.TemplateResponse(request=request, name="users/user_list.html", context={
        "request": request, "page_title": "사용자 관리", "rows": rows, "q": q,
        "page": page, "total_pages": total_pages, "total_count": total,
        "base_url": f"/users?q={q}&sort={sort}&dir={dir}",
        "groups": perms.GROUPS, "level_labels": LEVEL_LABELS,
        "client_role_labels": CLIENT_ROLE_LABELS, "u_role": u["role"],
        "current_uid": u["id"], "companies": companies,
        "sort": sort, "dir": dir,
    })


@router.post("/users/api/create")
async def user_create(request: Request, u: dict = Depends(require_user_admin), conn=Depends(get_db)):
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="유효하지 않은 요청입니다.")

    username = (data.get("username") or "").strip()
    name = (data.get("name") or "").strip()
    password = data.get("password") or ""
    dept = (data.get("dept") or "경영지원팀").strip() or "경영지원팀"
    position = (data.get("position") or "").strip()
    phone = (data.get("phone") or "").strip()
    role = (data.get("role") or "worker").strip()
    client_role = (data.get("client_role") or "all").strip()
    must_change_pw = 1 if data.get("must_change_password", True) else 0

    if not USERNAME_RE.match(username):
        return JSONResponse({"error": "아이디는 영문, 숫자, _, ., - 조합 3~32자로 입력해 주세요."}, status_code=400)
    if not name:
        return JSONResponse({"error": "이름을 입력해 주세요."}, status_code=400)
    if len(password) < 4:
        return JSONResponse({"error": "비밀번호는 4자 이상 입력해 주세요."}, status_code=400)

    allowed_roles = ("platform_staff", "client", "worker") if u["role"] == "platform_staff" else ("client", "worker")
    if role not in allowed_roles:
        return JSONResponse({"error": "허용되지 않은 역할입니다."}, status_code=403)

    if role == "platform_staff":
        company_id = None
    elif u["role"] == "client":
        company_id = u["company"]
    else:
        try:
            company_id = int(data.get("company_id") or 0)
        except (TypeError, ValueError):
            company_id = 0
        if not company_id or not conn.execute("SELECT 1 FROM client_companies WHERE id=?", (company_id,)).fetchone():
            return JSONResponse({"error": "소속 회사를 선택해 주세요."}, status_code=400)

    if role == "client" and client_role not in CLIENT_ROLE_LABELS:
        return JSONResponse({"error": "담당 구분 값이 올바르지 않습니다."}, status_code=400)

    if conn.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
        return JSONResponse({"error": "이미 사용 중인 아이디입니다."}, status_code=400)

    raw_perms = data.get("perms") if isinstance(data.get("perms"), dict) else {}
    assigned_perms = {}
    for g in perms.GROUPS:
        lv = raw_perms.get(g, "edit")
        if lv in ("none", "view", "edit") and lv != "edit":
            assigned_perms[g] = lv

    now_str = now_kst().strftime("%Y-%m-%d %H:%M:%S")
    cur = conn.execute(
        """INSERT INTO users (username, password, name, dept, role, position, phone, must_change_password, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (username, hash_pw(password), name, dept, role, position, phone, must_change_pw, now_str),
    )
    new_uid = cur.lastrowid

    if role == "client":
        conn.execute(
            "INSERT INTO client_users (user_id, company_id, client_role) VALUES (?, ?, ?)",
            (new_uid, company_id, client_role),
        )
    elif role == "worker":
        conn.execute(
            """INSERT INTO employees (user_id, name, dept, position, status, company_id, phone)
               VALUES (?, ?, ?, ?, 'active', ?, ?)""",
            (new_uid, name, dept, position or "사원", company_id, phone),
        )

    for g, lv in assigned_perms.items():
        conn.execute(
            "INSERT INTO user_perms (user_id, group_key, level) VALUES (?, ?, ?)",
            (new_uid, g, lv),
        )

    audit.log(
        conn, u["id"], "user_create", "user", new_uid, name,
        detail={"username": username, "role": role, "perms": assigned_perms},
        company_id=company_id,
    )
    conn.commit()
    return JSONResponse({"ok": True, "id": new_uid, "message": "사용자가 추가되었습니다."})


@router.delete("/users/{uid}")
@router.post("/users/{uid}/delete")
async def user_delete(uid: int, u: dict = Depends(require_user_admin), conn=Depends(get_db)):
    if uid == u["id"]:
        return JSONResponse({"error": "본인 계정은 삭제할 수 없습니다."}, status_code=400)
    target = _in_scope(conn, u, uid)
    if not target:
        raise HTTPException(status_code=404)

    for tbl in ("user_perms", "client_users", "menu_favs", "notifications", "chat_members"):
        try:
            conn.execute(f"DELETE FROM {tbl} WHERE user_id=?", (uid,))
        except Exception:
            pass
    conn.execute("UPDATE employees SET user_id=NULL WHERE user_id=?", (uid,))
    conn.execute("DELETE FROM users WHERE id=?", (uid,))

    audit.log(conn, u["id"], "user_delete", "user", uid, target["name"], company_id=u.get("company"))
    conn.commit()
    return JSONResponse({"ok": True, "message": "사용자가 삭제되었습니다."})


@router.patch("/users/{uid}/perms")
async def user_perms_update(request: Request, uid: int,
                            u: dict = Depends(require_user_admin), conn=Depends(get_db)):
    target = _in_scope(conn, u, uid)
    if not target:
        raise HTTPException(status_code=404)

    form = await request.form()
    changes = {}
    for group in perms.GROUPS:
        new = form.get(f"perm_{group}")
        if new is None or new not in ("none", "view", "edit"):
            continue
        old = perms.level(conn, uid, group)
        if new == old:
            continue
        if group == "admin" and uid == u["id"] and new != "edit":
            return JSONResponse({"error": "본인의 관리 권한은 낮출 수 없습니다."}, status_code=400)
        changes[group] = [old, new]

    for group, (old, new) in changes.items():
        if new == "edit":
            conn.execute("DELETE FROM user_perms WHERE user_id=? AND group_key=?", (uid, group))
        else:
            conn.execute(
                "INSERT INTO user_perms (user_id, group_key, level) VALUES (?,?,?) "
                "ON CONFLICT(user_id, group_key) DO UPDATE SET level=excluded.level",
                (uid, group, new),
            )
    if changes:
        audit.log(conn, u["id"], "perm_update", "user", uid, target["name"], detail=changes)
    conn.commit()
    return {"ok": True}


@router.patch("/users/{uid}/lock")
async def user_unlock(uid: int, u: dict = Depends(require_user_admin), conn=Depends(get_db)):
    target = _in_scope(conn, u, uid)
    if not target:
        raise HTTPException(status_code=404)
    conn.execute("UPDATE users SET locked_until=NULL WHERE id=?", (uid,))
    audit.log(conn, u["id"], "user_unlock", "user", uid, target["name"])
    conn.commit()
    return {"ok": True}


@router.patch("/users/{uid}/force-logout")
async def user_force_logout(uid: int, u: dict = Depends(require_user_admin), conn=Depends(get_db)):
    target = _in_scope(conn, u, uid)
    if not target:
        raise HTTPException(status_code=404)
    bump_sess_ver(conn, uid)
    audit.log(conn, u["id"], "user_force_logout", "user", uid, target["name"])
    conn.commit()
    return {"ok": True}


@router.patch("/users/{uid}/role")
async def user_client_role_update(request: Request, uid: int,
                                  u: dict = Depends(require_user_admin), conn=Depends(get_db)):
    if u["role"] != "platform_staff":
        raise HTTPException(status_code=403)
    target = conn.execute("SELECT name, role FROM users WHERE id=?", (uid,)).fetchone()
    if not target or target["role"] != "client":
        raise HTTPException(status_code=404)

    form = await request.form()
    client_role = form.get("client_role")
    if client_role not in CLIENT_ROLE_LABELS:
        return JSONResponse({"error": "담당 구분 값이 올바르지 않습니다."}, status_code=400)

    old = conn.execute("SELECT client_role FROM client_users WHERE user_id=?", (uid,)).fetchone()
    old_role = old["client_role"] if old else "all"
    conn.execute("UPDATE client_users SET client_role=? WHERE user_id=?", (client_role, uid))
    if client_role != old_role:
        audit.log(conn, u["id"], "role_change", "user", uid, target["name"],
                  detail={"client_role": [old_role, client_role]})
    conn.commit()
    return {"ok": True}
