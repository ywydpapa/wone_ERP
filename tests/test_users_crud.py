import re


def _login_raw(client, username):
    html = client.get("/login").text
    tok = re.search(r"[a-f0-9]{64}", html).group(0)
    return client.post(
        "/login_check",
        data={"username": username, "password": "1234", "csrf_token": tok},
        follow_redirects=False,
    )


def test_user_create_perms_and_delete(login, db, seed):
    staff = login("t_staff")
    mgr_a = login("a_mgr")
    mgr_b = login("b_mgr")

    # 1. 고객사 관리자는 platform_staff 생성 불가 (403)
    bad_role = mgr_a.post(
        "/users/api/create",
        json={"username": "bad_staff", "name": "불가", "password": "1234", "role": "platform_staff"},
    )
    assert bad_role.status_code == 403

    # 2. 고객사 관리자 A가 소속 근로자 생성 + 초기 권한 할당 (회계=none, 인사=view)
    create_res = mgr_a.post(
        "/users/api/create",
        json={
            "username": "new_wk_a",
            "name": "신규사원A",
            "password": "pass1234",
            "role": "worker",
            "dept": "영업팀",
            "position": "사원",
            "must_change_password": False,
            "perms": {"fi": "none", "hr": "view"},
        },
    )
    assert create_res.status_code == 200
    new_uid = create_res.json()["id"]

    # DB에 사용자, employees, user_perms, 감사 로그 확인
    u_row = db.execute("SELECT * FROM users WHERE id=?", (new_uid,)).fetchone()
    assert u_row["username"] == "new_wk_a"
    assert u_row["role"] == "worker"

    emp_row = db.execute("SELECT * FROM employees WHERE user_id=?", (new_uid,)).fetchone()
    assert emp_row is not None and emp_row["company_id"] == seed["a"]["company"]

    perms_map = {
        r["group_key"]: r["level"]
        for r in db.execute("SELECT group_key, level FROM user_perms WHERE user_id=?", (new_uid,)).fetchall()
    }
    assert perms_map == {"fi": "none", "hr": "view"}

    # 3. 운영팀은 특정 고객사 관리자(client) 생성 가능
    create_cli = staff.post(
        "/users/api/create",
        json={
            "username": "new_cli_b",
            "name": "B사담당자",
            "password": "pass1234",
            "role": "client",
            "company_id": seed["b"]["company"],
            "client_role": "hr",
            "perms": {"admin": "none"},
        },
    )
    assert create_cli.status_code == 200
    cli_uid = create_cli.json()["id"]
    cu = db.execute("SELECT * FROM client_users WHERE user_id=?", (cli_uid,)).fetchone()
    assert cu["company_id"] == seed["b"]["company"] and cu["client_role"] == "hr"

    # 4. 타 회사 관리자(B)는 A사 사용자 삭제 불가 (404)
    assert mgr_b.post(f"/users/{new_uid}/delete").status_code == 404

    # 5. 본인 계정 삭제 불가 (400)
    assert mgr_a.post(f"/users/{seed['a']['mgr']}/delete").status_code == 400

    # 6. A사 관리자가 본인 소속 신규 사용자 삭제 성공 및 데이터 정리 확인
    del_res = mgr_a.post(f"/users/{new_uid}/delete")
    assert del_res.status_code == 200
    assert db.execute("SELECT 1 FROM users WHERE id=?", (new_uid,)).fetchone() is None
    assert db.execute("SELECT 1 FROM user_perms WHERE user_id=?", (new_uid,)).fetchone() is None
    assert db.execute("SELECT 1 FROM audit_logs WHERE action='user_delete' AND target_id=?", (new_uid,)).fetchone() is not None


def test_user_create_delete_csrf(raw_client, seed):
    _login_raw(raw_client, "t_staff")
    res_no_csrf = raw_client.post(
        "/users/api/create",
        json={"username": "csrf_u", "name": "테스트", "password": "1234", "role": "platform_staff"},
    )
    assert res_no_csrf.status_code == 403
