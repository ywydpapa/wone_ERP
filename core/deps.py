import logging
import os
import time
from urllib.parse import urlencode

from fastapi import Request, Depends

log = logging.getLogger("wone.auth")
from fastapi.templating import Jinja2Templates

from core.csrf import ensure_token, csrf_input_html
from core.db import get_sqlite
from core.help import find_help, PAGES
from core.tz import now_kst, today_kst


def csrf_context(request):
    try:
        token = ensure_token(request)
    except Exception:
        return {"csrf_input": "", "csrf_token": ""}
    return {"csrf_input": csrf_input_html(token), "csrf_token": token}


def hr_book_context(request):
    # 급여 모듈 사이드바의 book 전환 위젯용. 스태프가 아니면 조회할 필요 없음
    if request.session.get("role") != "platform_staff":
        return {}
    from core.books import book_label
    conn = get_sqlite()
    try:
        book = int(request.session.get("hr_book", 0))
        delegated = [dict(r) for r in conn.execute(
            "SELECT id, name FROM client_companies WHERE payroll_delegated=1 AND status='active' ORDER BY name"
        ).fetchall()]
        name = book_label(conn, book)
    finally:
        conn.close()
    return {"hr_book": book, "hr_book_name": name, "hr_book_companies": delegated}


# 전표 변경 알림 대상 조회 화면
SLIP_VIEWS = ("/slip_list", "/slip_entry", "/ledger/", "/report/", "/tax/", "/budget/vs-actual", "/fi/closing", "/fi/year-end", "/fi/fiscal", "/fa", "/erp_fa")


def watch_context(request):
    return {"watch": "slip" if request.url.path.startswith(SLIP_VIEWS) else ""}


def fy_context(request):
    return {"fy": today_kst().year}


def fav_context(request):
    uid = request.session.get("id")
    if not uid or not request.session.get("logined"):
        return {}
    conn = get_sqlite()
    try:
        favs = [dict(r) for r in conn.execute(
            "SELECT href, label FROM menu_favs WHERE user_id=? ORDER BY sort, created_at", (uid,)
        ).fetchall()]
        row = conn.execute("SELECT hidden FROM menu_prefs WHERE user_id=?", (uid,)).fetchone()
        none_groups = [r["group_key"] for r in conn.execute(
            "SELECT group_key FROM user_perms WHERE user_id=? AND level='none'", (uid,)
        ).fetchall()]
    finally:
        conn.close()
    hidden = row["hidden"].split(",") if row and row["hidden"] else []
    # menu_prefs 저장값은 미변경. 권한 none 그룹은 표시 단계에서만 숨김 합산
    menu_hidden = list(set(hidden) | set(none_groups))
    return {"menu_favs": favs, "menu_hidden": menu_hidden}


templates = Jinja2Templates(directory="templates", context_processors=[csrf_context, hr_book_context, watch_context, fav_context, fy_context])


def req_period(request):
    now = now_kst()
    try:
        year = int(request.query_params.get("year", now.year))
        month = int(request.query_params.get("month", now.month))
    except ValueError:
        year, month = now.year, now.month
    return year, month


# 현재 쿼리 유지, None 값은 키 삭제
def qs(params, **kw):
    d = dict(params)
    for k, v in kw.items():
        if v is None:
            d.pop(k, None)
        else:
            d[k] = v
    return urlencode(d)


templates.env.filters["qs"] = qs
templates.env.globals["find_help"] = find_help
templates.env.globals["help_pages"] = PAGES
# DB 일시 문자열(YYYY-MM-DD HH:MM:SS) 자리수 기준 절단
for name, n in (("ymd", 10), ("ym", 7), ("ymdhm", 16), ("hm", 5)):
    templates.env.filters[name] = lambda v, n=n: (v or "")[:n]


class AuthRedirect(Exception):
    def __init__(self, url="/login"):
        self.url = url


IDLE_TIMEOUT = int(os.getenv("IDLE_TIMEOUT", "1800"))
# localhost는 포트가 달라도 쿠키 공유. recruit와 이름이 겹치면 세션 충돌
SESSION_COOKIE = "erp_session"


def check_idle(request: Request):
    if not request.session.get("logined"):
        # 세션 쿠키는 있는데 세션이 비어있으면 깨진 쿠키 - 교체
        if request.cookies.get(SESSION_COOKIE) and not request.session:
            log.warning("broken cookie: %s %s", request.method, request.url.path)
            request.session["_invalid"] = 1
        return
    now = time.time()
    last = request.session.get("last_seen")
    if last and now - last > IDLE_TIMEOUT:
        log.info("timeout: user=%s idle=%.0fs", request.session.get("id"), now - last)
        request.session.clear()
        raise AuthRedirect("/login?error=timeout")
    if request.url.path != "/chat/api/poll":
        request.session["last_seen"] = now


