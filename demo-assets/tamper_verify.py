import sys
import zipfile
from pathlib import Path

sys.path.insert(0, r"D:\Projects\CodeForge\backend\scripts")
from verify_task_package import verify_task_package

archive = Path(r"D:\Projects\CodeForge\demo-assets\tampered-demo-task.zip")
dest = Path(r"D:\Projects\CodeForge\demo-assets\tampered-extracted")
dest.mkdir(parents=True, exist_ok=True)

with zipfile.ZipFile(archive) as z:
    z.extractall(dest)

try:
    verify_task_package(dest)
except ValueError as error:
    print(f"TAMPER_REJECTED:{error}")
else:
    print("TAMPER_NOT_REJECTED")
