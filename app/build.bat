@echo off
REM Baut SliceMate.exe neu. Voraussetzung: Python 3.12 und  pip install pywebview anthropic pyinstaller
cd /d %~dp0
python -m PyInstaller --noconfirm --onefile --windowed --name SliceMate --icon icon.ico --add-data "ui;ui" --add-data "filament_db.json;." --add-data "..\bambu-mcp\bambu_mcp.py;core" --add-data "..\bambu-mcp\bambu_analyze.py;core" --add-data "..\bambu-mcp\bambu_strength.py;core" --add-data "..\bambu-mcp\bambu_slice.py;core" --paths ..\bambu-mcp --hidden-import bambu_analyze --hidden-import bambu_strength --hidden-import bambu_mcp --hidden-import printers --hidden-import claude_desktop --hidden-import troubleshoot --hidden-import history --hidden-import updater --hidden-import bambu_slice --collect-submodules webview --distpath ..\dist app.py
