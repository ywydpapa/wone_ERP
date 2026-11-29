# 채팅방 숨김/비우기 및 파일·이미지 첨부 컬럼 추가

def up(conn):
    mem_cols = {r[1] for r in conn.execute("PRAGMA table_info(chat_members)").fetchall()}
    if "is_hidden" not in mem_cols:
        conn.execute("ALTER TABLE chat_members ADD COLUMN is_hidden INTEGER NOT NULL DEFAULT 0")
    if "cleared_before_id" not in mem_cols:
        conn.execute("ALTER TABLE chat_members ADD COLUMN cleared_before_id INTEGER NOT NULL DEFAULT 0")

    msg_cols = {r[1] for r in conn.execute("PRAGMA table_info(chat_messages)").fetchall()}
    if "file_name" not in msg_cols:
        conn.execute("ALTER TABLE chat_messages ADD COLUMN file_name TEXT NOT NULL DEFAULT ''")
    if "file_path" not in msg_cols:
        conn.execute("ALTER TABLE chat_messages ADD COLUMN file_path TEXT NOT NULL DEFAULT ''")
    if "file_size" not in msg_cols:
        conn.execute("ALTER TABLE chat_messages ADD COLUMN file_size INTEGER NOT NULL DEFAULT 0")
    if "file_kind" not in msg_cols:
        conn.execute("ALTER TABLE chat_messages ADD COLUMN file_kind TEXT NOT NULL DEFAULT ''")

    conn.commit()
