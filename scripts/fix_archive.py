"""Check a transfer archive and repair its folder layout only if needed.

omero-cli-transfer 1.3.2 packs a file that was imported from inside a folder
under that folder twice, e.g. <prefix>/uploads/a/uploads/a/img.czi, while
transfer.xml records <prefix>/uploads/a/img.czi, so unpack cannot find it.
This reads the archive's file list first, and only extracts, moves the files
back and rewrites the archive when such a repeated folder is found.

Usage: fix_archive.py ARCHIVE    (a .zip, a .tar or a packed folder)
"""

import os
import shutil
import sys
import tarfile
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path, PurePosixPath

MOCK = "mock_folder"
FORMATS = {".zip": "zip", ".tar": "tar"}
TRANSFER_XML = PurePosixPath("transfer.xml")


def local_name(tag):
    return tag.rpartition("}")[2]


def recorded_paths(xml_bytes):
    paths = set()
    for el in ET.fromstring(xml_bytes).iter():
        if local_name(el.tag) == "CLITransferServerPath":
            for child in el:
                if local_name(child.tag) == "Path" and child.text:
                    paths.add(PurePosixPath(child.text.strip().lstrip("/")))
    return paths


def folder_files(root):
    return {
        PurePosixPath(p.relative_to(root).as_posix())
        for p in root.rglob("*")
        if p.is_file()
    }


def read_archive(src):
    """Return transfer.xml and the set of file paths, without extracting."""
    if src.is_dir():
        files = folder_files(src)
        if TRANSFER_XML not in files:
            sys.exit(f"{src} has no transfer.xml")
        return (src / TRANSFER_XML).read_bytes(), files
    if src.suffix == ".zip":
        with zipfile.ZipFile(src) as zf:
            names = {PurePosixPath(n): n for n in zf.namelist() if not n.endswith("/")}
            if TRANSFER_XML not in names:
                sys.exit(f"{src} has no transfer.xml")
            return zf.read(names[TRANSFER_XML]), set(names)
    if src.suffix == ".tar":
        with tarfile.open(src) as tf:
            members = {PurePosixPath(m.name): m for m in tf.getmembers() if m.isfile()}
            if TRANSFER_XML not in members:
                sys.exit(f"{src} has no transfer.xml")
            return tf.extractfile(members[TRANSFER_XML]).read(), set(members)
    sys.exit(f"{src} is not a .zip, a .tar or a folder")


def find_repeat(rel, files, dirs):
    """Return the fileset's top folder if rel's folder was packed twice."""
    folder = rel.parent
    for k in range(1, len(folder.parts)):
        repeated = folder.joinpath(*folder.parts[-k:])
        if rel.name == MOCK:
            found = repeated in dirs
        else:
            found = repeated / rel.name in files
        if found:
            return PurePosixPath(*folder.parts[:-k])
    return None


def classify(paths, files):
    """Split recorded paths into repeated folders and missing paths."""
    dirs = {parent for f in files for parent in f.parents}
    repeats, missing = {}, []
    for rel in sorted(paths):
        # A folder-based format (e.g. Zarr) is recorded as <folder>/mock_folder.
        if rel.name != MOCK and rel in files:
            continue
        top = find_repeat(rel, files, dirs)
        if top is not None:
            repeats[rel.parent] = top
        elif rel.name != MOCK or rel.parent not in dirs:
            missing.append(rel)
    return repeats, missing


def repair(root, repeats):
    moved = 0
    for folder, top in repeats.items():
        packed_dir = root / folder
        for f in [p for p in packed_dir.rglob("*") if p.is_file()]:
            dest = root / top / f.relative_to(packed_dir)
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.replace(f, dest)
            moved += 1
        for d, _, _ in os.walk(packed_dir, topdown=False):
            if not os.listdir(d):
                os.rmdir(d)
    return moved


def verify(root, paths):
    repeats, missing = classify(paths, folder_files(root))
    if repeats or missing:
        sys.exit(
            "Repair did not work, still misplaced:\n    "
            + "\n    ".join(str(p) for p in [*repeats, *missing])
        )


def main(archive):
    src = Path(archive)
    xml_bytes, files = read_archive(src)
    paths = recorded_paths(xml_bytes)
    repeats, missing = classify(paths, files)

    if missing:
        sys.exit(
            "These files are listed in transfer.xml but are not in the "
            "archive:\n    " + "\n    ".join(map(str, missing))
        )
    if not repeats:
        print("Archive layout OK, nothing to repair")
        return

    print("Found files packed under a repeated folder:")
    for folder, top in repeats.items():
        print(f"    {folder / folder.relative_to(top)}")

    if src.is_dir():
        moved = repair(src, repeats)
        verify(src, paths)
    else:
        fmt = FORMATS[src.suffix]
        with tempfile.TemporaryDirectory(dir=src.parent, prefix=".fix-") as tmp:
            work = Path(tmp, "pack")
            extra = {"filter": "data"} if fmt == "tar" else {}
            shutil.unpack_archive(src, work, fmt, **extra)
            moved = repair(work, repeats)
            verify(work, paths)
            fixed = shutil.make_archive(str(Path(tmp, "fixed")), fmt, work)
            os.replace(fixed, src)
    print(f"Moved {moved} file(s) to the paths recorded in transfer.xml")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
