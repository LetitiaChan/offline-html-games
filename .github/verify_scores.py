"""Shared validation used by local publication and GitHub Pages (standard library)."""
import json
import math
import re
from collections import defaultdict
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
MARGIN_WIN_WEIGHT = {"clear": 1.0, "slight": 0.75, "tie": 0.5}
BT_REG = 0.02
BT_SCALE = 100.0
BT_TIE_EPS = 1e-4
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


def duel_receipt_payload(category, policy, duel, artifacts, version="3.1"):
    active = POLICY_V32 if version == "3.2" else POLICY
    return dict(
        kind="pair",
        category=category,
        policy=policy,
        model=active["model"],
        effort=active["effort"],
        pairVersion=version,
        artifacts={f: artifacts[f] for f in sorted(duel["order"])},
        duel=duel,
    )


def _solve_linear(mat, rhs):
    n = len(rhs)
    a = [row[:] + [rhs[i]] for i, row in enumerate(mat)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(a[r][col]))
        if abs(a[pivot][col]) < 1e-15:
            raise ValueError("奇异矩阵")
        a[col], a[pivot] = a[pivot], a[col]
        div = a[col][col]
        for j in range(col, n + 1):
            a[col][j] /= div
        for r in range(n):
            if r == col:
                continue
            factor = a[r][col]
            if factor:
                for j in range(col, n + 1):
                    a[r][j] -= factor * a[col][j]
    return [a[i][n] for i in range(n)]


def _sigmoid(x):
    if x >= 0:
        z = math.exp(-x)
        return 1.0 / (1.0 + z)
    z = math.exp(x)
    return z / (1.0 + z)


def _duel_weights(duel):
    a, b = duel["order"]
    winner = duel["winner"]
    margin = duel["margin"]
    if winner == "tie":
        return a, b, 0.5, 0.5
    win_w = MARGIN_WIN_WEIGHT[margin]
    lose_w = 1.0 - win_w
    return (a, b, win_w, lose_w) if winner == "A" else (a, b, lose_w, win_w)


def compute_bt_entries(totals_by_file, duels):
    """Pure-stdlib Bradley-Terry ranking matching rank_v31.rank_category()."""
    names = sorted(totals_by_file)
    n = len(names)
    if n == 0:
        return []
    idx = {name: i for i, name in enumerate(names)}
    edges = []
    for d in duels:
        a, b, wa, wb = _duel_weights(d)
        if a in idx and b in idx and a != b:
            edges.append((idx[a], idx[b], wa, wb))

    theta = [0.0] * n
    if n > 1 and edges:
        def loss(th):
            val = 0.5 * BT_REG * sum(t * t for t in th)
            for i, j, wi, wj in edges:
                diff = th[i] - th[j]
                if diff >= 0:
                    l_pos = math.log1p(math.exp(-diff))
                    l_neg = diff + l_pos
                else:
                    l_neg = math.log1p(math.exp(diff))
                    l_pos = -diff + l_neg
                val += wi * l_pos + wj * l_neg
            return val

        for _ in range(60):
            grad = [BT_REG * t for t in theta]
            hess = [[BT_REG if r == c else 0.0 for c in range(n)] for r in range(n)]
            for i, j, wi, wj in edges:
                tot = wi + wj
                p = _sigmoid(theta[i] - theta[j])
                g = tot * p - wi
                h = tot * p * (1.0 - p)
                grad[i] += g
                grad[j] -= g
                hess[i][i] += h
                hess[j][j] += h
                hess[i][j] -= h
                hess[j][i] -= h
            if max(abs(g) for g in grad) < 1e-11:
                break
            step = _solve_linear(hess, [-g for g in grad])
            cur = loss(theta)
            alpha = 1.0
            while alpha > 1e-8:
                cand = [theta[k] + alpha * step[k] for k in range(n)]
                if loss(cand) <= cur + 1e-12:
                    theta = cand
                    break
                alpha *= 0.5
            if max(abs(alpha * s) for s in step) < 1e-11:
                break
        mean_t = sum(theta) / n
        theta = [t - mean_t for t in theta]

    thetas = {names[i]: theta[i] for i in range(n)}
    stats = {
        f: dict(wins=0, draws=0, losses=0, clearWins=0, slightWins=0,
                weightSum=0.0, played=0, h2h=defaultdict(float))
        for f in names
    }
    for d in duels:
        a, b, wa, wb = _duel_weights(d)
        winner, margin = d["winner"], d["margin"]
        for me, opp, w_me, w_opp, is_a in ((a, b, wa, wb, True), (b, a, wb, wa, False)):
            st = stats[me]
            st["played"] += 1
            st["weightSum"] += w_me
            st["h2h"][opp] += (w_me - w_opp)
            if winner == "tie":
                st["draws"] += 1
            elif (winner == "A") == is_a:
                st["wins"] += 1
                if margin == "clear":
                    st["clearWins"] += 1
                else:
                    st["slightWins"] += 1
            else:
                st["losses"] += 1

    def base_key(f):
        st = stats[f]
        q_bt = round(thetas[f] / BT_TIE_EPS)
        wrate = st["weightSum"] / st["played"] if st["played"] else 0.5
        return (-q_bt, -round(wrate, 6), -round(float(totals_by_file[f]), 4), f)

    ordered = sorted(names, key=base_key)
    changed = True
    while changed:
        changed = False
        for i in range(len(ordered) - 1):
            u, v = ordered[i], ordered[i + 1]
            if round(thetas[u] / BT_TIE_EPS) == round(thetas[v] / BT_TIE_EPS):
                if stats[v]["h2h"][u] > stats[u]["h2h"][v] + 1e-9:
                    ordered[i], ordered[i + 1] = v, u
                    changed = True

    entries = []
    for pos, f in enumerate(ordered, 1):
        st = stats[f]
        entries.append(dict(
            file=f,
            rank=pos,
            btRating=round(1000.0 + BT_SCALE * thetas[f], 1),
            wins=st["wins"],
            draws=st["draws"],
            losses=st["losses"],
            clearWins=st["clearWins"],
            slightWins=st["slightWins"],
            played=st["played"],
        ))
    return entries


