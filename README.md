# Website-Checker (Hostel-Checker)

Prüft regelmäßig auf Hostelworld, ob für einen Zeitraum ein Bett frei wird, und schickt eine Push-Nachricht über ntfy aufs Handy.

**Steuerseite:** https://daniel-mau.github.io/website-checker/
Dort siehst du den aktuellen Status, die letzten Prüfungen und den Verlauf. Mit einem GitHub-Schlüssel kannst du Hostel, Daten, Gäste, Takt und Erinnerung ändern, Prüfungen starten und die Überwachung pausieren.

## Dateien
| Datei | Zweck |
|---|---|
| `config.json` | Einstellungen: Hostel, Link, Anreise, Abreise, Gäste, Erinnerung |
| `state.json` | Letzter Stand (schreibt der Checker selbst) |
| `check_hostel.py` | Prüfskript |
| `.github/workflows/hostel-checker.yml` | Zeitplan (Takt) und Ablauf in GitHub Actions |
| `docs/index.html` | Steuerseite (GitHub Pages) |

## Benachrichtigungen
- **Bett frei**, danach Erinnerungen im eingestellten Abstand, solange es frei ist
- **Wieder ausgebucht**
- **Prüfung klappt nicht** nach 3 Fehlversuchen in Folge
- **Checker ist aktiv** beim Start und nach geänderten Daten oder neuem Hostel

Das ntfy-Thema ist als Repository-Secret `NTFY_TOPIC` hinterlegt. Ab dem Anreisetag prüft der Checker nicht mehr.

## Wenn etwas nicht klappt
In der Steuerseite unter „Letzte Prüfungen“ den Lauf öffnen. Unten im Lauf liegt das Artefakt **debug** mit Screenshot (`seite.png`) und den abgefangenen Hostelworld-Daten.
