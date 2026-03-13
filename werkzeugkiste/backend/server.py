"""
Werkzeugkiste Backend - Python/FastAPI
Startet mit: python server.py
"""

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel
from typing import Optional
import sqlite3
import os
import uuid
import json
from datetime import datetime, timedelta
from contextlib import asynccontextmanager
from pathlib import Path
import asyncio
import uvicorn

# ── Datenbank Setup ────────────────────────────────────────────────────────
DB_PATH = Path(__file__).parent / "werkzeug.db"

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row   # Zugriff wie Dictionary
    return conn

def datenbank_erstellen():
    conn = get_db()
    c = conn.cursor()
    c.executescript("""
        CREATE TABLE IF NOT EXISTS mitarbeiter (
            id          TEXT PRIMARY KEY,
            name        TEXT NOT NULL,
            abteilung   TEXT,
            nfc_uid     TEXT UNIQUE NOT NULL,
            ist_admin   INTEGER DEFAULT 0,
            erstellt_am TEXT DEFAULT (datetime('now', 'localtime'))
        );

        CREATE TABLE IF NOT EXISTS konfiguration (
            schluessel  TEXT PRIMARY KEY,
            wert        TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS werkzeug (
            id          TEXT PRIMARY KEY,
            name        TEXT NOT NULL,
            kategorie   TEXT,
            barcode     TEXT UNIQUE NOT NULL,
            standort    TEXT DEFAULT 'Lager',
            erstellt_am TEXT DEFAULT (datetime('now', 'localtime'))
        );

        CREATE TABLE IF NOT EXISTS ausleihen (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            werkzeug_id       TEXT NOT NULL,
            mitarbeiter_id    TEXT NOT NULL,
            ausgeliehen_am    TEXT DEFAULT (datetime('now', 'localtime')),
            zurueckgegeben_am TEXT,
            FOREIGN KEY(werkzeug_id)    REFERENCES werkzeug(id),
            FOREIGN KEY(mitarbeiter_id) REFERENCES mitarbeiter(id)
        );

        CREATE TABLE IF NOT EXISTS aktive_session (
            mitarbeiter_id TEXT PRIMARY KEY,
            eingeloggt_am  TEXT DEFAULT (datetime('now', 'localtime')),
            FOREIGN KEY(mitarbeiter_id) REFERENCES mitarbeiter(id)
        );
    """)

    # Admin-PIN Standardwert
    c.execute("INSERT OR IGNORE INTO konfiguration (schluessel, wert) VALUES ('admin_pin', '1234')")

    # ist_admin Spalte nachrüsten (falls DB bereits existiert)
    try:
        c.execute("ALTER TABLE mitarbeiter ADD COLUMN ist_admin INTEGER DEFAULT 0")
    except Exception:
        pass  # Spalte existiert bereits

    # Demodaten nur einfügen wenn Tabelle leer
    anzahl = c.execute("SELECT COUNT(*) FROM mitarbeiter").fetchone()[0]
    if anzahl == 0:
        c.executemany(
            "INSERT INTO mitarbeiter (id, name, abteilung, nfc_uid) VALUES (?,?,?,?)",
            [
                ("m1", "Klaus Müller",   "Produktion", "NFC-MA-001"),
                ("m2", "Anna Schmidt",   "Wartung",    "NFC-MA-002"),
                ("m3", "Peter Wagner",   "Produktion", "NFC-MA-003"),
            ]
        )
        c.executemany(
            "INSERT INTO werkzeug (id, name, kategorie, barcode) VALUES (?,?,?,?)",
            [
                ("w1", "Akkubohrmaschine Bosch",  "Bohrmaschinen", "WZ-0001"),
                ("w2", "Winkelschleifer 125mm",   "Schleifer",     "WZ-0002"),
                ("w3", "Digitales Multimeter",    "Messgeräte",    "WZ-0003"),
                ("w4", "Drehmomentschlüssel 50Nm","Schrauber",     "WZ-0004"),
                ("w5", "Stichsäge Makita",        "Sägen",         "WZ-0005"),
                ("w6", "Laser-Wasserwaage",       "Messgeräte",    "WZ-0006"),
            ]
        )
    conn.commit()
    conn.close()
    print("✅ Datenbank bereit:", DB_PATH)

