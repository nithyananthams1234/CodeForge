import os
import time
from pathlib import Path

from app.services.auth_store import delete_resource_owner
from app.services.file_cleanup import remove_tree
from app.services.task_approval_store import clear_repository_approvals


def configured_retention_days():
    try:
        days = int(os.getenv("CODEFORGE_RETENTION_DAYS", "0"))
    except ValueError as error:
        raise ValueError("CODEFORGE_RETENTION_DAYS must be an integer.") from error
    if not 0 <= days <= 3650:
        raise ValueError("CODEFORGE_RETENTION_DAYS must be between 0 and 3650.")
    return days


def cleanup_expired_resources(
    upload_dir: Path,
    export_dir: Path,
    retention_days: int,
    now: float | None = None,
    database_path: Path | None = None,
):
    if not 0 <= retention_days <= 3650:
        raise ValueError("Retention days must be between 0 and 3650.")
    if retention_days == 0:
        return {"repositories": 0, "exports": 0}

    Path(upload_dir).mkdir(parents=True, exist_ok=True)
    Path(export_dir).mkdir(parents=True, exist_ok=True)
    current_time = time.time() if now is None else now
    cutoff = current_time - retention_days * 24 * 60 * 60
    removed = {"repositories": 0, "exports": 0}

    for repository_path in Path(upload_dir).iterdir():
        if (
            repository_path.is_symlink()
            or not repository_path.is_dir()
            or repository_path.stat().st_mtime > cutoff
        ):
            continue
        remove_tree(repository_path)
        if database_path is None:
            clear_repository_approvals(repository_path.name)
            delete_resource_owner("repository", repository_path.name)
        else:
            clear_repository_approvals(repository_path.name, database_path)
            delete_resource_owner(
                "repository",
                repository_path.name,
                database_path,
            )
        removed["repositories"] += 1

    for export_path in Path(export_dir).iterdir():
        if (
            export_path.is_symlink()
            or not export_path.is_file()
            or export_path.suffix.lower() != ".zip"
            or export_path.stat().st_mtime > cutoff
        ):
            continue
        export_path.unlink()
        if database_path is None:
            delete_resource_owner("export", export_path.name)
        else:
            delete_resource_owner("export", export_path.name, database_path)
        removed["exports"] += 1

    return removed
