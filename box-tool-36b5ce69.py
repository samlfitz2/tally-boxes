#!/usr/bin/env python3
"""Validate and prepare Game Box releases locally. No command publishes anything."""
import argparse
import base64
import hashlib
import io
import json
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from jsonschema import validate
from PIL import Image

ROOT = Path(__file__).resolve().parent
ART = {
    "thumbnail.jpg": (256, 192), "cover.jpg": (1000, 750), "hero.jpg": (1440, 720),
    "tabletop-portrait.jpg": (1024, 1536), "tabletop-landscape.jpg": (1920, 1080),
}

def check(condition, message):
    if not condition:
        raise ValueError(message)

def unique(pairs):
    value = dict(pairs)
    check(len(value) == len(pairs), "Duplicate JSON key.")
    return value

def decode(raw):
    return json.loads(raw, object_pairs_hook=unique)

def read(path, cap=8_000_000):
    with path.open("rb") as handle:
        raw = handle.read(cap + 1)
    check(len(raw) <= cap, f"File exceeds its size limit: {path.name}")
    return raw

def schema(kind, value):
    validate(value, decode((ROOT / "schemas" / f"{kind}.schema.json").read_bytes()))

def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf8")

def sha(raw):
    return hashlib.sha256(raw).hexdigest()

def package_name(pin):
    identity = pin["identity"]
    return ".".join([identity["packageID"], str(pin["version"]), identity["editionID"], identity["canonicalID"]]) + ".json"

def review_catalog(payload):
    schema("catalog", payload)
    seen = set()
    for item in payload["releases"]:
        identity = item["pin"]["identity"]
        edition = (identity["canonicalID"], identity["editionID"])
        check(edition not in seen and edition[0] != "sea-salt-and-paper", "Duplicate or reserved edition.")
        seen.add(edition)
        check(item["minPlayers"] <= item["maxPlayers"], "Invalid player range.")
        if url := item.get("sourceURL"):
            parsed = urlsplit(url)
            check(parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password and not parsed.query,
                  "Invalid HTTPS publisher link.")

def review_archive(raw, item):
    check(len(raw) <= 8_000_000 and len(raw) == item["archiveBytes"] and sha(raw) == item["archiveSHA256"],
          "Archive size or SHA-256 mismatch.")
    box = decode(raw)
    schema("archive", box)
    check(box["pin"] == item["pin"], "Archive identity does not match listing.")
    definition = box["definition"]
    required = set(item["required"])
    mode = {"winnerOnly": "winner-only", "cumulativeLow": "cumulative-low", "cumulativeHigh": "cumulative-high"}
    check(required == ({mode[definition["scoring"]]} | ({"completed-no-winner"} if definition["allowNoWinner"] else set())), "Unsupported or inconsistent scoring.")
    check(item.get("minimumAppMinor", 6) <= 6 and item.get("minimumEngine", 1) == 1, "Unsupported app or engine version.")
    check(definition["scoring"] != "winnerOnly" or "fixedRounds" not in definition, "Winner-only has no rounds.")
    sections = definition["rules"]
    check(not sections or item.get("sourceURL"), "Native rules require a publisher source.")
    check(len({s["id"] for s in sections}) == len(sections), "Duplicate section ID.")
    for section in sections:
        check(section["heading"] in definition["sourceSections"], "Missing source section.")
        check(("rows" in section) == ("columns" in section), "Incomplete rule table.")
        check(all(row and len(row) == len(section["columns"]) for row in section.get("rows", [])), "Invalid table layout.")
    names = set()
    for file in box["files"]:
        name = file["name"]
        check(name not in names, "Duplicate artwork entry.")
        names.add(name)
        check(item["supportClass"] == "basic" or file.get("provenance"), "Missing artwork provenance.")
        data = base64.b64decode(file["data"], validate=True)
        check(len(data) <= 1_250_000 and sha(data) == file["sha256"], "Invalid artwork size or SHA-256.")
        with Image.open(io.BytesIO(data)) as image:
            check(image.format == "JPEG" and image.size == ART[name], f"Invalid artwork format or pixel size: {name}")
            image.verify()
    check(item["supportClass"] == "basic" or names == set(ART), "Missing curated artwork roles.")

def pack(stage, listing, out):
    check(set(path.name for path in stage.iterdir()) <= {"definition.json", "provenance.json", *ART}, "Unexpected staging file.")
    check(all(path.is_file() and not path.is_symlink() for path in stage.iterdir()), "Staging requires regular files.")
    item = decode(read(listing))
    definition = decode(read(stage / "definition.json"))
    provenance_path = stage / "provenance.json"
    provenance = decode(read(provenance_path, 16_000)) if provenance_path.exists() else {}
    check(isinstance(provenance, dict) and set(provenance) <= set(ART), "Invalid artwork provenance inventory.")
    files = []
    for name in sorted(ART):
        if (stage / name).exists():
            data = read(stage / name, 1_250_000)
            file = {"name": name, "sha256": sha(data), "data": base64.b64encode(data).decode()}
            if name in provenance:
                file["provenance"] = provenance[name]
            files.append(file)
    check(set(provenance) <= {f["name"] for f in files}, "Provenance refers to missing artwork.")
    raw = canonical({"schema": 1, "pin": item["pin"], "definition": definition, "files": files})
    item.update(archiveBytes=len(raw), archiveSHA256=sha(raw))
    review_catalog({"schema": 1, "revision": 1, "releases": [item]})
    review_archive(raw, item)
    out.mkdir(parents=True, exist_ok=True)
    path = out / package_name(item["pin"])
    check(not path.exists() or read(path) == raw, "Immutable archive already exists with different bytes.")
    path.write_bytes(raw)
    (out / "listing.json").write_bytes(canonical(item))

