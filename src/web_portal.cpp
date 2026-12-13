#include "web_portal.h"
#include <ArduinoJson.h>
#include "event_bus.h"
#include "network_manager.h"

WebServer server(80);
static bool webServerRunning = false;

static void sendSetupHtml();

// 极简 Captive Portal Wi-Fi 配网页（约 5KB，取代原先 2,500+ 行重型内嵌网页）
// 无需设置管理员密码、无需手抄 Token、默认自动发现局域网服务端！
const char SETUP_HTML[] PROGMEM = R"rawliteral(
<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
  <title>SmartDesk · 极简配网</title>
  <style>
    :root{--bg:#f4f6fb;--card:#fff;--sub:#f8fafc;--t:#0f172a;--t2:#475569;--bd:#e2e8f0;--p:#2563eb;--ok:#16a34a;--err:#dc2626;}
    @media(prefers-color-scheme:dark){:root{--bg:#0b0f17;--card:#141b29;--sub:#1c2538;--t:#f1f5f9;--t2:#94a3b8;--bd:#26324a;--p:#3b82f6;--ok:#4ade80;--err:#f87171;}}
    *{box-sizing:border-box;margin:0;padding:0}
    body{background:var(--bg);color:var(--t);font-family:-apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;padding:20px 16px 36px;line-height:1.5}
    .w{max-width:420px;margin:0 auto}
    h1{font-size:20px;text-align:center;margin-bottom:4px}
    .sub{font-size:13px;color:var(--t2);text-align:center;margin-bottom:16px}
    .card{background:var(--card);border:1px solid var(--bd);border-radius:16px;padding:16px;margin-bottom:12px}
    .row{display:flex;align-items:center;justify-content:space-between;margin-bottom:10px}
    .list{border:1px solid var(--bd);border-radius:12px;background:var(--sub);max-height:220px;overflow:auto}
    .net{width:100%;border:none;border-bottom:1px solid var(--bd);background:transparent;color:var(--t);padding:11px 12px;display:flex;justify-content:space-between;align-items:center;font-size:15px;cursor:pointer;text-align:left}
    .net:last-child{border-bottom:none}
    .net.sel{background:rgba(37,99,235,.14);color:var(--p);font-weight:600}
    label{display:block;font-size:13px;font-weight:600;color:var(--t2);margin:10px 0 6px}
    input{width:100%;height:44px;padding:0 12px;border-radius:10px;border:1px solid var(--bd);background:var(--sub);color:var(--t);font-size:15px;outline:none}
    input:focus{border-color:var(--p)}
    .btn{width:100%;height:46px;border:none;border-radius:12px;background:var(--p);color:#fff;font-size:15px;font-weight:600;cursor:pointer;margin-top:14px}
    .btn:disabled{opacity:.6}
    .ghost{border:none;background:transparent;color:var(--p);font-size:13px;font-weight:600;cursor:pointer}
    .msg{font-size:13px;margin-top:10px;min-height:18px}
    .ok{color:var(--ok)} .err{color:var(--err)}
    details{font-size:13px;color:var(--t2)}
    summary{cursor:pointer;font-weight:600;color:var(--t)}
    .tip{font-size:12px;color:var(--t2);text-align:center;margin-top:10px}
  </style>
</head>
<body>
<div class="w">
  <h1>SmartDesk 极简配网</h1>
  <div class="sub">只需连接 2.4GHz Wi-Fi，其余全在统一控制台一键配置</div>

  <div class="card">
    <div class="row">
      <strong>附近 Wi-Fi（2.4GHz）</strong>
      <button class="ghost" id="scanBtn" onclick="scan()">重新扫描</button>
    </div>
    <div id="list" class="list"><div style="padding:18px;text-align:center;font-size:13px;color:var(--t2)">正在扫描...</div></div>

    <label for="ssid">Wi-Fi 名称（可点击上方选择或手动输入）</label>
    <input id="ssid" placeholder="请输入 2.4GHz Wi-Fi 名称" autocomplete="off">

    <label for="pass">Wi-Fi 密码（开放网络留空）</label>
    <input id="pass" type="password" placeholder="请输入 Wi-Fi 密码" autocomplete="off">

    <details style="margin-top:12px">
      <summary>高级选项（远程公网服务端，局域网部署无需填写）</summary>
      <label for="srv">自定义 SmartDesk Server 地址（默认自动发现）</label>
      <input id="srv" placeholder="留空自动发现，或填 https://desk.example.com" autocomplete="off">
    </details>

    <div id="msg" class="msg"></div>
    <button class="btn" id="saveBtn" onclick="save()">保存并连接 Wi-Fi</button>
  </div>

  <div class="tip">
    连上 Wi-Fi 后屏幕将自动显示 6 位激活码<br>
    若系统弹窗意外关闭，直接在手机浏览器访问 192.168.4.1 即可
  </div>
</div>
<script>
let openSelected = false;
async function loadCfg(){
  try{
    const r = await (await fetch('/api/portal_info')).json();
    if(r.wifi_ssid) document.getElementById('ssid').value = r.wifi_ssid;
    if(r.server_url) document.getElementById('srv').value = r.server_url;
    if(r.last_error) showMsg(r.last_error, 'err');
  }catch(e){}
}
function showMsg(t, cls){ const m=document.getElementById('msg'); m.className='msg '+(cls||''); m.textContent=t||''; }
function renderNets(nets){
  const l=document.getElementById('list');
  if(!nets || !nets.length){ l.innerHTML='<div style="padding:16px;text-align:center;font-size:13px">暂未扫描到网络，可点击右上角重新扫描或手动输入</div>'; return; }
  l.innerHTML='';
  nets.forEach(n=>{
    const btn=document.createElement('button');
    btn.type='button'; btn.className='net';
    btn.innerHTML=`<span>${n.secure?'🔒 ':'🔓 '}${n.ssid.replace(/[<>&]/g,'')}</span><span style="font-size:12px;opacity:.7">${n.rssi} dBm</span>`;
    btn.onclick=()=>{
      document.getElementById('ssid').value=n.ssid;
      openSelected = !n.secure;
      document.querySelectorAll('.net').forEach(x=>x.classList.remove('sel'));
      btn.classList.add('sel');
      if(n.secure) document.getElementById('pass').focus();
    };
    l.appendChild(btn);
  });
}
async function loadCachedNets(){
  try{
    const d = await (await fetch('/api/wifi_scan_results')).json();
    renderNets(d.networks || []);
  }catch(e){ renderNets([]); }
}
async function scan(){
  const b=document.getElementById('scanBtn'), l=document.getElementById('list');
  b.disabled=true; b.textContent='扫描中...';
  try{
    await fetch('/api/wifi_scan_start');
    let d=null;
    for(let i=0;i<18;i++){
      await new Promise(r=>setTimeout(r,500));
      d = await (await fetch('/api/wifi_scan_results')).json();
      if(!d.running) break;
    }
    renderNets((d && d.networks) || []);
  }catch(e){ l.innerHTML='<div style="padding:16px;text-align:center;font-size:13px">扫描超时，可直接手动输入 Wi-Fi 名称</div>'; }
  finally{ b.disabled=false; b.textContent='重新扫描'; }
}
async function save(){
  const ssid=document.getElementById('ssid').value.trim();
  const pass=document.getElementById('pass').value;
  const server_url=document.getElementById('srv').value.trim();
  if(!ssid) return showMsg('请选择或输入 Wi-Fi 名称','err');
  const b=document.getElementById('saveBtn'); b.disabled=true; showMsg('正在保存配置...','ok');
  try{
    const res = await fetch('/api/wifi_save',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({ssid,pass,server_url,open_network:openSelected && !pass})});
    const d = await res.json();
    if(d.status==='ok'){ showMsg('✅ 已保存！设备正在重启并连接 Wi-Fi，请观察屏幕。','ok'); }
    else { showMsg(d.msg||'保存失败','err'); b.disabled=false; }
  }catch(e){ showMsg('✅ 指令已发送，设备正在重启连接 Wi-Fi！','ok'); }
}
loadCfg(); loadCachedNets();
</script>
</body>
</html>
)rawliteral";

static void sendSetupHtml() {
  server.sendHeader("Cache-Control", "no-store, no-cache, must-revalidate");
  server.sendHeader("Connection", "close");
  server.send_P(200, "text/html", SETUP_HTML);
}

static void redirectToPortal() {
  server.sendHeader("Location", "http://192.168.4.1/", true);
  server.sendHeader("Cache-Control", "no-store");
  server.sendHeader("Connection", "close");
  server.send(302, "text/plain", "");
}

void setupWebServer() {
  if (webServerRunning) return;

  server.on("/", HTTP_GET, []() {
    markPortalClientActivity();
    sendSetupHtml();
  });

  auto handleProbe = []() {
    markPortalClientActivity();
    redirectToPortal();
  };
  server.on("/hotspot-detect.html", HTTP_GET, handleProbe);
  server.on("/generate_204", HTTP_GET, handleProbe);
  server.on("/gen_204", HTTP_GET, handleProbe);
  server.on("/ncsi.txt", HTTP_GET, handleProbe);
  server.on("/connecttest.txt", HTTP_GET, handleProbe);
  server.on("/canonical.html", HTTP_GET, handleProbe);
  server.on("/redirect", HTTP_GET, handleProbe);

  server.on("/api/portal_info", HTTP_GET, []() {
    markPortalClientActivity();
    JsonDocument doc;
    doc["device_id"] = getDeviceId();
    doc["firmware_version"] = FIRMWARE_VERSION;
    doc["wifi_ssid"] = wifiSsid;
    doc["server_url"] = getCustomServerUrl();
    doc["last_error"] = getLastWifiFailReason();
    String out;
    serializeJson(doc, out);
    server.send(200, "application/json", out);
  });

  server.on("/api/wifi_scan_start", HTTP_GET, []() {
    markPortalClientActivity();
    startWifiScanAsync();
    server.send(200, "application/json", getWifiScanAsyncStatusJson());
  });

  server.on("/api/wifi_scan_results", HTTP_GET, []() {
    markPortalClientActivity();
    server.send(200, "application/json", getWifiScanAsyncStatusJson());
  });

  server.on("/api/wifi_save", HTTP_POST, []() {
    markPortalClientActivity();
    String ssid = "";
    String pass = "";
    String srv = "";
    bool openNet = false;
    if (server.hasArg("plain")) {
      JsonDocument doc;
      if (!deserializeJson(doc, server.arg("plain"))) {
        ssid = doc["ssid"] | "";
        pass = doc["pass"] | "";
        srv = doc["server_url"] | "";
        openNet = doc["open_network"] | false;
      }
    }
    ssid.trim();
    srv.trim();
    if (ssid.length() == 0) {
      server.send(400, "application/json", "{\"status\":\"error\",\"msg\":\"Wi-Fi 名称不能为空\"}");
      return;
    }
    bool updatePass = openNet || (pass.length() > 0) || (ssid != wifiSsid);
    if (openNet) pass = "";

    if (!saveWifiPortalConfig(ssid, pass, srv, updatePass)) {
      server.send(500, "application/json", "{\"status\":\"error\",\"msg\":\"写入闪存失败，请重试\"}");
      return;
    }
    server.send(200, "application/json", "{\"status\":\"ok\",\"msg\":\"保存成功，正在重启连接\"}");
    scheduleSystemRestart(1200);
  });

  server.onNotFound([]() {
    markPortalClientActivity();
    String host = server.hostHeader();
    if (host.length() > 0 && host != "192.168.4.1" && host != "192.168.4.1:80") {
      redirectToPortal();
      return;
    }
    sendSetupHtml();
  });

  if (WiFi.getMode() == WIFI_OFF) WiFi.mode(WIFI_STA);
  server.begin();
  webServerRunning = true;
}

void stopWebServer() {
  if (!webServerRunning) return;
  server.stop();
  webServerRunning = false;
}

void handleWebClient() {
  if (webServerRunning) server.handleClient();
}