def validate(root, data, receipts):
    scale = data["scale"]
    version = scale.get("rubricVersion", "3.1")
    if version not in ("3.1", "3.2"):
        raise ValueError("不支持的量表版本")
    active_policy = POLICY_V32 if version == "3.2" else POLICY
    if scale["max"] != 100 or {k: v["max"] for k, v in scale["dimensions"].items()} != MAXIMA:
        raise ValueError("量表与评审规则不符")
    names = {p.name for p in root.glob("*.html") if p.name != "index.html"}
    seen, sessions = set(), set()
    by_category = defaultdict(dict)
    artifacts = {}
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
        if "category" in e:
            by_category[e["category"]][f] = e["total"]
        artifacts[f] = art

    duel_sessions = set()
    rankings = data.get("rankings")
    if rankings is not None:
        if (not isinstance(rankings, dict) or rankings.get("version") != version
                or rankings.get("method") != "bradley-terry"
                or not isinstance(rankings.get("categories"), dict)):
            raise ValueError("无效盲比排位结构")
        for cat, info in rankings["categories"].items():
            if cat not in by_category or len(by_category[cat]) < 2:
                raise ValueError("无效盲比分类 " + cat)
            if not isinstance(info, dict) or not HEX64_RE.fullmatch(str(info.get("policy") or "")):
                raise ValueError("无效盲比策略 " + cat)
            duels = info.get("duels")
            entries = info.get("entries")
            if not isinstance(duels, list) or not duels or info.get("duelCount") != len(duels):
                raise ValueError("盲比对局清单无效 " + cat)
            seen_pairs = set()
            for d in duels:
                if not isinstance(d, dict):
                    raise ValueError("无效盲比记录 " + cat)
                sid = d.get("session") or ""
                if not UUID_RE.fullmatch(sid) or sid in sessions or sid in duel_sessions:
                    raise ValueError("重复或无效盲比会话 " + sid)
                order = d.get("order") or []
                if len(order) != 2 or order[0] == order[1] or any(f not in by_category[cat] for f in order):
                    raise ValueError("盲比对阵不属于该分类 " + cat)
                pair_key = tuple(sorted(order))
                if pair_key in seen_pairs:
                    raise ValueError("盲比存在重复对阵 " + cat)
                seen_pairs.add(pair_key)
                winner, margin = d.get("winner"), d.get("margin")
                if winner not in ("A", "B", "tie") or margin not in MARGIN_WIN_WEIGHT:
                    raise ValueError("盲比胜负或差距无效 " + sid)
                if (winner == "tie") != (margin == "tie"):
                    raise ValueError("盲比平局与差距不匹配 " + sid)
                if not HEX64_RE.fullmatch(str(d.get("evidence") or "")) or not datetime.fromisoformat(d["reviewedAt"]).tzinfo:
                    raise ValueError("盲比证据或时间无效 " + sid)
                if not str(d.get("reason") or "").strip():
                    raise ValueError("盲比缺少裁决理由 " + sid)
                payload = duel_receipt_payload(cat, info["policy"], d, artifacts, version=version)
                if receipts.get(sid) != receipt(payload):
                    raise ValueError("盲比回执不符 " + sid)
                duel_sessions.add(sid)
            expected_entries = compute_bt_entries(by_category[cat], duels)
            if any(ent["played"] <= 0 for ent in expected_entries):
                raise ValueError("盲比未覆盖分类全部已评作品 " + cat)
            if entries != expected_entries:
                raise ValueError("盲比排位与 BT 求解结果不符 " + cat)

    if (sessions | duel_sessions) != set(receipts) or set(data["pending"]) != names - seen:
        raise ValueError("评分清单和实际作品不一致")
    if not set(data["pending"].values()) <= {"待评分", "待复评"}:
        raise ValueError("待评状态不合法")


if __name__ == "__main__":
    import sys
    root = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent
    validate(root, json.loads((root / "scores.json").read_text(encoding="utf8")),
             json.loads((root / ".github/review-receipts.json").read_text(encoding="utf8")))
