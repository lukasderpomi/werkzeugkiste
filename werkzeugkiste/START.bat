@echo off
echo =========================================
echo     Werkzeugkiste - Server starten
echo =========================================
echo.

:: Pruefen ob Python installiert ist
python --version >nul 2>&1
if errorlevel 1 (
    echo FEHLER: Python ist nicht installiert!
    echo Bitte python.org/downloads aufrufen und Python installieren.
    echo Wichtig: "Add Python to PATH" anhaaken!
    pause
    exit /b 1
)

:: Ins Backend-Verzeichnis wechseln
cd /d "%~dp0backend"

:: Abhaengigkeiten installieren falls noetig
echo Installiere/pruefe Abhaengigkeiten...
pip install -r requirements.txt --quiet

echo.
echo =========================================
echo  Server laeuft!
echo  Browser oeffnen: http://localhost:8000
echo  Beenden mit: Strg+C
echo =========================================
echo.

python server.py

pause
