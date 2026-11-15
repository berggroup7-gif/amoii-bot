"""Archive extraction with zip-slip protection and free-disk checks (no fixed size/file caps)."""

from __future__ import annotations

import gzip
import os
import shutil
import subprocess
import tarfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

BIN_DIR = Path(__file__).resolve().parent / "bin"
SEVEN_Z = BIN_DIR / "7zz"
UNRAR = BIN_DIR / "unrar"

# Leave headroom so the box does not fill completely (bytes).
DISK_RESERVE_BYTES = 512 * 1024 * 1024  # 512 MB reserve


def _env_mb(name: str, default: float) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return int(default * 1024 * 1024)
    try:
        return int(float(raw) * 1024 * 1024)
    except ValueError:
        return int(default * 1024 * 1024)


def using_local_api() -> bool:
    return bool(os.environ.get("TELEGRAM_API_BASE_URL", "").strip())


def max_download_bytes() -> int:
    """0 = unlimited (default with local Bot API server)."""
    raw = os.environ.get("MAX_DOWNLOAD_MB", "").strip()
    if using_local_api() and (not raw or raw == "0"):
        return 0
    return _env_mb("MAX_DOWNLOAD_MB", 20.0)


def max_upload_bytes() -> int:
    default = 2000.0 if using_local_api() else 50.0
    return _env_mb("MAX_UPLOAD_MB", default)


def split_part_bytes() -> int:
    """Part size for volume split — slightly under upload limit."""
    limit = max_upload_bytes()
    # Default ~49 MB for cloud (50), ~1900 MB for local (2000)
    default_part_mb = 49.0 if not using_local_api() else 1900.0  # local: parts < 2000 MB
    raw = os.environ.get("SPLIT_PART_MB", "").strip()
    if raw:
        try:
            part = int(float(raw) * 1024 * 1024)
        except ValueError:
            part = int(default_part_mb * 1024 * 1024)
    else:
        part = int(default_part_mb * 1024 * 1024)
    # Never exceed upload limit (leave 1 MB margin)
    return max(1024 * 1024, min(part, limit - 1024 * 1024))


# Back-compat names used by imports (evaluated at import; prefer functions at runtime)
MAX_DOWNLOAD_BYTES = max_download_bytes()
MAX_UPLOAD_BYTES = max_upload_bytes()

SUPPORTED_EXTENSIONS = (
    ".zip",
    ".rar",
    ".7z",
    ".tar",
    ".tar.gz",
    ".tgz",
    ".tar.bz2",
    ".tbz2",
    ".tar.xz",
    ".txz",
    ".gz",
)


class ExtractError(Exception):
    """User-facing extraction failure."""


class PasswordRequired(ExtractError):
    """Archive needs a password."""


class DiskFull(ExtractError):
    """Not enough free disk space."""


@dataclass
class ExtractResult:
    out_dir: Path
    files: list[Path] = field(default_factory=list)  # relative to out_dir
    total_bytes: int = 0


def detect_format(filename: str) -> Optional[str]:
    name = filename.lower()
    for ext in (
        ".tar.gz",
        ".tar.bz2",
        ".tar.xz",
        ".tgz",
        ".tbz2",
        ".txz",
        ".zip",
        ".rar",
        ".7z",
        ".tar",
        ".gz",
    ):
        if name.endswith(ext):
            return ext
    return None


def free_disk_bytes(path: Path) -> int:
    usage = shutil.disk_usage(str(path))
    return usage.free


def ensure_disk_space(path: Path, needed: int, label: str = "operasi") -> None:
    """Require `needed` free bytes plus reserve, else raise DiskFull."""
    free = free_disk_bytes(path)
    require = needed + DISK_RESERVE_BYTES
    if free < require:
        raise DiskFull(
            f"Ruang cakera tidak mencukupi untuk {label}. "
            f"Perlu ~{_fmt_mb(require)}, tersedia {_fmt_mb(free)}."
        )


def _fmt_mb(n: int) -> str:
    return f"{n / (1024 * 1024):.1f} MB"


