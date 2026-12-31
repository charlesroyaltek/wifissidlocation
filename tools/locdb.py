#!/usr/bin/env python3
"""用「Wi-Fi 收點」的紀錄檔建立自己的 Wi-Fi 位置資料庫，並用它查詢房間或大略位置。

  建立：python3 tools/locdb.py build --db site.sqlite --labels labels.csv 紀錄檔 [...]
  查詢：python3 tools/locdb.py query --db site.sqlite --log 紀錄檔        （合併檔案裡最後 30 秒的掃描）
        nmcli -t -f BSSID,FREQ,SIGNAL,SSID dev wifi list --rescan no | python3 tools/locdb.py query --db site.sqlite --nmcli -
  測試：python3 tools/locdb.py evaluate --db site.sqlite --labels labels.csv 紀錄檔 [...]

1.2 版以上的「Wi-Fi 收點」會把地點名稱寫進紀錄檔，所以通常不需要 labels.csv。
沒有地點名稱的紀錄檔可以用 labels.csv 補上；欄位是 file,place,floor，內容會優先於紀錄檔裡的名稱。
有地點名稱的紀錄檔會當成室內房間，不使用 GPS；沒有地點名稱的紀錄檔會當成戶外資料，用 GPS 標示位置。
程式只使用 Python 標準函式庫，也不會連上網路。資料庫含有真實的基地台 MAC 位址，請不要提交到 git。"""
import argparse, collections, csv, json, math, os, re, sqlite3, statistics, sys
from to_beacondb import dist, load, reject

MISSING = -95        # 沒收到某個基地台時，當成這個訊號強度（dBm）
K = 7                # 比對最像的幾筆掃描
CAP = 15             # 單一基地台最多算多少差異（dB）。手機單次掃描會隨機漏掉基地台，連強訊號也會漏，所以不能讓少數漏掉的基地台主導結果
MIN_COMMON = 3       # 至少要有幾個共同的基地台才比較
MAX_DIFF = 10.5      # 訊號差異（dB）超過這個值，就不採用。目前只依照一個室內位置的資料訂定，收集多個房間後要重新檢查
STABLE_MS = 3 * 3600 * 1000     # 同一個地點前後至少隔這麼久都收得到，才算固定的基地台
WINDOW_MS = 30 * 1000            # 判斷室內房間時，合併最近這段時間內的掃描，降低單次掃描漏掉基地台和訊號跳動的影響
MIN_SCANS = 8        # 合併的掃描至少要有幾次；次數不夠時，改用單次掃描比對
MERGED_MAX_DIFF = 8.5           # 合併之後的差異（dB）超過這個值，就不採用。依照 2026-12-30 的 7 個室內地點訂定
MIN_SHARE = 0.6      # 同一個房間的權重要占多少，才回答是那個房間

SCHEMA = '''
create table source(name text primary key);
create table place(id integer primary key, name text, floor text, unique(name, floor));
create table scan(id integer primary key, source text, place integer references place, lat real, lng real, time integer);
create table unstable(mac text primary key);
create table ap(scan integer references scan, mac text, dbm integer);
create index ap_scan on ap(scan);'''


def usable(aps):
    """隱藏網路的 MAC 位址仍然可以比對，所以保留；擁有者拒絕收錄的基地台和疑似手機熱點則不使用"""
    return {a['mac'].lower(): a['dbm'] for a in aps if reject(a['ssid']) in (None, '隱藏網路')}


def merge(scans):
    """把多次掃描合併成一次：每個基地台取訊號中位數，並去掉一半以上掃描都收不到的基地台"""
    seen = collections.defaultdict(list)
    for q in scans:
        for m, d in q.items(): seen[m].append(d)
    return {m: statistics.median(v) for m, v in seen.items() if 2 * len(v) >= len(scans)}


def difference(q, aps):
    u = q.keys() | aps.keys()
    return math.sqrt(sum(min(CAP, abs(q.get(m, MISSING) - aps.get(m, MISSING))) ** 2 for m in u) / len(u))


