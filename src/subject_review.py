"""Create a local photographer review form for a completed subject-validation session."""
import argparse
from hashlib import sha256
from html import escape
import json
from pathlib import Path
from string import Template


def write_review(folder: Path, title: str | None = None) -> Path:
    report = json.loads((folder / "results.json").read_text(encoding="utf-8-sig"))
    samples = report["review_sample"]
    groups = {group["id"]: group["name_zh"] for group in report["groups"]}
    sections = {True: [], False: []}
    for item in samples:
        index = item["capture"]
        row = report["captures"][index]
        number = index + 1
        named = any(reason.startswith("named_") or reason == "dual" for reason in item["strata"])
        labels = "、".join(escape(groups[group_id]) for group_id in row["groups"])
        # Use the validation runner's local thumbnail convention.
        thumb = f'<img loading="lazy" src="thumbs/{number}.jpg" alt="样片 {number}">' if row["thumbnail"] else "预览不可用"
        sections[named].append(
            f'<article data-number="{number}" data-named="{int(named)}"><h3>#{number}</h3>{thumb}'
            f'<details><summary>查看分组并评价</summary><p><strong>{labels}</strong></p>'
            f'<label>这张放在这里 <select id="v{number}"><option value="">未评价</option>'
            '<option>贴切</option><option>有错</option><option>看不清</option></select></label>'
            f'<label>漏掉的主体 <input id="m{number}"></label></details></article>'
        )
    cards = []
    for named, group_title in ((True, "已命名抽查"), (False, "补充抽查")):
        rows = sections[named]
        if rows:
            cards.extend([f'<h2>{group_title} · {len(rows)} 张</h2><div class="grid">', *rows, "</div>"])
    identity = [report["id"], report["source_listing_sha256"], report["spec"], samples]
    key = sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf-8")
    page = Template(template).substitute(KEY=key, TITLE=escape(title or report["id"]), CARDS="\n".join(cards))
    output = folder / "photographer.html"
    output.write_text(page, encoding="utf-8")
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="Session directory containing results.json")
    parser.add_argument("--title", help="Session name shown to the photographer")
    args = parser.parse_args()
    print(write_review(args.folder, args.title))


if __name__ == "__main__":
    main()