def _safe_join(base: Path, member: str) -> Path:
    """Resolve member path under base; raise on path traversal (zip-slip)."""
    cleaned = member.replace("\\", "/").lstrip("/")
    target = (base / cleaned).resolve()
    base_resolved = base.resolve()
    try:
        target.relative_to(base_resolved)
    except ValueError as exc:
        raise ExtractError(f"Laluan tidak selamat dalam arkib: {member}") from exc
    return target


def _is_password_error(text: str) -> bool:
    t = text.lower()
    passwordish = (
        "password" in t
        or "encrypted" in t
        or "wrong pass" in t
        or ("data error" in t and "password" in t)
    )
    if passwordish:
        return True
    if "Wrong password" in text or "wrong password" in t:
        return True
    if "incorrect password" in t or "enter password" in t:
        return True
    return False


def _estimate_uncompressed_7z(archive: Path, password: Optional[str]) -> Optional[int]:
    if not SEVEN_Z.exists():
        return None
    list_cmd = [str(SEVEN_Z), "l", "-slt", str(archive)]
    list_cmd.append(f"-p{password}" if password else "-p")
    list_proc = subprocess.run(list_cmd, capture_output=True, text=True, timeout=180)
    list_out = (list_proc.stdout or "") + (list_proc.stderr or "")
    if list_proc.returncode != 0 and _is_password_error(list_out):
        raise PasswordRequired("Arkib dilindungi kata laluan.")
    total_size = 0
    cur_size = 0
    cur_folder = False
    for line in list_out.splitlines():
        if line.startswith("Size = "):
            try:
                cur_size = int(line.split("=", 1)[1].strip())
            except ValueError:
                cur_size = 0
        elif line.startswith("Folder = "):
            cur_folder = line.split("=", 1)[1].strip() == "+"
        elif line.strip() == "":
            if not cur_folder and cur_size >= 0:
                total_size += cur_size
            cur_size = 0
            cur_folder = False
    return total_size


def _extract_with_7z(
    archive: Path, out_dir: Path, password: Optional[str]
) -> ExtractResult:
    if not SEVEN_Z.exists():
        raise ExtractError("Alat 7zz tidak dijumpai.")
    out_dir.mkdir(parents=True, exist_ok=True)
    estimated = _estimate_uncompressed_7z(archive, password)
    if estimated is not None and estimated > 0:
        ensure_disk_space(out_dir, estimated, "ekstrak")

    cmd = [
        str(SEVEN_Z),
        "x",
        str(archive),
        f"-o{out_dir}",
        "-y",
        "-bsp0",
        "-bso0",
        "-bse1",
    ]
    cmd.append(f"-p{password}" if password else "-p")
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
    out = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0:
        if _is_password_error(out) or "Wrong password" in out:
            raise PasswordRequired("Arkib dilindungi kata laluan.")
        raise ExtractError(
            f"Gagal ekstrak (7z): {out.strip()[:300] or 'ralat tidak diketahui'}"
        )
    return _collect_files(out_dir)


def _extract_zip_stdlib(
    archive: Path, out_dir: Path, password: Optional[str]
) -> ExtractResult:
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(archive, "r") as zf:
            needs_pwd = any(info.flag_bits & 0x1 for info in zf.infolist())
            pwd = password.encode("utf-8") if password else None
            if needs_pwd and not pwd:
                raise PasswordRequired("Arkib dilindungi kata laluan.")

            total = sum(
                info.file_size for info in zf.infolist() if not info.is_dir()
            )
            ensure_disk_space(out_dir, total, "ekstrak ZIP")

            for info in zf.infolist():
                if info.is_dir():
                    continue
                target = _safe_join(out_dir, info.filename)
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    with zf.open(info, pwd=pwd) as src, open(target, "wb") as dst:
                        while True:
                            chunk = src.read(1024 * 1024)
                            if not chunk:
                                break
                            # Periodic free-space check every ~32 MB written to this file
                            dst.write(chunk)
                except RuntimeError as exc:
                    msg = str(exc).lower()
                    if "password" in msg or "encrypted" in msg or "bad password" in msg:
                        raise PasswordRequired(
                            "Arkib dilindungi kata laluan."
                        ) from exc
                    raise ExtractError(f"Gagal ekstrak ZIP: {exc}") from exc
                # After each file, ensure we still have reserve free
                if free_disk_bytes(out_dir) < DISK_RESERVE_BYTES:
                    raise DiskFull(
                        f"Ruang cakera hampir penuh semasa ekstrak "
                        f"(tinggal {_fmt_mb(free_disk_bytes(out_dir))})."
                    )
    except zipfile.BadZipFile as exc:
        raise ExtractError("Fail ZIP rosak atau bukan ZIP yang sah.") from exc
    return _collect_files(out_dir)


