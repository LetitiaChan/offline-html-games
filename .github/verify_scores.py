"""Shared validation used by local publication and GitHub Pages (standard library)."""
import json
import math
import re
from datetime import datetime
from hashlib import sha256
from pathlib import Path

MAXIMA = dict(visual=30, gameplay=25, audio=15, craft=20, creativity=10)
POLICY = dict(model="gemini-4-neon", effort="xhigh", rubricVersion="3.1", blindReview=True,
              rubric="0db1e930b9f00667a1c7e189fca3068b4f4fb47962f443d98348eeb185b1d24e",
              anchors="62ac5c94571f2089435ac1677b25d2124b8164a9061b57de181bebe808e69d81")
POLICY_V32 = dict(model="gemini-4-neon", effort="xhigh", rubricVersion="3.2", blindReview=True,
                  rubric="b1f804476873b4320ee2d24efa7dab5cd381d4d0d70bfb0c0a1e7a807e41b49d",
                  anchors="5eb86fd008fcf38d6055b3e2010150fd39522288eaf0318767f327572d554161",
                  contract="d4280c5482716957f1507e84846a2faa8df6b74aafe68f7e6c7071ba06165ff3")
LIMITS_V32 = dict(none=100, minor=100, noticeable=89, serious=79, critical=59)
UUID_RE = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
HEX64_RE = re.compile(r"[a-f0-9]{64}")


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
    version = scale.get("rubricVersion", "3.1")
    if version not in ("3.1", "3.2"):
        raise ValueError("不支持的量表版本")
    active_policy = POLICY_V32 if version == "3.2" else POLICY
    if scale["max"] != 100 or {k: v["max"] for k, v in scale["dimensions"].items()} != MAXIMA:
        raise ValueError("量表与评审规则不符")
    if data.get("rankings") is not None:
        raise ValueError("当前展厅已停用同类盲比排位")
    names = {p.name for p in root.glob("*.html") if p.name != "index.html"}
    seen, sessions = set(), set()
    for e in data["scores"]:
        f, m, b = e["file"], e["reviewer"], e["breakdown"]
        if f not in names or f in seen or m["session"] in sessions:
            raise ValueError("重复或未知作品 / 会话 " + f)
        if any(m.get(k) != v for k, v in active_policy.items()) or m.get("blindReview") is not True:
            raise ValueError("评委不符 " + f)
        if m.get("repeat"):
            raise ValueError("复测会话不可作为正式分 " + f)
        art = fingerprint(root / f)
        if m["artifact"] != art:
            raise ValueError("作品已变化，请先移入待复评 " + f)
        if not UUID_RE.fullmatch(m["session"]):
            raise ValueError("无效会话 " + f)
        if not HEX64_RE.fullmatch(m["evidence"]) or not datetime.fromisoformat(m["reviewedAt"]).tzinfo:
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
        if version == "3.2":
            adj = m.get("adjustment")
            if not isinstance(adj, dict):
                raise ValueError("缺少封顶调整信息 " + f)
            sev = adj.get("severity")
            if sev not in LIMITS_V32 or adj.get("limit") != LIMITS_V32[sev]:
                raise ValueError("无效严重度封顶 " + f)
            if scaled_int(adj.get("rawTotal"), 10) != expected_tenths:
                raise ValueError("封顶前原始总分不符 " + f)
            affected = adj.get("affected")
            if not isinstance(affected, list) or (LIMITS_V32[sev] < 100 and not affected) or (
                    LIMITS_V32[sev] == 100 and affected):
                raise ValueError("无效受影响子项清单 " + f)
            expected_final_tenths = min(expected_tenths, LIMITS_V32[sev] * 10)
        else:
            expected_final_tenths = expected_tenths
        if actual_tenths is None or actual_tenths != expected_final_tenths or not e["note"].strip():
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
