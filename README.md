# Drawboard-Kamera

Fotos mit dem Handy aufnehmen → landen **nicht** in der Galerie → automatisch über die TUHH-Cloud an den PC → dort in die Zwischenablage und (wenn Drawboard vorne ist) direkt eingefügt.

## Download
Unter **Releases → „latest“**:
- `DrawboardKamera.apk` → aufs Handy
- `DrawboardKamera.exe` → auf den PC

## Einrichtung
1. **Handy:** APK installieren, öffnen, Kamera erlauben, ⚙ → „Mit TUHH-Cloud verbinden“ → im Browser anmelden → „Zugriff gewähren“ → zurück zur App.
2. **PC:** `DrawboardKamera.exe` starten (Windows-Warnung ggf. mit „Weitere Informationen → Trotzdem ausführen“). Beim ersten Start öffnet sich der TUHH-Login im Browser. Danach sitzt ein blaues Kamera-Symbol unten rechts in der Taskleiste und startet ab jetzt unsichtbar mit Windows.

**Einstellungen am PC:** Startmenü → „Drawboard-Kamera“, oder Klick aufs Taskleisten-Symbol. Dort: Modus (automatisch einfügen / nur Zwischenablage / aus), Autostart, Cloud, „Einfügen testen“ und die letzten Ereignisse. Das Fenster öffnet sich nie von selbst.

Der Cloud-Ordner `DrawboardCam` wird automatisch angelegt.

## Zoom
Balken über dem Auslöser (logarithmisch), Schnelltasten **0,5× / 1× / 2× / 5×** und Zwei-Finger-Zoom. Das Pixel wechselt dabei selbst die Linse: 0,5× = Ultraweitwinkel, ab 1× Hauptkamera, 2× = Sensor-Ausschnitt in fast optischer Qualität, darüber digital (max. 10×). Einmal tippen = dort scharfstellen.

## Tafel-/Folien-Scan
Scan-Taste (links neben dem Zahnrad) einschalten → im Sucher erscheint live ein blauer Rahmen um die erkannte Tafel/Folie. Nach dem Foto:
- 3 Sekunden Vorschau mit dem erkannten Viereck → wird dann automatisch gesendet.
- Ecke antippen stoppt den Countdown; Ecken mit Lupe verschieben → „Jetzt senden“. Lautstärketaste = sofort senden, Zurück = nicht senden.
- Gesendet wird nur das entzerrte Bild (`…_scan.jpg`, Kontrast + Schärfe verbessert, Folien rasten auf 16:9/4:3 ein). Das Original bleibt nur auf dem Handy.

Läuft komplett lokal mit OpenCV, kein Google-Dokumentenscanner.

## Stifttaste (hinten, z. B. ASUS Pen 2)
Solange **Drawboard läuft**, bekommt die hintere Taste neue Aufgaben (statt OneNote):

| Taste | Was passiert |
|---|---|
| 1× drücken | neue Seite in Drawboard (eingelernter Ablauf, mit den Seiten-Einstellungen von Drawboard) |
| lang drücken | Bildschirm friert ein → Bereich mit dem Stift aufziehen → landet in der **eigenen Ablage** |
| 2× drücken | letzten Ausschnitt in Drawboard einfügen |

- **Eigene Ablage:** Ausschnitte gehen nicht in die Windows-Zwischenablage. Beim Einfügen wird die Zwischenablage kurz benutzt und nach 2 Sekunden wieder auf den alten Inhalt gesetzt – Strg+C/Strg+V bleiben unberührt. Die letzten 30 Ausschnitte liegen als PNG im Ordner (Einstellungen → Stifttaste → „Ordner öffnen“).
- **Neue Seite einlernen (einmalig):** Einstellungen → Stifttaste → „Einlernen …“ → in Drawboard wie gewohnt eine Seite einfügen (alle Klicks, auch Bestätigen) → Stifttaste 1× drücken. Danach mit „Testen“ prüfen. Die Knöpfe werden über Windows-Bedienungshilfe (UI Automation) gesucht, notfalls wird an die gemerkte Stelle geklickt.
- **Ist Drawboard zu**, macht die Taste wieder, was Windows eingestellt hat (optional: OneNote immer unterdrücken).
- Alles einzeln abschaltbar im Reiter „Stifttaste“ oder im Taskleisten-Menü.

**Falls die Taste nicht erkannt wird** (im Reiter steht dann „Zuletzt erkannte Stifttaste: noch keine“): In Windows unter *Einstellungen → Bluetooth & Geräte → Stift & Windows Ink → Stifttastenkürzel* für 1×/2×/lang jeweils „Programm öffnen“ wählen und `DrawboardKamera.exe` mit `--stift einmal` / `--stift doppelt` / `--stift lang` eintragen (falls deine Windows-Version Argumente erlaubt). Das reagiert etwas langsamer als der normale Weg.

## Verhalten
| Situation | Was passiert |
|---|---|
| Foto aufgenommen, Internet da | Upload in `DrawboardCam` |
| Kein Internet | Foto bleibt nur auf dem Handy (kein automatischer zweiter Versuch; manuell über das Vorschaubild → „An PC senden“) |
| PC: Drawboard ist das aktive Fenster | Zwischenablage + Strg+V |
| PC: Drawboard nicht aktiv / nicht offen | nur Zwischenablage |
| Foto älter als 10 Minuten, wenn der PC es sieht | wird nicht eingefügt, nur aus der Cloud entfernt |

Nach dem Abholen wird das Foto aus der Cloud gelöscht; das Original bleibt auf dem Handy.

## Sicherheit für Drawboard
Das PC-Programm ist komplett eigenständig: kein Eingriff in Drawboard, niedrige Priorität, Strg+V nur wenn keine Maus-/Stift- oder Strg/Shift/Alt-Taste gedrückt ist. Stürzt es ab, läuft Drawboard ganz normal weiter. Die Stifttaste wird nur abgefangen, solange Drawboard offen und die Funktion an ist; alle anderen Tasten laufen unverändert durch.

Zugangsdaten: Es wird jeweils ein eigenes App-Passwort erstellt (widerrufbar in der TUHH-Cloud unter Einstellungen → Sicherheit), am Handy verschlüsselt, am PC mit Windows-DPAPI gespeichert.
