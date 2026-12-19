import json

from cell.security.audit import AuditLog, verify


def test_chain_verifies_and_survives_reopen(tmp_path):
    p = tmp_path / "a.jsonl"
    log = AuditLog(p)
    for i in range(5):
        log.write("write", value=i)
    log2 = AuditLog(p)  # continues the chain
    log2.write("deny", reason="x")
    assert verify(p) == (True, 6, None)


def test_edit_is_detected(tmp_path):
    p = tmp_path / "a.jsonl"
    log = AuditLog(p)
    for i in range(4):
        log.write("write", value=i)
    lines = p.read_text().splitlines()
    rec = json.loads(lines[2])
    rec["value"] = 99
    lines[2] = json.dumps(rec, sort_keys=True)
    p.write_text("\n".join(lines) + "\n")
    assert verify(p) == (False, 2, 3)


def test_deleted_line_is_detected(tmp_path):
    p = tmp_path / "a.jsonl"
    log = AuditLog(p)
    for i in range(4):
        log.write("write", value=i)
    lines = p.read_text().splitlines()
    del lines[1]
    p.write_text("\n".join(lines) + "\n")
    ok, n, bad = verify(p)
    assert not ok and bad == 2
