const express = require('express');
const cors = require('cors');
const http = require('http');
const WebSocket = require('ws');
const Database = require('better-sqlite3');
const path = require('path');

const app = express();
const server = http.createServer(app);
const wss = new WebSocket.Server({ server });

app.use(cors());
app.use(express.json());

// ── Datenbank ──────────────────────────────────────────────────────────────
const db = new Database(path.join(__dirname, 'werkzeug.db'));

db.exec(`
  CREATE TABLE IF NOT EXISTS mitarbeiter (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    abteilung TEXT,
    nfc_uid TEXT UNIQUE NOT NULL,
    erstellt_am TEXT DEFAULT (datetime('now'))
  );

  CREATE TABLE IF NOT EXISTS werkzeug (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kategorie TEXT,
    nfc_uid TEXT UNIQUE NOT NULL,
    standort TEXT DEFAULT 'Lager',
    bild_url TEXT,
    erstellt_am TEXT DEFAULT (datetime('now'))
  );

  CREATE TABLE IF NOT EXISTS ausleihen (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    werkzeug_id TEXT NOT NULL,
    mitarbeiter_id TEXT NOT NULL,
    ausgeliehen_am TEXT DEFAULT (datetime('now')),
    zurueckgegeben_am TEXT,
    FOREIGN KEY(werkzeug_id) REFERENCES werkzeug(id),
    FOREIGN KEY(mitarbeiter_id) REFERENCES mitarbeiter(id)
  );

  CREATE TABLE IF NOT EXISTS aktive_session (
    mitarbeiter_id TEXT PRIMARY KEY,
    eingeloggt_am TEXT DEFAULT (datetime('now')),
    FOREIGN KEY(mitarbeiter_id) REFERENCES mitarbeiter(id)
  );
`);

// Demodaten einfügen wenn leer
const mitarbeiterCount = db.prepare('SELECT COUNT(*) as c FROM mitarbeiter').get().c;
if (mitarbeiterCount === 0) {
  const insertM = db.prepare('INSERT INTO mitarbeiter (id, name, abteilung, nfc_uid) VALUES (?, ?, ?, ?)');
  insertM.run('m1', 'Klaus Müller', 'Produktion', 'NFC-MA-001');
  insertM.run('m2', 'Anna Schmidt', 'Wartung', 'NFC-MA-002');
  insertM.run('m3', 'Peter Wagner', 'Produktion', 'NFC-MA-003');

  const insertW = db.prepare('INSERT INTO werkzeug (id, name, kategorie, nfc_uid) VALUES (?, ?, ?, ?)');
  insertW.run('w1', 'Akkubohrmaschine Bosch', 'Bohrmaschinen', 'NFC-WZ-001');
  insertW.run('w2', 'Winkelschleifer 125mm', 'Schleifer', 'NFC-WZ-002');
  insertW.run('w3', 'Digitales Multimeter', 'Messgeräte', 'NFC-WZ-003');
  insertW.run('w4', 'Drehmomentschlüssel 50Nm', 'Schrauber', 'NFC-WZ-004');
  insertW.run('w5', 'Stichsäge Makita', 'Sägen', 'NFC-WZ-005');
  insertW.run('w6', 'Laser-Wasserwaage', 'Messgeräte', 'NFC-WZ-006');
}

// ── WebSocket Broadcast ────────────────────────────────────────────────────
function broadcast(data) {
  const msg = JSON.stringify(data);
  wss.clients.forEach(c => { if (c.readyState === WebSocket.OPEN) c.send(msg); });
}

