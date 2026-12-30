#!/usr/bin/env python3
"""把「Wi-Fi 收點」的紀錄檔轉換成 beaconDB 的 geosubmit v2 格式。

用法：python3 tools/to_beacondb.py --out 輸出目錄 紀錄檔 [紀錄檔 ...]

這個程式只在本機讀寫檔案，不會連上網路，也不會上傳任何資料。每一次 Wi-Fi 掃描會變成一筆 item。
程式會刪掉以下資料：
  - 隱藏網路，以及 SSID 含有 _nomap 或 _optout 的基地台（擁有者拒絕被收錄）
  - SSID 看起來像手機熱點的基地台（只能依照常見名稱判斷，無法找出全部熱點）
  - 任何一段路線的起點或終點附近 --trim 公尺以內的掃描（直線距離，所有檔案一起計算；設為 0 就不刪）
  - 模擬位置、GPS 誤差超過 --max-acc 公尺的位置，以及 2 秒內沒有 GPS 定位的掃描"""
import argparse, collections, json, math, os, re, statistics

HOTSPOT = re.compile(r'iphone|ipad|android|galaxy|pixel|redmi|xiaomi|oppo|vivo|realme|huawei|zenfone|hotspot|熱點|的手機', re.I)


def load(path):
    with open(path, encoding='utf-8') as f: rows = [json.loads(line) for line in f]
    start = next(r for r in rows if r['type'] == 'start')
    locs = sorted((r for r in rows if r['type'] == 'loc'), key=lambda r: r['t'])
    return start, locs, [r for r in rows if r['type'] == 'scan']


def dist(a, b):
    """兩個位置的距離（公尺）。範圍只有幾公里，用平面近似就足夠"""
    k = math.cos(math.radians((a['lat'] + b['lat']) / 2))
    return math.hypot((a['lat'] - b['lat']) * 110574, (a['lng'] - b['lng']) * 111320 * k)


def reject(ssid):
    s = ssid.replace('\0', '').strip()
    if not s: return '隱藏網路'
    if '_nomap' in s.lower() or '_optout' in s.lower(): return '擁有者拒絕收錄'
    if HOTSPOT.search(s): return '疑似手機熱點'


def convert(start, locs, scans, ends, trim, max_acc):
    items, why, dropped = [], collections.Counter(), collections.defaultdict(set)
    usable = [l for l in locs if not l['mock'] and l.get('acc', 1e9) <= max_acc]
    for s in scans:
        mid = statistics.median(a['t'] for a in s['aps'])
        near = min(usable, key=lambda l: abs(l['t'] - mid), default=None)
        if near is None or abs(near['t'] - mid) > 2000: why['沒有可用的 GPS'] += 1; continue
        if trim > 0 and any(dist(near, e) <= trim for e in ends): why['靠近起點或終點'] += 1; continue
        ref = max(s['t'], near['t'])      # age 都以這個時間為準，所以不會出現負值
        aps = []
        for a in s['aps']:
            r = reject(a['ssid'])
            if r: dropped[r].add(a['mac']); continue
            aps.append({'macAddress': a['mac'], 'ssid': a['ssid'], 'signalStrength': a['dbm'], 'frequency': a['freq'], 'age': ref - a['t']})
        if len(aps) < 2: why['可用基地台少於 2 個'] += 1; continue
        pos = {'latitude': near['lat'], 'longitude': near['lng'], 'accuracy': round(near['acc'], 1), 'age': ref - near['t'], 'source': 'gps'}
        if 'alt' in near: pos['altitude'] = round(near['alt'], 1)
        if 'speed' in near: pos['speed'] = round(near['speed'], 2)
        items.append({'timestamp': start['unix_ms'] + ref - start['t'], 'position': pos, 'wifiAccessPoints': aps})
    return items, why, dropped


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('logs', nargs='+'); p.add_argument('--out', required=True)
    p.add_argument('--trim', type=float, default=50); p.add_argument('--max-acc', type=float, default=25)
    o = p.parse_args()
    data = [(f, *load(f)) for f in o.logs]
    ends = [e for _, _, locs, _ in data if locs for e in (locs[0], locs[-1])]
    os.makedirs(o.out, exist_ok=True)
    for f, start, locs, scans in data:
        items, why, dropped = convert(start, locs, scans, ends, o.trim, o.max_acc)
        name = os.path.join(o.out, os.path.splitext(os.path.basename(f))[0] + '.beacondb.json')
        with open(name, 'w', encoding='utf-8') as w: json.dump({'items': items}, w, ensure_ascii=False, indent=1)
        print(f"{name}\n  掃描：保留 {len(items)} / {len(scans)}，刪除原因 {dict(why)}")
        print(f"  基地台：保留 {len({a['macAddress'] for i in items for a in i['wifiAccessPoints']})} 個，刪除 { {k: len(v) for k, v in dropped.items()} }")


if __name__ == '__main__':
    main()
