"""Check the registered record of this repository, offline, in a few seconds, with the Python standard library and git.

    python3 scripts/verify_record.py

It checks that the committed files, the signed tags, and the OpenTimestamps proofs agree with each other:

1. each record note in docs/ names the tag object and the commit that this clone has;
2. each of those tags, and protocol-v2 and final-eval-2026-10-20, is in the history of HEAD, and all signatures are
   made by one SSH key;
3. each OpenTimestamps proof belongs to the committed file and has a Bitcoin attestation;
4. the sealed bundle and the identity salt have the hashes that the lock note committed to before the evaluation;
5. the proposed rule has the hashes in the freeze note, at the freeze tag and at HEAD;
6. the locked inputs have the hashes in experiments/locked.yaml.

It does not check the Bitcoin block headers (it prints the Merkle roots, so you can compare them with a block explorer),
who owns the SSH key (it prints the fingerprint), or the results: scripts/reproduce.py and
docs/revision/deviation/reproduce_deviation.py do that from the release files. Exit 0 means every check passed.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.ots_proof import ProofError, parse  # noqa: E402
from sim.sealed import bundle_hash, stray_files  # noqa: E402

NOTES = ("lock-2026-10-17", "lock-2026-10-17-amendment-1", "lock-2026-10-17-amendment-2", "lock-2026-10-17-amendment-3",
         "lock-2026-10-17-amendment-4", "freeze-2026-10-18")
OTHER_TAGS = ("final-eval-2026-10-20", "protocol-v2")
STAMPED = tuple(f"docs/{n}.txt" for n in NOTES) + ("experiments/protocol-v2.yaml", "experiments/v2/replication-manifest.json")
FROZEN_RULE = {"proposed.py": "sim/mechanisms/proposed.py", "proposed.yaml": "experiments/proposed.yaml",
               "proposed_describe.yaml": "experiments/proposed_describe.yaml"}
LOCKED_INPUTS = {"experiments/calibration.json": "sha256", "experiments/calibration_T100.json": "sha256",
                 "experiments/coverage_report.json": "coverage_report_sha256", "experiments/tuned/tuned_B1.json": "B1",
                 "experiments/tuned/tuned_B2.json": "B2", "experiments/tuned/tuned_B3.json": "B3"}       # file -> its key in locked.yaml


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fields(text: str) -> dict:
    """The `name: value` lines of a record note."""
    return dict(m.groups() for m in re.finditer(r"^([^:\n]+): (.+)$", text, re.M))


class Record:
    def __init__(self, root: Path):
        self.root = Path(root); self.passed: list[str] = []; self.failed: list[str] = []; self.info: list[str] = []
        self.keys: set[bytes] = set(); self.unverified: list[str] = []

    def check(self, ok: bool, what: str) -> bool:
        (self.passed if ok else self.failed).append(what)
        return ok

    def read(self, rel: str) -> bytes | None:
        p = self.root / rel
        if p.is_file():
            return p.read_bytes()
        self.check(False, f"{rel} exists")
        return None

    def git(self, *args: str) -> bytes | None:
        r = subprocess.run(["git", *args], cwd=self.root, capture_output=True)
        return r.stdout if r.returncode == 0 else None

    def tag(self, name: str) -> tuple[str, str] | None:
        """(tag object, commit), after the history and signature checks."""
        obj, commit = (self.git("rev-parse", "-q", "--verify", f"refs/tags/{name}{s}") for s in ("", "^{commit}"))
        if obj is None or commit is None:
            self.check(False, f"tag {name} is in this clone (run: git fetch --unshallow --tags)")
            return None
        obj, commit = obj.decode().strip(), commit.decode().strip()
        self.check(self.git("merge-base", "--is-ancestor", commit, "HEAD") is not None, f"tag {name} is in the history of HEAD")
        self.signature(name, self.git("cat-file", "tag", obj))
        return obj, commit

    def signature(self, name: str, raw: bytes | None) -> None:
        start = (raw or b"").find(b"-----BEGIN SSH SIGNATURE-----")
        if not self.check(start >= 0, f"tag {name} has an SSH signature"):
            return
        blob = base64.b64decode(b"".join(raw[start:].splitlines()[1:-1]))      # SSHSIG: magic, uint32 version, string key, ...
        n = int.from_bytes(blob[10:14], "big"); key = blob[14:14 + n]; self.keys.add(key)
        if shutil.which("ssh-keygen") is None:
            self.unverified.append(name)
            return
        with tempfile.TemporaryDirectory() as d:
            kind = key[4:4 + int.from_bytes(key[:4], "big")].decode()
            (Path(d) / "sig").write_bytes(raw[start:]); (Path(d) / "keys").write_text(f"author {kind} {base64.b64encode(key).decode()}\n")
            r = subprocess.run(["ssh-keygen", "-Y", "verify", "-f", f"{d}/keys", "-I", "author", "-n", "git", "-s", f"{d}/sig"],
                               input=raw[:start], capture_output=True)
        self.check(r.returncode == 0, f"tag {name}: the signature matches the tag content")

    def run(self) -> bool:
        notes = {}
        for name in NOTES:
            raw, tag = self.read(f"docs/{name}.txt"), self.tag(name)
            notes[name] = fields(raw.decode()) if raw else {}
            if raw and tag:
                self.check((notes[name].get("tag object"), notes[name].get("commit")) == tag, f"docs/{name}.txt names the tag object and commit of {name}")
        for name in OTHER_TAGS:
            self.tag(name)
        if self.keys:
            self.check(len(self.keys) == 1, "one SSH key signed all tags")
            for k in self.keys:
                self.info.append("signing key SHA256:" + base64.b64encode(hashlib.sha256(k).digest()).decode().rstrip("=") + "  (compare: https://api.github.com/users/demirelo/ssh_signing_keys)")
        if self.unverified:
            self.info.append(f"ssh-keygen not found: {len(self.unverified)} tag signatures were read but not verified")

        for rel in STAMPED:
            data, proof = self.read(rel), self.read(rel + ".ots")
            if data is None or proof is None:
                continue
            try:
                doc = parse(proof)
            except ProofError as err:
                self.check(False, f"{rel}.ots is a valid proof ({err})")
                continue
            if self.check(doc["digest"] == sha256(data), f"{rel}.ots is for the committed {rel}") and \
                    self.check(bool(doc["attestations"]), f"{rel}.ots has a Bitcoin attestation"):
                height, root = doc["attestations"][0]
                self.info.append(f"{rel}: Bitcoin block {height}, Merkle root {root}")

        lock = notes["lock-2026-10-17"]
        self.check(bundle_hash(self.root / "sealed") == lock.get("sealed_bundle_sha256"), "sealed/ has the hash in the lock note")
        self.check(not stray_files(self.root / "sealed"), "sealed/ has no extra files")
        salt = self.read("sealed/identity_salt.hex")
        if salt is not None:
            self.check(lock.get("identity_salt_sha256") in (sha256(salt), sha256(salt.strip()), _hex_sha(salt)), "the identity salt has the hash in the lock note")

        for short, rel in FROZEN_RULE.items():
            want, now = notes["freeze-2026-10-18"].get(f"{short} sha256"), self.read(rel)
            then = self.git("show", f"refs/tags/freeze-2026-10-18:{rel}")
            self.check(then is not None and sha256(then) == want, f"{rel} at the freeze tag has the hash in the freeze note")
            self.check(now is not None and sha256(now) == want, f"{rel} at HEAD has the hash in the freeze note")

        locked = (self.read("experiments/locked.yaml") or b"").decode()
        for rel, key in LOCKED_INPUTS.items():
            data = self.read(rel)
            if data is not None:
                self.check(re.search(rf"\b{key}: {sha256(data)}\b", locked) is not None, f"{rel} has the hash in locked.yaml")
        return not self.failed


def _hex_sha(text: bytes) -> str | None:
    try:
        return sha256(bytes.fromhex(text.decode().strip()))
    except ValueError:
        return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Check the tags, timestamps and committed hashes of the registered record (offline).")
    ap.add_argument("--repo", default=str(ROOT)); ap.add_argument("-v", "--verbose", action="store_true", help="also print each passed check")
    a = ap.parse_args(argv); rec = Record(Path(a.repo)); ok = rec.run()
    if a.verbose:
        print("\n".join(f"ok      {x}" for x in rec.passed))
    print("\n".join([f"FAILED  {x}" for x in rec.failed] + [f"info    {x}" for x in rec.info]))
    print(f"{'ok' if ok else 'FAILED'}: {len(rec.passed)} of {len(rec.passed) + len(rec.failed)} checks passed")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
