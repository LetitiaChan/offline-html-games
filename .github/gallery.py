import json
import re
import subprocess
import urllib.parse
from pathlib import Path

from verify_scores import validate


def catalog(root):
    html_files = {
        p.name: p
        for p in sorted(root.glob("*.html"), key=lambda x: x.name.lower())
        if p.name.lower() != "index.html"
    }

    thumb_dir = root / "thumbnails"
    thumb_map = {}
    if thumb_dir.is_dir():
        for tp in sorted(thumb_dir.iterdir()):
            if tp.is_file() and tp.suffix.lower() in {".webp", ".png", ".jpg", ".jpeg", ".avif"}:
                if tp.stem not in thumb_map or tp.suffix.lower() == ".webp":
                    thumb_map[tp.stem] = "thumbnails/" + urllib.parse.quote(tp.name)

    def find_thumb(fname: str) -> str:
        return thumb_map.get(Path(fname).stem, "")

    def format_size(size: int) -> str:
        if size >= 1024 * 1024:
            return f"{size / (1024 * 1024):.2f} MB"
        return f"{max(1, round(size / 1024))} KB"

    def split_title(name: str):
        m = re.match(r"^([\u4e00-\u9fff\u3000-\u303f\uff00-\uffef·—\|\-\s0-9A-Za-z]+?)\s+([A-Z][A-Za-z0-9\s'’:\-\u00C0-\u024F]{2,})$", name)
        if m and re.search(r"[\u4e00-\u9fff]", m.group(1)):
            return m.group(1).rstrip(" ·—|-:|").strip(), m.group(2).strip()
        return name.strip(), ""

    def split_agent_model(text: str):
        raw = text.strip().strip("`")
        if not raw:
            return "", "", ""
        parts = [p.strip() for p in re.split(r"\s*[·+]\s*|\s+/\s+", raw) if p.strip()]
        if len(parts) >= 3:
            agent, model = parts[0], parts[1]
            effort = " / ".join(parts[2:])
        elif len(parts) == 2:
            agent, model, effort = parts[0], parts[1], ""
        else:
            agent, model, effort = raw, "", ""
        m = re.match(r"^(.*?)\s*\(([^()]+)\)\s*$", model)
        if m and m.group(2).strip().lower() in ("low", "medium", "high", "extra high", "xhigh", "max"):
            model = m.group(1).strip()
            if not effort:
                effort = m.group(2).strip()
        if agent.lower() == "tclaude":
            agent = "Claude Code"
        return agent, model, effort

    def split_table_cells(line: str):
        parts = re.split(r"(?<!\\)\|", line.strip().strip("|"))
        return [c.replace("\\|", "|").strip() for c in parts]

    readme_path = root / "README.md"
    rows = {}
    games = []
    seen = set()

    if readme_path.exists():
        category = "精选作品"
        col_idx = {"link": 1, "desc": 2, "agent": 3, "prompt": 4}
        for line in readme_path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            m_h3 = re.match(r"^###\s+(.+)$", s)
            if m_h3:
                category = m_h3.group(1).strip()
                continue
            if not s.startswith("|") or s.count("|") < 4:
                continue
            cells = split_table_cells(s)
            if len(cells) < 3 or all(set(c.replace("-", "").replace(":", "").strip()) == set() for c in cells):
                continue
            if cells[0] == "作品":
                col_idx = {"link": 1, "desc": 2, "agent": 3, "prompt": 4}
                for ci, h in enumerate(cells):
                    if "文件" in h or "在线试玩" in h:
                        col_idx["link"] = ci
                    elif "简介" in h:
                        col_idx["desc"] = ci
                    elif "Agent" in h or "Model" in h:
                        col_idx["agent"] = ci
                    elif "Prompt" in h:
                        col_idx["prompt"] = ci
                continue
            link_cell = cells[col_idx["link"]] if col_idx["link"] < len(cells) else ""
            links = re.findall(r"\]\(([^)]+\.html)\)", link_cell, re.I)
            fname = None
            for link in links:
                cand = urllib.parse.unquote(link.split("?")[0].split("#")[0].rstrip("/").split("/")[-1])
                if cand in html_files:
                    fname = cand
                    break
            if not fname or fname in seen:
                continue
            rows[fname] = line
            seen.add(fname)
            p = html_files[fname]
            main_title, sub_title = split_title(cells[0])
            desc_raw = cells[col_idx["desc"]] if col_idx["desc"] < len(cells) else ""
            agent_raw = cells[col_idx["agent"]] if col_idx["agent"] < len(cells) else ""
            prompt_raw = cells[col_idx["prompt"]].strip().strip("`") if col_idx["prompt"] < len(cells) else ""
            agent, model, effort = split_agent_model(agent_raw)
            games.append({
                "title": main_title,
                "subtitle": sub_title,
                "file": fname,
                "href": urllib.parse.quote(fname),
                "thumb": find_thumb(fname),
                "category": category,
                "desc": desc_raw,
                "agent": agent,
                "model": model,
                "effort": effort,
                "prompt": prompt_raw,
                "size": p.stat().st_size,
                "sizeText": format_size(p.stat().st_size),
            })

    missing = html_files.keys() - seen
    if missing:
        raise ValueError("请补全 README 作品表 " + str(missing))

    total_mb = sum(g["size"] for g in games) / (1024 * 1024)
    # Checkout timestamps are identical on Pages. Only changes to the
    # playable files count. Tied categories keep their README order.
    latest = {}
    changed = set(subprocess.check_output(
        ["git", "ls-files", "-m", "-o", "--exclude-standard", "-z", "--", "*.html"],
        cwd=root
    ).decode("utf8").split("\0"))
    changed.update(subprocess.check_output(
        ["git", "diff", "--cached", "--name-only", "-z", "--", "*.html"], cwd=root
    ).decode("utf8").split("\0"))
    for g in games:
        stamp = subprocess.check_output(
            ["git", "log", "-1", "--format=%ct", "--", g["file"]], cwd=root, text=True
        ).strip()
        if g["file"] in changed:
            stamp = 10**12
        cat = g["category"]
        latest[cat] = max(latest.get(cat, 0), int(stamp or 0))
    categories = sorted(latest, key=latest.get, reverse=True)

    return games, categories, rows, round(total_mb, 1)


