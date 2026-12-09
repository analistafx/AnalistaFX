"""Login e senha do FX Analista.

- Senhas NUNCA ficam em texto: só um hash PBKDF2-SHA256 com sal aleatório (padrão de mercado).
- Sessão = cookie com um token aleatório; no banco fica só o hash do token.
- Cada usuário tem "acesso até" (expires_at) — base para os planos mensais. Admin não expira.
- Muitas tentativas erradas seguidas bloqueiam o login por alguns minutos.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
import threading
import time
from pathlib import Path

DB = Path(__file__).with_name("users.db")
COOKIE = "fxa_sess"
ITER = 240_000
SESSION_DAYS_REMEMBER = 30
SESSION_HOURS = 12
_lock = threading.Lock()
_fails: dict[str, list[float]] = {}          # ip -> horários das tentativas erradas
MAX_FAILS, FAIL_WINDOW, BLOCK = 5, 600, 300  # 5 erros em 10 min → bloqueia 5 min


def _db() -> sqlite3.Connection:
    c = sqlite3.connect(DB, timeout=10)
    c.row_factory = sqlite3.Row
    return c


def init() -> None:
    with _lock, _db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS users(
            id INTEGER PRIMARY KEY, username TEXT UNIQUE COLLATE NOCASE, name TEXT,
            pw_hash TEXT, salt TEXT, role TEXT DEFAULT 'cliente',
            expires_at INTEGER, active INTEGER DEFAULT 1, created_at INTEGER, last_login INTEGER)""")
        c.execute("""CREATE TABLE IF NOT EXISTS prefs(user_id INTEGER PRIMARY KEY, balance REAL, risk REAL)""")
        if "mesa" not in {r[1] for r in c.execute("PRAGMA table_info(prefs)")}:
            c.execute("ALTER TABLE prefs ADD COLUMN mesa TEXT")          # regras da mesa proprietária (mesa.py)
        c.execute("""CREATE TABLE IF NOT EXISTS sessions(
            token_hash TEXT PRIMARY KEY, user_id INTEGER, expires INTEGER, created_at INTEGER, ip TEXT)""")


def _hash(pw: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), bytes.fromhex(salt), ITER).hex()


def _th(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def has_users() -> bool:
    init()
    with _db() as c:
        return c.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None


def _check_new(username: str, pw: str) -> str:
    username = (username or "").strip()
    if not (3 <= len(username) <= 40) or not all(ch.isalnum() or ch in "._-@" for ch in username):
        raise ValueError("Login: de 3 a 40 caracteres (letras, números, ponto, traço ou @).")
    if len(pw or "") < 8:
        raise ValueError("A senha precisa ter pelo menos 8 caracteres.")
    return username


def create_user(username: str, pw: str, name: str = "", role: str = "cliente", expires_at: int | None = None) -> int:
    username = _check_new(username, pw)
    salt = secrets.token_hex(16)
    init()
    with _lock, _db() as c:
        if c.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
            raise ValueError("Esse login já existe.")
        cur = c.execute("INSERT INTO users(username, name, pw_hash, salt, role, expires_at, created_at) VALUES (?,?,?,?,?,?,?)",
                        (username, name.strip() or username, _hash(pw, salt), salt, role, expires_at, int(time.time())))
        return cur.lastrowid


def setup_admin(username: str, pw: str, name: str = "") -> int:
    """Primeira conta do sistema (a sua). Só funciona enquanto não existe nenhum usuário."""
    if has_users():
        raise ValueError("O administrador já foi criado. Entre com seu login.")
    return create_user(username, pw, name, role="admin", expires_at=None)


def blocked(ip: str) -> int:
    now = time.time()
    with _lock:
        f = [t for t in _fails.get(ip, []) if now - t < FAIL_WINDOW]
        _fails[ip] = f
        if len(f) >= MAX_FAILS:
            return max(0, int(f[-1] + BLOCK - now))
    return 0


def login(username: str, pw: str, ip: str, remember: bool) -> tuple[str, int]:
    """Confere login/senha. Devolve (token, segundos de validade). Erros vêm como ValueError com a mensagem da tela."""
    wait = blocked(ip)
    if wait:
        raise ValueError(f"Muitas tentativas erradas. Tente de novo em {wait // 60 + 1} min.")
    init()
    with _db() as c:
        u = c.execute("SELECT * FROM users WHERE username = ?", ((username or "").strip(),)).fetchone()
    ok = bool(u) and hmac.compare_digest(_hash(pw or "", u["salt"]), u["pw_hash"])
    if not ok:
        if not u:
            _hash(pw or "", "00" * 16)        # mesmo tempo de resposta com ou sem usuário
        with _lock:
            _fails.setdefault(ip, []).append(time.time())
        raise ValueError("Login ou senha incorretos.")
    if not u["active"]:
        raise ValueError("Esse acesso está desativado.")
    if u["role"] != "admin" and u["expires_at"] and u["expires_at"] < time.time():
        raise ValueError("Seu plano venceu. Renove para continuar acessando.")
    with _lock:
        _fails.pop(ip, None)
    token = secrets.token_urlsafe(32)
    ttl = SESSION_DAYS_REMEMBER * 86400 if remember else SESSION_HOURS * 3600
    now = int(time.time())
    with _lock, _db() as c:
        c.execute("DELETE FROM sessions WHERE expires < ?", (now,))
        c.execute("INSERT INTO sessions VALUES (?,?,?,?,?)", (_th(token), u["id"], now + ttl, now, ip))
        c.execute("UPDATE users SET last_login = ? WHERE id = ?", (now, u["id"]))
    return token, ttl


_cache: dict[str, tuple[float, dict | None]] = {}


def user_from_token(token: str | None) -> dict | None:
    """Usuário da sessão (ou None). Cache de 20 s para não ir ao banco a cada clique."""
    if not token:
        return None
    now = time.time()
    hit = _cache.get(token)
    if hit and now - hit[0] < 20:
        return hit[1]
    with _db() as c:
        r = c.execute("""SELECT u.id, u.username, u.name, u.role, u.expires_at, u.active, s.expires FROM sessions s
                         JOIN users u ON u.id = s.user_id WHERE s.token_hash = ?""", (_th(token),)).fetchone()
    u = None
    if r and r["expires"] > now and r["active"] and (r["role"] == "admin" or not r["expires_at"] or r["expires_at"] > now):
        u = {k: r[k] for k in ("id", "username", "name", "role", "expires_at")}
    if len(_cache) > 2000:
        _cache.clear()
    _cache[token] = (now, u)
    return u


def get_prefs(user_id: int) -> dict | None:
    """Banca e risco salvos por esse login (None se ainda não salvou)."""
    init()
    with _db() as c:
        r = c.execute("SELECT balance, risk FROM prefs WHERE user_id = ?", (user_id,)).fetchone()
    return {"balance": r["balance"], "risk": r["risk"]} if r else None


def set_prefs(user_id: int, balance: float, risk: float) -> None:
    init()
    with _lock, _db() as c:
        c.execute("INSERT INTO prefs(user_id, balance, risk) VALUES (?,?,?) "
                  "ON CONFLICT(user_id) DO UPDATE SET balance = excluded.balance, risk = excluded.risk", (user_id, balance, risk))


def logout(token: str | None) -> None:
    if not token:
        return
    _cache.pop(token, None)
    with _lock, _db() as c:
        c.execute("DELETE FROM sessions WHERE token_hash = ?", (_th(token),))