def recent(scans, i):
    """第 i 次掃描，以及它之前 WINDOW_MS 以內的掃描"""
    return [s for s in scans[:i + 1] if scans[i]['t'] - s['t'] < WINDOW_MS]


def blocks(scans):
    """把一個房間的掃描切成不重複的 30 秒片段。結尾不足 MIN_SCANS 次的片段不使用；如果全部片段都不足，就全部保留"""
    out = collections.defaultdict(list)
    for s in scans: out[(s['t'] - scans[0]['t']) // WINDOW_MS].append(s)
    return [b for b in out.values() if len(b) >= MIN_SCANS] or list(out.values())


def read_labels(path):
    if not path: return {}
    with open(path, encoding='utf-8-sig', newline='') as f:
        return {r['file'].strip(): (r['place'].strip(), (r.get('floor') or '').strip()) for r in csv.DictReader(f)}


def label_of(name, start, labels):
    place = start.get('place', '').strip()
    return labels.get(name) or ((place, '') if place else None)


def nearest_fix(locs, s, max_acc=25):
    t = statistics.median(a['t'] for a in s['aps'])
    good = [l for l in locs if not l['mock'] and l.get('acc', 1e9) <= max_acc and abs(l['t'] - t) <= 2000]
    return min(good, key=lambda l: abs(l['t'] - t), default=None)


def build(db_path, labels, logs):
    if os.path.exists(db_path): sys.exit(f'{db_path} 已經存在，請換一個檔名或先移走舊檔')
    missing = set(labels) - {os.path.basename(f) for f in logs}
    if missing: sys.exit(f'labels.csv 列出的檔案沒有提供：{sorted(missing)}')
    db = sqlite3.connect(db_path); db.executescript(SCHEMA); count = collections.Counter()
    for f in logs:
        name = os.path.basename(f); start, locs, scans = load(f); place = None; label = label_of(name, start, labels)
        db.execute('insert into source values(?)', (name,))
        if label:
            db.execute('insert or ignore into place(name, floor) values(?,?)', label)
            place = db.execute('select id from place where name=? and floor=?', label).fetchone()[0]
        for s in scans:
            aps = usable(s['aps']); fix = None if place else nearest_fix(locs, s)
            if len(aps) < MIN_COMMON or not (place or fix): count['略過'] += 1; continue
            i = db.execute('insert into scan(source, place, lat, lng, time) values(?,?,?,?,?)', (name, place, fix and fix['lat'], fix and fix['lng'], start['unix_ms'] + s['t'] - start['t'])).lastrowid
            db.executemany('insert into ap values(?,?,?)', [(i, m, d) for m, d in aps.items()])
            count[' '.join(label).strip() if place else '戶外'] += 1
    once = mark_unstable(db); db.commit(); db.close(); return count, once


def mark_unstable(db):
    """找出不固定的基地台（例如同事的手機熱點）。只有隔了 STABLE_MS 以上重複收集過的地點才能判斷；
    在這些地點出現過，但整個資料庫裡前後出現的時間不到 STABLE_MS 的基地台，就不採用。
    回傳還沒有重複收集、因此無法判斷的地點"""
    span = {p: (n, d) for p, n, d in db.execute('select p.id, trim(p.name || " " || p.floor), max(s.time) - min(s.time) from place p join scan s on s.place = p.id group by p.id'.replace('"', "'"))}
    db.execute(f"""insert into unstable select a.mac from ap a join scan s on s.id = a.scan group by a.mac
                   having max(s.time) - min(s.time) < {STABLE_MS} and max(s.place in ({','.join(str(p) for p, (_, d) in span.items() if d >= STABLE_MS) or 'null'})) = 1""")
    return [n for n, d in span.values() if d < STABLE_MS]


class Locator:
    def __init__(self, path):
        if not os.path.exists(path): sys.exit(f'找不到資料庫 {path}')
        db = sqlite3.connect(path); self.sources = {r[0] for r in db.execute('select name from source')}
        aps = collections.defaultdict(dict)
        for i, m, d in db.execute('select scan, mac, dbm from ap where mac not in (select mac from unstable)'): aps[i][m] = d
        self.known = {m for a in aps.values() for m in a}
        self.scans = [(aps[i], (n, fl) if n is not None else None, lat, lng) for i, n, fl, lat, lng in
                      db.execute('select s.id, p.name, p.floor, s.lat, s.lng from scan s left join place p on p.id = s.place')]
        self.merged = []; by_source = collections.defaultdict(list)
        for i, src, n, fl, t in db.execute('select s.id, s.source, p.name, p.floor, s.time from scan s join place p on p.id = s.place order by s.source, s.time'): by_source[src, n, fl].append((t, aps[i]))
        for (_, n, fl), rows in by_source.items():
            t = rows[0][0]
            while t <= rows[-1][0]:         # 每段 30 秒，前後兩段重疊一半
                part = [a for x, a in rows if t <= x < t + WINDOW_MS]
                if len(part) >= 3: self.merged.append((merge(part), (n, fl)))
                t += WINDOW_MS // 2
        db.close()

    def locate_recent(self, scans):
        """scans 是最近一段時間的掃描，每個元素都是 {mac: dbm}，最新的放在最後。
        掃描次數足夠時，先用合併後的結果判斷房間；不像任何房間時，再用最新一次掃描估計戶外位置，因為走路時不適合合併"""
        if len(scans) < MIN_SCANS: return {**self.locate(scans[-1] if scans else {}), 'scans': 1}
        full = merge(scans); q = {m: d for m, d in full.items() if m in self.known}
        near = sorted(((difference(q, a), p, None, None) for a, p in self.merged if len(q.keys() & a.keys()) >= MIN_COMMON), key=lambda n: n[0])[:K]
        base = {'diff_db': near and round(near[0][0], 1) or None, 'known_ratio': round(len(q) / len(full), 2) if full else 0, 'scans': len(scans)}
        near = [n for n in near if n[0] <= MERGED_MAX_DIFF]
        if near: return self.vote(near, base)
        out = self.locate(scans[-1], outdoor_only=True)
        return {**out, 'scans': 1} if out['type'] == 'outdoor' else {'type': 'unknown', **base}

    def locate(self, q, outdoor_only=False):
        """q 是 {mac: dbm}。回傳 type 為 room、ambiguous、outdoor 或 unknown 的結果。
        spread_m 只表示參考點有多分散，不是定位誤差。known_ratio 是資料庫認得的基地台比例，
        比例很低時，使用者可能在沒有收集過的地方"""
        total_aps = len(q); q = {m: d for m, d in q.items() if m in self.known}      # 資料庫沒有的基地台（例如新開的手機熱點）不算差異
        known = round(len(q) / total_aps, 2) if total_aps else 0; near = []
        for aps, place, lat, lng in self.scans:
            if outdoor_only and place or len(q.keys() & aps.keys()) < MIN_COMMON: continue
            near.append((difference(q, aps), place, lat, lng))
        near = sorted(near, key=lambda n: n[0])[:K]
        best = near[0][0] if near else None
        near = [n for n in near if n[0] <= MAX_DIFF]
        if not near: return {'type': 'unknown', 'diff_db': best and round(best, 1), 'known_ratio': known}
        return self.vote(near, {'diff_db': round(best, 1), 'known_ratio': known})

    def vote(self, near, base):
        share = collections.Counter()
        for d, place, _, _ in near: share[place] += 1 / (d + 0.5)
        total = sum(share.values()); top, w = share.most_common(1)[0]
        indoor = 1 - share[None] / total
        if top is not None and w / total >= MIN_SHARE:
            return {'type': 'room', 'place': top[0], 'floor': top[1], 'confidence': round(w / total, 2), **base}
        if indoor >= 0.5:
            return {'type': 'ambiguous', 'candidates': [{'place': p[0], 'floor': p[1], 'confidence': round(v / total, 2)} for p, v in share.most_common() if p], **base}
        out = [(1 / (d + 0.5), {'lat': lat, 'lng': lng}) for d, place, lat, lng in near if place is None]; tw = sum(v for v, _ in out)
        pos = {k: sum(v * p[k] for v, p in out) / tw for k in ('lat', 'lng')}
        return {'type': 'outdoor', 'lat': round(pos['lat'], 6), 'lng': round(pos['lng'], 6), 'spread_m': round(max(dist(pos, p) for _, p in out)), **base}


def parse_nmcli(text):
    """讀取 nmcli -t -f BSSID,FREQ,SIGNAL,SSID 的輸出；SIGNAL 是百分比，只能約略換算成 dBm"""
    aps = []
    for line in text.replace('\\:', ':').splitlines():
        m = re.match(r'((?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}):\d+(?: MHz)?:(\d+):(.*)', line)
        if m: aps.append({'mac': m[1], 'dbm': round(int(m[2]) / 2 - 100), 'ssid': m[3]})
    return aps


def evaluate(loc, labels, logs):
    used = loc.sources & {os.path.basename(f) for f in logs}
    if used: sys.exit(f'這些檔案已經用來建立資料庫，不能再拿來測試：{sorted(used)}')
    table, errors = collections.defaultdict(collections.Counter), []
    for f in logs:
        name = os.path.basename(f); start, locs, scans = load(f); truth = label_of(name, start, labels)
        for used_scans in [recent(scans, i) for i in range(len(scans))] if not truth else blocks(scans):
            s = used_scans[-1]
            r = loc.locate_recent([usable(x['aps']) for x in used_scans]); name_of = lambda p: ' '.join((p['place'], p['floor'])).strip()
            label = {'room': lambda: name_of(r), 'ambiguous': lambda: '（不確定：' + '／'.join(sorted(map(name_of, r['candidates']))) + '）', 'outdoor': lambda: '（戶外）', 'unknown': lambda: '（不知道）'}[r['type']]()
            table[' '.join(truth).strip() if truth else '（戶外）'][label] += 1
            fix = nearest_fix(locs, s) if not truth and r['type'] == 'outdoor' else None
            if fix: errors.append(dist(fix, r))
    return table, sorted(errors)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter); sub = p.add_subparsers(dest='cmd', required=True)
    for c in ('build', 'evaluate'):
        s = sub.add_parser(c); s.add_argument('--db', required=True); s.add_argument('--labels'); s.add_argument('logs', nargs='+')
    s = sub.add_parser('query'); s.add_argument('--db', required=True); g = s.add_mutually_exclusive_group(required=True); g.add_argument('--log'); g.add_argument('--nmcli')
    o = p.parse_args()
    if o.cmd == 'build':
        count, once = build(o.db, read_labels(o.labels), o.logs)
        for k, v in count.items(): print(f'{k}：{v} 次掃描')
        if once: print(f"注意：以下地點沒有隔 {STABLE_MS // 3600000} 小時以上重複收集，無法找出不固定的基地台：{'、'.join(once)}")
    elif o.cmd == 'query':
        if o.log:
            scans = load(o.log)[2]
            if not scans: sys.exit('這個紀錄檔裡沒有 Wi-Fi 掃描')
            aps = [s['aps'] for s in recent(scans, len(scans) - 1)]
        else: aps = [parse_nmcli(sys.stdin.read() if o.nmcli == '-' else open(o.nmcli, encoding='utf-8').read())]
        print(json.dumps(Locator(o.db).locate_recent([usable(a) for a in aps]), ensure_ascii=False))
    else:
        table, errors = evaluate(Locator(o.db), read_labels(o.labels), o.logs)
        for truth, c in table.items():
            n = sum(c.values()); print(f'{truth}：判斷 {n} 次，正確 {c[truth]}（{100 * c[truth] / n:.0f}%）；回答 {dict(c.most_common())}')
        if errors: print(f'戶外距離誤差：中位數 {statistics.median(errors):.0f} 公尺，90% 在 {errors[int(.9 * (len(errors) - 1))]:.0f} 公尺內，共 {len(errors)} 次')


if __name__ == '__main__':
    main()
