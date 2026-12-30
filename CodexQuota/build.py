"""Build an unpacked Windows distribution and a portable ZIP from this source tree."""
from pathlib import Path
from importlib.metadata import files
import hashlib
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parent
OUTPUT = ROOT / "dist"
APP = ROOT / "app"


def build():
    if sys.platform != "win32":
        raise SystemExit("Build this desktop application on Windows.")
    OUTPUT.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="quota-build-") as scratch:
        src = Path(scratch).resolve()
        for path in APP.glob("*.py"):
            shutil.copyfile(path, src / path.name)
        for name in ["app.ico", "version.txt", "CodexQuota.spec"]:
            shutil.copyfile(ROOT / name, src / name)
        shutil.copyfile(APP / "desktop.ps1", src / "desktop.ps1")
        shutil.copyfile(APP / "dashboard.pyw", src / "quota_dashboard.py")
        entry = (APP / "float_quota.pyw").read_text(encoding="utf-8-sig")
        main = 'if __name__ == "__main__":'
        if entry.count(main) != 1:
            raise RuntimeError("Unexpected entry point in float_quota.pyw")
        entry = entry.replace(main, 'if __name__ == "__main__" and "--dashboard" in sys.argv:\n    import quota_dashboard\nelif __name__ == "__main__":')
        (src / "launch.py").write_text(entry, encoding="utf-8")
        subprocess.run([sys.executable, "-m", "PyInstaller", "--clean", "--log-level", "WARN",
                        "--noconfirm", "--distpath", str(OUTPUT), "CodexQuota.spec"],
                       check=True, cwd=src)
    folder = OUTPUT / "CodexQuota"
    for name in ["使用说明.txt", "ModelTool-NOTICE.txt"]:
        (folder / name).write_text((ROOT / name).read_text(encoding="utf-8-sig"), encoding="utf-8-sig")
    licenses = folder / "Licenses"
    licenses.mkdir(exist_ok=True)
    base = Path(sys.base_prefix)
    shutil.copyfile(base / "LICENSE.txt", licenses / "Python.txt")
    shutil.copyfile(base / "tcl/tk8.6/license.terms", licenses / "Tk.txt")
    for pkg, suffix, name in [
        ("Pillow", ".dist-info/LICENSE", "Pillow"),
        ("pywin32", ".dist-info/licenses/win32/License.txt", "PyWin32"),
        ("PyInstaller", ".dist-info/licenses/COPYING.txt", "PyInstaller"),
    ]:
        license_path = next(x.locate() for x in files(pkg) if str(x).endswith(suffix))
        shutil.copyfile(license_path, licenses / (name + ".txt"))
    archive = OUTPUT / "CodexQuota-2.5.0-Win64.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                z.write(path, path.relative_to(OUTPUT).as_posix())
    with zipfile.ZipFile(archive) as z:
        if z.testzip() is not None:
            raise RuntimeError("ZIP verification failed")
    print(archive, hashlib.sha256(archive.read_bytes()).hexdigest())


if __name__ == "__main__":
    build()

