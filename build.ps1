$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
python -c "from PySide6.QtCore import QCoreApplication; from app import icon_image; app = QCoreApplication([]); assert icon_image().save('rewind.ico')"
if ($LASTEXITCODE) { exit $LASTEXITCODE }
python -m PyInstaller --noconfirm --clean --onefile --windowed --name VRCRewind --icon rewind.ico app.py
exit $LASTEXITCODE
