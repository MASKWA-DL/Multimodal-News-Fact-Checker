"""Publishing a finished run directory.

Artifacts are written into a staging directory first; only when all of them exist are
they moved into the real output directory. If a move fails midway, the files that were
already published are removed again, so a failed run never leaves a partial report
behind that still looks complete.
"""
import shutil
from pathlib import Path


def publish(staging: str | Path, target: str | Path) -> None:
    staging, target = Path(staging), Path(target)
    target.mkdir(parents=True, exist_ok=True)

    # Refuse to publish over anything that already exists: a directory move would nest
    # the new files inside the old directory and a rollback could delete old data.
    conflicts = [item.name for item in staging.iterdir() if (target / item.name).exists()]
    if conflicts:
        raise FileExistsError(f"目标目录中已存在同名文件，拒绝发布：{conflicts}")

    moved: list[Path] = []
    try:
        for item in sorted(staging.iterdir()):
            destination = target / item.name
            shutil.move(str(item), str(destination))
            moved.append(destination)
    except BaseException:
        # Covers ordinary errors as well as KeyboardInterrupt / SystemExit: a user
        # interrupt must not leave a half-published report that looks complete.
        # Only paths created by this call are removed; pre-existing entries are protected
        # by the existence check above.
        for path in reversed(moved):
            try:
                if path.is_dir():
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    path.unlink(missing_ok=True)
            except OSError:
                pass
        raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
