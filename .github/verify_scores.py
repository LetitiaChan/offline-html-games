"""Shared validation used by local publication and GitHub Pages (standard library)."""
import json
import math
import re
from hashlib import sha256
from pathlib import Path
from datetime import datetime

MAXIMA = dict(visual=30, gameplay=25, audio=15, craft=20, creativity=10)
POLICY = dict(model="gemini-4-neon", effort="xhigh", rubricVersion="3.1", blindReview=True,
              rubric="0db1e930b9f00667a1c7e189fca3068b4f4fb47962f443d98348eeb185b1d24e",
              anchors="62ac5c94571f2089435ac1677b25d2124b8164a9061b57de181bebe808e69d81")


def scaled_int(value, factor):
    if type(value) not in (int, float) or not math.isfinite(value):
        return None
    n = round(value * factor)
    return n if abs(value * factor - n) < 1e-6 else None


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
        if set(b) != set(MAXIMA):
            raise ValueError("无效维度 " + f)
        units = {}
        for k, n in MAXIMA.items():
            u = scaled_int(b[k], 100)
            if u is None or not 0 <= u <= n * 100:
                raise ValueError("无效维度 " + f)
            units[k] = u
        expected_tenths = (sum(units.values()) + 5) // 10
        actual_tenths = scaled_int(e["total"], 10)
        if actual_tenths is None or actual_tenths != expected_tenths or not e["note"].strip():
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
    import sys
    root = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent
    validate(root, json.loads((root / "scores.json").read_text(encoding="utf8")),
             json.loads((root / ".github/review-receipts.json").read_text(encoding="utf8")))