def render(root, data, receipts, source=None):
    validate(root, data, receipts)
    games, categories, rows, total_mb = source or catalog(root)
    scores = {entry["file"]: entry for entry in data["scores"]}

    for game in games:
        f = game["file"]
        if f in scores:
            entry = scores[f]
            if entry["category"] != game["category"]:
                raise ValueError("作品分类已变更 " + f)
            game["score"] = {key: entry[key] for key in ("total", "breakdown", "note", "reviewer")}
        else:
            game["reviewStatus"] = data["pending"][f]

    games.sort(key=lambda g: (
        categories.index(g["category"]),
        0 if "score" in g else 1,
        -g.get("score", {}).get("total", -1),
        g["file"],
    ))
    payload = dict(games=games, categories=categories, totalMB=total_mb, scoreScale=data["scale"],
                   scoreUpdatedAt=data["updatedAt"])
    raw = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    template = (root / "index.html").read_text(encoding="utf8")
    page, count = re.subn(r'(<script id="gallery-data" type="application/json">).*?(</script>)',
                          lambda m: m[1] + raw + m[2], template, flags=re.S)
    if count != 1:
        raise ValueError("展厅模板需要唯一的 gallery-data")

    readme = (root / "README.md").read_text(encoding="utf8")
    head, section = readme.split("## 作品一览\n", 1)
    tables, tail = section.split("\n## 使用", 1)
    headers = {}
    for block in re.split(r"^### ", tables, flags=re.M)[1:]:
        lines = block.rstrip().splitlines()
        if len(lines) < 4 or "评分" not in lines[2] or any(line not in rows.values() for line in lines[4:]):
            raise ValueError("请核对作品表，避免丢失说明或重复行 " + lines[0])
        headers[lines[0]] = lines[:4]
    out = [head + "## 作品一览"]
    for cat in categories:
        out.extend(["", "### " + cat, *headers[cat][1:]])
        for game in games:
            if game["category"] != cat:
                continue
            value = f'{game["score"]["total"]:.1f}' if "score" in game else game["reviewStatus"]
            row, count = re.subn(r"^(\|.*?(?<!\\)\|)[^|]*\|", lambda m: m[1] + " " + value + " |", rows[game["file"]])
            if count != 1:
                raise ValueError(game["file"])
            out.append(row)
    return page, "\n".join(out) + "\n\n## 使用" + tail


def build(root, site):
    import shutil
    data = json.loads((root / "scores.json").read_text(encoding="utf8"))
    receipts = json.loads((root / ".github/review-receipts.json").read_text(encoding="utf8"))
    page, readme = render(root, data, receipts)
    if readme != (root / "README.md").read_text(encoding="utf8"):
        raise ValueError("作品表分数或排序未同步")
    if page != (root / "index.html").read_text(encoding="utf8"):
        raise ValueError("离线展厅数据未同步")
    site.mkdir()
    (site / ".nojekyll").touch()
    for path in root.glob("*.html"):
        if path.name != "index.html":
            shutil.copyfile(path, site / path.name)
    (site / "thumbnails").mkdir()
    for path in (root / "thumbnails").iterdir():
        if path.suffix.lower() in {".webp", ".png", ".jpg", ".jpeg", ".avif"}:
            shutil.copyfile(path, site / "thumbnails" / path.name)
    (site / "index.html").write_text(page, encoding="utf8", newline="\n")


if __name__ == "__main__":
    build(Path.cwd(), Path("_site"))
