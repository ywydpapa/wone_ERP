import json
import mimetypes
import os
import time

mimetypes.add_type("text/javascript", ".mjs")
mimetypes.add_type("application/wasm", ".wasm")
mimetypes.add_type("application/octet-stream", ".onnx")
import traceback
from contextlib import asynccontextmanager

from dotenv import load_dotenv
load_dotenv()

# SQLite localtime, date.today() 기준을 서버 타임존 설정과 무관하게 KST로 고정
os.environ["TZ"] = "Asia/Seoul"
if hasattr(time, "tzset"):
    time.tzset()

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from core.csrf import verify_csrf
from core.deps import AuthRedirect, templates, check_idle, check_session, check_pw_reset, SESSION_COOKIE
from core.db import get_sqlite
from core.perms import check_perm
from core.notification import get_unread_count

from routers.files import router as files_router
from routers import auth, dashboard, community
from routers.hr import router as hr_router
from routers.platform import router as platform_router
from routers.platform_work import router as platform_work_router
from routers.platform_export import router as platform_export_router
from routers.platform_company import router as platform_company_router
from routers.client import router as client_router
from routers.client_hr import router as client_hr_router
from routers.client_leave import router as client_leave_router
from routers.client_eval import router as client_eval_router
from routers.client_form import router as client_form_router
from routers.worker import router as worker_router
from routers.worker_message import router as message_router
from routers.slip import router as slip_router
from routers.erp_doc import router as erp_doc_router
from routers.erp_dashboard import router as erp_dashboard_router
from routers.erp_master import router as erp_master_router
from routers.erp_stock import router as erp_stock_router
from routers.erp_purchase import router as erp_purchase_router
from routers.erp_pr import router as erp_pr_router
from routers.erp_rfq import router as erp_rfq_router
from routers.erp_sales import router as erp_sales_router
from routers.erp_crm import router as erp_crm_router
from routers.erp_production import router as erp_production_router
from routers.erp_accounting import router as erp_accounting_router
from routers.erp_ledger import router as erp_ledger_router
from routers.erp_asset import router as erp_asset_router
from routers.erp_settlement import router as erp_settlement_router
from routers.erp_bank import router as erp_bank_router
from routers.erp_note import router as erp_note_router
from routers.erp_accrual import router as erp_accrual_router
from routers.erp_funds import router as erp_funds_router
from routers.erp_tax_extra import router as erp_tax_extra_router
from routers.erp_card import router as erp_card_router
from routers.erp_equity import router as erp_equity_router
from routers.accessibility import router as accessibility_router
from routers.mypage import router as mypage_router
from routers.hr_book import router as hr_book_router
from routers.hr_book_pay import router as hr_book_pay_router
from routers.hr_book_tax import router as hr_book_tax_router
from routers.hr_training import router as hr_training_router
from routers.audit import router as audit_router
from routers.users import router as users_router
from routers.settings import router as settings_router
from routers.labor_contract import router as labor_contract_router
from routers.help import router as help_router
from routers.cardnews import router as cardnews_router
from routers.banner import router as banner_router
from routers.chat import router as chat_router, get_total_chat_unread
from init_db import init_db


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title="WONE ERP", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None,
              dependencies=[Depends(check_idle), Depends(check_session), Depends(check_pw_reset), Depends(verify_csrf), Depends(check_perm)])


@app.exception_handler(AuthRedirect)
async def handle_auth_redirect(request: Request, exc: AuthRedirect):
    return RedirectResponse(url=exc.url, status_code=303)