# ── WebSocket Manager ──────────────────────────────────────────────────────
class VerbindungsManager:
    def __init__(self):
        self.verbindungen: list[WebSocket] = []

    async def verbinden(self, ws: WebSocket):
        await ws.accept()
        self.verbindungen.append(ws)

    def trennen(self, ws: WebSocket):
        self.verbindungen.remove(ws)

    async def senden(self, daten: dict):
        nachricht = json.dumps(daten, ensure_ascii=False)
        for ws in self.verbindungen.copy():
            try:
                await ws.send_text(nachricht)
            except Exception:
                self.verbindungen.remove(ws)

manager = VerbindungsManager()

# ── App Start ──────────────────────────────────────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    datenbank_erstellen()
    yield

app = FastAPI(title="Werkzeugkiste API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Frontend-Dateien bereitstellen
frontend_pfad = Path(__file__).parent.parent / "frontend" / "static"
if frontend_pfad.exists():
    app.mount("/static", StaticFiles(directory=str(frontend_pfad)), name="static")

# ── Datenmodelle ───────────────────────────────────────────────────────────
class ScanEingabe(BaseModel):
    uid: str
    typ: str = "auto"   # "auto", "nfc", "barcode"

class NeuesMitarbeiter(BaseModel):
    name: str
    abteilung: Optional[str] = None
    nfc_uid: str
    ist_admin: int = 0

class AdminVerify(BaseModel):
    typ: str   # "pin" oder "nfc"
    wert: str

class NeuesWerkzeug(BaseModel):
    name: str
    kategorie: Optional[str] = None
    barcode: str

# ── NFC + Barcode Logik ────────────────────────────────────────────────────
def verarbeite_scan(uid: str, typ: str = "auto"):
    """
    Haupt-Logik für jeden Scan.
    - NFC-Chip → Mitarbeiter-Login/Logout
    - Barcode  → Werkzeug ausleihen oder zurückgeben
    """
    conn = get_db()
    try:
        # 1. Mitarbeiter-NFC?
        if typ in ("auto", "nfc"):
            ma = conn.execute(
                "SELECT * FROM mitarbeiter WHERE nfc_uid = ?", (uid,)
            ).fetchone()
            if ma:
                session = conn.execute(
                    "SELECT * FROM aktive_session WHERE mitarbeiter_id = ?", (ma["id"],)
                ).fetchone()
                if session:
                    conn.execute("DELETE FROM aktive_session WHERE mitarbeiter_id = ?", (ma["id"],))
                    conn.commit()
                    return {"aktion": "logout", "mitarbeiter": dict(ma)}
                else:
                    conn.execute(
                        "INSERT OR REPLACE INTO aktive_session (mitarbeiter_id) VALUES (?)", (ma["id"],)
                    )
                    conn.commit()
                    return {"aktion": "login", "mitarbeiter": dict(ma)}

        # 2. Werkzeug-Barcode?
        if typ in ("auto", "barcode"):
            wz = conn.execute(
                "SELECT * FROM werkzeug WHERE barcode = ?", (uid,)
            ).fetchone()
            if wz:
                sessions = conn.execute("""
                    SELECT s.*, m.name as mitarbeiter_name
                    FROM aktive_session s
                    JOIN mitarbeiter m ON s.mitarbeiter_id = m.id
                """).fetchall()

                if not sessions:
                    return {"aktion": "fehler", "nachricht": "⚠️ Kein Mitarbeiter eingeloggt! Bitte zuerst NFC-Chip scannen."}

                eingeloggt = sessions[0]

                # Bereits ausgeliehen?
                aktiv = conn.execute("""
                    SELECT a.*, m.name as von_name
                    FROM ausleihen a
                    JOIN mitarbeiter m ON a.mitarbeiter_id = m.id
                    WHERE a.werkzeug_id = ? AND a.zurueckgegeben_am IS NULL
                """, (wz["id"],)).fetchone()

                if aktiv:
                    # Rückgabe – nur derjenige der es ausgeliehen hat
                    if aktiv["mitarbeiter_id"] != eingeloggt["mitarbeiter_id"]:
                        return {
                            "aktion": "fehler",
                            "nachricht": f"⚠️ Werkzeug wurde von {aktiv['von_name']} ausgeliehen – nur diese Person kann es zurückgeben."
                        }
                    conn.execute("""
                        UPDATE ausleihen SET zurueckgegeben_am = datetime('now','localtime')
                        WHERE id = ?
                    """, (aktiv["id"],))
                    conn.execute("UPDATE werkzeug SET standort = 'Lager' WHERE id = ?", (wz["id"],))
                    conn.commit()
                    wz_aktuell = dict(conn.execute("SELECT * FROM werkzeug WHERE id = ?", (wz["id"],)).fetchone())
                    return {"aktion": "rueckgabe", "werkzeug": wz_aktuell, "mitarbeiter_name": eingeloggt["mitarbeiter_name"]}
                else:
                    # Ausleihe
                    conn.execute("""
                        INSERT INTO ausleihen (werkzeug_id, mitarbeiter_id) VALUES (?, ?)
                    """, (wz["id"], eingeloggt["mitarbeiter_id"]))
                    conn.execute("UPDATE werkzeug SET standort = ? WHERE id = ?", (eingeloggt["mitarbeiter_name"], wz["id"]))
                    conn.commit()
                    wz_aktuell = dict(conn.execute("SELECT * FROM werkzeug WHERE id = ?", (wz["id"],)).fetchone())
                    return {"aktion": "ausleihe", "werkzeug": wz_aktuell, "mitarbeiter_name": eingeloggt["mitarbeiter_name"]}

        return {"aktion": "unbekannt", "uid": uid, "nachricht": "UID nicht in der Datenbank gefunden."}

    finally:
        conn.close()

# ── API Routen ─────────────────────────────────────────────────────────────

@app.get("/")
def startseite():
    kiosk = frontend_pfad / "kiosk.html"
    if kiosk.exists():
        return FileResponse(str(kiosk))
    return {"status": "Werkzeugkiste API läuft!", "docs": "/docs"}

@app.get("/admin")
def admin_seite():
    admin = frontend_pfad / "admin.html"
    if admin.exists():
        return FileResponse(str(admin))
    index = frontend_pfad / "index.html"
    if index.exists():
        return FileResponse(str(index))
    return {"fehler": "admin.html nicht gefunden"}

@app.post("/api/admin/verify")
def admin_verify(daten: AdminVerify):
    conn = get_db()
    try:
        if daten.typ == "pin":
            row = conn.execute(
                "SELECT wert FROM konfiguration WHERE schluessel = 'admin_pin'"
            ).fetchone()
            if row and row["wert"] == daten.wert:
                return {"erfolg": True}
            return {"erfolg": False, "nachricht": "Falscher PIN"}
        elif daten.typ == "nfc":
            ma = conn.execute(
                "SELECT * FROM mitarbeiter WHERE nfc_uid = ? AND ist_admin = 1", (daten.wert,)
            ).fetchone()
            if ma:
                return {"erfolg": True, "mitarbeiter_name": ma["name"]}
            return {"erfolg": False, "nachricht": "Kein Admin-NFC-Chip"}
        return {"erfolg": False, "nachricht": "Unbekannter Typ"}
    finally:
        conn.close()

@app.post("/api/scan")
async def scan(eingabe: ScanEingabe):
    """Verarbeitet einen NFC- oder Barcode-Scan"""
    ergebnis = verarbeite_scan(eingabe.uid, eingabe.typ)
    # Echtzeit-Update an alle Browser senden
    await manager.senden({"typ": ergebnis["aktion"], **ergebnis})
    return ergebnis

@app.get("/api/dashboard")
def dashboard():
    """Statistiken für die Hauptseite"""
    conn = get_db()
    gesamt  = conn.execute("SELECT COUNT(*) FROM werkzeug").fetchone()[0]
    ausgeliehen = conn.execute(
        "SELECT COUNT(*) FROM ausleihen WHERE zurueckgegeben_am IS NULL"
    ).fetchone()[0]
    aktive_ma = conn.execute("SELECT COUNT(*) FROM aktive_session").fetchone()[0]
    ueberfaellig = conn.execute("""
        SELECT COUNT(*) FROM ausleihen
        WHERE zurueckgegeben_am IS NULL
        AND datetime(ausgeliehen_am) < datetime('now', 'localtime', '-8 hours')
    """).fetchone()[0]
    conn.close()
    return {
        "gesamt_werkzeug":   gesamt,
        "ausgeliehen":       ausgeliehen,
        "verfuegbar":        gesamt - ausgeliehen,
        "aktive_mitarbeiter": aktive_ma,
        "ueberfaellig":      ueberfaellig,
    }

@app.get("/api/werkzeug")
def werkzeug_liste():
    """Alle Werkzeuge mit aktuellem Ausleih-Status"""
    conn = get_db()
    rows = conn.execute("""
        SELECT w.*,
            (SELECT m.name FROM ausleihen a
             JOIN mitarbeiter m ON a.mitarbeiter_id = m.id
             WHERE a.werkzeug_id = w.id AND a.zurueckgegeben_am IS NULL
             LIMIT 1) AS ausgeliehen_von,
            (SELECT a.ausgeliehen_am FROM ausleihen a
             WHERE a.werkzeug_id = w.id AND a.zurueckgegeben_am IS NULL
             LIMIT 1) AS ausgeliehen_seit
        FROM werkzeug w ORDER BY w.name
    """).fetchall()
    conn.close()
    return [dict(r) for r in rows]

@app.get("/api/werkzeug/{wz_id}")
def werkzeug_detail(wz_id: str):
    conn = get_db()
    wz = conn.execute("SELECT * FROM werkzeug WHERE id = ?", (wz_id,)).fetchone()
    if not wz:
        raise HTTPException(404, "Werkzeug nicht gefunden")
    verlauf = conn.execute("""
        SELECT a.*, m.name AS mitarbeiter_name
        FROM ausleihen a
        JOIN mitarbeiter m ON a.mitarbeiter_id = m.id
        WHERE a.werkzeug_id = ?
        ORDER BY a.ausgeliehen_am DESC LIMIT 30
    """, (wz_id,)).fetchall()
    conn.close()
    return {**dict(wz), "verlauf": [dict(v) for v in verlauf]}

@app.post("/api/werkzeug")
async def werkzeug_anlegen(daten: NeuesWerkzeug):
    conn = get_db()
    wz_id = "w" + str(uuid.uuid4())[:8]
    try:
        conn.execute(
            "INSERT INTO werkzeug (id, name, kategorie, barcode) VALUES (?,?,?,?)",
            (wz_id, daten.name, daten.kategorie, daten.barcode)
        )
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        raise HTTPException(400, "Barcode bereits vergeben!")
    conn.close()
    return {"erfolg": True, "id": wz_id}

@app.delete("/api/werkzeug/{wz_id}")
def werkzeug_loeschen(wz_id: str):
    conn = get_db()
    conn.execute("DELETE FROM werkzeug WHERE id = ?", (wz_id,))
    conn.commit()
    conn.close()
    return {"erfolg": True}

@app.get("/api/mitarbeiter")
def mitarbeiter_liste():
    conn = get_db()
    rows = conn.execute("""
        SELECT m.*,
            (SELECT COUNT(*) FROM aktive_session WHERE mitarbeiter_id = m.id) AS eingeloggt,
            (SELECT COUNT(*) FROM ausleihen
             WHERE mitarbeiter_id = m.id AND zurueckgegeben_am IS NULL) AS aktive_ausleihen
        FROM mitarbeiter m ORDER BY m.name
    """).fetchall()
    conn.close()
    return [dict(r) for r in rows]

@app.get("/api/mitarbeiter/{ma_id}/verlauf")
def mitarbeiter_verlauf(ma_id: str):
    conn = get_db()
    rows = conn.execute("""
        SELECT a.*, w.name AS werkzeug_name, w.kategorie
        FROM ausleihen a
        JOIN werkzeug w ON a.werkzeug_id = w.id
        WHERE a.mitarbeiter_id = ?
        ORDER BY a.ausgeliehen_am DESC LIMIT 50
    """, (ma_id,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]

@app.post("/api/mitarbeiter")
def mitarbeiter_anlegen(daten: NeuesMitarbeiter):
    conn = get_db()
    ma_id = "m" + str(uuid.uuid4())[:8]
    try:
        conn.execute(
            "INSERT INTO mitarbeiter (id, name, abteilung, nfc_uid, ist_admin) VALUES (?,?,?,?,?)",
            (ma_id, daten.name, daten.abteilung, daten.nfc_uid, daten.ist_admin)
        )
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        raise HTTPException(400, "NFC-UID bereits vergeben!")
    conn.close()
    return {"erfolg": True, "id": ma_id}

@app.delete("/api/mitarbeiter/{ma_id}")
def mitarbeiter_loeschen(ma_id: str):
    conn = get_db()
    conn.execute("DELETE FROM aktive_session WHERE mitarbeiter_id = ?", (ma_id,))
    conn.execute("DELETE FROM mitarbeiter WHERE id = ?", (ma_id,))
    conn.commit()
    conn.close()
    return {"erfolg": True}

@app.get("/api/ausleihen/aktiv")
def aktive_ausleihen():
    conn = get_db()
    rows = conn.execute("""
        SELECT a.*, w.name AS werkzeug_name, w.kategorie,
               m.name AS mitarbeiter_name,
               ROUND((julianday('now','localtime') - julianday(a.ausgeliehen_am)) * 24, 1) AS stunden
        FROM ausleihen a
        JOIN werkzeug w ON a.werkzeug_id = w.id
        JOIN mitarbeiter m ON a.mitarbeiter_id = m.id
        WHERE a.zurueckgegeben_am IS NULL
        ORDER BY a.ausgeliehen_am
    """).fetchall()
    conn.close()
    return [dict(r) for r in rows]

@app.get("/api/ausleihen/ueberfaellig")
def ueberfaellige_ausleihen():
    conn = get_db()
    rows = conn.execute("""
        SELECT a.*, w.name AS werkzeug_name, m.name AS mitarbeiter_name,
               ROUND((julianday('now','localtime') - julianday(a.ausgeliehen_am)) * 24, 1) AS stunden
        FROM ausleihen a
        JOIN werkzeug w ON a.werkzeug_id = w.id
        JOIN mitarbeiter m ON a.mitarbeiter_id = m.id
        WHERE a.zurueckgegeben_am IS NULL
          AND datetime(a.ausgeliehen_am) < datetime('now','localtime','-8 hours')
        ORDER BY a.ausgeliehen_am
    """).fetchall()
    conn.close()
    return [dict(r) for r in rows]

@app.get("/api/sessions")
def aktive_sessions():
    conn = get_db()
    rows = conn.execute("""
        SELECT s.*, m.name, m.abteilung,
            (SELECT COUNT(*) FROM ausleihen
             WHERE mitarbeiter_id = s.mitarbeiter_id AND zurueckgegeben_am IS NULL) AS werkzeuge
        FROM aktive_session s
        JOIN mitarbeiter m ON s.mitarbeiter_id = m.id
    """).fetchall()
    conn.close()
    return [dict(r) for r in rows]

# ── WebSocket für Echtzeit-Updates ─────────────────────────────────────────
@app.websocket("/ws")
async def websocket_endpunkt(ws: WebSocket):
    await manager.verbinden(ws)
    try:
        await ws.send_text(json.dumps({"typ": "verbunden", "nachricht": "Echtzeit aktiv"}))
        while True:
            await ws.receive_text()  # Verbindung offen halten
    except WebSocketDisconnect:
        manager.trennen(ws)

# ── Server starten ─────────────────────────────────────────────────────────
if __name__ == "__main__":
    print("🔧 Werkzeugkiste startet...")
    print("📖 API-Dokumentation: http://localhost:8000/docs")
    print("🌐 Web-Oberfläche:     http://localhost:8000")
    uvicorn.run("server:app", host="0.0.0.0", port=8000, ssl_certfile="cert.pem", ssl_keyfile="key.pem")

