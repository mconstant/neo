"""CycloneDX inventories for one measured artifact and its shipped components."""
import argparse
import hashlib
from io import BytesIO
import json
from pathlib import Path, PurePosixPath
import sys
import tarfile
import tempfile
import re
from urllib.parse import urlsplit


def _component(name, version, sha256, kind, source=None):
    for field in (name, version):
        if not isinstance(field, str) or not field or not field.isprintable():
            raise ValueError("component identity must be nonempty printable text")
    if not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise ValueError("component needs a SHA-256 digest")
    component = {"type": kind, "name": name, "version": version,
                 "hashes": [{"alg": "SHA-256", "content": sha256}]}
    if source is not None:
        url = urlsplit(source)
        if url.scheme != "https" or not url.hostname or url.username or url.password:
            raise ValueError("component source must be a public HTTPS reference")
        component["externalReferences"] = [{"type": "vcs", "url": source}]
    return component


def inventory(artifact, name, revision, components):
    """Build from exact bytes and the packager's measured, versioned component records."""
    subject = _component(name, revision, hashlib.sha256(artifact).hexdigest(), "file")
    entries = {}
    for record in components:
        component = _component(record["name"], record["version"], record["sha256"],
                               "library", record.get("source"))
        if component["name"] in entries:
            raise ValueError("ambiguous component identity: " + component["name"])
        entries[component["name"]] = component
    return {"bomFormat": "CycloneDX", "specVersion": "1.6", "version": 1,
            "metadata": {"component": subject}, "components": [entries[k] for k in sorted(entries)]}


def verify_inventory(artifact, bom):
    """Verify the subject only. A packager must independently measure its component set."""
    expected = [{"alg": "SHA-256", "content": hashlib.sha256(artifact).hexdigest()}]
    if bom["metadata"]["component"]["hashes"] != expected:
        raise ValueError("SBOM subject digest mismatch")


def _direction(old, new):
    if old is None:
        return "added"
    if new is None:
        return "removed"
    versions = [c["version"] for c in (old, new)]
    # A Git pin or ecosystem-specific prerelease has no portable version ordering.
    if all(re.fullmatch(r"v?\d+(?:\.\d+){1,3}", v) for v in versions):
        a, b = [tuple(int(n) for n in v.removeprefix("v").split(".")) for v in versions]
        width = max(len(a), len(b))
        a += (0,) * (width - len(a))
        b += (0,) * (width - len(b))
        if a < b:
            return "upgraded"
        if a > b:
            return "downgraded"
    return "changed"


def comparison(previous_bom_or_None, current_bom):
    """Return a complete stable component delta with a bounded human-readable summary."""
    baseline = previous_bom_or_None is None
    old = {} if baseline else {c["name"]: c for c in previous_bom_or_None["components"]}
    new = {c["name"]: c for c in current_bom["components"]}
    changes = []
    lines = []
    for name in sorted(old.keys() | new.keys()):
        before, after = old.get(name), new.get(name)
        if before == after:
            continue
        change = _direction(before, after)
        changes.append({"name": name, "change": change, "before": before, "after": after})
        if len(lines) < 8:
            versions = " → ".join(c["version"] for c in (before, after) if c)
            lines.append(f"{change} {name} ({versions})")
    prefix = "Initial inventory. " if baseline else ""
    if not changes:
        detail = "No bundled components." if baseline else "No component changes."
    else:
        detail = ", ".join(lines) + "."
        if len(changes) > len(lines):
            detail += f" See the full delta for {len(changes) - len(lines)} additional changes."
    return {"baseline": baseline, "changes": changes, "summary": prefix + detail}


def archive_inventory(path, revision, manifest, name):
    """Read a regular-file Git tar without extracting files or executing package code."""
    with path.open("rb") as stream:
        data = stream.read(64 * 1024 * 1024 + 1)
    if len(data) > 64 * 1024 * 1024:
        raise ValueError("source archive exceeds the 64 MiB adapter limit")
    files = {}
    with tarfile.open(fileobj=BytesIO(data), mode="r:") as archive:
        if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", revision) or archive.pax_headers.get("comment") != revision:
            raise ValueError("expected a Git archive from the named full commit")
        for member in archive:
            if member.isdir():
                continue
            member_path = PurePosixPath(member.name)
            if (not member.isreg() or member.issparse() or member_path.is_absolute()
                    or ".." in member_path.parts or member.name != str(member_path)
                    or member.name in files or len(files) >= 10000):
                raise ValueError("expected unique relative regular files in the Git archive")
            with archive.extractfile(member) as stream:
                files[member.name] = hashlib.sha256(stream.read()).hexdigest()
    declared = json.loads(manifest.read_text())
    if not isinstance(declared, list):
        raise ValueError("component map must be an array")
    measured = []
    for record in declared:
        if record["path"] not in files or files[record["path"]] != record["sha256"]:
            raise ValueError(f"locked component missing or digest differs: {record['name']}")
        measured.append(record)
    bom = inventory(data, name, revision, measured)
    bom["metadata"]["component"]["components"] = [
        {"type": "file", "name": key, "hashes": [{"alg": "SHA-256", "content": files[key]}]}
        for key in sorted(files)]
    return bom


def receipt_files(previous, current):
    delta = comparison(previous, current)
    files = {"current.cdx.json": current, "delta.json": delta}
    links = ["[Current SBOM](current.cdx.json)", "[Full component delta](delta.json)"]
    if previous:
        files["previous.cdx.json"] = previous
        links.insert(0, "[Previous SBOM](previous.cdx.json)")
    result = {name: (json.dumps(document, sort_keys=True, indent=2) + "\n").encode()
              for name, document in files.items()}
    sha = current["metadata"]["component"]["hashes"][0]["content"]
    result["changelog.md"] = (f"## Software bill of materials\n\n{delta['summary']}\n\n"
                              f"Artifact SHA-256 `{sha}`. {' · '.join(links)}\n").encode()
    return result


def verify_files(folder, files):
    actual = {p.name for p in folder.iterdir()}
    if set(files) != actual:
        raise ValueError("release inventory artifact set differs from the preview")
    for name, content in files.items():
        if (folder / name).read_bytes() != content:
            raise ValueError(f"release inventory evidence differs: {name}")


def main():
    parser = argparse.ArgumentParser(description="Generate or verify evidence for immutable regular-file Git archives.")
    parser.add_argument("command", choices=["preview", "verify"])
    parser.add_argument("--name", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--current", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--components", type=Path, required=True)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--previous-revision")
    parser.add_argument("--previous-components", type=Path)
    args = parser.parse_args()
    older = (args.previous, args.previous_revision, args.previous_components)
    if any(older) and not all(older):
        parser.error("previous archive, revision and component map must be supplied together")
    current = archive_inventory(args.current, args.revision, args.components, args.name)
    previous = archive_inventory(*older, args.name) if args.previous else None
    files = receipt_files(previous, current)
    if args.command == "preview" and not args.out.exists():
        with tempfile.TemporaryDirectory(dir=args.out.parent) as tmp:
            staged = Path(tmp) / "release-inventory"
            staged.mkdir()
            for name, data in files.items():
                (staged / name).write_bytes(data)
            try:
                staged.rename(args.out)
            except OSError:
                if not args.out.is_dir():
                    raise
    verify_files(args.out, files)
    print((args.out / "changelog.md").read_text(), end="")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, tarfile.TarError) as exc:
        sys.exit(f"SBOM gate blocked: {exc}")
