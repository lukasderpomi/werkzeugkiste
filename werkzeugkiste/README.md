# 🔧 Werkzeugkiste – NFC & Barcode Verwaltungssystem

## Schnellstart

1. **Python installieren**: https://python.org/downloads
   - ⚠️ Wichtig: "Add Python to PATH" anhaken!

2. **`START.bat` doppelklicken** – fertig!

3. Browser öffnen: http://localhost:8000

---

## Ordnerstruktur

```
werkzeugkiste/
├── START.bat               ← Hier doppelklicken zum Starten
├── backend/
│   ├── server.py           ← Python Backend (FastAPI)
│   ├── requirements.txt    ← Python-Pakete
│   └── werkzeug.db         ← Datenbank (wird automatisch erstellt)
└── frontend/
    └── static/
        └── index.html      ← Web-Oberfläche
```

---

## Wie es funktioniert

### NFC-Chip (Mitarbeiter-Login)
- Mitarbeiter scannt seinen NFC-Chip → wird eingeloggt
- Nochmal scannen → ausgeloggt
- Die NFC-UID kommt vom vorhandenen Stempelchip (IT-Abteilung fragen)

### Barcode (Werkzeug ausleihen/zurückgeben)
- Barcode-Sticker auf Werkzeug aufkleben
- Eingeloggter Mitarbeiter scannt Barcode → Werkzeug ausgeliehen
- Nochmal scannen → zurückgegeben

### Barcode-Sticker erstellen
Kostenlos: https://barcode.tec-it.com
- Format: Code-128
- Inhalt: z.B. WZ-0001, WZ-0002, ...
- Auf Normalpapier drucken, laminieren, aufkleben

### USB-Scanner anschließen
Einfach einstecken – funktioniert wie eine Tastatur.
Scan-Terminal im Browser öffnen und drauflos scannen.

### Handy-Kamera (für Tests ohne Scanner)
Im "Scan-Terminal" auf "Kamera starten" klicken.
Funktioniert in Chrome auf Android am besten.

---

## API-Dokumentation
http://localhost:8000/docs
