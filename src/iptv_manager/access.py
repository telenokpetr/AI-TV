"""Persistent panel identity and independently revocable IPTV credentials."""
import base64
import hashlib
import json
import secrets
import string
from datetime import datetime, timezone


def password_hash(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1)
    return salt.hex() + ":" + digest.hex()


def password_matches(password: str, encoded: str) -> bool:
    salt, expected = encoded.split(":")
    actual = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1)
    return secrets.compare_digest(actual, bytes.fromhex(expected))


def client_password() -> str:
    while True:
        value = ''.join(secrets.choice(string.ascii_letters + string.digits) for _ in range(8))
        if any(c.isalpha() for c in value) and any(c.isdigit() for c in value):
            return value


def basic_credentials(header: str) -> tuple[str, str] | None:
    try:
        scheme, payload = header.split(" ", 1)
        if scheme.lower() != "basic" or len(payload) > 2048:
            return None
        username, password = base64.b64decode(payload, validate=True).decode("utf-8").split(":", 1)
        return username, password
    except (ValueError, UnicodeError):
        return None


class AccessStore:
    def __init__(self, repo):
        self.repo = repo

    def initialize(self, username: str, password: str):
        with self.repo.connect() as db:
            if not db.execute("SELECT 1 FROM access_settings WHERE key='admin'").fetchone():
                value = json.dumps({"username": username, "hash": password_hash(password)})
                db.execute("INSERT OR IGNORE INTO access_settings VALUES ('admin',?)", (value,))
        self.worker_token()

    def playback_secret(self, *, rotate=False):
        with self.repo.connect() as db:
            if rotate:
                db.execute("DELETE FROM access_settings WHERE key='admin_playback'")
            row = db.execute("SELECT value FROM access_settings WHERE key='admin_playback'").fetchone()
            if row:
                return row[0]
            db.execute("INSERT OR IGNORE INTO access_settings VALUES ('admin_playback',?)",
                       (secrets.token_urlsafe(32),))
            return db.execute("SELECT value FROM access_settings WHERE key='admin_playback'").fetchone()[0]

    def admin(self):
        with self.repo.connect() as db:
            row = db.execute("SELECT value FROM access_settings WHERE key='admin'").fetchone()
            return json.loads(row[0])

    def authenticate_admin(self, username: str, password: str) -> bool:
        admin = self.admin()
        return (len(password) <= 128 and secrets.compare_digest(username.encode(), admin['username'].encode())
                and password_matches(password, admin['hash']))

    def create_session(self, username: str, password: str):
        token = secrets.token_urlsafe(32)
        key = "session:" + hashlib.sha256(token.encode()).hexdigest()
        with self.repo.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            admin = json.loads(db.execute("SELECT value FROM access_settings WHERE key='admin'").fetchone()[0])
            if username != admin["username"] or not password_matches(password, admin["hash"]):
                return None
            db.execute("INSERT INTO access_settings VALUES (?,?)", (key, admin["hash"]))
        return token

    def session_username(self, token: str):
        if len(token) != 43:
            return None
        key = "session:" + hashlib.sha256(token.encode()).hexdigest()
        with self.repo.connect() as db:
            row = db.execute("SELECT value FROM access_settings WHERE key=?", (key,)).fetchone()
            if not row:
                return None
            admin = json.loads(db.execute("SELECT value FROM access_settings WHERE key='admin'").fetchone()[0])
        if secrets.compare_digest(row[0], admin["hash"]):
            return admin["username"]
        return None

    def change_admin(self, current_username: str, current_password: str, username: str, password: str):
        hashed = password_hash(password)
        with self.repo.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            admin = json.loads(db.execute("SELECT value FROM access_settings WHERE key='admin'").fetchone()[0])
            if admin['username'] != current_username or not password_matches(current_password, admin['hash']):
                raise PermissionError("Текущий пароль неверен")
            if db.execute("SELECT 1 FROM iptv_clients WHERE username=?", (username,)).fetchone():
                raise ValueError("Этот логин уже используется клиентом IPTV")
            db.execute("DELETE FROM access_settings WHERE key='admin_playback'")
            db.execute("DELETE FROM access_settings WHERE key LIKE 'session:%'")
            db.execute("UPDATE access_settings SET value=? WHERE key='admin'",
                       (json.dumps({"username": username, "hash": hashed}),))

    def worker_token(self) -> str:
        with self.repo.connect() as db:
            db.execute("INSERT OR IGNORE INTO access_settings VALUES ('worker_token',?)", (secrets.token_urlsafe(32),))
            return db.execute("SELECT value FROM access_settings WHERE key='worker_token'").fetchone()[0]

    def clients(self):
        with self.repo.connect() as db:
            return [self._client(row) for row in db.execute("SELECT * FROM iptv_clients ORDER BY created_at DESC,id")]

    def create_automatic_client(self):
        client_id = secrets.token_hex(12)
        with self.repo.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT value FROM access_settings WHERE key='client_counter'").fetchone()
            number = int(row[0]) if row else 0
            admin = json.loads(db.execute("SELECT value FROM access_settings WHERE key='admin'").fetchone()[0])
            while True:
                number += 1
                username = f'usertv{number}'
                if username != admin['username'] and not db.execute("SELECT 1 FROM iptv_clients WHERE username=?", (username,)).fetchone():
                    break
            db.execute("INSERT INTO access_settings VALUES ('client_counter',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(number),))
            db.execute("INSERT INTO iptv_clients VALUES (?,?,?,?,?,1,?)",
                       (client_id, f'Клиент {number}', username, client_password(),
                        json.dumps(['my', 'kids', 'relax']), datetime.now(timezone.utc).isoformat()))
        return client_id

    @staticmethod
    def _client(row):
        return dict(row) | {"channels": json.loads(row['channels']), "enabled": bool(row['enabled'])}

    def update_client(self, client_id, *, enabled=None, channels=None, password=None, delete=False):
        with self.repo.connect() as db:
            if not db.execute("SELECT 1 FROM iptv_clients WHERE id=?", (client_id,)).fetchone():
                raise KeyError(client_id)
            if delete:
                db.execute("DELETE FROM iptv_clients WHERE id=?", (client_id,))
                return
            for key, value in (("enabled", int(enabled) if enabled is not None else None),
                               ("channels", json.dumps(channels) if channels is not None else None),
                               ("password", password)):
                if value is not None:
                    db.execute(f"UPDATE iptv_clients SET {key}=? WHERE id=?", (value, client_id))

    def playback_channels(self, username, password):
        if not username or not password or len(password) > 128:
            return None
        with self.repo.connect() as db:
            row = db.execute("SELECT * FROM iptv_clients WHERE username=?", (username,)).fetchone()
        if row:
            if row['enabled'] and secrets.compare_digest(password.encode(), row['password'].encode()):
                return json.loads(row['channels'])
            return None
        if username == self.admin()["username"] and secrets.compare_digest(password.encode(), self.playback_secret().encode()):
            return ["my", "kids", "relax"]
        return None
