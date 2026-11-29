# 구성원 간 채팅(1:1 및 그룹) 테이블 생성

def up(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS chat_rooms (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL DEFAULT '',
            room_type TEXT NOT NULL DEFAULT 'dm',
            dm_key TEXT DEFAULT NULL,
            created_by INTEGER,
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
        )
    """)
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_chat_rooms_dm_key
        ON chat_rooms (dm_key)
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS chat_members (
            room_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            last_read_id INTEGER NOT NULL DEFAULT 0,
            joined_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            PRIMARY KEY (room_id, user_id)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_chat_members_user_id
        ON chat_members (user_id, room_id)
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS chat_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            room_id INTEGER NOT NULL,
            sender_id INTEGER NOT NULL,
            sender_name TEXT NOT NULL DEFAULT '',
            msg_type TEXT NOT NULL DEFAULT 'text',
            body TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_chat_messages_room_id
        ON chat_messages (room_id, id)
    """)
    conn.commit()
