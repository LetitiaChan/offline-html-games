"""Shared validation used by local publication and GitHub Pages (standard library)."""
import json
import math
import re
from datetime import datetime
from hashlib import sha256
from pathlib import Path

MAXIMA = dict(visual=30, gameplay=25, audio=15, craft=20, creativity=10)
MAXIMA_V32 = dict(visual=30, gameplay=30, audio=15, craft=15, creativity=10)
POLICY = dict(model="gemini-4-neon", effort="xhigh", rubricVersion="3.1", blindReview=True,
              rubric="0db1e930b9f00667a1c7e189fca3068b4f4fb47962f443d98348eeb185b1d24e",
              anchors="62ac5c94571f2089435ac1677b25d2124b8164a9061b57de181bebe808e69d81")
POLICY_V32 = dict(model="gemini-4-neon", effort="xhigh", rubricVersion="3.2", blindReview=True,
                  rubric="f19edb3bfdbbb3b7e4eb60b0a56ab0545c70c4ac1ca086fadebe4b0087db6fde",
                  anchors="d787389e91018893e02223bf4ab2815bcdc682c87d3526838e28d4ca83f2531a",
                  contract="cffb4691705a82c60e0cacda41fb47d65a46058e41f530cf33c885374a0faf7e")
ADJUSTMENTS_V32 = {
    "none": dict(penalty=0, limit=100),
    "minor": dict(penalty=0, limit=100),
    "noticeable": dict(penalty=0, limit=100),
    "serious": dict(penalty=4, limit=79),
    "critical": dict(penalty=4, limit=59),
}
PILLAR_MARGIN_TENTHS_V32 = 60
PANEL_SPREAD_TENTHS_V32 = 30
PANEL_SPREAD_BASIS_V32 = "rawTotal"
# SHA-256 of scale_v32.panel_policy() (rawTotal trigger spread; adjustedTotal quorum & scoring).
PANEL_CONTRACT_V32 = "986901b0679e60deef5cae125c288999e3a8f26eae8194357a7a76dd463206f9"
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


def _parse_breakdown(b, f, maxima):
    if not isinstance(b, dict) or set(b) != set(maxima):
        raise ValueError("无效维度 " + f)
    units = {}
    for k, n in maxima.items():
        u = scaled_int(b[k], 100)
        if u is None or not 0 <= u <= n * 100:
            raise ValueError("无效维度 " + f)
        units[k] = u
    return units


