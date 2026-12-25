import shutil
from pathlib import Path

import pytest

from scripts.ots_proof import MAGIC
from scripts.verify_record import FROZEN_RULE, LOCKED_INPUTS, ROOT, STAMPED, Record, main
from sim.sealed import BUNDLE_FILES

FILES = (*STAMPED, *(f + ".ots" for f in STAMPED), *FROZEN_RULE.values(), *LOCKED_INPUTS, "experiments/locked.yaml", *(f"sealed/{f}" for f in BUNDLE_FILES))


@pytest.fixture
def copy(tmp_path):
    """The checked files in a new folder that uses this clone's git data (read only)."""
    for rel in FILES:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True); shutil.copy(ROOT / rel, tmp_path / rel)
    git = ROOT / ".git"
    (tmp_path / ".git").write_text(git.read_text() if git.is_file() else f"gitdir: {git}\n")
    return tmp_path


def test_the_committed_record_passes(capsys):
    assert main([]) == 0
    out = capsys.readouterr().out
    assert "FAILED" not in out and out.count("Bitcoin block") == len(STAMPED)


def test_the_copy_passes(copy):
    rec = Record(copy)
    assert rec.run(), rec.failed


@pytest.mark.parametrize("rel", [f for f in FILES if f != "experiments/locked.yaml"])
def test_a_changed_file_is_refused(copy, rel):
    p = copy / rel; raw = bytearray(p.read_bytes()); at = len(MAGIC) + 2 if rel.endswith(".ots") else len(raw) // 2      # in a proof: the file digest
    raw[at] ^= 1; p.write_bytes(raw)
    assert not Record(copy).run()


def test_a_change_inside_a_proof_changes_the_printed_merkle_root(copy):
    """Offline, only the printed root shows such a change; the reader compares it with the block."""
    p = copy / "docs/freeze-2026-10-18.txt.ots"; raw = bytearray(p.read_bytes()); raw[len(MAGIC) + 40] ^= 1
    p.write_bytes(raw); rec = Record(copy); rec.run()
    good = Record(ROOT); good.run()
    line = lambda r: next((x for x in r.info if x.startswith("docs/freeze")), None)
    assert line(rec) != line(good)


def test_a_missing_and_an_extra_sealed_file_are_refused(copy):
    (copy / "sealed/extra.txt").write_text("x")
    rec = Record(copy); assert not rec.run() and rec.failed == ["sealed/ has no extra files"]
    (copy / "sealed/extra.txt").unlink(); (copy / "docs/lock-2026-10-17.txt.ots").unlink()
    rec = Record(copy); assert not rec.run() and "docs/lock-2026-10-17.txt.ots exists" in rec.failed


def test_a_forged_tag_signature_is_refused():
    if shutil.which("ssh-keygen") is None:
        pytest.skip("needs ssh-keygen")
    rec = Record(ROOT); raw = rec.git("cat-file", "tag", "protocol-v2")
    rec.signature("good", raw); assert not rec.failed
    rec.signature("bad", raw.replace(b"Protocol v2", b"Protocol v3")); assert rec.failed == ["tag bad: the signature matches the tag content"]
