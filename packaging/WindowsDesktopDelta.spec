# Build on Windows, in a virtual environment containing the OCR and build extras.
from importlib.metadata import distributions
from pathlib import Path
import sys

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules
from PyInstaller import isolated


@isolated.decorate
def prepare_windows_type_library():
    # Generate the COM type definitions without opening an interactive desktop.
    from comtypes.client import GetModule
    GetModule("UIAutomationCore.dll")


prepare_windows_type_library()

ROOT = Path(SPECPATH).parent
datas = collect_data_files("rapidocr")
datas.append((str(ROOT / "examples" / "OrderLookup.template.json"), "examples"))
datas.append((str(ROOT / "desktop_core" / "locales"), "desktop_core/locales"))
datas.append((str(ROOT / "desktop_core" / "ocr_models"), "desktop_core/ocr_models"))
datas.append((str(ROOT / "LICENSE"), "licenses/WindowsDesktopDelta"))
python_license = Path(sys.base_prefix) / "LICENSE.txt"
if python_license.is_file():
    datas.append((str(python_license), "licenses/Python"))
for dist in distributions():
    if dist.metadata["Name"] == "windows-desktop-delta-mcp":
        continue  # project LICENSE is copied once from the source tree above
    for entry in dist.files or ():
        name = entry.name.lower()
        if name.startswith(("license", "licence", "copying", "notice", "model_licenses")):
            source = Path(dist.locate_file(entry))
            if source.is_file() and source.suffix.lower() not in {".py", ".pyc", ".pyd"}:
                dest = Path("licenses") / dist.metadata["Name"] / entry.parent
                datas.append((str(source), str(dest)))

hidden = collect_submodules("rapidocr") + collect_submodules("comtypes.gen")
hidden.extend(["pywinauto.controls.uia_controls", "pywinauto.controls.win32_controls",
               "uvicorn.protocols.http.h11_impl", "uvicorn.loops.asyncio", "uvicorn.lifespan.on"])
a = Analysis([str(ROOT / "packaging" / "windows_gui.py")], pathex=[str(ROOT)],
             datas=datas, binaries=collect_dynamic_libs("onnxruntime"), hiddenimports=hidden)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name="WindowsDesktopDelta",
          console=False, upx=False)