def sign(payload_path, packages, approvals_path, key, out):
    payload = decode(read(payload_path, 256_000))
    review_catalog(payload)
    approvals = decode(read(approvals_path, 256_000))
    for item in payload["releases"]:
        filename = package_name(item["pin"])
        approved = approvals.get(filename, {})
        check(approved.get("founderApproved") is True and approved.get("rightsCleared") is True and
              approved.get("archiveSHA256") == item["archiveSHA256"] and approved.get("approvalReference"),
              f"Explicit founder and rights approval tied to the archive hash is required: {filename}")
        path = packages / filename
        check(path.is_file() and not path.is_symlink(), "Archives must be regular files.")
        review_archive(read(path), item)
    raw = canonical(payload)
    with tempfile.TemporaryDirectory() as work:
        temporary = Path(work) / "payload.json"
        temporary.write_bytes(raw)
        result = subprocess.run(["openssl", "pkeyutl", "-sign", "-rawin", "-inkey", str(key), "-in", str(temporary)], capture_output=True)
        check(result.returncode == 0, "Catalog signing failed.")
        signature = result.stdout
    check(len(signature) == 64, "Sign with an Ed25519 private key.")
    envelope = canonical({"payload": base64.b64encode(raw).decode(), "signature": base64.b64encode(signature).decode()})
    check(len(envelope) <= 256_000, "Signed catalog exceeds its limit.")
    with out.open("xb") as handle:
        handle.write(envelope)

def verify(path, public_key):
    envelope = decode(read(path, 256_000))
    check(isinstance(envelope, dict) and set(envelope) == {"payload", "signature"}, "Invalid catalog envelope.")
    raw = base64.b64decode(envelope["payload"], validate=True)
    signature = base64.b64decode(envelope["signature"], validate=True)
    key = base64.b64decode(read(public_key, 128).strip(), validate=True)
    check(len(key) == 32 and len(signature) == 64, "Invalid Ed25519 key or signature length.")
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        (work / "public.der").write_bytes(bytes.fromhex("302a300506032b6570032100") + key)
        (work / "payload").write_bytes(raw)
        (work / "signature").write_bytes(signature)
        result = subprocess.run(["openssl", "pkeyutl", "-verify", "-pubin", "-keyform", "DER",
                                 "-inkey", str(work / "public.der"), "-rawin", "-in", str(work / "payload"),
                                 "-sigfile", str(work / "signature")], capture_output=True)
        check(result.returncode == 0, "Catalog signature verification failed.")
    payload = decode(raw)
    review_catalog(payload)
    return payload

def prepare_publication(candidate, public_key, staging, destination):
    incoming = verify(candidate, public_key)
    current = destination / "catalog.json"
    packages = destination / "packages"
    if current.exists():
        previous = verify(current, public_key)
        check(incoming["revision"] > previous["revision"], "Catalog revision must increase.")
        editions = {(item["pin"]["identity"]["canonicalID"], item["pin"]["identity"]["editionID"]): item
                    for item in incoming["releases"]}
        for old in previous["releases"]:
            identity = old["pin"]["identity"]
            new = editions.get((identity["canonicalID"], identity["editionID"]))
            check(new is not None and new["pin"]["identity"] == identity and new["pin"]["version"] >= old["pin"]["version"],
                  "Keep previous editions and do not downgrade package versions.")
            if old["pin"] == new["pin"]:
                check(old["archiveSHA256"] == new["archiveSHA256"], "An existing release cannot change its archive.")
    expected = {package_name(item["pin"]): item for item in incoming["releases"]}
    check({path.name for path in staging.iterdir()} == set(expected), "Staging archive inventory does not match the catalog.")
    check(not packages.is_symlink() and not current.is_symlink(), "Publication paths must not be symlinks.")
    for name, item in expected.items():
        source = staging / name
        target = packages / name
        check(source.is_file() and not source.is_symlink() and not target.is_symlink(), "Archives must be regular files.")
        data = read(source)
        review_archive(data, item)
        check(not target.exists() or read(target) == data, "Existing archive has different bytes.")
    packages.mkdir(exist_ok=True)
    for name in expected:
        (staging / name).replace(packages / name)
    current.write_bytes(read(candidate, 256_000))

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for action, args in {
        "pack": ["stage", "listing", "out"],
        "validate": ["archive", "listing"],
        "sign": ["payload", "packages", "approvals", "key", "out"],
        "verify": ["catalog", "public_key"],
        "prepare-publication": ["catalog", "public_key", "staging", "destination"],
    }.items():
        command = sub.add_parser(action)
        for arg in args:
            command.add_argument(arg, type=Path)
    args = parser.parse_args()
    if args.action == "pack":
        pack(args.stage, args.listing, args.out)
    elif args.action == "validate":
        item = decode(read(args.listing))
        review_catalog({"schema": 1, "revision": 1, "releases": [item]})
        review_archive(read(args.archive), item)
    elif args.action == "sign":
        sign(args.payload, args.packages, args.approvals, args.key, args.out)
    elif args.action == "verify":
        verify(args.catalog, args.public_key)
    else:
        prepare_publication(args.catalog, args.public_key, args.staging, args.destination)
    print("Game Box checks passed.")

if __name__ == "__main__":
    main()
