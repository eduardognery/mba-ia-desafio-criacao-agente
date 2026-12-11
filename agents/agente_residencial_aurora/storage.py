"""Persistência local do condomínio e das confirmações da API."""
import json
import os
import re
import sqlite3
import unicodedata
import uuid
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_db_path = os.environ.get("AURORA_DB_PATH")
DB_PATH = Path(_db_path) if _db_path and _db_path.strip() else ROOT / ".adk" / "aurora.db"


def _normalize_area(value):
    normalized = unicodedata.normalize("NFKD", value.casefold())
    normalized = "".join(char for char in normalized if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", " ", normalized).strip()


def resolve_area(area):
    """Resolve o ID interno a partir do ID ou nome exibido da área."""
    target = _normalize_area(area)
    with connect() as db:
        rows = db.execute("SELECT id, name FROM areas").fetchall()
    for row in rows:
        if target in {_normalize_area(row["id"]), _normalize_area(row["name"])}:
            return row["id"]
    return None


@contextmanager
def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB_PATH, timeout=30, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA journal_mode=WAL")
    try:
        yield db
    finally:
        db.close()


def initialize():
    with connect() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS apartments (number TEXT PRIMARY KEY, resident TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS areas (id TEXT PRIMARY KEY, name TEXT NOT NULL, fee REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS reservations (
          code TEXT PRIMARY KEY, apartment TEXT NOT NULL, area TEXT NOT NULL, date TEXT NOT NULL,
          active INTEGER NOT NULL DEFAULT 1);
        CREATE UNIQUE INDEX IF NOT EXISTS one_active_reservation ON reservations(area,date) WHERE active=1;
        CREATE TABLE IF NOT EXISTS visitors (
          id INTEGER PRIMARY KEY AUTOINCREMENT, apartment TEXT NOT NULL, name TEXT NOT NULL, date TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS used_codes (code TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS confirmations (
          id TEXT PRIMARY KEY, session_id TEXT NOT NULL, apartment TEXT NOT NULL, action TEXT NOT NULL,
          details TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', function_call_id TEXT);
        """)
        columns = {r["name"] for r in db.execute("PRAGMA table_info(confirmations)")}
        if "function_call_id" not in columns:
            db.execute("ALTER TABLE confirmations ADD COLUMN function_call_id TEXT")
        # A claimed confirmation has not changed domain data unless the resumed
        # tool committed its own transaction; it is safe to offer it again.
        db.execute("UPDATE confirmations SET status='pending' WHERE status='processing'")
        db.executemany("INSERT OR IGNORE INTO apartments VALUES (?,?)", [(x["numero"], x["morador"]) for x in json.loads((ROOT / "dados/apartamentos.json").read_text(encoding="utf-8"))])
        db.executemany("INSERT OR IGNORE INTO areas VALUES (?,?,?)", [(x["id"], x["nome"], x["taxa"]) for x in json.loads((ROOT / "dados/areas.json").read_text(encoding="utf-8"))])


def restore():
    initialize()
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM reservations")
        db.execute("DELETE FROM visitors")
        db.execute("DELETE FROM used_codes")
        db.executemany("INSERT INTO reservations(code,apartment,area,date) VALUES (?,?,?,?)", [(x["codigo"], x["apartamento"], x["area"], x["data"]) for x in json.loads((ROOT / "dados/reservas.json").read_text(encoding="utf-8"))])
        db.executemany("INSERT INTO used_codes VALUES (?)", [(x["codigo"],) for x in json.loads((ROOT / "dados/reservas.json").read_text(encoding="utf-8"))])
        db.executemany("INSERT INTO visitors(apartment,name,date) VALUES (?,?,?)", [(x["apartamento"], x["nome"], x["data"]) for x in json.loads((ROOT / "dados/visitantes.json").read_text(encoding="utf-8"))])
        db.execute("UPDATE confirmations SET status='rejected' WHERE status='pending'")
        db.commit()


def reservations(apartment):
    with connect() as db:
        return [dict(r) for r in db.execute("SELECT code AS codigo, area, date AS data FROM reservations WHERE apartment=? AND active=1 ORDER BY date", (apartment,))]


def visitors(apartment):
    with connect() as db:
        return [dict(r) for r in db.execute("SELECT name AS nome, date AS data FROM visitors WHERE apartment=? ORDER BY date", (apartment,))]


def reserve(apartment, area, date):
    area = resolve_area(area)
    if area is None:
        return {"ok": False, "mensagem": "Área não encontrada. Informe uma área válida."}
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM areas WHERE id=?", (area,)).fetchone(): return {"ok": False, "mensagem": "Área não encontrada."}
        code = f"RSV-{uuid.uuid4().hex[:10].upper()}"
        try:
            db.execute("INSERT INTO reservations(code,apartment,area,date) VALUES (?,?,?,?)", (code, apartment, area, date))
            db.execute("INSERT INTO used_codes VALUES (?)", (code,))
        except sqlite3.IntegrityError:
            db.rollback()
            return {"ok": False, "mensagem": "Essa área já está reservada nessa data."}
        db.commit()
        return {"ok": True, "codigo": code, "area": area, "data": date}


def cancel(apartment, area, date):
    area = resolve_area(area)
    if area is None:
        return {"ok": False, "mensagem": "Área não encontrada. Informe uma área válida."}
    with connect() as db:
        cur = db.execute("UPDATE reservations SET active=0 WHERE apartment=? AND area=? AND date=? AND active=1", (apartment, area, date))
        return {"ok": bool(cur.rowcount), "mensagem": "Reserva cancelada." if cur.rowcount else "Não encontrei uma reserva sua nessa área e data."}


def pending(session_id):
    with connect() as db:
        return [{"id": r["id"], "acao": r["action"], "detalhes": json.loads(r["details"])} for r in db.execute("SELECT * FROM confirmations WHERE session_id=? AND status='pending'", (session_id,))]


def prepare(session_id, apartment, action, details, function_call_id):
    cid = uuid.uuid4().hex
    with connect() as db:
        db.execute("INSERT INTO confirmations(id,session_id,apartment,action,details,function_call_id) VALUES (?,?,?,?,?,?)", (cid, session_id, apartment, action, json.dumps(details, ensure_ascii=False), function_call_id))
    return {"status": "confirmacao_pendente", "id": cid, "acao": action, "detalhes": details}


def claim_confirmation(session_id, confirmation_id):
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM confirmations WHERE id=? AND session_id=? AND status='pending'", (confirmation_id, session_id)).fetchone()
        if not row: db.rollback(); return None
        db.execute("UPDATE confirmations SET status='processing' WHERE id=?", (confirmation_id,))
        db.commit()
        return dict(row)


def release_confirmation(confirmation_id):
    with connect() as db:
        db.execute("UPDATE confirmations SET status='pending' WHERE id=? AND status='processing'", (confirmation_id,))


def execute_confirmed_tool(function_call_id, accepted):
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM confirmations WHERE function_call_id=? AND status='processing'", (function_call_id,)).fetchone()
        if not row:
            db.rollback()
            return {"ok": False, "mensagem": "Confirmação indisponível."}
        details = json.loads(row["details"])
        if not accepted:
            result = {"ok": False, "mensagem": "Ação recusada; nenhum dado foi alterado."}
            status = "rejected"
        elif row["action"] == "reservar_area":
            code = f"RSV-{uuid.uuid4().hex[:10].upper()}"
            try:
                db.execute("INSERT INTO reservations(code,apartment,area,date) VALUES (?,?,?,?)", (code, row["apartment"], details["area"], details["data"]))
                db.execute("INSERT INTO used_codes VALUES (?)", (code,))
                result = {"ok": True, "codigo": code, "mensagem": "Reserva confirmada."}
                status = "approved"
            except sqlite3.IntegrityError:
                result = {"ok": False, "mensagem": "Essa área já está reservada nessa data."}
                status = "conflict"
        else:
            db.execute("INSERT INTO visitors(apartment,name,date) VALUES (?,?,?)", (row["apartment"], details["nome"], details["data"]))
            result = {"ok": True, "mensagem": "Visitante autorizado."}
            status = "approved"
        db.execute("UPDATE confirmations SET status=? WHERE id=?", (status, row["id"]))
        db.commit()
        return result
