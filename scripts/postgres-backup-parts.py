#!/usr/bin/env python3
"""Queue, upload and restore verified PostgreSQL archives."""

import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path


PART_SIZE = 2 * 1024**2
DEFAULT_PART_SIZE = 256 * 1024
TRANSFERS = 8
BACKUP_ID = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}Z")
MANIFEST = "manifest.json"


def rclone(*args, capture=False, retries=1):
    return subprocess.run(
        ["rclone", *args, "--contimeout", "15s", "--timeout", "3m",
         "--retries", str(retries), "--low-level-retries", "1"],
        check=True, stdout=subprocess.PIPE if capture else None,
    ).stdout


def require(condition, message):
    if not condition:
        raise ValueError(message)


def capture(queue):
    limit = int(os.environ["BACKUP_QUEUE_MAX_BYTES"])
    part_size = int(os.environ.get("BACKUP_PART_BYTES", DEFAULT_PART_SIZE))
    require(64 * 1024 <= part_size <= PART_SIZE, "BACKUP_PART_BYTES must be between 64 KiB and 2 MiB")
    used = 0
    for path in queue.glob("*/*"):
        try:
            used += path.stat().st_size
        except FileNotFoundError:
            # The uploader can retire a published bundle while capture starts.
            continue
    available = min(limit - used, shutil.disk_usage(queue).free)
    require(available > part_size, "Backup queue is full")
    backup_id = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%SZ")
    compose = ["docker", "compose", "exec", "-T", "db"]
    with tempfile.TemporaryDirectory(prefix=".capture-", dir=queue.parent) as temp:
        staging = Path(temp)
        parts = staging / backup_id
        parts.mkdir()
        archive = staging / "archive.dump"
        digest = hashlib.sha256()
        entries = []
        size = 0
        with archive.open("wb") as dump, subprocess.Popen(
            [*compose, "sh", "-ceu", 'pg_dump --username="$POSTGRES_USER" '
             '--dbname="$POSTGRES_DB" --format=custom --no-owner --no-privileges'],
            cwd=os.environ["APP_DIR"], stdout=subprocess.PIPE,
        ) as process:
            try:
                while data := process.stdout.read(part_size):
                    size += len(data)
                    require(2 * size + part_size <= available, "Backup queue has insufficient space")
                    dump.write(data)
                    digest.update(data)
            except BaseException:
                process.kill()
                raise
            require(process.wait() == 0 and size, "pg_dump failed or returned an empty archive")
        with archive.open("rb") as dump:
            subprocess.run([*compose, "pg_restore", "--list"], cwd=os.environ["APP_DIR"],
                           stdin=dump, stdout=subprocess.DEVNULL, check=True)
        with subprocess.Popen(["zstd", "-q", "-T1", "-12", "-c", str(archive)],
                              stdout=subprocess.PIPE) as compressor:
            compressed_size = 0
            try:
                while data := compressor.stdout.read(part_size):
                    compressed_size += len(data)
                    require(size + compressed_size + part_size <= available,
                            "Backup queue has insufficient space for compressed parts")
                    name = f"part-{len(entries):06d}"
                    (parts / name).write_bytes(data)
                    entries.append({"name": name, "size": len(data),
                                    "sha256": hashlib.sha256(data).hexdigest()})
            except BaseException:
                compressor.kill()
                raise
            require(compressor.wait() == 0 and entries, "zstd failed or returned an empty archive")
        (parts / MANIFEST).write_text(json.dumps({
            "version": 2, "compression": "zstd", "id": backup_id,
            "parts": entries, "sha256": digest.hexdigest(),
        }) + "\n", encoding="utf-8")
        parts.rename(queue / backup_id)
    print(f"Backup queued: {backup_id} ({size} bytes, compressed to {compressed_size} bytes, "
          f"{len(entries)} parts)", flush=True)


def parse_manifest(raw, backup_id):
    manifest = json.loads(raw)
    require(manifest["id"] == backup_id and (
        manifest["version"] == 1
        or (manifest["version"] == 2 and manifest.get("compression") == "zstd")
    ), "Invalid manifest")
    require(manifest["parts"], "Empty manifest")
    for index, part in enumerate(manifest["parts"]):
        require(part["name"] == f"part-{index:06d}" and 0 < part["size"] <= PART_SIZE,
                "Invalid part name or size")
    return manifest


def listing(remote, *flags):
    return json.loads(rclone("lsjson", remote, *flags, capture=True))


def remote_sizes(remote):
    return {entry["Name"]: entry["Size"] for entry in listing(remote, "--files-only")}


def copy_parts(source, target, names):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8") as files:
        files.writelines(f"{name}\n" for name in names)
        files.flush()
        rclone("copy", str(source), str(target), "--files-from-raw", files.name,
               "--size-only", "--transfers", str(TRANSFERS), "--checkers", str(TRANSFERS),
               "--stats", "30s", "--stats-one-line", "--log-level", "INFO", retries=3)


def write_marker(name, value):
    directory = Path(os.environ["STATE_DIRECTORY"])
    with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as marker:
        marker.write(f"{value}\n")
    path = Path(marker.name)
    path.chmod(0o644)
    path.replace(directory / name)


