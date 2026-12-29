"""Builds one self-contained Windows ZIP per application in dist/."""
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "apps")]
import ecotel_studio  # noqa: E402
import elizatty  # noqa: E402

APPS = (("ecotel_modem_studio", "ecotel_studio", "run_studio.py", ecotel_studio.__version__, "MODEM"),
        ("elizatty", "elizatty", "run_elizatty.py", elizatty.__version__, "ELIZA"))
INSTALL = """@echo off
cd /d "%~dp0"
where py >nul 2>nul || (echo Python was not found. Install Python 3.10 or later from python.org, then run this again.& pause& exit /b 1)
py -3 -m venv .venv || (echo Could not create the Python environment.& pause& exit /b 1)
.venv\\Scripts\\python -m pip install -r requirements.txt || (echo Installation failed. Check the Internet connection.& pause& exit /b 1)
echo.
echo Installed. Use start.bat to run the program.
pause
"""
START = """@echo off
cd /d "%~dp0"
if not exist .venv\\Scripts\\python.exe (echo Run install.bat first.& pause& exit /b 1)
.venv\\Scripts\\python {run}
if errorlevel 1 pause
"""


def build():
    out = ROOT / "dist"
    out.mkdir(exist_ok=True)
    for name, package, run, version, doc in APPS:
        base = f"{name}_windows_v{version}"
        path = out / f"{base}.zip"
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            for folder, where in ((ROOT / "ttylib", "ttylib"), (ROOT / "apps" / package, package)):
                for f in sorted(folder.rglob("*")):
                    if f.suffix in (".py", ".txt"):
                        z.write(f, f"{base}/{where}/{f.relative_to(folder).as_posix()}")
            z.write(ROOT / "apps" / run, f"{base}/{run}")
            z.write(ROOT / "requirements.txt", f"{base}/requirements.txt")
            z.write(ROOT / "docs" / "MODEM.md", f"{base}/docs/MODEM.md")
            if doc == "ELIZA":
                z.write(ROOT / "docs" / "ELIZA.md", f"{base}/docs/ELIZA.md")
            for f in ("README.md", "CHANGELOG.md"):
                z.write(ROOT / "packaging" / package / f, f"{base}/{f}")
            for f, text in (("install.bat", INSTALL), ("start.bat", START.format(run=run))):
                z.writestr(f"{base}/{f}", text.replace("\n", "\r\n"))
        print(path)


if __name__ == "__main__":
    build()
