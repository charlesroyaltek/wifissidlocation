package tw.poc.wifilog;

import android.Manifest;
import android.app.Activity;
import android.content.*;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.location.*;
import android.net.Uri;
import android.net.wifi.*;
import android.os.*;
import android.provider.MediaStore;
import android.provider.Settings;
import android.view.*;
import android.widget.*;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.text.SimpleDateFormat;
import java.util.*;
import org.json.*;

/** 走路時同時記錄 GPS 與 Wi-Fi 掃描。每行一筆 JSON，時間都用開機後毫秒，沒有網路權限，資料不會自動送出。 */
public class MainActivity extends Activity implements LocationListener {
    private final Handler h = new Handler(Looper.getMainLooper());
    private WifiManager wifi;
    private LocationManager lm;
    private TextView status;
    private Button go, share;
    private Writer out;
    private File cur;
    private Uri saved;
    private boolean on;
    private int nLoc, nScan, nRefused, lastAps;
    private long lastLoc, lastScan, tStart;
    private float acc = -1;
    private final Set<String> seen = new HashSet<>();
    private final Map<String, Long> stamp = new HashMap<>();   // 每個基地台上次的時間，避免重複記錄舊結果

    private final BroadcastReceiver rx = new BroadcastReceiver() {
        @Override public void onReceive(Context c, Intent i) {
            if (!on || !i.getBooleanExtra(WifiManager.EXTRA_RESULTS_UPDATED, false)) return;
            record();
            h.removeCallbacks(scan);
            h.postDelayed(scan, throttled() ? 30000 : 1000);
        }
    };
    private final Runnable scan = new Runnable() {
        @Override public void run() {
            if (!on) return;
            boolean ok = wifi.startScan();
            if (!ok) nRefused++;
            h.postDelayed(this, ok && !throttled() ? 12000 : 30000);   // 沒收到結果時的後備重試
        }
    };
    private final Runnable tick = new Runnable() {
        @Override public void run() { show(); h.postDelayed(this, 1000); }
    };

    private boolean throttled() { return Build.VERSION.SDK_INT < 30 || wifi.isScanThrottleEnabled(); }

    @Override protected void onCreate(Bundle b) {
        super.onCreate(b);
        wifi = (WifiManager) getApplicationContext().getSystemService(WIFI_SERVICE);
        lm = (LocationManager) getSystemService(LOCATION_SERVICE);
        LinearLayout v = new LinearLayout(this);
        v.setOrientation(LinearLayout.VERTICAL);
        int p = (int) (16 * getResources().getDisplayMetrics().density);
        v.setPadding(p, p, p, p);
        status = new TextView(this);
        status.setTextSize(18);
        go = new Button(this);
        go.setTextSize(22);
        go.setMinHeight(p * 5);
        go.setOnClickListener(x -> { if (on) stop(); else start(); });
        share = new Button(this);
        share.setText("分享紀錄檔");
        share.setOnClickListener(x -> share());
        v.addView(go); v.addView(share); v.addView(status);
        ScrollView s = new ScrollView(this);
        s.addView(v);
        setContentView(s);
        recover();
        registerReceiver(rx, new IntentFilter(WifiManager.SCAN_RESULTS_AVAILABLE_ACTION));
        h.post(tick);
    }

    /** 程式在背景時系統會拒絕掃描，回到畫面就立刻重新掃描，不等 30 秒的後備重試 */
    @Override protected void onResume() {
        super.onResume();
        if (on) { h.removeCallbacks(scan); h.post(scan); }
    }

    @Override protected void onDestroy() {
        if (on) stop();
        h.removeCallbacksAndMessages(null);
        unregisterReceiver(rx);
        super.onDestroy();
    }

    private void toast(String s) { Toast.makeText(this, s, Toast.LENGTH_LONG).show(); }