ERROR_MESSAGES = {
    404: ("페이지를 찾을 수 없습니다", "요청하신 페이지가 존재하지 않거나 이동되었습니다."),
    403: ("접근 권한이 없습니다", "이 페이지에 접근할 수 있는 권한이 없습니다."),
    400: ("잘못된 요청입니다", "입력값을 확인한 뒤 다시 시도해 주세요."),
    500: ("서버 오류", "일시적인 오류가 발생했습니다. 잠시 후 다시 시도해 주세요."),
    "no_book": ("등록된 회사가 없습니다", "소속 회사가 등록된 계정만 이용할 수 있습니다. 관리자에게 회사 등록을 요청해 주세요."),
    "no_perm": ("접근 권한이 없습니다", "해당 메뉴에 대한 접근 권한이 없습니다. 관리자에게 문의해 주세요."),
}


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    # 로그인 폼의 CSRF 만료는 403 대신 로그인 페이지로 돌려보냄
    if exc.status_code == 403 and request.url.path == "/login_check":
        return RedirectResponse(url="/login?error=expired", status_code=303)
    title, message = ERROR_MESSAGES.get(exc.detail) or ERROR_MESSAGES.get(exc.status_code, ("오류", str(exc.detail)))
    return templates.TemplateResponse(
        request=request, name="error.html",
        context={"request": request, "page_title": title, "code": exc.status_code, "title": title, "message": message},
        status_code=exc.status_code,
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    return await http_exception_handler(request, StarletteHTTPException(status_code=400))


@app.exception_handler(Exception)
async def generic_exception_handler(request: Request, exc: Exception):
    traceback.print_exc()
    return templates.TemplateResponse(
        request=request, name="error.html",
        context={"request": request, "page_title": "서버 오류", "code": 500,
                 "title": "서버 오류", "message": "처리 중 오류가 발생했습니다. 잠시 후 다시 시도해 주세요."},
        status_code=500,
    )

SESSION_SECRET = os.getenv("SESSION_SECRET_KEY")
if not SESSION_SECRET:
    raise RuntimeError("SESSION_SECRET_KEY가 설정되지 않았습니다")

if not os.getenv("ERP_RNO_KEY"):
    raise RuntimeError("ERP_RNO_KEY가 설정되지 않았습니다")

A11Y_DEFAULT = {"high_contrast": False, "font_size": 100, "menu_font": 100, "large_target": False, "easy_mode": False, "head_mouse": False, "voice_amount": False, "dwell_read": False, "click_read": False, "tts_voice": "F1", "tts_speed": "normal", "sr_mode": False, "menu_code": False}


@app.middleware("http")
async def inject_nav_counts(request: Request, call_next):
    if not request.url.path.startswith("/static") and request.cookies.get(SESSION_COOKIE):
        logined = request.session.get("logined", False)

        if logined:
            conn = get_sqlite()
            try:
                uid = request.session.get("id")

                request.state.unread_messages = conn.execute(
                    "SELECT COUNT(*) FROM messages WHERE user_id=? AND direction='in' AND is_read=0",
                    (uid,),
                ).fetchone()[0]

                request.state.notif_count = get_unread_count(conn, uid)
                request.state.unread_chat = get_total_chat_unread(conn, uid)

                row = conn.execute(
                    "SELECT accessibility_settings FROM users WHERE id=?", (uid,)
                ).fetchone()
                request.state.accessibility = json.loads(row["accessibility_settings"]) if row and row["accessibility_settings"] else {}
            finally:
                conn.close()
        else:
            request.state.unread_messages = 0
            request.state.notif_count = 0
            request.state.unread_chat = 0
            request.state.accessibility = {}
    else:
        request.state.unread_messages = 0
        request.state.notif_count = 0
        request.state.unread_chat = 0
        request.state.accessibility = {}

    # 저장값에 없는 키(head_mouse 등)는 기본값으로
    request.state.accessibility = {**A11Y_DEFAULT, **request.state.accessibility}
    resp = await call_next(request)
    # 탭 작업창 iframe 허용 범위. 외부 사이트 프레이밍 차단
    resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    if request.url.path.startswith("/static"):
        resp.headers["Cache-Control"] = "no-cache, must-revalidate"
        if request.url.path.endswith(".mjs"):
            resp.headers["Content-Type"] = "text/javascript; charset=utf-8"
        elif request.url.path.endswith(".wasm"):
            resp.headers["Content-Type"] = "application/wasm"
        elif request.url.path.endswith(".onnx"):
            resp.headers["Content-Type"] = "application/octet-stream"
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return resp

# SessionMiddleware는 inject_nav_counts보다 나중에 등록해야
# add_middleware(insert(0))로 인해 바깥쪽(outer)에 위치함
app.add_middleware(
    SessionMiddleware,
    secret_key=SESSION_SECRET,
    session_cookie=SESSION_COOKIE,
    same_site="lax",
    https_only=os.getenv("ENV") == "production",
    max_age=43200,
)

app.mount("/static", StaticFiles(directory="static"), name="static")

app.include_router(files_router)
app.include_router(auth.router)
app.include_router(dashboard.router)
app.include_router(hr_router)
app.include_router(platform_work_router)
app.include_router(platform_router)
app.include_router(platform_export_router)
app.include_router(platform_company_router)
app.include_router(community.router)
app.include_router(client_router)
app.include_router(client_hr_router)
app.include_router(client_leave_router)
app.include_router(client_eval_router)
app.include_router(client_form_router)
app.include_router(worker_router)
app.include_router(message_router)
app.include_router(slip_router)
app.include_router(erp_doc_router)
app.include_router(erp_dashboard_router)
app.include_router(erp_master_router)
app.include_router(erp_stock_router)
app.include_router(erp_purchase_router)
app.include_router(erp_pr_router)
app.include_router(erp_rfq_router)
app.include_router(erp_sales_router)
app.include_router(erp_crm_router)
app.include_router(erp_production_router)
app.include_router(erp_accounting_router)
app.include_router(erp_ledger_router)
app.include_router(erp_asset_router)
app.include_router(erp_settlement_router)
app.include_router(erp_bank_router)
app.include_router(erp_note_router)
app.include_router(erp_accrual_router)
app.include_router(erp_funds_router)
app.include_router(erp_tax_extra_router)
app.include_router(erp_equity_router)
app.include_router(erp_card_router)
app.include_router(accessibility_router)
app.include_router(mypage_router)
app.include_router(hr_book_router)
app.include_router(hr_book_pay_router)
app.include_router(hr_book_tax_router)
app.include_router(hr_training_router)
app.include_router(audit_router)
app.include_router(users_router)
app.include_router(settings_router)
app.include_router(labor_contract_router)
app.include_router(help_router)
app.include_router(cardnews_router)
app.include_router(banner_router)
app.include_router(chat_router)
