import re


def _login_raw(client, username):
    html = client.get("/login").text
    tok = re.search(r"[a-f0-9]{64}", html).group(0)
    return client.post(
        "/login_check",
        data={"username": username, "password": "1234", "csrf_token": tok},
        follow_redirects=False,
    )


def test_settings_admin_access_and_save(login, db, seed):
    staff = login("t_staff")
    mgr_a = login("a_mgr")
    wk_a = login("a_wk")

    # 1. 관리자(platform_staff, client)는 접근 가능, 근로자(worker)는 403 차단
    assert staff.get("/settings").status_code == 200
    res_a = mgr_a.get("/settings")
    assert res_a.status_code == 200
    assert "프로그램 설정" in res_a.text
    assert "결재선" in res_a.text

    assert wk_a.get("/settings").status_code == 403
    assert wk_a.post("/settings/api/save", json={"settings": {"chat_enabled": "0"}}).status_code == 403

    # 2. 고객사 A 설정 저장 및 회사별 격리 확인
    save_res = mgr_a.post(
        "/settings/api/save",
        json={
            "settings": {
                "company_display_name": "테스트회사A",
                "chat_enabled": "0",
                "chat_file_upload": "0",
                "notify_approval_request": "0",
            }
        },
    )
    assert save_res.status_code == 200
    assert save_res.json()["ok"] is True

    # 감사 로그 기록 확인
    audit_row = db.execute(
        "SELECT 1 FROM audit_logs WHERE action='settings_update' AND target_id=?",
        (seed["a"]["company"],),
    ).fetchone()
    assert audit_row is not None

    # 3. 채팅 비활성화 설정 실제 반영 확인 (A사 근로자는 /chat 접근 차단, B사는 영향 없음)
    assert wk_a.get("/chat").status_code == 403
    mgr_b = login("b_mgr")
    assert mgr_b.get("/chat").status_code == 200

    # 4. 다시 활성화 후 파일 업로드 제한 테스트
    mgr_a.post(
        "/settings/api/save",
        json={"settings": {"chat_enabled": "1", "chat_file_upload": "0"}},
    )
    assert wk_a.get("/chat").status_code == 200
    dm_id = mgr_a.post("/chat/api/rooms/dm", json={"target_user_id": seed["a"]["wk"]}).json()["room_id"]
    up_res = mgr_a.post(
        f"/chat/api/rooms/{dm_id}/files",
        files={"file": ("doc.pdf", b"%PDF-1.4", "application/pdf")},
    )
    assert up_res.status_code == 403


def test_settings_csrf_protection(raw_client, seed):
    _login_raw(raw_client, "a_mgr")

    # CSRF 헤더 없이 POST 시 403
    res_no_csrf = raw_client.post("/settings/api/save", json={"settings": {"default_currency": "USD"}})
    assert res_no_csrf.status_code == 403

    # 유효한 CSRF 헤더 포함 시 200
    page_html = raw_client.get("/settings").text
    csrf_tok = re.search(r'<meta\s+name=["\']csrf-token["\']\s+content=["\']([a-f0-9]{64})["\']', page_html).group(1)

    res_ok = raw_client.post(
        "/settings/api/save",
        json={"settings": {"default_currency": "USD"}},
        headers={"X-CSRF-Token": csrf_tok},
    )
    assert res_ok.status_code == 200
    assert res_ok.json()["ok"] is True
