"""Собирает файловую систему runtime из выбранного образа Python."""

import os
import shutil
import ssl
import subprocess
import sys
import sysconfig
from collections.abc import Iterable
from pathlib import Path

# Данные для DNS, TLS, локали и определения версии ОС при сканировании.
SYSTEM_DATA = (
    "/etc/passwd",
    "/etc/group",
    "/etc/nsswitch.conf",
    "/etc/gai.conf",
    "/etc/ld.so.conf",
    "/etc/ld.so.conf.d",
    "/etc/os-release",
    "/etc/debian_version",
    "/etc/ssl",
    "/etc/localtime",
    "/etc/timezone",
    "/usr/lib/locale",
    "/usr/local/share/ca-certificates",
    "/usr/share/ca-certificates",
    "/usr/share/common-licenses",
    "/usr/share/zoneinfo",
)
DEBIAN_PACKAGE_DB = Path("/var/lib/dpkg")
DEBIAN_DOCS = Path("/usr/share/doc")

STDLIB_EXCLUDES = shutil.ignore_patterns(
    "__pycache__",
    "config-*",
    "site-packages",
    "ensurepip",
    "venv",
    "test",
    "tests",
    "_test*.so",
    "_ctypes_test*.so",
    "_xxtestfuzz*.so",
    "xxlimited*.so",
    "_tkinter*.so",
    "idlelib",
    "tkinter",
    "turtle.py",
    "turtledemo",
)


def include(source: Path, root: Path) -> None:
    """Копирует цель ссылки и сохраняет имя, нужное загрузчику."""
    resolved = source.resolve(strict=True)
    target = root / resolved.relative_to("/")
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        if resolved.is_dir():
            shutil.copytree(resolved, target, symlinks=True)
        else:
            shutil.copy2(resolved, target)

    alias = root / source.relative_to("/")
    if alias != target and not alias.is_symlink() and not alias.exists():
        alias.parent.mkdir(parents=True, exist_ok=True)
        alias.symlink_to(os.path.relpath(target, alias.parent))


def linked_libraries(binaries: Iterable[Path]) -> set[Path]:
    """Возвращает нативные зависимости, разрешённые системным загрузчиком."""
    libraries: set[Path] = set()
    for binary in sorted(set(binaries)):
        output = subprocess.check_output(
            ["ldd", binary], text=True, env=os.environ | {"LC_ALL": "C"}
        )
        for line in output.splitlines():
            path = line.split(" => ")[-1].split(" (0x", 1)[0].strip()
            if path == "not found":
                raise RuntimeError(f"Unresolved dependency of {binary}: {line.strip()}")
            if path.startswith("/"):
                libraries.add(Path(os.path.normpath(path)))
    return libraries


def include_debian_metadata(root: Path) -> None:
    """Сохраняет сведения и лицензии пакетов, чьи файлы попали в runtime."""
    retained_files = {
        Path("/") / path.relative_to(root)
        for path in root.rglob("*")
        if path.is_file() or path.is_symlink()
    }
    packages = []
    for manifest in sorted((DEBIAN_PACKAGE_DB / "info").glob("*.list")):
        paths = map(Path, manifest.read_text(encoding="utf-8").splitlines())
        if any(
            path in retained_files or path.resolve() in retained_files for path in paths
        ):
            packages.append(manifest.stem)
    if not packages:
        raise RuntimeError("No Debian packages matched the runtime filesystem")

    database = root / DEBIAN_PACKAGE_DB.relative_to("/")
    database.mkdir(parents=True, exist_ok=True)
    (database / "status").write_bytes(
        subprocess.check_output(["dpkg-query", "--status", *packages])
    )
    for package in packages:
        license_file = DEBIAN_DOCS / package.partition(":")[0] / "copyright"
        if license_file.is_file():
            include(license_file, root)


def assemble(root: Path, venv: Path) -> None:
    """Переносит интерпретатор, стандартную библиотеку и зависимости."""
    root = root.resolve()
    venv = venv.resolve()
    python = Path(sys.executable).resolve()
    stdlib = Path(sysconfig.get_path("stdlib"))
    stdlib_target = root / stdlib.relative_to("/")
    shutil.copytree(stdlib, stdlib_target, symlinks=True, ignore=STDLIB_EXCLUDES)
    for executable in python.parent.iterdir():
        if executable.resolve() == python:
            include(executable, root)

    extensions = (
        stdlib / path.relative_to(stdlib_target) for path in stdlib_target.rglob("*.so")
    )
    wheels = (*venv.rglob("*.so"), *venv.rglob("*.so.*"))
    # У FFmpeg есть собственные системные зависимости помимо расширений Python.
    ffmpeg = tuple(
        venv.glob("lib/python*/site-packages/imageio_ffmpeg/binaries/ffmpeg-*")
    )
    if not ffmpeg:
        raise RuntimeError("The imageio-ffmpeg wheel has no bundled decoder")
    libraries = linked_libraries((python, *extensions, *wheels, *ffmpeg))
    # NSS и провайдеры OpenSSL загружаются по мере использования.
    library_dirs = {
        path.resolve().parent for path in libraries if not path.is_relative_to(venv)
    }
    plugins = {
        plugin
        for directory in library_dirs
        for pattern in ("libnss_*.so.*", "ossl-modules/*.so")
        for plugin in directory.glob(pattern)
    }
    libraries.update(plugins | linked_libraries(plugins))
    for library in sorted(libraries):
        if not library.is_relative_to(venv) and not library.is_relative_to(stdlib):
            include(library, root)

    tls = ssl.get_default_verify_paths()
    certificates = Path(tls.openssl_cafile)
    system_paths = (
        *(Path(path) for path in SYSTEM_DATA),
        certificates,
        Path(tls.openssl_capath),
        certificates.with_name("openssl.cnf"),
    )
    # Сначала каталоги, затем ссылки на отдельные файлы в них.
    present = (path for path in system_paths if path.exists())
    for path in sorted(present, key=lambda path: (not path.is_dir(), len(path.parts))):
        include(path, root)
    include_debian_metadata(root)

    temp = root / "tmp"
    temp.mkdir()
    temp.chmod(0o1777)
    subprocess.run(["ldconfig", "-r", root], check=True)


if __name__ == "__main__":
    assemble(Path(sys.argv[1]), Path(sys.argv[2]))
