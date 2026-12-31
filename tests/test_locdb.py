"""用虛構的基地台測試 tools/locdb.py。執行方式：python3 -m unittest discover tests"""
import json, math, os, random, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
import locdb

APS = [(f'02:00:00:00:00:{i:02x}', (i * 37) % 120, (i * 53) % 60) for i in range(30)]     # 虛構基地台的位置（公尺）


def scan(x, y, t, rnd, prefix=''):
    aps = []
    for mac, ax, ay in APS:
        dbm = round(-35 - 28 * math.log10(max(1, math.hypot(x - ax, y - ay))) + rnd.gauss(0, 3))
        if dbm > -92: aps.append({'mac': prefix + mac[len(prefix):], 'ssid': 'ap', 'dbm': dbm, 'freq': 2412, 't': t - 500})
    return {'type': 'scan', 't': t, 'aps': aps}


def write(d, name, points, seed, gps=False, prefix='', hours=0, extra=(), place=''):
    rnd = random.Random(seed); rows = [{'type': 'start', 'unix_ms': 1700000000000 + hours * 3600000, 'place': place, 't': 0}]
    for i, (x, y) in enumerate(points):
        t = 3000 * (i + 1)
        if gps: rows.append({'type': 'loc', 't': t - 500, 'lat': y / 110574, 'lng': x / 111320, 'acc': 4.0, 'mock': False})
        rows.append(scan(x, y, t, rnd, prefix)); rows[-1]['aps'] += [{'mac': m, 'ssid': 'my-own-name', 'dbm': -45, 'freq': 2437, 't': t - 500} for m in extra]
    p = os.path.join(d, name)
    with open(p, 'w', encoding='utf-8') as f: f.writelines(json.dumps(r) + '\n' for r in rows)
    return p


class LocdbTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); d = self.d = self.tmp.name
        self.labels = {'a.txt': ('會議室 A', '2F'), 'b.txt': ('會議室 B', '2F')}
        logs = [write(d, 'a.txt', [(10, 10)] * 15, 1), write(d, 'b.txt', [(45, 40)] * 15, 2), write(d, 'walk.txt', [(70 + i * 2, 5) for i in range(25)], 3, gps=True)]
        self.db = os.path.join(d, 'x.sqlite'); locdb.build(self.db, self.labels, logs); self.loc = locdb.Locator(self.db)

    def tearDown(self): self.tmp.cleanup()

    def test_rooms_and_outdoor(self):
        t = [write(self.d, 'a2.txt', [(11, 9)] * 10, 11), write(self.d, 'b2.txt', [(44, 41)] * 10, 12), write(self.d, 'walk2.txt', [(71 + i * 4, 5) for i in range(12)], 13, gps=True)]
        table, err = locdb.evaluate(self.loc, {'a2.txt': ('會議室 A', '2F'), 'b2.txt': ('會議室 B', '2F')}, t)
        self.assertEqual(dict(table['會議室 A 2F']), {'會議室 A 2F': 1}); self.assertEqual(dict(table['會議室 B 2F']), {'會議室 B 2F': 1})     # 10 次掃描合併成一次判斷
        self.assertGreaterEqual(table['（戶外）']['（戶外）'], 11); self.assertLess(err[len(err) // 2], 10)

    def test_new_hotspots_do_not_change_the_answer(self):
        hot = [f'06:00:00:00:01:{i:02x}' for i in range(15)]
        table, _ = locdb.evaluate(self.loc, {'a3.txt': ('會議室 A', '2F')}, [write(self.d, 'a3.txt', [(10, 11)] * 10, 21, extra=hot)])
        self.assertEqual(dict(table['會議室 A 2F']), {'會議室 A 2F': 1})

    def test_hotspot_seen_in_one_session_is_dropped(self):
        hot = '06:00:00:00:02:01'; db = os.path.join(self.d, 'y.sqlite')
        logs = [write(self.d, 'm.txt', [(10, 10)] * 5, 31, extra=[hot]), write(self.d, 'n.txt', [(10, 10)] * 5, 32, hours=5)]
        _, once = locdb.build(db, {'m.txt': ('A', ''), 'n.txt': ('A', '')}, logs)
        known = locdb.Locator(db).known; self.assertEqual(once, []); self.assertNotIn(hot, known); self.assertGreater(len(known), 10)

    def test_place_name_inside_the_log(self):
        db = os.path.join(self.d, 'z.sqlite'); loc_ok = write(self.d, 'q.txt', [(10, 10)] * 5, 42, place='2F A')
        locdb.build(db, {}, [write(self.d, 'p.txt', [(10, 10)] * 8, 41, place='2F A')])
        table, _ = locdb.evaluate(locdb.Locator(db), {}, [loc_ok]); self.assertEqual(dict(table['2F A']), {'2F A': 1})

    def test_merge_ignores_dropouts_and_brief_aps(self):
        scans = [{'a': -50, 'b': -60}, {'a': -54}, {'a': -52, 'b': -62}, {'a': -90, 'b': -61, 'c': -40}]
        self.assertEqual(locdb.merge(scans), {'a': -53, 'b': -61})

    def test_merged_scans_reject_a_place_that_was_never_recorded(self):
        rnd = random.Random(7); far = [locdb.usable(scan(100, 58, 3000 * i + 3000, rnd)['aps']) for i in range(10)]; here = [locdb.usable(scan(10, 10, 3000 * i + 3000, rnd)['aps']) for i in range(10)]
        self.assertIn(self.loc.locate_recent(far)['type'], ('unknown', 'outdoor'))     # 不可以說成任何一個房間
        r = self.loc.locate_recent(here); self.assertEqual((r['type'], r['place'], r['scans']), ('room', '會議室 A', 10))
        self.assertEqual(self.loc.locate_recent(here[:1])['scans'], 1); self.assertEqual(self.loc.locate_recent([])['type'], 'unknown')

    def test_two_places_with_the_same_signals_are_ambiguous(self):
        db = os.path.join(self.d, 'w.sqlite'); logs = [write(self.d, f'{n}.txt', [(10, 10)] * 40, i, place=n) for i, n in ((51, '會議室 C'), (52, '會議室 D'))]
        locdb.build(db, {}, logs); rnd = random.Random(53)
        r = locdb.Locator(db).locate_recent([locdb.usable(scan(10, 10, 3000 * i, rnd)['aps']) for i in range(10)])
        self.assertIn(r['type'], ('ambiguous', 'room')); self.assertLess(r.get('confidence', 0), 0.9)

    def test_unknown(self):
        self.assertEqual(self.loc.locate({})['type'], 'unknown')
        self.assertEqual(self.loc.locate({f'06:00:00:00:00:{i:02x}': -50 for i in range(9)})['type'], 'unknown')

    def test_training_data_is_refused(self):
        with self.assertRaises(SystemExit): locdb.evaluate(self.loc, self.labels, [os.path.join(self.d, 'a.txt')])

    def test_existing_db_is_kept(self):
        with self.assertRaises(SystemExit): locdb.build(self.db, {}, [])

    def test_filter_and_nmcli(self):
        aps = locdb.parse_nmcli('02\\:00\\:00\\:00\\:00\\:01:2412 MHz:80:ap:x\n02:00:00:00:00:02:5180 MHz:60:\n02:00:00:00:00:03:2412 MHz:60:home_nomap\n')
        self.assertEqual(locdb.usable(aps), {'02:00:00:00:00:01': -60, '02:00:00:00:00:02': -70})


if __name__ == '__main__':
    unittest.main()