def upload(queue, root):
    for bundle in sorted(queue.iterdir()):
        if not bundle.is_dir() or not BACKUP_ID.fullmatch(bundle.name):
            continue
        raw = (bundle / MANIFEST).read_bytes()
        manifest = parse_manifest(raw, bundle.name)
        remote = f"{root}/{bundle.name}"
        rclone("mkdir", remote)
        sizes = remote_sizes(remote)
        if MANIFEST in sizes:
            require(rclone("cat", f"{remote}/{MANIFEST}", capture=True) == raw,
                    f"Remote manifest differs for {bundle.name}")
        pending = []
        for part in manifest["parts"]:
            name, size = part["name"], part["size"]
            if sizes.get(name) == size:
                continue
            data = (bundle / name).read_bytes()
            require(len(data) == size and hashlib.sha256(data).hexdigest() == part["sha256"],
                    f"Local part is corrupt: {bundle.name}/{name}")
            pending.append(name)
        print(f"Backup upload: {bundle.name}, {len(pending)}/{len(manifest['parts'])} parts pending",
              flush=True)
        if pending:
            copy_parts(bundle, remote, pending)
        sizes = remote_sizes(remote)
        require(all(sizes.get(p["name"]) == p["size"] for p in manifest["parts"]),
                f"Remote parts are incomplete for {bundle.name}")
        if MANIFEST not in sizes:
            rclone("copyto", str(bundle / MANIFEST), f"{remote}/{MANIFEST}", "--ignore-times")
        require(rclone("cat", f"{remote}/{MANIFEST}", capture=True) == raw,
                f"Remote manifest could not be verified for {bundle.name}")
        write_marker("last-success", int(time.time()))
        write_marker("last-result", "success")
        completed = queue.parent / ".uploaded-backup"
        bundle.rename(completed)
        shutil.rmtree(completed)
        print(f"Backup uploaded: {remote}", flush=True)


def rotate(queue, root):
    days = int(os.environ.get("RETENTION_DAYS", "30"))
    require(days > 0, "RETENTION_DAYS must be positive")
    cutoff = time.time() - days * 86400
    for entry in listing(root, "--dirs-only"):
        name = entry["Name"]
        if not BACKUP_ID.fullmatch(name) or (queue / name).exists():
            continue
        created = datetime.strptime(name, "%Y-%m-%dT%H-%M-%SZ").replace(tzinfo=timezone.utc)
        if created.timestamp() >= cutoff:
            continue
        remote = f"{root}/{name}"
        sizes = remote_sizes(remote)
        if MANIFEST not in sizes:
            continue
        manifest = parse_manifest(rclone("cat", f"{remote}/{MANIFEST}", capture=True), name)
        for part in manifest["parts"]:
            part_name = part["name"]
            if part_name in sizes:
                rclone("deletefile", f"{remote}/{part_name}")
        rclone("deletefile", f"{remote}/{MANIFEST}")
        rclone("rmdir", remote)
        print(f"Expired backup removed: {remote}", flush=True)


def restore(root, backup_id, output):
    require(BACKUP_ID.fullmatch(backup_id), "Invalid backup ID")
    remote = f"{root}/{backup_id}"
    manifest = parse_manifest(rclone("cat", f"{remote}/{MANIFEST}", capture=True), backup_id)
    digest = hashlib.sha256()
    with tempfile.TemporaryDirectory(prefix=".restore-", dir=output.parent) as temp:
        archive = Path(temp) / "archive.dump"
        compressed = manifest["version"] == 2
        assembled = Path(temp) / "archive.zst" if compressed else archive
        parts = Path(temp) / "parts"
        parts.mkdir()
        copy_parts(remote, parts, [part["name"] for part in manifest["parts"]])
        with assembled.open("wb") as dump:
            for part in manifest["parts"]:
                data = (parts / part["name"]).read_bytes()
                require(len(data) == part["size"] and hashlib.sha256(data).hexdigest() == part["sha256"],
                        f"Downloaded part is corrupt: {part['name']}")
                dump.write(data)
        if compressed:
            with archive.open("wb") as dump:
                subprocess.run(["zstd", "-q", "-d", "-c", str(assembled)],
                               stdout=dump, check=True)
        with archive.open("rb") as dump:
            while data := dump.read(PART_SIZE):
                digest.update(data)
        require(digest.hexdigest() == manifest["sha256"], "Restored archive checksum differs")
        with archive.open("rb") as dump:
            subprocess.run(["docker", "compose", "exec", "-T", "db", "pg_restore", "--list"],
                           cwd=os.environ["APP_DIR"], stdin=dump, stdout=subprocess.DEVNULL,
                           check=True)
        os.link(archive, output)
    print(f"Backup verified and assembled: {output}", flush=True)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("capture", "upload", "record-result"):
        commands.add_parser(name)
    restore_args = commands.add_parser("restore")
    restore_args.add_argument("backup_id")
    restore_args.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.command == "record-result":
        result = os.environ.get("SERVICE_RESULT")
        if result and result != "success":
            write_marker("last-result", result)
        return
    if args.command != "capture":
        root = f"{os.environ['RCLONE_REMOTE']}:{os.environ['RCLONE_PATH'].strip('/')}/parts-v1"
        if args.command == "restore":
            restore(root, args.backup_id, args.output)
            return
    queue = Path(os.environ["BACKUP_DIR"]) / "parts-queue"
    queue.mkdir(parents=True, exist_ok=True)
    with (queue.parent / f".parts-{args.command}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.command == "capture":
            for leftover in queue.parent.glob(".capture-*"):
                if leftover.is_dir():
                    shutil.rmtree(leftover)
            capture(queue)
        else:
            completed = queue.parent / ".uploaded-backup"
            if completed.exists():
                shutil.rmtree(completed)
            rclone("mkdir", root)
            upload(queue, root)
            rotate(queue, root)


if __name__ == "__main__":
    main()
