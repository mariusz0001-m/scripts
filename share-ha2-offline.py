#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import json
import asyncio
import websockets
import requests
from datetime import datetime, timezone

# --- KONFIG -> DODAJ SWOJ HOST IP I TOKEN, POZNIEJ WARTO TOKEN ZAPISAC BEZPIECZNIEJ JAKO NP. ENV: TOKEN = os.getenv("HA_TOKEN", "") ---
HOST = ""
WS_URL = f"ws://{HOST}:8123/api/websocket"
BASE_URL = f"http://{HOST}:8123"
TOKEN = (
    ""
)

HTML_OUT = r"C:\ha_minicard.html"
HISTORY_JSON = r"C:\ha_minicard_history.json"
HISTORY_MAX = 100
INTERVAL_SECONDS = 10 * 60

# ====== UTIL ======
def _parse_iso_dt(dt_str: str):
    if not dt_str:
        return None
    s = dt_str.strip()
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            local = dt.astimezone()
            dt = dt.replace(tzinfo=local.tzinfo).astimezone(timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)
        return dt
    except Exception:
        return None

def _ago_minutes(dt_aware_utc):
    if not dt_aware_utc:
        return None
    now = datetime.now(timezone.utc)
    delta = now - dt_aware_utc
    return max(0, int(delta.total_seconds() // 60))

def _fmt_seen_suffix(minutes):
    if minutes is None:
        return ""
    if minutes < 60:
        return f" (~{minutes} min temu)"
    hours = minutes // 60
    return f" (~{hours} h temu)"

def _fmt_age_short(minutes):
    if minutes is None:
        return ""
    return f"{minutes//60}h" if minutes >= 60 else f"{minutes}m"

def normalize_name(d):
    return (d.get("user_given_name") or d.get("name") or "?").strip()

def ha_get_states():
    url = f"{BASE_URL}/api/states"
    headers = {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}
    resp = requests.get(url, headers=headers, timeout=10)
    resp.raise_for_status()
    return resp.json()

# ====== ZHA (WebSocket) ======
async def zha_get_devices():
    try:
        async with websockets.connect(WS_URL, ping_interval=None, close_timeout=2) as ws:
            await ws.recv()  # hello
            await ws.send(json.dumps({"type": "auth", "access_token": TOKEN}))
            auth = json.loads(await ws.recv())
            if auth.get("type") != "auth_ok":
                print("❌ Błąd autoryzacji WS:", auth)
                return []
            await ws.send(json.dumps({"id": 1, "type": "zha/devices"}))
            while True:
                msg = json.loads(await ws.recv())
                if msg.get("id") == 1:
                    if msg.get("success"):
                        return msg["result"]
                    else:
                        print("❌ Błąd odpowiedzi ZHA:", msg)
                        return []
    except Exception as e:
        print(f"❌ Błąd połączenia WS: {e}")
        return []

# ====== KLASYFIKACJE ======
def is_moisture(entity):
    eid = entity.get("entity_id","")
    attrs = entity.get("attributes",{}) or {}
    return eid.startswith("binary_sensor.") and (
        attrs.get("device_class") == "moisture" or "moisture" in eid or "zalania" in eid
    )

def is_motion_or_occupancy(entity):
    eid = entity.get("entity_id","")
    attrs = entity.get("attributes",{}) or {}
    if not eid.startswith("binary_sensor."):
        return False
    dc = (attrs.get("device_class") or "").lower()
    return dc in ("motion", "occupancy")

def is_light(entity):
    return entity.get("entity_id","").startswith("light.")

def pick_preferred_motion(entities):
    occ = [e for e in entities if (e.get("attributes") or {}).get("device_class") == "occupancy"]
    return occ[0] if occ else entities[0]

def moisture_to_online(state: str) -> str:
    return "ONLINE" if str(state).lower() == "off" else "OFFLINE"

# ====== HISTORIA JSON ======
def _load_history():
    try:
        with open(HISTORY_JSON, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, list):
                return data
    except FileNotFoundError:
        return []
    except Exception as e:
        print(f"⚠️ Nie udało się wczytać historii: {e}")
    return []

def _save_history_entry(entry: dict):
    hist = _load_history()
    hist.append(entry)
    if len(hist) > HISTORY_MAX:
        hist = hist[-HISTORY_MAX:]
    try:
        with open(HISTORY_JSON, "w", encoding="utf-8") as f:
            json.dump(hist, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"❌ JSON write error: {e}")

# ====== HTML (lista + tabela historii per czujnik) ======
def _html(current_li, table_html):
    cur_items = "\n".join(current_li)
    return f"""<!doctype html>
<html lang="pl">
<meta charset="utf-8">
<title>HA mini</title>
<style>
  :root {{ color-scheme: dark; }}
  html, body {{
    margin: 0; padding: 0;
    background: #0b0f16;
    color: #e5e7eb;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace;
  }}
  .card {{
    width: 750px;
    background: #0f172a;
    border: 1px solid #1f2937;
    border-radius: 12px;
    box-shadow: 0 6px 18px rgba(0,0,0,.45), inset 0 0 0 1px rgba(255,255,255,.03);
    padding: 10px;
    margin: 8px;
  }}
  ul {{ list-style: none; padding: 0; margin: 0; font-size: 11px; line-height: 1.25; }}
  li {{ margin-bottom: 4px; white-space: nowrap; text-overflow: ellipsis; overflow: hidden; }}
  .ok {{ color: #22c55e; }}
  .bad {{ color: #f97316; }}
  .dim {{ color: #9ca3af; }}

  .wrap {{
    overflow-x: auto;
    border: 1px solid #1f2937;
    border-radius: 8px;
  }}
  table {{
    border-collapse: collapse;
    font-family: Verdana, sans-serif;
    font-size: 10px;
    width: 100%;
  }}
  th, td {{
    border: 1px solid #1f2937;
    padding: 2px 4px;
    text-align: center;
  }}
  th.sticky-first {{ position: sticky; left: 0; background: #1e293b; text-align: left; }}
  thead th {{ background: #1e293b; }}
</style>


<div class="card">
  <h4 style="margin:0 0 8px 0;">Bieżący stan</h4>
  <ul>{cur_items}</ul>
</div>

<div class="card">
  <h4 style="margin:0 0 8px 0;">Historia (ostatnie {HISTORY_MAX})</h4>
  <div class="wrap">
    {table_html}
  </div>
</div>
</html>"""

def _build_history_table(history):
    # pełna lista nazw czujników z historii
    sensor_names = []
    seen = set()
    for h in history:
        for it in (h.get("items") or []):
            name = it.get("name","?")
            if name not in seen:
                seen.add(name)
                sensor_names.append(name)
    # nagłówek: data + każdy czujnik jako kolumna
    header = "<tr><th class='sticky-first'>data</th>" + "".join(f"<th>{n}</th>" for n in sensor_names) + "</tr>"

    # wiersze: najnowsze na górze
    rows = []
    for h in reversed(history):  # newest -> oldest
        ts = (h.get("ts_utc","") or "")[:19].replace("T"," ")
        row_map = {it.get("name","?"): _fmt_age_short(it.get("seen_min")) for it in (h.get("items") or [])}
        cells = ""
        for n in sensor_names:
            val = row_map.get(n, "")
            cls = "bad" if val.endswith("h") and int(val[:-1] or 0) >= 2 else ""
            cells += f"<td class='{cls}'>{val}</td>"

        rows.append(f"<tr><th class='sticky-first'>{ts}</th>{cells}</tr>")

    return f"<table><thead>{header}</thead><tbody>{''.join(rows)}</tbody></table>"

# ====== JEDEN CYKL ======
async def one_cycle():
    # mapy ZHA
    zha_devs = await zha_get_devices()
    entity_to_devkey, zha_info_by_key = {}, {}
    for d in zha_devs:
        key = d.get("device_reg_id") or d.get("ieee") or normalize_name(d)
        zha_info_by_key[key] = {
            "name": normalize_name(d),
            "available": bool(d.get("available")),
            "seen_min": _ago_minutes(_parse_iso_dt(d.get("last_seen") or "")),
        }
        for ent in d.get("entities") or []:
            eid = ent.get("entity_id")
            if eid:
                entity_to_devkey[eid] = key

    states = ha_get_states()

    # grupy
    lights_raw = [s for s in states if is_light(s)]
    lights_by_key = {}
    for s in lights_raw:
        eid = s["entity_id"]
        key = entity_to_devkey.get(eid, f"NA-{eid}")
        if key not in lights_by_key:
            lights_by_key[key] = s

    mot_raw = [s for s in states if is_motion_or_occupancy(s)]
    mot_group = {}
    for s in mot_raw:
        eid = s["entity_id"]
        key = entity_to_devkey.get(eid, f"NA-{eid}")
        mot_group.setdefault(key, []).append(s)
    motion_by_key = {k: pick_preferred_motion(v) for k, v in mot_group.items()}

    moist_raw = [s for s in states if is_moisture(s)]
    moist_by_key = {}
    for s in moist_raw:
        eid = s["entity_id"]
        key = entity_to_devkey.get(eid, f"NA-{eid}")
        if key not in moist_by_key:
            moist_by_key[key] = s

    # widoki
    text_lines = []
    html_li = []
    items_detail = []

    # Lights (tylko ZHA)
    for key, s in lights_by_key.items():
        attrs = s.get("attributes", {}) or {}
        friendly = (attrs.get("friendly_name") or s["entity_id"]).strip()
        z = zha_info_by_key.get(key)
        if not z:
            continue
        status = "ONLINE" if z["available"] else "OFFLINE"
        seen_min = z["seen_min"]
        line = f"{friendly} - {status}{_fmt_seen_suffix(seen_min)}"
        text_lines.append(line)
        html_li.append(f'<li class="{"ok" if status=="ONLINE" else "bad"}">{line}</li>')
        items_detail.append({"name": friendly, "status": status, "seen_min": seen_min, "line": line})

    # Motion
    for key, s in motion_by_key.items():
        attrs = s.get("attributes",{}) or {}
        friendly = (attrs.get("friendly_name") or s["entity_id"]).strip()
        z = zha_info_by_key.get(key)
        if z:
            status = "ONLINE" if z["available"] else "OFFLINE"
            seen_min = z["seen_min"]
        else:
            status = "—"
            seen_min = None
        line = f"{friendly} - {status}{_fmt_seen_suffix(seen_min)}"
        cls = "ok" if status=="ONLINE" else ("bad" if status=="OFFLINE" else "dim")
        text_lines.append(line)
        html_li.append(f'<li class="{cls}">{line}</li>')
        items_detail.append({"name": friendly, "status": status, "seen_min": seen_min, "line": line})

    # Moisture
    for key, s in moist_by_key.items():
        attrs = s.get("attributes",{}) or {}
        friendly = (attrs.get("friendly_name") or s["entity_id"]).strip()
        z = zha_info_by_key.get(key)
        if z:
            status = "ONLINE" if z["available"] else "OFFLINE"
            seen_min = z["seen_min"]
        else:
            st = (s.get("state") or "").lower()
            status = moisture_to_online(st)
            lc_dt = _parse_iso_dt(s.get("last_updated") or s.get("last_changed") or "")
            seen_min = _ago_minutes(lc_dt)  # fallback: wylicz z HA timestamps
        line = f"{friendly} - {status}{_fmt_seen_suffix(seen_min)}"
        cls = "ok" if status=="ONLINE" else ("bad" if status=="OFFLINE" else "dim")
        text_lines.append(line)
        html_li.append(f'<li class="{cls}">{line}</li>')
        items_detail.append({"name": friendly, "status": status, "seen_min": seen_min, "line": line})

    # stdout
    for l in text_lines:
        print(l)

    # historia -> JSON
    entry = {
        "ts_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "items": items_detail,
    }
    _save_history_entry(entry)

    # zbuduj tabelę historii: kolumny = czujniki, wiersze = ticki, komórki = wiek last_seen (2h/23m/…)
    history = _load_history()[-HISTORY_MAX:]
    table_html = _build_history_table(history)

    # zapis HTML
    html = _html(html_li, table_html)
    try:
        with open(HTML_OUT, "w", encoding="utf-8") as f:
            f.write(html)
    except Exception as e:
        print(f"❌ HTML write error: {e}")

# ====== PĘTLA CO 4 MIN ======
async def run_forever():
    while True:
        try:
            await one_cycle()
        except Exception as e:
            print(f"⚠️ Błąd cyklu: {e}")
        # komunikat po zakończeniu cyklu
        now = datetime.now().strftime("%H:%M:%S")
        print(f"[{now}] ✅ Czekam na kolejne uruchomienie ({INTERVAL_SECONDS//60} min)...")
        await asyncio.sleep(INTERVAL_SECONDS)


if __name__ == "__main__":
    asyncio.run(run_forever())
