from core.tz import now_kst

SETTING_DEFAULTS = {
    # 일반 설정
    "company_display_name": "",
    "default_currency": "KRW",
    "date_format": "YYYY-MM-DD",
    # 결재선 및 결재 정책
    "approval_allow_final": "1",
    "approval_allow_deputy": "1",
    "approval_auto_preset": "1",
    "notify_approval_request": "1",
    "notify_approval_done": "1",
    "notify_approval_reject": "1",
    "notify_approval_ref": "1",
    # 메시지 / 채팅 / 알림 수신 설정
    "chat_enabled": "1",
    "chat_file_upload": "1",
    "chat_max_file_mb": "10",
    "msg_enabled": "1",
    "msg_allow_worker_dm": "1",
    "notify_new_message": "1",
    "notify_work_request": "1",
    "notify_leave_request": "1",
    # 보안 및 운영
    "audit_log_retention_days": "365",
    "export_require_reason": "1",
}

ALLOWED_KEYS = set(SETTING_DEFAULTS.keys())


def get_settings(conn, company_id: int) -> dict:
    result = dict(SETTING_DEFAULTS)
    try:
        rows = conn.execute(
            "SELECT setting_key, setting_value FROM system_settings WHERE company_id=?",
            (company_id or 0,),
        ).fetchall()
        for r in rows:
            k = r["setting_key"]
            if k in ALLOWED_KEYS:
                result[k] = r["setting_value"]
    except Exception:
        pass
    return result


def get_setting(conn, company_id: int, key: str) -> str:
    default_val = SETTING_DEFAULTS.get(key, "")
    try:
        row = conn.execute(
            "SELECT setting_value FROM system_settings WHERE company_id=? AND setting_key=?",
            (company_id or 0, key),
        ).fetchone()
        return row["setting_value"] if row else default_val
    except Exception:
        return default_val


def is_enabled(conn, company_id: int, key: str) -> bool:
    return get_setting(conn, company_id, key) == "1"


def save_settings(conn, company_id: int, updates: dict, user_id: int):
    cid = company_id or 0
    now_str = now_kst().strftime("%Y-%m-%d %H:%M:%S")
    for k, v in updates.items():
        if k not in ALLOWED_KEYS:
            continue
        val = str(v) if v is not None else ""
        conn.execute(
            """INSERT OR REPLACE INTO system_settings
               (company_id, setting_key, setting_value, updated_by, updated_at)
               VALUES (?, ?, ?, ?, ?)""",
            (cid, k, val, user_id, now_str),
        )
    conn.commit()