def retired(conn, uid):
    # 퇴사일 당일까지 근무일. 재입사 등으로 재직 중인 소속이 하나라도 있으면 허용
    rows = conn.execute(
        "SELECT status, resign_date FROM employees WHERE user_id=?", (uid,)
    ).fetchall()
    today = today_kst().isoformat()
    return bool(rows) and all(
        r["status"] == "retired" and (not r["resign_date"] or r["resign_date"] < today) for r in rows
    )


def bump_sess_ver(conn, uid):
    conn.execute("UPDATE users SET sess_ver = sess_ver + 1 WHERE id=?", (uid,))


def check_session(request: Request):
    if not request.session.get("logined"):
        return
    uid = request.session.get("id")
    conn = get_sqlite()
    try:
        row = conn.execute(
            "SELECT role, is_hr_admin, locked_until, sess_ver FROM users WHERE id=?", (uid,)
        ).fetchone()
        if not row:
            request.session.clear()
            raise AuthRedirect("/login")

        now = now_kst().strftime("%Y-%m-%d %H:%M:%S")
        if row["locked_until"] and row["locked_until"] > now:
            log.info("locked mid-session: user=%s", uid)
            request.session.clear()
            raise AuthRedirect("/login?error=locked")

        if row["sess_ver"] != request.session.get("sess_ver", 0):
            log.info("forced logout: user=%s", uid)
            request.session.clear()
            raise AuthRedirect("/login?error=forced")

        # 권한 변경 즉시 반영 위해 role, 담당 구분, HR 관리자 여부는 매 요청 DB 기준 갱신
        request.session["role"] = row["role"]
        request.session["is_hr_admin"] = bool(row["is_hr_admin"])
        if row["role"] == "client":
            cu = conn.execute("SELECT client_role FROM client_users WHERE user_id=?", (uid,)).fetchone()
            request.session["client_role"] = cu["client_role"] if cu else "all"

        if row["role"] == "worker" and retired(conn, uid):
            log.info("retired session closed: user=%s", uid)
            request.session.clear()
            raise AuthRedirect("/login?error=retired")
    finally:
        conn.close()


# 임시 비번 상태에서는 이 경로들만 허용
PW_RESET_ALLOWED = ("/mypage/profile", "/logout", "/static/", "/login")


def check_pw_reset(request: Request):
    if not request.session.get("pw_reset"):
        return
    path = request.url.path
    if any(path == p or path.startswith(p) for p in PW_RESET_ALLOWED):
        return
    raise AuthRedirect("/mypage/profile?pw_required=1")


def require_login(request: Request):
    if not request.session.get("logined", False):
        has_cookie = bool(request.cookies.get(SESSION_COOKIE))
        keys = list(request.session.keys())
        print(f"[AUTH] BLOCKED {request.method} {request.url.path} | cookie={has_cookie} session_keys={keys}")
        raise AuthRedirect("/login")
    return get_current_user(request)


def check_login(request):
    return request.session.get("logined", False)


def get_current_user(request):
    return {
        "id": request.session.get("id", 1),
        "name": request.session.get("name", ""),
        "role": request.session.get("role", "employee"),
        "is_hr_admin": request.session.get("is_hr_admin", False),
    }


def get_db():
    conn = get_sqlite()
    try:
        yield conn
    finally:
        conn.close()




def require_staff(request: Request):
    user = require_login(request)
    if user["role"] != "platform_staff":
        raise AuthRedirect("/")
    return user


def require_client(allowed_roles=None):
    def dep(request: Request):
        user = require_login(request)
        if user["role"] != "client":
            raise AuthRedirect("/")
        if allowed_roles:
            client_role = request.session.get("client_role", "all")
            if client_role != "all" and client_role not in allowed_roles:
                raise AuthRedirect("/")
        return user
    return dep


def require_client_hr(request: Request):
    return require_client(allowed_roles=("hr",))(request)


def require_client_with_company(allowed_roles=None):
    from core.attendance import get_company_id_for_client

    def dep(request: Request, conn=Depends(get_db)):
        user = require_client(allowed_roles)(request)
        company_id = get_company_id_for_client(conn, user["id"])
        if company_id is None:
            raise AuthRedirect("/")
        return {**user, "company_id": company_id}
    return dep


def require_client_hr_with_company(request: Request, conn=Depends(get_db)):
    from core.attendance import get_company_id_for_client

    user = require_client_hr(request)
    company_id = get_company_id_for_client(conn, user["id"])
    if company_id is None:
        raise AuthRedirect("/")
    return {**user, "company_id": company_id}


def require_worker(request: Request, conn=Depends(get_db)):
    user = require_login(request)
    if user["role"] != "worker":
        raise AuthRedirect("/")
    emp_id = get_employee_id(conn, user["id"])
    return {**user, "employee_id": emp_id}



def get_employee_id(conn, user_id):
    row = conn.execute(
        "SELECT id FROM employees WHERE user_id = ?", (user_id,)
    ).fetchone()
    return row["id"] if row else None
