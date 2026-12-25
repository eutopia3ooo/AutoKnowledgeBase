"""Build the empty distribution from the reviewed manifest, never from a directory walk."""
from __future__ import annotations

import argparse
from hashlib import sha256
from io import BytesIO
import json
import posixpath
from pathlib import Path, PurePosixPath
import re
import stat
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "manifest.json"
FIRST = ["AGENTS.md", "README.md", "LICENSE", "deploy.py", "预输入协议.md", "AI自动入库.md"]
FOLDERS = {"adapters", "intake_lab", "kb4", "kbplus", "manual", "skills", "ui"}
SUFFIXES = {".py", ".md", ".json", ".mjs", ".js", ".css", ".html", ".svg"}


def read_file(path: Path) -> bytes:
    if (not path.is_relative_to(ROOT) or path.resolve() != path or not path.is_file()
            or path.stat().st_nlink != 1 or not stat.S_ISREG(path.lstat().st_mode)):
        raise ValueError(f"Not a regular project file: {path.name}")
    return path.read_bytes()


def source_file(name: str) -> bytes:
    rel = PurePosixPath(name)
    if (not name or ":" in name or "\\" in name or rel.is_absolute() or rel.as_posix() != name
            or any(p.startswith(".") or p in {"node_modules", "__pycache__"} for p in rel.parts)
            or (len(rel.parts) > 1 and rel.parts[0] not in FOLDERS)
            or (len(rel.parts) == 1 and rel.suffix == ".json")
            or (rel.suffix not in SUFFIXES and name not in {"LICENSE", "requirements.txt"})):
        raise ValueError(f"Unexpected distribution path: {name}")
    data = read_file(ROOT.joinpath(*rel.parts))
    data.decode("utf-8")
    if rel.suffix == ".py":
        compile(data, name, "exec")
    if rel.suffix == ".json":
        json.loads(data)
    return data


def manifest(version: str, files: dict[str, bytes]) -> bytes:
    checksums = {
        name: {"bytes": len(data), "sha256": sha256(data).hexdigest()}
        for name, data in sorted(files.items())
    }
    info = {"version": version, "files": checksums}
    return (json.dumps(info, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def destination(name: str) -> str:
    if name in ("deploy.py", "AGENTS.md", "README.md"):
        return name
    if name.startswith("manual/"):
        return "docs/" + name.removeprefix("manual/")
    if name == "LICENSE" or ("/" not in name and name.endswith(".md")):
        return "docs/" + name
    return "app/" + name


def release_doc(name: str, data: bytes) -> bytes:
    """Keep links relative to each document, example commands relative to the launch folder."""
    def link(match):
        url=match.group(1)
        if ":" in url or url.startswith("#"):
            return match.group()
        path,separator,fragment=url.partition("#")
        src=posixpath.normpath(posixpath.join(posixpath.dirname(name),path))
        target=destination(src)
        rel=posixpath.relpath(target,posixpath.dirname(destination(name)) or ".")
        return "]("+rel+separator+fragment+")"
    text=re.sub(r"\]\(([^()\s]+)\)",link,data.decode("utf-8"))
    # Only rewrite root-relative examples, never URLs or markdown destinations.
    text=re.sub(r'(?<![\w./(\-])(?:kb\.py|skills/|adapters/|\.models/|\.venv/|ui/|manifest\.json|requirements\.txt)',
                lambda m: "app/"+m[0],text)
    text=text.replace("解压目录/kb.py","解压目录/app/kb.py").replace("根目录的 `CLAUDE.md`","根目录的 `docs/CLAUDE.md`")
    text=re.sub(r'(?<![\w./(])(?:CLAUDE|GEMINI)\.md',lambda m:"docs/"+m[0],text)
    text=re.sub(r'(?<![\w./(])(?:入库工作台/|AI协作记录/|运行选项\.json|本地向量\.json|工作台备份/|工作台整合备份/|tomb/|fail/|\.deploy/)',
                lambda m:"data/"+m[0],text)
    return text.encode("utf-8")


def release_files(version, files):
    mapped={destination(k):release_doc(k,v) if k.endswith(".md") else v for k,v in files.items()}
    if len(mapped)!=len(files) or len(set(k.casefold() for k in mapped))!=len(mapped):
        raise ValueError("Release path collision")
    mapped["app/manifest.json"]=manifest(version,mapped)
    if {k.split("/")[0] for k in mapped}!={"app","docs","README.md","AGENTS.md","deploy.py"}:
        raise ValueError("Unexpected files at the root of the release")
    for name,content in mapped.items():
        if name.endswith(".md"):
            for link in re.findall(r"\]\(([^()\s]+)\)",content.decode("utf-8")):
                if ":" not in link and not link.startswith("#"):
                    path=posixpath.normpath(posixpath.join(posixpath.dirname(name),link.split("#")[0]))
                    if path not in mapped:
                        raise ValueError(f"Unresolved link in {name}: {link}")
    prefix=f"AutoKnowledgeBase-v{version}/"
    return {prefix+name:content for name,content in mapped.items()}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refresh", action="store_true",
                        help="Refresh the source manifest after reviewing changes, then exit")
    args = parser.parse_args()
    raw = read_file(MANIFEST)
    meta = json.loads(raw)
    version = meta["version"]
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("Invalid version")
    files = {name: source_file(name) for name in meta["files"]}
    required = set(FIRST) | {"kb.py", "runtime.py", "requirements.txt", "kb4/archive.py",
                             "ui/index.html", "local_web.py"}
    if not required.issubset(files) or len({n.casefold() for n in files}) != len(files):
        raise ValueError("Missing or duplicate paths in the distribution manifest")
    current = manifest(version, files)
    if args.refresh:
        if current != raw:
            MANIFEST.write_bytes(current)
        print(f"manifest.json  {len(files)} files")
        return
    if current != raw:
        raise SystemExit("Manifest mismatch. Review changes before running --refresh.")

    files["README.md"] = read_file(ROOT / "tools" / "README.release.md.in")
    files = release_files(version, files)
    dist = ROOT / "dist"
    if dist.resolve() != dist:
        raise ValueError("Invalid distribution directory")
    dist.mkdir(exist_ok=True)
    target = dist / f"auto-knowledge-base-v{version}.zip"
    # A fixed timestamp and order keep builds reproducible with the same zlib version.
    buffer = BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED, compresslevel=9) as archive:
        for name in sorted(files,key=lambda k:(k.count("/"),k)):
            entry = ZipInfo(name, date_time=(2026, 12, 25, 0, 0, 0))
            entry.create_system = 0
            entry.external_attr = 0o100644 << 16
            entry.compress_type = ZIP_DEFLATED
            archive.writestr(entry, files[name], compresslevel=9)
    with ZipFile(buffer) as archive:
        if set(archive.namelist()) != set(files) or any(archive.read(n) != b for n, b in files.items()):
            raise RuntimeError("Release verification failed")
    data = buffer.getvalue()
    try:
        with target.open("xb") as handle:
            handle.write(data)
    except FileExistsError:
        if read_file(target) != data:
            raise SystemExit("A different archive already exists at the target path.")
    if read_file(target) != data:
        raise RuntimeError("Written archive did not verify")
    print(f"{sha256(data).hexdigest()}  {target.name}")


if __name__ == "__main__":
    main()