    private void start() {
        if (checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_COARSE_LOCATION}, 1);
            return;
        }
        if (!lm.isProviderEnabled(LocationManager.GPS_PROVIDER)) {
            toast("請先開啟定位服務");
            startActivity(new Intent(Settings.ACTION_LOCATION_SOURCE_SETTINGS));
            return;
        }
        if (!wifi.isWifiEnabled()) {
            toast("請先開啟 Wi-Fi");
            startActivity(new Intent(Settings.Panel.ACTION_WIFI));
            return;
        }
        try {
            cur = new File(getFilesDir(), "wifi_log_" + new SimpleDateFormat("yyyyMMdd_HHmmss", Locale.US).format(new Date()) + ".txt");
            out = new OutputStreamWriter(new FileOutputStream(cur), StandardCharsets.UTF_8);
            nLoc = nScan = nRefused = lastAps = 0; lastLoc = lastScan = 0; acc = -1; seen.clear(); stamp.clear(); saved = null;
            on = true;
            tStart = SystemClock.elapsedRealtime();
            write(new JSONObject().put("type", "start").put("version", 1).put("unix_ms", System.currentTimeMillis())
                .put("t", tStart).put("model", Build.MODEL).put("sdk", Build.VERSION.SDK_INT).put("throttled", throttled()));
            lm.requestLocationUpdates(LocationManager.GPS_PROVIDER, 0, 0, this, Looper.getMainLooper());   // 0：每一筆 GPS 定位都收。設 1000 時，間隔略短於 1 秒的定位點會被系統濾掉
            getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
            h.post(scan);
        } catch (IOException | JSONException | SecurityException e) {
            on = false;
            toast("無法開始：" + e.getMessage());
        }
        show();
    }

    @Override public void onRequestPermissionsResult(int code, String[] perms, int[] r) {
        if (checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED) start();
        else toast("需要「精確位置」權限，才能讀 GPS 和掃描 Wi-Fi");
    }

    private void stop() {
        on = false;
        h.removeCallbacks(scan);
        lm.removeUpdates(this);
        getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        try { out.close(); } catch (IOException e) { toast("關閉檔案失敗：" + e.getMessage()); }
        export(cur);
        show();
    }

    private void write(JSONObject o) {
        try { out.write(o.toString() + "\n"); out.flush(); }
        catch (IOException e) { toast("寫入失敗：" + e.getMessage()); }
    }

    @Override public void onLocationChanged(Location l) {
        if (!on) return;
        try {
            JSONObject o = new JSONObject().put("type", "loc").put("t", l.getElapsedRealtimeNanos() / 1000000)
                .put("lat", l.getLatitude()).put("lng", l.getLongitude()).put("mock", l.isFromMockProvider());
            if (l.hasAccuracy()) o.put("acc", (double) l.getAccuracy());
            if (l.hasAltitude()) o.put("alt", l.getAltitude());
            if (l.hasSpeed()) o.put("speed", (double) l.getSpeed());
            write(o);
            nLoc++; lastLoc = SystemClock.elapsedRealtime(); acc = l.hasAccuracy() ? l.getAccuracy() : -1;
        } catch (JSONException e) { toast("GPS 紀錄錯誤：" + e.getMessage()); }
    }
    @Override public void onProviderDisabled(String p) { toast("GPS 已關閉"); }
    @Override public void onProviderEnabled(String p) { }
    @Override public void onStatusChanged(String p, int s, Bundle b) { }

    private void record() {
        try {
            JSONArray a = new JSONArray();
            for (ScanResult r : wifi.getScanResults()) {
                long t = r.timestamp / 1000;
                Long old = stamp.put(r.BSSID, t);
                if (old != null && old >= t) continue;
                a.put(new JSONObject().put("mac", r.BSSID).put("ssid", r.SSID == null ? "" : r.SSID)
                    .put("dbm", r.level).put("freq", r.frequency).put("t", t));
                seen.add(r.BSSID);
            }
            if (a.length() == 0) return;
            write(new JSONObject().put("type", "scan").put("t", SystemClock.elapsedRealtime()).put("aps", a));
            nScan++; lastAps = a.length(); lastScan = SystemClock.elapsedRealtime();
        } catch (SecurityException | JSONException e) { toast("掃描紀錄錯誤：" + e.getMessage()); }
    }

    private void show() {
        long now = SystemClock.elapsedRealtime();
        go.setText(on ? "停止並存檔" : "開始記錄");
        share.setEnabled(!on && saved != null);
        StringBuilder s = new StringBuilder();
        if (on) {
            s.append("記錄中 ").append((now - tStart) / 1000).append(" 秒，請保持這個畫面開著\n\n");
            boolean gps = lastLoc > 0 && now - lastLoc < 5000;
            s.append("GPS：").append(!gps ? "還沒定位，請到空曠處等一下" : String.format(Locale.US, "誤差約 %.0f 公尺%s", acc, acc > 15 ? "，偏大，先等一下再走" : "，可以走了")).append("\n");
            s.append("GPS 筆數：").append(nLoc).append("\n");
            s.append("Wi-Fi 掃描：").append(nScan).append(" 次，上次 ").append(lastAps).append(" 個基地台");
            if (lastScan > 0) s.append("，").append((now - lastScan) / 1000).append(" 秒前");
            s.append("\n不同基地台：").append(seen.size()).append("\n");
            if (nRefused > 0) s.append("系統拒絕掃描：").append(nRefused).append(" 次\n");
            status.setTextColor(gps && acc <= 15 ? Color.rgb(0, 110, 50) : Color.rgb(180, 60, 0));
        } else {
            status.setTextColor(Color.DKGRAY);
            if (saved != null) {
                s.append("已存到「下載」資料夾：").append(cur.getName()).append("\n");
                if (nLoc + nScan > 0) s.append("GPS ").append(nLoc).append(" 筆，Wi-Fi ").append(nScan).append(" 次\n");   // 補存的舊檔沒有計數，不顯示 0
            }
        }
        if (throttled()) s.append("\n掃描被系統限速，約 30 秒一次。請到「開發人員選項」關閉「Wi-Fi 掃描調節」，就會變成幾秒一次。\n");
        status.setText(s);
    }

    /** 上次若沒有正常停止，把留下的檔案補存出來 */
    private void recover() {
        File[] f = getFilesDir().listFiles((d, n) -> n.startsWith("wifi_log_") && n.endsWith(".txt"));
        if (f == null || f.length == 0) return;
        Arrays.sort(f);
        for (File x : f) { cur = x; export(x); }
        toast("已補存上次沒有正常結束的紀錄");
    }

    private void export(File f) {
        ContentValues v = new ContentValues();
        v.put(MediaStore.Downloads.DISPLAY_NAME, f.getName());
        v.put(MediaStore.Downloads.MIME_TYPE, "text/plain");
        Uri u = null;
        try {
            u = getContentResolver().insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, v);
            if (u == null) throw new IOException("無法建立檔案");
            try (OutputStream o = getContentResolver().openOutputStream(u)) { Files.copy(f.toPath(), o); }
            saved = u;
            f.delete();   // 已經有「下載」裡的那一份
        } catch (IOException | RuntimeException e) {
            if (u != null) getContentResolver().delete(u, null, null);
            toast("存檔失敗，原始紀錄仍保留在程式內：" + e.getMessage());
        }
    }

    private void share() {
        Intent i = new Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_STREAM, saved)
            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
        i.setClipData(ClipData.newRawUri("", saved));
        startActivity(Intent.createChooser(i, "分享紀錄檔"));
    }
}
