#!/usr/bin/env python3
"""直播源每日测活 + 自动换线。

逻辑：
1. 读取 live.m3u 里所有频道/线路
2. 并发探测每条线路（HTTP 200 + 内容是 m3u8/TS + 响应时间）
3. 失效或超过 SLOW_THRESHOLD 的线路，从公开测活仓库找同频道替换
4. 每频道保留最多 MAX_LINES 条，按响应速度排序
5. 写回 live.m3u / live.txt，输出 check-report.json

用法：
    python3 check_live.py              # 实际写文件
    python3 check_live.py --dry-run    # 只报告不写文件
"""
import argparse
import concurrent.futures
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path
from urllib.parse import quote

_HERE = Path(__file__).resolve().parent
# 本地位于 bin/ 子目录，云端位于仓库根目录，两种都兼容
ROOT = _HERE.parent if (_HERE / "bin" / "check_live.py").exists() else _HERE
M3U = ROOT / "live.m3u"
TXT = ROOT / "live.txt"
REPORT = ROOT / "check-report.json"

SLOW_THRESHOLD = 3.0   # 秒，超过视为慢
TIMEOUT = 10           # 单条探测超时
MAX_LINES = 2          # 每频道最多保留线路数
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"
WORKERS = 8

SOURCE_REPOS = [
    "https://raw.githubusercontent.com/Qingyxiong/live-sources/main/cctv.m3u",
    "https://raw.githubusercontent.com/Qingyxiong/live-sources/main/weishi.m3u",
    "https://raw.githubusercontent.com/Qingyxiong/live-sources/main/difang.m3u",
]

# 广州本地频道不在公开仓库，内置官方源作为后备池
LOCAL_FALLBACK = {
    "广州综合": [
        "https://tencentplaygzrb01.gztv.com/live/zonghes.m3u8",
        "https://tencentplaybusiness.gztv.com/live/zonghes.m3u8",
        "https://aplay.gztv.com/sec/zhonghe.m3u8",
    ],
    "广州新闻": [
        "http://tencentplay.gztv.com/live/xinwen.m3u8?txSecret=d2c2db0b598c02ec1b5623728434d367&txTime=18d57929bd3",
        "https://aplay.gztv.com/sec/xinwen.m3u8",
    ],
    "广州影视": ["https://aplay.gztv.com/sec/yingshi.m3u8"],
    "广州法治": ["https://aplay.gztv.com/sec/fazhi.m3u8"],
    "广州竞赛": ["http://8.138.7.223/tv/gzjs.m3u8", "https://aplay.gztv.com/sec/jingsai.m3u8"],
    "南国都市": ["http://120.221.226.226/aplay.gztv.com/sec/shenghuos.m3u8", "https://aplay.gztv.com/sec/shenghuos.m3u8"],
    "广东珠江": ["http://120.198.95.220:9901/tsfile/live/1007_1.m3u8?key=txiptv&playlive=1&down=1", "http://r.jdshipin.com/sE5vO"],
    "广东体育": ["http://120.198.95.220:9901/tsfile/live/1010_1.m3u8?key=txiptv&playlive=1&down=1"],
    "广东民生": ["http://183.11.239.36:808/hls/18/index.m3u8"],
}


def probe(url):
    """探测线路：返回 (valid, latency)。valid = HTTP 200 且内容是 m3u8 或 TS。"""
    fd, tmp = tempfile.mkstemp()
    os.close(fd)
    try:
        r = subprocess.run(
            ["curl", "-sL", "-m", str(TIMEOUT), "-A", UA,
             "-o", tmp, "-w", "%{http_code} %{time_total}", url],
            capture_output=True, text=True, timeout=TIMEOUT + 3,
        )
        parts = r.stdout.strip().split()
        code = int(parts[0]) if parts and parts[0].isdigit() else 0
        latency = float(parts[1]) if len(parts) > 1 else 999.0
        with open(tmp, "rb") as f:
            head = f.read(256)
        is_m3u8 = head.lstrip().startswith(b"#EXTM3U")
        is_ts = len(head) > 0 and head[0] == 0x47
        return (code == 200 and (is_m3u8 or is_ts), round(latency, 3))
    except Exception:
        return (False, 999.0)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def parse_m3u(path):
    """解析 M3U -> [(name, group, logo, [urls])]，保序。"""
    channels = []
    cur = None
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("#EXTINF"):
            m = re.search(r'group-title="([^"]*)"', line)
            logo = re.search(r'tvg-logo="([^"]*)"', line)
            name = line.rsplit(",", 1)[1].strip()
            cur = {"name": name, "group": m.group(1) if m else "其他",
                   "logo": logo.group(1) if logo else "", "urls": []}
            channels.append(cur)
        elif line.startswith(("http://", "https://")) and cur:
            cur["urls"].append(line.strip())
    return channels


def norm_name(s):
    """标准化频道名用于匹配：去空格/符号/画质后缀。"""
    s = re.sub(r"[\s\-_（）()【】\[\]]", "", s)
    s = re.sub(r"(高清|超清|标清|HD|SD|4K|8K|1080P|720P)", "", s, flags=re.I)
    return s.lower()


def base_name(s):
    """提取频道主名（去掉运营商/画质修饰），用于跨线路替换。
    例：CCTV-04 咪咕 -> cctv04；CCTV-4 中文国际 -> cctv4；湖南卫视咪咕 -> 湖南卫视
    """
    s = re.sub(r"(咪咕|电信|联通|移动|华数|百视通|炫佳|新视听|4K|8K|高清|超清|HD|SD|时移)", "", s, flags=re.I)
    s = re.sub(r"[\s\-_（）()【】\[\]]", "", s)
    # CCTV-04 / CCTV04 / CCTV4 统一成 cctv4
    m = re.fullmatch(r"cctv0*(\d+)", s.lower())
    if m:
        return "cctv" + str(int(m.group(1)))
    return s.lower()


