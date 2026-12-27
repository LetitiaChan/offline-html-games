"""Shared validation used by local publication and GitHub Pages (standard library)."""
import json
import re
from hashlib import sha256
from pathlib import Path
from datetime import datetime

MAXIMA = dict(visual=30, gameplay=25, audio=15, craft=20, creativity=10)
POLICY = dict(model="gpt-6.3-astra", effort="max", rubricVersion="2.0", blindReview=True,
              rubric="2806b501b4df260ef84ee3653392c1e9ff3698f599553bd6d55795d2c3f96687",
              anchors="2f112952fdb35f0936c6dc23bad0aea5d9f8d7ea0603fe355d7b1433d8c3f54c")


def fingerprint(path):
    return sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def receipt(entry):
    return sha256(json.dumps(entry, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def validate(root, data, receipts):
    scale = data["scale"]
    if scale["max"] != 100 or {k: v["max"] for k, v in scale["dimensions"].items()} != MAXIMA:
        raise ValueError("量表与评审规则不符")
    names = {p.name for p in root.glob("*.html") if p.name != "index.html"}
    seen, sessions = set(), set()
    for e in data["scores"]:
        f, m, b = e["file"], e["reviewer"], e["breakdown"]
        if f not in names or f in seen or m["session"] in sessions:
            raise ValueError("重复或未知作品 / 会话 " + f)
        if any(m[k] != v for k, v in POLICY.items()) or m["blindReview"] is not True:
            raise ValueError("评委不符 " + f)
        if m["artifact"] != fingerprint(root / f):
            raise ValueError("作品已变化，请先移入待复评 " + f)
        if not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", m["session"]):
            raise ValueError("无效会话 " + f)
        if not re.fullmatch(r"[a-f0-9]{64}", m["evidence"]) or not datetime.fromisoformat(m["reviewedAt"]).tzinfo:
            raise ValueError("无效会话 " + f)
        if set(b) != set(MAXIMA) or any(type(b[k]) != int or not 0 <= b[k] <= n for k, n in MAXIMA.items()):
            raise ValueError("无效维度 " + f)
        if type(e["total"]) != int or sum(b.values()) != e["total"] or not e["note"].strip():
            raise ValueError("无效总分或评语 " + f)
        if receipts.get(m["session"]) != receipt(e):
            raise ValueError("与评审记录不符 " + f)
        seen.add(f)
        sessions.add(m["session"])
    if sessions != set(receipts) or set(data["pending"]) != names - seen:
        raise ValueError("评分清单和实际作品不一致")
    if not set(data["pending"].values()) <= {"待评分", "待复评"}:
        raise ValueError("待评状态不合法")


if __name__ == "__main__":
    validate(Path("."), json.loads(Path("scores.json").read_text(encoding="utf8")),
             json.loads(Path(".github/review-receipts.json").read_text(encoding="utf8")))
