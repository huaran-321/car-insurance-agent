"""建表 + 演示账号（契约 11 节）。幂等可重复执行：python scripts/init_db.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.shared import db as dbmod
from app.shared import security

DEMO_USERS = [
    ("user01", "123456", "user", "A001"),   # 需求：用户登录自带业务员 ID
    ("agent01", "123456", "agent", "A001"),
    ("op01", "123456", "operator", None),
]


def main():
    dbmod.init_db()
    conn = dbmod.connect()
    created = 0
    for username, pw, role, agent_id in DEMO_USERS:
        if dbmod.q1(conn, "SELECT id FROM users WHERE username=?", (username,)) is None:
            conn.execute(
                "INSERT INTO users(username,password_hash,role,agent_id,created_at) VALUES(?,?,?,?,?)",
                (username, security.hash_password(pw), role, agent_id, dbmod.now_iso()))
            created += 1
    conn.commit()
    users = dbmod.q1(conn, "SELECT COUNT(*) c FROM users")["c"]
    tables = [r["name"] for r in dbmod.qa(conn,
              "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    print(f"init_db OK: db={dbmod.settings.DB_PATH}")
    print(f"users={users} (new {created}): user01/agent01/op01 密码均 123456")
    print(f"tables({len(tables)}): {', '.join(tables)}")
    conn.close()


if __name__ == "__main__":
    main()
