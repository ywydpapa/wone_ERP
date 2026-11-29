import re


def _login_raw(client, username):
    html = client.get("/login").text
    tok = re.search(r"[a-f0-9]{64}", html).group(0)
    return client.post(
        "/login_check",
        data={"username": username, "password": "1234", "csrf_token": tok},
        follow_redirects=False,
    )


def test_chat_dm_group_and_unread_flow(login, seed):
    staff = login("t_staff")
    mgr_a = login("a_mgr")
    wk_a = login("a_wk")

    # 1. 채팅 페이지 및 구성원 목록 조회
    res = mgr_a.get("/chat")
    assert res.status_code == 200
    assert "팀 채팅" in res.text

    members_res = mgr_a.get("/chat/api/members")
    assert members_res.status_code == 200
    member_ids = {m["id"] for m in members_res.json()["members"]}
    assert seed["a"]["wk"] in member_ids
    assert seed["b"]["mgr"] not in member_ids  # 타 회사 구성원은 격리

    # 2. 타 회사 사용자와 DM 생성 시 403 차단
    res_forbidden = mgr_a.post("/chat/api/rooms/dm", json={"target_user_id": seed["b"]["mgr"]})
    assert res_forbidden.status_code == 403

    # 3. 같은 회사 구성원과 1:1 DM 생성 및 중복 방지 확인
    r_dm1 = mgr_a.post("/chat/api/rooms/dm", json={"target_user_id": seed["a"]["wk"]})
    assert r_dm1.status_code == 200
    dm_id = r_dm1.json()["room_id"]

    r_dm2 = wk_a.post("/chat/api/rooms/dm", json={"target_user_id": seed["a"]["mgr"]})
    assert r_dm2.status_code == 200
    assert r_dm2.json()["room_id"] == dm_id

    # 4. 메시지 전송 및 상대방 미읽음 카운트 확인
    send_res = mgr_a.post(f"/chat/api/rooms/{dm_id}/messages", json={"body": "안녕하세요, 업무 확인 부탁드립니다."})
    assert send_res.status_code == 200
    msg_id = send_res.json()["message"]["id"]

    poll_wk = wk_a.get("/chat/api/poll?room_id=0&after_id=0")
    assert poll_wk.status_code == 200
    assert poll_wk.json()["total_unread"] == 1

    # 5. 상대방이 방을 열면 읽음 처리됨
    msgs_res = wk_a.get(f"/chat/api/rooms/{dm_id}/messages")
    assert msgs_res.status_code == 200
    assert any(m["id"] == msg_id for m in msgs_res.json()["messages"])

    poll_wk_after = wk_a.get("/chat/api/poll?room_id=0&after_id=0")
    assert poll_wk_after.json()["total_unread"] == 0

    # 6. 그룹 채팅 생성, 초대, 나가기
    grp_res = staff.post(
        "/chat/api/rooms/group",
        json={"name": "프로젝트 협업방", "member_ids": [seed["a"]["mgr"]]},
    )
    assert grp_res.status_code == 200
    grp_id = grp_res.json()["room_id"]

    inv_res = staff.post(
        f"/chat/api/rooms/{grp_id}/members",
        json={"user_ids": [seed["a"]["wk"]]},
    )
    assert inv_res.status_code == 200
    assert inv_res.json()["added_count"] == 1

    leave_res = wk_a.post(f"/chat/api/rooms/{grp_id}/leave")
    assert leave_res.status_code == 200

    # 나간 후 메시지 조회 시 403
    after_leave = wk_a.get(f"/chat/api/rooms/{grp_id}/messages")
    assert after_leave.status_code == 403


def test_chat_csrf_protection(raw_client, seed):
    _login_raw(raw_client, "a_mgr")

    # CSRF 헤더 없이 POST 시 403
    res_no_csrf = raw_client.post("/chat/api/rooms/dm", json={"target_user_id": seed["a"]["wk"]})
    assert res_no_csrf.status_code == 403

    # 유효한 CSRF 토큰과 함께 POST 시 200
    page_html = raw_client.get("/chat").text
    csrf_tok = re.search(r'<meta\s+name=["\']csrf-token["\']\s+content=["\']([a-f0-9]{64})["\']', page_html).group(1)

    res_ok = raw_client.post(
        "/chat/api/rooms/dm",
        json={"target_user_id": seed["a"]["wk"]},
        headers={"X-CSRF-Token": csrf_tok},
    )
    assert res_ok.status_code == 200
    assert res_ok.json()["ok"] is True


