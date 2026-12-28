#!/usr/bin/env python3
"""disabled 源自动恢复（2026-12-05）
读 out/retry_disabled.json，把稳定有产出（got>=3 且 kept>=1）的 disabled 源改回 enabled: true（2026-12-28 提高门槛，防单次侥幸命中后反复归零）。
只改 feeds.yaml 的 enabled 字段，不删除任何行（辰星纪律）。
"""
import json, os, sys

def main():
    rp = "out/retry_disabled.json"
    if not os.path.exists(rp):
        print("[auto-recover] 无 retry_disabled.json，跳过")
        return 0
    rep = json.load(open(rp, encoding="utf-8"))
    recovered = [n for n, v in rep.items() if v.get("got", 0) >= 3 and v.get("kept", 0) >= 1]
    if not recovered:
        print(f"[auto-recover] 复检 {len(rep)} 个 disabled 源，无恢复")
        return 0
    lines = open("feeds.yaml", encoding="utf-8").read().splitlines(keepends=True)
    out, changed = [], []
    for ln in lines:
        hit = next((n for n in recovered if f"name: {n}," in ln), None)
        if hit:
            ln2 = ln.replace("enabled: false", "enabled: true").replace("enabled:false", "enabled: true")
            if ln2 != ln:
                changed.append(hit)
                ln = ln2
        out.append(ln)
    open("feeds.yaml", "w", encoding="utf-8").write("".join(out))
    print(f"[auto-recover] 恢复 {len(changed)} 个源: {changed}")
    return 0

if __name__ == "__main__":
    sys.exit(main())
