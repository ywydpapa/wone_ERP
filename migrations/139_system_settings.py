# 프로그램 전반 설정(결재선/메시지/알림/일반/보안) 저장 테이블

def up(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS system_settings (
            company_id INTEGER NOT NULL DEFAULT 0,
            setting_key TEXT NOT NULL,
            setting_value TEXT NOT NULL DEFAULT '',
            updated_by INTEGER,
            updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            PRIMARY KEY (company_id, setting_key)
        )
    """)
    conn.commit()