def _validate_v32_panel(f, m, entry_units, actual_tenths, all_sessions):
    panel = m.get("panel")
    if not isinstance(panel, dict):
        raise ValueError("缺少 3.2 多评共识信息 " + f)
    method = panel.get("method")
    runs = panel.get("runs")
    if method not in ("mean2", "median3") or not isinstance(runs, list):
        raise ValueError("无效 3.2 多评方式 " + f)
    expected_len = 2 if method == "mean2" else 3
    if len(runs) != expected_len:
        raise ValueError("3.2 多评次数不符 " + f)

    run_tenths = []
    raw_run_tenths = []
    run_units = []
    evidences = []
    timestamps = []
    for run in runs:
        if not isinstance(run, dict):
            raise ValueError("无效单次盲评记录 " + f)
        rsid = run.get("session", "")
        rev = run.get("evidence", "")
        if not UUID_RE.fullmatch(rsid) or rsid in all_sessions:
            raise ValueError("重复或无效子会话 " + f)
        if not HEX64_RE.fullmatch(rev) or not datetime.fromisoformat(run["reviewedAt"]).tzinfo:
            raise ValueError("无效子会话证据或时间 " + f)
        all_sessions.add(rsid)
        evidences.append(rev)
        timestamps.append(run["reviewedAt"])

        u = _parse_breakdown(run.get("breakdown"), f, MAXIMA_V32)
        raw_tenths = (sum(u.values()) + 5) // 10
        adj = run.get("adjustment")
        if not isinstance(adj, dict):
            raise ValueError("缺少严重度调整信息 " + f)
        sev = adj.get("severity")
        if sev not in ADJUSTMENTS_V32:
            raise ValueError("无效严重度 " + f)
        rule = ADJUSTMENTS_V32[sev]
        if adj.get("penalty") != rule["penalty"] or adj.get("limit") != rule["limit"]:
            raise ValueError("无效严重度扣分或上限 " + f)
        if scaled_int(adj.get("rawTotal"), 10) != raw_tenths:
            raise ValueError("调整前原始总分不符 " + f)
        active = rule["penalty"] > 0 or rule["limit"] < 100
        affected = adj.get("affected")
        if not isinstance(affected, list) or (active and not affected) or (not active and affected):
            raise ValueError("无效受影响子项清单 " + f)

        # Verify continuous dual-pillar ceiling: min(visual%, gameplay%) + 6.0 (max 100.0).
        vis_t = (u["visual"] * 2 + 3) // 6
        play_t = (u["gameplay"] * 2 + 3) // 6
        min_pillar_t = min(vis_t, play_t)
        pillar_limit_t = min(1000, min_pillar_t + PILLAR_MARGIN_TENTHS_V32)
        if scaled_int(adj.get("minPillar"), 10) != min_pillar_t or scaled_int(adj.get("pillarLimit"), 10) != pillar_limit_t:
            raise ValueError("双核支柱上限信息不符 " + f)

        sev_tenths = max(0, min(raw_tenths - rule["penalty"] * 10, rule["limit"] * 10))
        expected_run_tenths = min(sev_tenths, pillar_limit_t)
        got_run_tenths = scaled_int(run.get("total"), 10)
        if got_run_tenths is None or got_run_tenths != expected_run_tenths:
            raise ValueError("单次盲评总分不符 " + f)
        run_tenths.append(got_run_tenths)
        raw_run_tenths.append(raw_tenths)
        run_units.append(u)

    if m["evidence"] != receipt(evidences):
        raise ValueError("多评证据摘要不符 " + f)
    if m["reviewedAt"] != max(timestamps):
        raise ValueError("多评评审时间不符 " + f)

    # Quorum trigger uses RAW (pre-adjustment) spread; totals/quorum selection use ADJUSTED totals.
    spread12 = abs(raw_run_tenths[0] - raw_run_tenths[1])
    adj_spread12 = abs(run_tenths[0] - run_tenths[1])
    if panel.get("spreadBasis") != PANEL_SPREAD_BASIS_V32:
        raise ValueError("多评触发口径不符 " + f)
    if scaled_int(panel.get("spread"), 10) != spread12:
        raise ValueError("首两评原分差值不符 " + f)
    if scaled_int(panel.get("adjSpread"), 10) != adj_spread12:
        raise ValueError("首两评调整后差值不符 " + f)

    if method == "mean2":
        if spread12 > PANEL_SPREAD_TENTHS_V32:
            raise ValueError("首两评原分差超阈值，必须补第 3 评 " + f)
        if m["session"] != runs[0]["session"]:
            raise ValueError("双评主会话标识不符 " + f)
        expected_total = (run_tenths[0] + run_tenths[1] + 1) // 2
        expected_units = {k: (run_units[0][k] + run_units[1][k] + 1) // 2 for k in MAXIMA_V32}
    else:
        if spread12 <= PANEL_SPREAD_TENTHS_V32:
            raise ValueError("首两评原分差未超阈值，不得启用第 3 评 " + f)
        if scaled_int(panel.get("range"), 10) != max(run_tenths) - min(run_tenths):
            raise ValueError("三评极差不符 " + f)
        ordered = sorted(range(3), key=lambda i: (run_tenths[i], runs[i]["session"]))
        mid = ordered[1]
        if panel.get("selected") != runs[mid]["session"] or m["session"] != runs[mid]["session"]:
            raise ValueError("三评中位数会话不符 " + f)
        expected_total = run_tenths[mid]
        expected_units = run_units[mid]

    if actual_tenths is None or actual_tenths != expected_total or entry_units != expected_units:
        raise ValueError("多评聚合总分或五维不符 " + f)


def validate(root, data, receipts):
    scale = data["scale"]
    version = scale.get("rubricVersion", "3.1")
    if version not in ("3.1", "3.2"):
        raise ValueError("不支持的量表版本")
    active_policy = POLICY_V32 if version == "3.2" else POLICY
    active_maxima = MAXIMA_V32 if version == "3.2" else MAXIMA
    if scale["max"] != 100 or {k: v["max"] for k, v in scale["dimensions"].items()} != active_maxima:
        raise ValueError("量表与评审规则不符")
    if data.get("rankings") is not None:
        raise ValueError("当前展厅已停用同类盲比排位")
    names = {p.name for p in root.glob("*.html") if p.name != "index.html"}
    seen, sessions, panel_sessions = set(), set(), set()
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
        units = _parse_breakdown(b, f, active_maxima)
        actual_tenths = scaled_int(e["total"], 10)
        if version == "3.2":
            if m.get("panelContract") != PANEL_CONTRACT_V32:
                raise ValueError("多评聚合规则版本不符 " + f)
            _validate_v32_panel(f, m, units, actual_tenths, panel_sessions)
            if not e["note"].strip():
                raise ValueError("无效总分或评语 " + f)
        else:
            expected_tenths = (sum(units.values()) + 5) // 10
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