// ── NFC Scan Verarbeitung ──────────────────────────────────────────────────
function verarbeiteNfcScan(uid) {
  const mitarbeiter = db.prepare('SELECT * FROM mitarbeiter WHERE nfc_uid = ?').get(uid);
  if (mitarbeiter) {
    // Mitarbeiter-Chip: Login/Logout
    const session = db.prepare('SELECT * FROM aktive_session WHERE mitarbeiter_id = ?').get(mitarbeiter.id);
    if (session) {
      db.prepare('DELETE FROM aktive_session WHERE mitarbeiter_id = ?').run(mitarbeiter.id);
      broadcast({ typ: 'logout', mitarbeiter });
      return { aktion: 'logout', mitarbeiter };
    } else {
      db.prepare('INSERT OR REPLACE INTO aktive_session (mitarbeiter_id) VALUES (?)').run(mitarbeiter.id);
      broadcast({ typ: 'login', mitarbeiter });
      return { aktion: 'login', mitarbeiter };
    }
  }

  const werkzeug = db.prepare('SELECT * FROM werkzeug WHERE nfc_uid = ?').get(uid);
  if (werkzeug) {
    // Aktive Session prüfen
    const sessions = db.prepare(`
      SELECT a.*, m.name as mitarbeiter_name 
      FROM aktive_session a JOIN mitarbeiter m ON a.mitarbeiter_id = m.id
    `).all();

    if (sessions.length === 0) {
      return { aktion: 'fehler', nachricht: 'Kein Mitarbeiter eingeloggt!' };
    }

    const session = sessions[0];
    const aktiveAusleihe = db.prepare(`
      SELECT * FROM ausleihen 
      WHERE werkzeug_id = ? AND zurueckgegeben_am IS NULL
    `).get(werkzeug.id);

    if (aktiveAusleihe) {
      // Rückgabe
      if (aktiveAusleihe.mitarbeiter_id !== session.mitarbeiter_id) {
        return { aktion: 'fehler', nachricht: `Werkzeug wurde von ${aktiveAusleihe.mitarbeiter_id} ausgeliehen!` };
      }
      db.prepare(`
        UPDATE ausleihen SET zurueckgegeben_am = datetime('now') WHERE id = ?
      `).run(aktiveAusleihe.id);
      db.prepare(`UPDATE werkzeug SET standort = 'Lager' WHERE id = ?`).run(werkzeug.id);
      const updated = db.prepare('SELECT * FROM werkzeug WHERE id = ?').get(werkzeug.id);
      broadcast({ typ: 'rueckgabe', werkzeug: updated, mitarbeiter_id: session.mitarbeiter_id });
      return { aktion: 'rueckgabe', werkzeug: updated };
    } else {
      // Ausleihe
      db.prepare(`
        INSERT INTO ausleihen (werkzeug_id, mitarbeiter_id) VALUES (?, ?)
      `).run(werkzeug.id, session.mitarbeiter_id);
      db.prepare(`UPDATE werkzeug SET standort = ? WHERE id = ?`).run(session.mitarbeiter_name, werkzeug.id);
      const updated = db.prepare('SELECT * FROM werkzeug WHERE id = ?').get(werkzeug.id);
      broadcast({ typ: 'ausleihe', werkzeug: updated, mitarbeiter_id: session.mitarbeiter_id });
      return { aktion: 'ausleihe', werkzeug: updated };
    }
  }

  return { aktion: 'unbekannt', uid };
}

// ── API Routen ─────────────────────────────────────────────────────────────

// NFC Scan (von Frontend oder Hardware-Bridge)
app.post('/api/nfc/scan', (req, res) => {
  const { uid } = req.body;
  if (!uid) return res.status(400).json({ fehler: 'UID fehlt' });
  const ergebnis = verarbeiteNfcScan(uid);
  res.json(ergebnis);
});

// Dashboard Stats
app.get('/api/dashboard', (req, res) => {
  const gesamtWerkzeug = db.prepare('SELECT COUNT(*) as c FROM werkzeug').get().c;
  const ausgeliehen = db.prepare(`SELECT COUNT(*) as c FROM ausleihen WHERE zurueckgegeben_am IS NULL`).get().c;
  const aktiveMitarbeiter = db.prepare('SELECT COUNT(*) as c FROM aktive_session').get().c;
  const ueberfaellig = db.prepare(`
    SELECT COUNT(*) as c FROM ausleihen 
    WHERE zurueckgegeben_am IS NULL 
    AND datetime(ausgeliehen_am) < datetime('now', '-1 day')
  `).get().c;

  res.json({ gesamtWerkzeug, ausgeliehen, verfuegbar: gesamtWerkzeug - ausgeliehen, aktiveMitarbeiter, ueberfaellig });
});

// Werkzeug Liste
app.get('/api/werkzeug', (req, res) => {
  const liste = db.prepare(`
    SELECT w.*, 
      (SELECT m.name FROM ausleihen a JOIN mitarbeiter m ON a.mitarbeiter_id = m.id 
       WHERE a.werkzeug_id = w.id AND a.zurueckgegeben_am IS NULL LIMIT 1) as ausgeliehen_von,
      (SELECT a.ausgeliehen_am FROM ausleihen a 
       WHERE a.werkzeug_id = w.id AND a.zurueckgegeben_am IS NULL LIMIT 1) as ausgeliehen_seit
    FROM werkzeug w ORDER BY w.name
  `).all();
  res.json(liste);
});

// Einzelnes Werkzeug
app.get('/api/werkzeug/:id', (req, res) => {
  const werkzeug = db.prepare('SELECT * FROM werkzeug WHERE id = ?').get(req.params.id);
  if (!werkzeug) return res.status(404).json({ fehler: 'Nicht gefunden' });
  const verlauf = db.prepare(`
    SELECT a.*, m.name as mitarbeiter_name 
    FROM ausleihen a JOIN mitarbeiter m ON a.mitarbeiter_id = m.id
    WHERE a.werkzeug_id = ? ORDER BY a.ausgeliehen_am DESC LIMIT 20
  `).all(req.params.id);
  res.json({ ...werkzeug, verlauf });
});

