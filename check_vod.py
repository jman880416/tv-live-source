#!/usr/bin/env python3
"""点播源每日测活 + 自动换线。

读取 vod-sites.json 里所有站点，测活（?ac=list 返回 JSON list），
失效的从候选池（MEMBER_POOL）里挑可用的新站替换，按速度排序，
写回 vod-sites.json 并输出 vod-report.json。
"""
import argparse
import concurrent.futures
import json
import subprocess
import tempfile
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if not (ROOT / "vod-sites.json").exists() and (ROOT.parent / "vod-sites.json").exists():
    ROOT = ROOT.parent

VOD = ROOT / "vod-sites.json"
REPORT = ROOT / "vod-report.json"
TIMEOUT = 12
WORKERS = 10
UA = "Mozilla/5.0"

# 候选池：源码内置的 32 个接口 + 已知备用，失效时从这里补
MEMBER_POOL = {
    "zuid": ("最大", "https://api.zuidapi.com/api.php/provide/vod/"),
    "wujin": ("无尽", "https://api.wujinapi.me/api.php/provide/vod/"),
    "hhzyapi": ("豪华", "https://hhzyapi.com/api.php/provide/vod/"),
    "dyttzy": ("电影天堂", "http://caiji.dyttzyapi.com/api.php/provide/vod/"),
    "bdzy": ("百度", "https://api.apibdzy.com/api.php/provide/vod/"),
    "jisu": ("极速", "https://jszyapi.com/api.php/provide/vod/"),
    "ffzy": ("非凡", "http://api.ffzyapi.com/api.php/provide/vod/"),
    "subocaiji": ("速博", "https://subocaiji.com/api.php/provide/vod/"),
    "ckzy": ("CK", "https://ckzy.me/api.php/provide/vod/"),
    "myzy": ("猫眼", "https://api.maoyanapi.top/api.php/provide/vod/"),
    "liangzi": ("量子", "https://cj.lziapi.com/api.php/provide/vod/"),
    "bfzy": ("暴风", "https://bfzyapi.com/api.php/provide/vod/"),
    "suoni": ("索尼", "https://suoniapi.com/api.php/provide/vod/"),
    "guangsuapi": ("光速", "https://api.guangsuapi.com/api.php/provide/vod/"),
    "niuniu": ("牛牛", "https://api.niuniuzy.me/api.php/provide/vod/"),
    "hongniu": ("红牛", "https://www.hongniuzy2.com/api.php/provide/vod/"),
    "ikun": ("iKun", "https://ikunzyapi.com/api.php/provide/vod/"),
    "tyyszy": ("天涯", "https://tyyszy.com/api.php/provide/vod/"),
    "yaya": ("鸭鸭", "https://cj.yayazy.net/api.php/provide/vod/"),
    "yinghua": ("樱花", "https://m3u8.apiyhzy.com/api.php/provide/vod/"),
    "360": ("360", "https://360zy.com/api.php/provide/vod/"),
    "jinyingzy": ("金鹰点播", "https://jinyingzy.com/api.php/provide/vod/"),
    "ruyi": ("如意", "https://cj.rycjapi.com/api.php/provide/vod/"),
    "xinlangaa": ("新浪", "https://api.xinlangapi.com/xinlangapi.php/provide/vod/"),
    "aqyzy": ("爱奇艺", "https://iqiyizyapi.com/api.php/provide/vod/"),
    "1080zyk": ("1080", "https://api.1080zyku.com/inc/apijson.php/"),
    "ukuapi": ("U酷", "https://api.ukuapi.com/api.php/provide/vod/"),
    "mdzy": ("魔都", "https://www.mdzyapi.com/api.php/provide/vod/"),
    "yzzy": ("优质", "https://api.yzzy-api.com/inc/apijson.php/"),
    "maotaizy": ("茅台", "https://caiji.maotaizy.cc/api.php/provide/vod/"),
}


def probe(url):
    full = url + ("&" if "?" in url else "?") + "ac=list"
    fd, tmp = tempfile.mkstemp()
    os.close(fd)
    try:
        r = subprocess.run(
            ["curl", "-sL", "-m", str(TIMEOUT), "-A", UA,
             "-o", tmp, "-w", "%{http_code}|%{time_total}", full],
            capture_output=True, text=True, timeout=TIMEOUT + 3,
        )
        parts = r.stdout.strip().split("|")
        code = parts[0] if parts else "000"
        try:
            latency = float(parts[1])
        except (IndexError, ValueError):
            latency = 999.0
        count = 0
        try:
            with open(tmp, encoding="utf-8") as f:
                count = len(json.load(f).get("list", []))
        except Exception:
            pass
        return (code == "200" and count > 0, round(latency, 3), count)
    except Exception:
        return (False, 999.0, 0)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    cfg = json.loads(VOD.read_text(encoding="utf-8"))
    lines = cfg.get("lines", [])
    print(f"[info] 读取 {len(lines)} 个站点")

    all_urls = sorted({u for line in lines for u in line.get("baseUrls", [])})
    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as ex:
        results = dict(zip(all_urls, ex.map(probe, all_urls)))

    good_lines, failed_ids = [], []
    for line in lines:
        ok_urls = [u for u in line.get("baseUrls", []) if results.get(u, (False,))[0]]
        if ok_urls:
            best = min(ok_urls, key=lambda u: results[u][1])
            good_lines.append((results[best][1], line["id"], line["name"], best))
        else:
            failed_ids.append(line["id"])

    # 失效站点从候选池补
    used_ids = {x[1] for x in good_lines}
    replacements = []
    candidates = []
    for sid, (name, url) in MEMBER_POOL.items():
        if sid in used_ids:
            continue
        candidates.append((sid, name, url))
    if candidates:
        with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as ex:
            cand_res = list(zip(candidates, ex.map(lambda c: probe(c[2]), candidates)))
        for (sid, name, url), (valid, t, cnt) in sorted(cand_res, key=lambda x: x[1][1]):
            if valid:
                good_lines.append((t, sid, name, url))
                replacements.append({"id": sid, "name": name, "url": url})
            if len(replacements) >= len(failed_ids):
                break

    good_lines.sort(key=lambda x: x[0])
    new_lines = []
    seen = set()
    for t, sid, name, url in good_lines:
        if sid in seen:
            continue
        seen.add(sid)
        new_lines.append({"id": sid, "name": name, "baseUrls": [url]})

    report = {
        "before": len(lines), "after": len(new_lines),
        "failed": failed_ids, "replacements": replacements,
        "top_sites": [{"name": n, "latency": t} for t, s, n, u in good_lines[:8]],
    }
    print(f"[info] 完成：{len(new_lines)} 站点，失效 {len(failed_ids)}，替换 {len(replacements)}")

    if args.dry_run:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return

    cfg["lines"] = new_lines
    cfg["updatedAt"] = __import__("datetime").date.today().isoformat()
    VOD.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[ok] 已写入 {VOD.name} / {REPORT.name}")


if __name__ == "__main__":
    main()