def fetch_source_index():
    """从公开测活仓库拉取所有频道的候选线路，返回 {norm_name: [url,...]}。"""
    index = defaultdict(list)
    for url in SOURCE_REPOS:
        try:
            r = subprocess.run(
                ["curl", "-sL", "-m", "30", "-A", UA, url],
                capture_output=True, text=True, timeout=35,
            )
            if r.returncode != 0:
                continue
            cur = None
            for line in r.stdout.splitlines():
                if line.startswith("#EXTINF"):
                    cur = norm_name(line.rsplit(",", 1)[1].strip())
                elif line.startswith(("http://", "https://")) and cur:
                    index[cur].append(line.strip())
        except Exception as e:
            print(f"[warn] 拉取源仓库失败 {url}: {e}", file=sys.stderr)
    return index


def extinf(name, group, logo):
    logo_attr = f' tvg-logo="{logo}"' if logo else ""
    return f'#EXTINF:-1{logo_attr} group-title="{group}",{name}'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    channels = parse_m3u(M3U)
    print(f"[info] 读取 {len(channels)} 个频道条目，{sum(len(c['urls']) for c in channels)} 条线路")

    all_urls = sorted({u for c in channels for u in c["urls"]})
    print(f"[info] 并发探测 {len(all_urls)} 条唯一线路 ...")
    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as ex:
        results = dict(zip(all_urls, ex.map(probe, all_urls)))

    source_index = fetch_source_index()
    print(f"[info] 公开源索引 {len(source_index)} 个频道")

    report = {"total_channels": 0, "total_lines_before": len(all_urls),
              "lines_after": 0, "replaced": [], "slow": [], "removed": [],
              "no_replacement": [], "probe_detail": {}}
    seen_channels = set()
    out_lines = ["#EXTM3U x-tvg-url=\"https://epg.erw.cc/all.xml\"", "", "# 广州本地频道（置顶）"]

    for c in channels:
        name = c["name"]
        if name not in seen_channels:
            seen_channels.add(name)
            report["total_channels"] += 1
        else:
            continue

        good, bad = [], []
        for u in c["urls"]:
            valid, t = results.get(u, (False, 999.0))
            report["probe_detail"][u] = {"valid": valid, "latency": t}
            if valid and t <= SLOW_THRESHOLD:
                good.append((t, u))
            else:
                bad.append((u, t, "失效" if not valid else "慢"))

        # 对慢/失效线路尝试替换：先精确名匹配，不足则用主名跨线路匹配
        candidates = []
        candidates += source_index.get(norm_name(name), [])
        candidates += source_index.get(base_name(name), [])
        candidates += LOCAL_FALLBACK.get(name, [])
        candidates = [u for u in dict.fromkeys(candidates) if u not in c["urls"]]

        need = MAX_LINES - len(good)
        new_found = []
        if need > 0 and candidates:
            with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as ex:
                cand_res = list(zip(candidates, ex.map(probe, candidates)))
            for u, (valid, t) in sorted(cand_res, key=lambda x: x[1][1]):
                if valid and t <= SLOW_THRESHOLD:
                    new_found.append((t, u))
                    if len(new_found) >= need:
                        break

        new_urls = {u for _, u in new_found}
        for u, t, why in bad:
            if new_urls:
                # 取一条新线路替换这条失效线路
                new_u = new_urls.pop()
                report["replaced"].append({"channel": name, "old": u, "reason": why,
                                           "new": new_u})
            else:
                report["removed"].append({"channel": name, "url": u, "reason": why,
                                          "latency": t})

        final = sorted(good + new_found, key=lambda x: x[0])[:MAX_LINES]
        if not final:
            # 全部失效且无替换：保留原第一条，避免频道消失
            report["no_replacement"].append(name)
            fallback = c["urls"][0] if c["urls"] else None
            final = [(999.0, fallback)] if fallback else []
        report["lines_after"] += len(final)

        inf = extinf(name, c["group"], c["logo"])
        for _, u in final:
            out_lines.append(inf)
            out_lines.append(u)
        # 央视/卫视之间不插注释，广州组之后加一个分隔
        if name == "广东民生":
            out_lines.append("")
            out_lines.append("# 央视 / 卫视")

    txt_lines = []
    group = None
    name = None
    for line in out_lines:
        if line.startswith("#EXTINF"):
            m = re.search(r'group-title="([^"]*)"', line)
            g = m.group(1) if m else "其他"
            if g != group:
                txt_lines.append(f"{g},#genre#")
                group = g
            name = line.rsplit(",", 1)[1].strip()
        elif line.startswith(("http://", "https://")) and name:
            txt_lines.append(f"{name},{line}")

    print(f"[info] 完成：{report['total_channels']} 频道，{report['lines_after']} 线路")
    print(f"[info] 替换 {len(report['replaced'])} / 移除 {len(report['removed'])} / 无替换 {len(report['no_replacement'])}")

    if args.dry_run:
        print("[dry-run] 未写文件")
        print(json.dumps({k: v for k, v in report.items() if k != "probe_detail"},
                         ensure_ascii=False, indent=2)[:3000])
        return

    M3U.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
    TXT.write_text("\n".join(txt_lines) + "\n", encoding="utf-8")
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[ok] 已写入 {M3U.name} / {TXT.name} / {REPORT.name}")


if __name__ == "__main__":
    main()