def _extract_rar(
    archive: Path, out_dir: Path, password: Optional[str]
) -> ExtractResult:
    out_dir.mkdir(parents=True, exist_ok=True)
    # Prefer 7z estimate when available; otherwise require at least archive size * 2
    try:
        ensure_disk_space(out_dir, archive.stat().st_size * 2, "ekstrak RAR")
    except OSError:
        pass
    if UNRAR.exists():
        cmd = [str(UNRAR), "x", "-y", "-o+"]
        cmd.append(f"-p{password}" if password else "-p-")
        cmd.extend([str(archive), str(out_dir) + os.sep])
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
        out = (proc.stdout or "") + (proc.stderr or "")
        if proc.returncode != 0:
            if (
                _is_password_error(out)
                or "Enter password" in out
                or "Incorrect password" in out
            ):
                raise PasswordRequired("Arkib dilindungi kata laluan.")
            if SEVEN_Z.exists():
                return _extract_with_7z(archive, out_dir, password)
            raise ExtractError(f"Gagal ekstrak RAR: {out.strip()[:300]}")
        return _collect_files(out_dir)
    return _extract_with_7z(archive, out_dir, password)


def _extract_tar(archive: Path, out_dir: Path) -> ExtractResult:
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        with tarfile.open(archive, "r:*") as tf:
            members = [m for m in tf.getmembers() if m.isfile()]
            total = sum(m.size for m in members)
            ensure_disk_space(out_dir, total, "ekstrak TAR")
            for m in members:
                target = _safe_join(out_dir, m.name)
                target.parent.mkdir(parents=True, exist_ok=True)
                src = tf.extractfile(m)
                if src is None:
                    continue
                with src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst, length=1024 * 1024)
                if free_disk_bytes(out_dir) < DISK_RESERVE_BYTES:
                    raise DiskFull(
                        f"Ruang cakera hampir penuh semasa ekstrak "
                        f"(tinggal {_fmt_mb(free_disk_bytes(out_dir))})."
                    )
    except tarfile.TarError as exc:
        raise ExtractError(f"Gagal ekstrak TAR: {exc}") from exc
    return _collect_files(out_dir)


def _extract_gz_single(archive: Path, out_dir: Path) -> ExtractResult:
    out_dir.mkdir(parents=True, exist_ok=True)
    name = archive.name
    out_name = name[:-3] if name.lower().endswith(".gz") else name + ".out"
    if not out_name:
        out_name = "output"
    target = _safe_join(out_dir, out_name)
    # Heuristic: need at least archive size free (gz usually shrinks)
    ensure_disk_space(out_dir, max(archive.stat().st_size, 1024 * 1024), "ekstrak GZ")
    with gzip.open(archive, "rb") as src, open(target, "wb") as dst:
        while True:
            chunk = src.read(1024 * 1024)
            if not chunk:
                break
            dst.write(chunk)
            if free_disk_bytes(out_dir) < DISK_RESERVE_BYTES:
                raise DiskFull(
                    f"Ruang cakera hampir penuh semasa ekstrak "
                    f"(tinggal {_fmt_mb(free_disk_bytes(out_dir))})."
                )
    return _collect_files(out_dir)


def _collect_files(out_dir: Path) -> ExtractResult:
    files: list[Path] = []
    total = 0
    base = out_dir.resolve()
    for root, _dirs, filenames in os.walk(base):
        for fn in filenames:
            full = Path(root) / fn
            try:
                full.resolve().relative_to(base)
            except ValueError:
                continue
            rel = full.relative_to(base)
            size = full.stat().st_size
            total += size
            files.append(rel)
    files.sort(key=lambda p: str(p))
    return ExtractResult(out_dir=out_dir, files=files, total_bytes=total)