def test_chat_hide_delete_and_file_upload(login, raw_client, seed):
    staff = login("t_staff")
    mgr_a = login("a_mgr")
    wk_a = login("a_wk")
    mgr_b = login("b_mgr")

    # 1. DM 생성 및 메시지 전송
    dm_id = mgr_a.post("/chat/api/rooms/dm", json={"target_user_id": seed["a"]["wk"]}).json()["room_id"]
    mgr_a.post(f"/chat/api/rooms/{dm_id}/messages", json={"body": "첫 번째 메시지"})

    # 2. PDF, 이미지 업로드 및 허용되지 않은 확장자 차단 확인
    pdf_res = mgr_a.post(
        f"/chat/api/rooms/{dm_id}/files",
        files={"file": ("report.pdf", b"%PDF-1.4 sample pdf", "application/pdf")},
        data={"body": "견적서 첨부합니다"},
    )
    assert pdf_res.status_code == 200
    pdf_msg = pdf_res.json()["message"]
    assert pdf_msg["file_kind"] == "pdf"
    assert pdf_msg["file_name"] == "report.pdf"

    img_res = mgr_a.post(
        f"/chat/api/rooms/{dm_id}/files",
        files={"file": ("photo.png", b"\x89PNG\r\n\x1a\nfake", "image/png")},
        data={"body": ""},
    )
    assert img_res.status_code == 200
    img_msg = img_res.json()["message"]
    assert img_msg["file_kind"] == "image"
    assert img_msg["msg_type"] == "image"

    bad_res = mgr_a.post(
        f"/chat/api/rooms/{dm_id}/files",
        files={"file": ("malware.exe", b"MZ...", "application/octet-stream")},
    )
    assert bad_res.status_code == 400

    # 3. 참여자만 /files/chat/{path} 다운로드 가능 (비참여자 404)
    dl_ok = wk_a.get(f"/files/chat/{pdf_msg['file_path']}")
    assert dl_ok.status_code == 200
    dl_denied = mgr_b.get(f"/files/chat/{pdf_msg['file_path']}")
    assert dl_denied.status_code == 404

    # 4. 대화방 숨기기 -> 목록에서 사라짐 -> 상대방 새 메시지 시 다시 나타남
    hide_res = mgr_a.post(f"/chat/api/rooms/{dm_id}/hide")
    assert hide_res.status_code == 200
    rooms_after_hide = mgr_a.get("/chat/api/rooms").json()["rooms"]
    assert all(r["id"] != dm_id for r in rooms_after_hide)

    wk_a.post(f"/chat/api/rooms/{dm_id}/messages", json={"body": "숨김 해제 테스트"})
    rooms_after_msg = mgr_a.get("/chat/api/rooms").json()["rooms"]
    assert any(r["id"] == dm_id for r in rooms_after_msg)

    # 5. DM 삭제(대화 지우기) -> 본인에게 이전 내역 비워짐, 상대방은 유지
    del_dm = mgr_a.post(f"/chat/api/rooms/{dm_id}/delete")
    assert del_dm.status_code == 200
    assert del_dm.json()["mode"] == "cleared"
    assert all(r["id"] != dm_id for r in mgr_a.get("/chat/api/rooms").json()["rooms"])

    # 다시 DM 열어도 이전 메시지는 보이지 않음, 상대방은 그대로 보임
    mgr_a.post("/chat/api/rooms/dm", json={"target_user_id": seed["a"]["wk"]})
    assert len(mgr_a.get(f"/chat/api/rooms/{dm_id}/messages").json()["messages"]) == 0
    assert len(wk_a.get(f"/chat/api/rooms/{dm_id}/messages").json()["messages"]) >= 3

    # 6. 방장이 그룹 채팅방 삭제 시 전체 삭제 확인
    grp_id = staff.post(
        "/chat/api/rooms/group",
        json={"name": "삭제 테스트방", "member_ids": [seed["a"]["mgr"]]},
    ).json()["room_id"]
    del_grp = staff.post(f"/chat/api/rooms/{grp_id}/delete")
    assert del_grp.status_code == 200
    assert del_grp.json()["mode"] == "deleted"
    assert mgr_a.get(f"/chat/api/rooms/{grp_id}/messages").status_code == 403

