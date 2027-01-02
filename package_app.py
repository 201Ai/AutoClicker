"""Build a fresh Windows directory bundle and checksum without touching live data."""
from hashlib import sha256
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent


def build(version):
    base = ROOT / "build"
    base.mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=f"v{version}-", dir=base))
    output = work / "out"
    numeric = tuple(map(int, version.split("."))) + (0,)
    resource = work / "version.txt"
    resource.write_text(f"""VSVersionInfo(
 ffi=FixedFileInfo(filevers={numeric}, prodvers={numeric}, mask=63, flags=0,
 OS=0x40004, fileType=1, subtype=0, date=(0,0)),
 kids=[StringFileInfo([StringTable('080404B0', [
 StringStruct('ProductName','AutoClicker'),
 StringStruct('FileDescription','AutoClicker 连点器'),
 StringStruct('FileVersion','{version}'),
 StringStruct('ProductVersion','{version}')])]),
 VarFileInfo([VarStruct('Translation',[2052,1200])])])""", encoding="utf-8")
    subprocess.run([sys.executable, "-m", "PyInstaller", "--windowed", "--onedir",
                    "--name", "AutoClicker", "--icon", str(ROOT / "AutoClicker.ico"),
                    "--add-data", f"{ROOT / 'AutoClicker.ico'};.", "--add-data", f"{ROOT / 'LICENSE'};.",
                    "--exclude-module", "ui.sequence", "--exclude-module", "archive",
                    "--exclude-module", "PIL._avif", "--exclude-module", "PIL.AvifImagePlugin",
                    "--hidden-import", "pystray._win32", "--version-file", str(resource),
                    "--distpath", str(output), "--specpath", str(work),
                    "--workpath", str(work / "temp"), str(ROOT / "auto_clicker.py")],
                   cwd=ROOT, check=True)
    app = output / "AutoClicker"
    for name in ("docs/使用说明.txt", "LICENSE", "README.md"):
        shutil.copy2(ROOT / name, app)
    # Ship the current release notes. The source changelog also documents retired features.
    shutil.copy2(ROOT / "docs" / f"变更清单-v{version}.md", app / "CHANGELOG.md")
    for path in app.rglob("*"):
        if path.name.lower() in {"settings.json", "profiles.json", "backups"} or path.name.startswith("autoclicker.log"):
            raise ValueError(f"发现运行数据 {path.name}")
    archive = Path(shutil.make_archive(str(work / f"AutoClicker-v{version}"), "zip", output, app.name))
    digest = sha256(archive.read_bytes()).hexdigest()
    archive.with_suffix(".zip.sha256").write_text(f"{digest}  {archive.name}\n", encoding="ascii")
    print(archive)


if __name__ == "__main__":
    from core.storage import VERSION
    build(VERSION)