// Werkzeug anlegen/bearbeiten
app.post('/api/werkzeug', (req, res) => {
  const { id, name, kategorie, nfc_uid } = req.body;
  if (!id || !name || !nfc_uid) return res.status(400).json({ fehler: 'Felder fehlen' });
  db.prepare('INSERT OR REPLACE INTO werkzeug (id, name, kategorie, nfc_uid) VALUES (?, ?, ?, ?)').run(id, name, kategorie, nfc_uid);
  res.json({ erfolg: true });
});

app.delete('/api/werkzeug/:id', (req, res) => {
  db.prepare('DELETE FROM werkzeug WHERE id = ?').run(req.params.id);
  res.json({ erfolg: true });
});

// Mitarbeiter Liste
app.get('/api/mitarbeiter', (req, res) => {
  const liste = db.prepare(`
    SELECT m.*, 
      (SELECT COUNT(*) FROM aktive_session WHERE mitarbeiter_id = m.id) as eingeloggt,
      (SELECT COUNT(*) FROM ausleihen WHERE mitarbeiter_id = m.id AND zurueckgegeben_am IS NULL) as aktive_ausleihen
    FROM mitarbeiter m ORDER BY m.name
  `).all();
  res.json(liste);
});

app.get('/api/mitarbeiter/:id/verlauf', (req, res) => {
  const verlauf = db.prepare(`
    SELECT a.*, w.name as werkzeug_name, w.kategorie
    FROM ausleihen a JOIN werkzeug w ON a.werkzeug_id = w.id
    WHERE a.mitarbeiter_id = ? ORDER BY a.ausgeliehen_am DESC LIMIT 50
  `).all(req.params.id);
  res.json(verlauf);
});

app.post('/api/mitarbeiter', (req, res) => {
  const { id, name, abteilung, nfc_uid } = req.body;
  if (!id || !name || !nfc_uid) return res.status(400).json({ fehler: 'Felder fehlen' });
  db.prepare('INSERT OR REPLACE INTO mitarbeiter (id, name, abteilung, nfc_uid) VALUES (?, ?, ?, ?)').run(id, name, abteilung, nfc_uid);
  res.json({ erfolg: true });
});

// Aktive Ausleihen
app.get('/api/ausleihen/aktiv', (req, res) => {
  const liste = db.prepare(`
    SELECT a.*, w.name as werkzeug_name, w.kategorie, m.name as mitarbeiter_name
    FROM ausleihen a 
    JOIN werkzeug w ON a.werkzeug_id = w.id
    JOIN mitarbeiter m ON a.mitarbeiter_id = m.id
    WHERE a.zurueckgegeben_am IS NULL
    ORDER BY a.ausgeliehen_am
  `).all();
  res.json(liste);
});

// Überfällige Ausleihen (> 8 Stunden)
app.get('/api/ausleihen/ueberfaellig', (req, res) => {
  const liste = db.prepare(`
    SELECT a.*, w.name as werkzeug_name, m.name as mitarbeiter_name,
      round((julianday('now') - julianday(a.ausgeliehen_am)) * 24, 1) as stunden
    FROM ausleihen a 
    JOIN werkzeug w ON a.werkzeug_id = w.id
    JOIN mitarbeiter m ON a.mitarbeiter_id = m.id
    WHERE a.zurueckgegeben_am IS NULL 
    AND datetime(a.ausgeliehen_am) < datetime('now', '-8 hours')
    ORDER BY a.ausgeliehen_am
  `).all();
  res.json(liste);
});

// Aktive Sessions
app.get('/api/sessions', (req, res) => {
  const sessions = db.prepare(`
    SELECT s.*, m.name, m.abteilung,
      (SELECT COUNT(*) FROM ausleihen WHERE mitarbeiter_id = s.mitarbeiter_id AND zurueckgegeben_am IS NULL) as werkzeuge
    FROM aktive_session s JOIN mitarbeiter m ON s.mitarbeiter_id = m.id
  `).all();
  res.json(sessions);
});

// WebSocket Verbindung
wss.on('connection', (ws) => {
  ws.send(JSON.stringify({ typ: 'verbunden', nachricht: 'Echtzeit-Verbindung aktiv' }));
});

const PORT = process.env.PORT || 3001;
server.listen(PORT, () => console.log(`🔧 Werkzeugkiste-Server läuft auf Port ${PORT}`));
