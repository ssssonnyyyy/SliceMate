# SliceMate mit GitHub verbinden

Diese Anleitung bringt den Ordner `SliceMate` als Projekt (Repository) auf GitHub und zeigt, wie du neue Versionen
mit fertiger `SliceMate.exe` veröffentlichst.

**Was hochgeladen wird:** der Quellcode, die Anleitungen und die Bauanleitung für GitHub.
**Was nicht hochgeladen wird** (steht in `.gitignore`): der Ordner `dist` mit der `.exe`, Build-Reste und lokale
Einstellungen. Die `.exe` kommt stattdessen als **Release** auf GitHub. Persönliche Daten (API-Schlüssel, Verlauf,
Preise) liegen in `%APPDATA%\SliceMate` und sind gar nicht im Projektordner.

---

## 1. Einmalig vorbereiten

1. **GitHub-Konto** anlegen auf <https://github.com/signup> (falls noch nicht vorhanden).
2. **Leeres Repository anlegen:** <https://github.com/new>
   - Name: `SliceMate`
   - Öffentlich (*Public*) oder privat (*Private*) – wie du möchtest
   - **Keine** README, keine `.gitignore`, keine Lizenz ankreuzen (liegen schon im Ordner)
   - *Create repository*

Dann **einen** der beiden Wege nehmen: A (mit Maus, empfohlen) oder B (Kommandozeile).

---

## 2A. Mit GitHub Desktop (empfohlen)

1. GitHub Desktop installieren: <https://desktop.github.com> und mit deinem GitHub-Konto anmelden.
   Beim ersten Start fragt es nach Name und E-Mail für deine Änderungen – GitHub bietet dafür auch eine
   anonyme `…@users.noreply.github.com`-Adresse an (Einstellungen → E-Mails).
2. **File → Add local repository …** → Ordner `C:\Users\<du>\Desktop\SliceMate` wählen → *Add repository*.
   (Der Ordner ist bereits als Git-Repository vorbereitet.)
3. Links stehen alle Dateien. Unten bei *Summary* z.B. `Erste Version` eintragen → **Commit to main**.
4. Oben **Publish repository** klicken. Den Namen `SliceMate` lassen. Soll es privat bleiben, Haken bei
   *Keep this code private* setzen → *Publish repository*.

Fertig – dein Code ist auf GitHub. Später: Änderungen erscheinen links → *Commit to main* → **Push origin**.

---

## 2B. Mit der Kommandozeile

Im Ordner `SliceMate` eine Eingabeaufforderung oder PowerShell öffnen (im Explorer in die Adresszeile `cmd` tippen).

Einmalig deinen Namen und deine E-Mail für Git eintragen (die anonyme GitHub-Adresse findest du unter
GitHub → Settings → Emails):

```bash
git config --global user.name "Dein Name"
```

```bash
git config --global user.email "deinname@users.noreply.github.com"
```

Erste Version speichern und hochladen (`DEINNAME` durch deinen GitHub-Benutzernamen ersetzen):

```bash
git add .
```

```bash
git commit -m "Erste Version"
```

```bash
git remote add origin https://github.com/DEINNAME/SliceMate.git
```

```bash
git push -u origin main
```

Beim ersten `push` öffnet sich ein Fenster zur Anmeldung bei GitHub (Git Credential Manager) – einfach im Browser bestätigen.

Später reichen diese drei Befehle:

```bash
git add .
```

```bash
git commit -m "Was sich geändert hat"
```

```bash
git push
```

---

## 3. Die fertige SliceMate.exe veröffentlichen (Release)

### Automatisch (empfohlen)

Im Projekt liegt `.github/workflows/build.yml`. Sobald du ein **Versions-Tag** hochlädst, baut GitHub die
`SliceMate.exe` selbst (auf einem Windows-Rechner von GitHub) und legt ein Release mit der Datei an.

- **GitHub Desktop:** *History* → Rechtsklick auf den letzten Commit → *Create Tag …* → `v1.0.0` → danach *Push origin*.
- **Kommandozeile:**

```bash
git tag v1.0.0
```

```bash
git push origin v1.0.0
```

Die Versionsnummer in der App wird dabei automatisch aus dem Tag übernommen, und alle installierten SliceMate-Kopien
bieten die neue Version über ihr **Auto-Update** an (Einstellungen → Updates).

Den Fortschritt siehst du auf GitHub unter **Actions** (dauert ca. 3–5 Minuten). Danach steht die `.exe` unter
**Releases** zum Herunterladen bereit. Für die nächste Version einfach ein neues Tag, z.B. `v1.1.0`.

Ohne Tag bauen (zum Testen): GitHub → **Actions** → *SliceMate.exe bauen* → **Run workflow**. Die `.exe` liegt
dann unten beim Lauf unter *Artifacts* (als ZIP).

### Von Hand

GitHub → dein Repository → **Releases** → *Draft a new release* → Tag `v1.0.0` eintragen → die Datei
`dist\SliceMate.exe` in das Feld ziehen → *Publish release*.

---

## Gut zu wissen

- **Private Repositories:** Releases sind dann auch nur für dich (und eingeladene Personen) sichtbar.
- **Versionsnummer in der App:** kommt beim automatischen Build aus dem Tag (`v1.2.0` → 1.2.0). Tags immer größer wählen als die letzte Version, sonst bietet das Auto-Update sie nicht an.
- **Auto-Update braucht ein öffentliches Repository** und ein Release mit der Datei `SliceMate.exe`.
- **Lizenz:** GPL-3.0 (Datei `LICENSE`). Jeder darf SliceMate nutzen und verändern; wer eine veränderte Version
  weitergibt, muss deren Code ebenfalls offenlegen. Der Copyright-Hinweis steht in der README.
- **Nie hochladen:** API-Schlüssel, `BambuStudio.conf` oder Dateien aus `%APPDATA%` – die enthalten Zugangsdaten.