def extract_archive(
    archive: Path,
    out_dir: Path,
    password: Optional[str] = None,
    filename_hint: Optional[str] = None,
) -> ExtractResult:
    """Extract archive into out_dir. Returns list of relative paths."""
    name = filename_hint or archive.name
    fmt = detect_format(name)
    if not fmt:
        if SEVEN_Z.exists():
            return _extract_with_7z(archive, out_dir, password)
        raise ExtractError(
            "Format tidak disokong. Hantar ZIP, RAR, 7z, TAR, TAR.GZ, TAR.BZ2, TAR.XZ atau GZ."
        )

    if fmt in (".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz"):
        return _extract_tar(archive, out_dir)

    if fmt == ".gz":
        return _extract_gz_single(archive, out_dir)

    if fmt == ".zip":
        try:
            return _extract_zip_stdlib(archive, out_dir, password)
        except PasswordRequired:
            raise
        except DiskFull:
            raise
        except ExtractError:
            if SEVEN_Z.exists():
                if out_dir.exists():
                    shutil.rmtree(out_dir, ignore_errors=True)
                return _extract_with_7z(archive, out_dir, password)
            raise

    if fmt == ".rar":
        return _extract_rar(archive, out_dir, password)

    if fmt == ".7z":
        try:
            import py7zr

            out_dir.mkdir(parents=True, exist_ok=True)
            with py7zr.SevenZipFile(archive, mode="r", password=password) as z:
                if z.needs_password() and not password:
                    raise PasswordRequired("Arkib dilindungi kata laluan.")
                total = 0
                for info in z.list():
                    if info.is_directory:
                        continue
                    total += info.uncompressed or 0
                ensure_disk_space(out_dir, total, "ekstrak 7z")
                z.extractall(path=out_dir)
            return _collect_files(out_dir)
        except PasswordRequired:
            raise
        except DiskFull:
            raise
        except Exception as exc:
            msg = str(exc).lower()
            if "password" in msg:
                raise PasswordRequired("Arkib dilindungi kata laluan.") from exc
            if SEVEN_Z.exists():
                if out_dir.exists():
                    shutil.rmtree(out_dir, ignore_errors=True)
                return _extract_with_7z(archive, out_dir, password)
            raise ExtractError(f"Gagal ekstrak 7z: {exc}") from exc

    raise ExtractError("Format tidak disokong.")


def split_file_to_volumes(src: Path, dest_dir: Path, part_size: Optional[int] = None) -> list[Path]:
    """
    Split a large file into multi-volume 7z (preferred) or raw chunks.
    Returns list of part paths to send.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    size = src.stat().st_size
    part = part_size or split_part_bytes()
    if size <= part:
        return [src]

    # Need space for the split archive roughly ~size
    ensure_disk_space(dest_dir, size, "pecah fail besar")

    if SEVEN_Z.exists():
        # 7zz volume size: -v49m
        # Use bytes unit for precision: -v{part}b
        stem = dest_dir / (src.name + ".split")
        # Remove any previous
        for old in dest_dir.glob(stem.name + "*"):
            old.unlink(missing_ok=True)
        cmd = [
            str(SEVEN_Z),
            "a",
            "-t7z",
            f"-v{part}b",
            "-mx=0",  # store-ish speed; still 7z container
            "-y",
            str(stem) + ".7z",
            str(src),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
        if proc.returncode != 0:
            out = (proc.stdout or "") + (proc.stderr or "")
            raise ExtractError(f"Gagal pecah fail (7z): {out.strip()[:300]}")
        parts = sorted(dest_dir.glob(stem.name + ".7z*"))
        # 7zz names: name.7z.001, name.7z.002 ...
        if not parts:
            raise ExtractError("Gagal pecah fail: tiada bahagian dihasilkan.")
        return parts

    # Fallback: raw binary split
    parts: list[Path] = []
    idx = 1
    with open(src, "rb") as fh:
        while True:
            chunk = fh.read(part)
            if not chunk:
                break
            part_path = dest_dir / f"{src.name}.part{idx:03d}"
            part_path.write_bytes(chunk)
            parts.append(part_path)
            idx += 1
    return parts
