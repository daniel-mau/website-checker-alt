# Website-Checker

Überwacht Websites und meldet Änderungen per Push über ntfy aufs Handy. Jede Aufgabe hat ein eigenes ntfy-Thema.

**Steuerseite:** https://daniel-mau.github.io/website-checker/
Dort siehst du alle Aufgaben mit Status, legst neue an, bearbeitest, pausierst oder löschst sie, änderst den Takt und testest die Benachrichtigungen (sofort direkt an ntfy oder als kompletten Lauf über GitHub). Zum Ändern braucht die Seite einen GitHub-Schlüssel, die Anleitung steht unten auf der Seite.

## Aufgabentypen
- **Website:** meldet, wenn sich der sichtbare Text einer Seite ändert. Optional nur ein Bereich per CSS-Selektor, das verhindert Fehlalarme durch Werbung oder Uhrzeiten.
- **Hostelworld:** meldet, wenn für einen Zeitraum ein Bett frei wird. Endet automatisch am Anreisetag.

## ntfy-Themen
Das Secret `NTFY_TOPIC` ist das Basisthema. Eine Aufgabe meldet an `<Basisthema>-<topic_suffix>` (bei leerem Suffix an das Basisthema selbst). So stehen keine Themen im öffentlichen Repo.

## Dateien
| Datei | Zweck |
|---|---|
| `config.json` | Aufgaben (pflegt die Steuerseite) |
| `state.json` | Letzter Stand je Aufgabe (schreibt der Checker) |
| `check_hostel.py` | Prüfskript für alle Aufgaben |
| `.github/workflows/hostel-checker.yml` | Zeitplan (Takt) und Ablauf in GitHub Actions |
| `docs/index.html` | Steuerseite (GitHub Pages) |

## Wenn etwas nicht klappt
Auf der Steuerseite unter „Letzte Läufe“ den Lauf öffnen. Unten im Lauf liegt das Artefakt **debug** mit Screenshot und gelesenem Text je Aufgabe. Nach 3 Fehlversuchen in Folge kommt eine Warnung aufs Handy.
