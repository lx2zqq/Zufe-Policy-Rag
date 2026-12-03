import json
from pathlib import Path

root = Path(".")
data = json.loads((root / "data/manifests/policies_manifest.json").read_text(encoding="utf-8-sig"))

skip_kw = (
    "教职工", "教师", "干部", "党建", "党组织", "党委", "人才引进", "高层次人才",
    "文华百人", "专业技术", "聘用", "聘任", "公务接待", "待聘", "访问学者",
    "留基委", "职级晋升", "管理服务岗位", "外聘", "特聘教授", "兼职教授", "突出贡献人才"
)

student_items, skipped_titles = [], []
for item in data["items"]:
    if item.get("file_type") != "doc" or not item.get("file_path"):
        continue
    docx_rel = str(Path(item["file_path"]).with_suffix(".docx")).replace("\\", "/")
    if not (root / docx_rel).exists():
        continue
    title = item.get("title", "")
    if any(k in title for k in skip_kw):
        skipped_titles.append(title)
        continue
    clone = dict(item)
    clone["file_path"] = docx_rel
    clone["file_type"] = "docx"
    clone["parse_error"] = None
    reasons = [r for r in (clone.get("review_reasons") or []) if "暂不支持旧版 .doc" not in r]
    clone["review_reasons"] = reasons
    clone["review_required"] = len(reasons) > 0
    student_items.append(clone)

out = root / "data/manifests/converted_docx.json"
out.write_text(json.dumps({"items": student_items}, ensure_ascii=False, indent=2), encoding="utf-8")

print(f"已写入学生相关增量清单 {len(student_items)} 份 -> {out}")
for x in student_items:
    print("  [保留]", x["title"])
print(f"\n已过滤非学生政策 {len(skipped_titles)} 份：")
for t in skipped_titles:
    print("  [跳过]", t)