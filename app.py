import json, os, re, sqlite3, urllib.request, uuid
from datetime import datetime, timezone
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse

DB = os.getenv("DB_PATH", "/tmp/aireception.db" if os.getenv("VERCEL") else "aireception.db")
app = FastAPI(title="AIReceptionCRM")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

DATABASE_URL = os.getenv("DATABASE_URL", "")
class PG:
    def __init__(self, conn): self.conn = conn
    def execute(self, sql, params=()):
        cur = self.conn.cursor(); cur.execute(sql.replace("?", "%s"), params); return cur
    def commit(self): self.conn.commit()
    def close(self): self.conn.close()
def db():
    if DATABASE_URL.startswith("postgres"):
        import psycopg
        from psycopg.rows import dict_row
        c = PG(psycopg.connect(DATABASE_URL, row_factory=dict_row))
    else:
        c = sqlite3.connect(DB); c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE IF NOT EXISTS leads(id TEXT PRIMARY KEY,name TEXT,phone TEXT,address TEXT,
      service TEXT,issue TEXT,urgency TEXT,status TEXT,preferred_time TEXT,estimated_value REAL,created_at TEXT)""")
    c.execute("""CREATE TABLE IF NOT EXISTS call_logs(id TEXT PRIMARY KEY,lead_id TEXT,provider_call_id TEXT UNIQUE,
      caller_phone TEXT,transcript TEXT,summary TEXT,recording_url TEXT,created_at TEXT)""")
    c.commit()
    return c

def now(): return datetime.now(timezone.utc).isoformat()

def notify_n8n(lead, transcript, summary):
    """Optional: nayi lead n8n ko bhejo. Env na ho to no-op, fail ho to bhi webhook jawab nahi rukta."""
    url = os.getenv("N8N_WEBHOOK_URL", "").strip()
    if not url:
        return False
    try:
        data = json.dumps({"event": "new_lead", "lead": lead,
                           "transcript": transcript, "summary": summary}).encode()
        req = urllib.request.Request(url, data=data, method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=3) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False

def pick(patterns, text, default=""):
    for p in patterns:
        m = re.search(p, text, re.I)
        if m: return m.group(1).strip(" .,")
    return default

def parse(t, caller):
    low = t.lower()
    urgency = "emergency" if any(x in low for x in ["burst pipe","flooding","sewage","gas smell","emergency"]) else \
              "high" if any(x in low for x in ["leak","no hot water","blocked drain","clog"]) else "normal"
    service = "Emergency leak repair" if urgency=="emergency" else "Drain cleaning" if "drain" in low or "clog" in low else \
              "Water heater repair" if "water heater" in low else "Leak detection" if "leak" in low else "General plumbing"
    name = pick([r"my name is ([A-Z][a-z]+(?: [A-Z][a-z]+)?)", r"name is ([A-Z][a-z]+(?: [A-Z][a-z]+)?)"], t, "Unknown caller")
    phone = pick([r"(\+?\d[\d\- ]{7,}\d)"], t, caller)
    address = pick([r"(?:address is|at) (\d+ [A-Za-z ]+(?:Street|St|Avenue|Ave|Road|Rd)[^.\n]*)"], t, "")
    when = pick([r"(today|tomorrow|as soon as possible|morning|evening)"], t, "")
    value = 650 if urgency=="emergency" else 350 if urgency=="high" else 250
    return name, phone, address, service, urgency, when, value

@app.get("/health")
def health(): return {"status":"ok","service":"AIReceptionCRM",
                      "n8n_configured": bool(os.getenv("N8N_WEBHOOK_URL", "").strip())}

@app.get("/api/leads")
def leads():
    c=db(); rows=c.execute("SELECT * FROM leads ORDER BY created_at DESC LIMIT 200").fetchall(); c.close()
    return [dict(r) for r in rows]

@app.get("/api/call-logs")
def call_logs():
    c=db(); rows=c.execute("SELECT * FROM call_logs ORDER BY created_at DESC LIMIT 200").fetchall(); c.close()
    return [dict(r) for r in rows]

@app.patch("/api/leads/{lead_id}/status")
async def status(lead_id: str, request: Request):
    body = await request.json(); c=db()
    c.execute("UPDATE leads SET status=? WHERE id=?", (body.get("status","new"), lead_id)); c.commit(); c.close()
    return {"ok": True}

@app.post("/api/webhooks/vapi")
async def vapi(request: Request):
    payload = await request.json(); msg = payload.get("message", payload)
    if msg.get("type") not in ("end-of-call-report", None):
        return {"received": True, "action": "ignored_not_end_of_call"}
    call = msg.get("call", {}) or {}; customer = call.get("customer", {}) or {}
    transcript = msg.get("transcript") or (msg.get("artifact") or {}).get("transcript","") or ""
    summary = msg.get("summary") or (msg.get("analysis") or {}).get("summary","") or ""
    recording = msg.get("recordingUrl") or (msg.get("artifact") or {}).get("recordingUrl")
    call_id = call.get("id") or msg.get("callId") or str(uuid.uuid4())
    caller = customer.get("number") or "+1-555-000-0000"
    if not transcript and not summary:
        return {"received": True, "action": "ignored_no_transcript"}
    c=db()
    if c.execute("SELECT id FROM call_logs WHERE provider_call_id=?", (call_id,)).fetchone():
        c.close(); return {"received": True, "action": "duplicate_ignored"}
    name, phone, address, service, urgency, when, value = parse(transcript or summary, caller)
    lead_id = str(uuid.uuid4()); created = now()
    c.execute("INSERT INTO leads VALUES (?,?,?,?,?,?,?,?,?,?,?)",
              (lead_id,name,phone,address,service,transcript or summary,urgency,"booked",when,value,created))
    c.execute("INSERT INTO call_logs VALUES (?,?,?,?,?,?,?,?)",
              (str(uuid.uuid4()),lead_id,call_id,caller,transcript,summary,recording,created))
    c.commit(); c.close()
    lead = {"id": lead_id, "name": name, "phone": phone, "address": address,
            "service": service, "issue": transcript or summary, "urgency": urgency,
            "status": "booked", "preferred_time": when, "estimated_value": value,
            "created_at": created, "caller_phone": caller, "recording_url": recording}
    n8n_sent = notify_n8n(lead, transcript, summary)
    return {"received": True, "lead_id": lead_id, "urgency": urgency, "n8n_notified": n8n_sent}

DASH = '<!doctype html><html><head><meta charset=utf-8><meta name=viewport content=\'width=device-width,initial-scale=1\'>\n<title>AIReceptionCRM</title><style>\n*{box-sizing:border-box}body{font-family:Inter,Arial,sans-serif;background:#071827;color:#eef6fb;margin:0}\nheader{background:linear-gradient(90deg,#0b2a44,#075e75);padding:26px 28px;display:flex;justify-content:space-between;flex-wrap:wrap;gap:12px}\nh1{margin:0;font-size:28px}.sub{opacity:.85;margin-top:6px}.live{background:#0f766e;padding:8px 14px;border-radius:999px;font-weight:700;height:fit-content}\nmain{max-width:1150px;margin:auto;padding:22px}.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:14px;margin-bottom:16px}\n@media(max-width:800px){.stats{grid-template-columns:repeat(2,1fr)}}\n.stat,.panel{background:#0d2438;border:1px solid #1d425f;border-radius:16px;padding:18px}.stat b{font-size:32px;display:block}\n.toolbar{display:flex;justify-content:space-between;flex-wrap:wrap;gap:10px;margin-bottom:12px}\nbutton,select{background:#22d3ee;border:0;padding:9px 14px;border-radius:9px;font-weight:700;cursor:pointer}\nselect{background:#081b2c;color:#fff;border:1px solid #1d425f}\ntable{width:100%;border-collapse:collapse;font-size:14px}th,td{padding:10px;border-bottom:1px solid #1d425f;text-align:left;vertical-align:top}\n.badge{padding:3px 9px;border-radius:999px;background:#2563eb;font-size:11px;font-weight:800}.emergency{background:#dc2626}.high{background:#d97706}\ndetails{background:#081b2c;border-radius:12px;padding:12px;margin:8px 0}summary{cursor:pointer;font-weight:800}\npre{white-space:pre-wrap;font-family:inherit;line-height:1.55;background:#061423;padding:12px;border-radius:10px}\na{color:#67e8f9}.empty{text-align:center;opacity:.85;padding:28px}.small{opacity:.75;font-size:12px}\n</style></head><body>\n<header><div><h1>🔧 AIReceptionCRM</h1><div class=sub>AI Voice Receptionist + CRM Automation · RapidFlow Plumbing</div>\n<div class=sub>React-style live dashboard · FastAPI · Full A-to-Z call transcript</div></div>\n<span class=live id=live>● Checking…</span></header>\n<main><section class=stats id=stats></section>\n<section class=panel><div class=toolbar><h2 style="margin:0">Live Leads & Jobs</h2>\n<div><button onclick=load(true)>Refresh</button>\n<select id=filter onchange=render()><option value=all>All urgency</option><option>emergency</option><option>high</option><option>normal</option></select></div></div>\n<div id=list></div><p class=small>Har call backend database mein save hoti hai. Dashboard har 10 second mein sirf data update karta hai, page refresh nahi hota.</p></section></main>\n<script>\nlet leads=[],logs=[],last=\'\';\nconst esc=s=>String(s??\'\').replace(/[&<>"\']/g,c=>({\'&\':\'&amp;\',\'<\':\'&lt;\',\'>\':\'&gt;\',\'"\':\'&quot;\',"\'":\'&#39;\'}[c]));\nasync function load(force){\n try{\n  const [a,b]=await Promise.all([fetch(\'/api/leads\').then(r=>r.json()),fetch(\'/api/call-logs\').then(r=>r.json())]);\n  const key=JSON.stringify([a,b]);\n  live.textContent=\'● Live database connected\';\n  if(force||key!==last){last=key;leads=a;logs=b;render();}\n }catch(e){live.textContent=\'● Backend offline\';live.style.background=\'#b91c1c\'}\n}\nfunction render(){\n const f=filter.value, shown=f==\'all\'?leads:leads.filter(x=>x.urgency==f);\n const pipe=leads.reduce((s,x)=>s+(+x.estimated_value||0),0);\n stats.innerHTML=[[leads.length,\'Total Leads\'],[leads.filter(x=>x.urgency==\'emergency\').length,\'Emergencies\'],\n [leads.filter(x=>x.status==\'booked\').length,\'Booked Jobs\'],[\'$\'+pipe.toLocaleString(),\'Estimated Pipeline\']]\n .map(x=>`<div class=stat><b>${x[0]}</b>${x[1]}</div>`).join(\'\');\n if(!shown.length){list.innerHTML=\'<div class=empty>Abhi koi lead nahi hai. Jab asli call aayegi, lead aur full transcript yahan khud nazar aayega.</div>\';return}\n list.innerHTML=`<div style="overflow-x:auto"><table><thead><tr><th>Customer</th><th>Service</th><th>Urgency</th><th>When</th><th>Status</th><th>Value</th></tr></thead><tbody>${\n shown.map(l=>{const c=logs.find(x=>x.lead_id==l.id);return `<tr><td><b>${esc(l.name)}</b><br><small>${esc(l.phone)}</small><br><small>${esc(l.address||\'\')}</small></td>\n <td>${esc(l.service)}</td><td><span class="badge ${esc(l.urgency)}">${esc(l.urgency.toUpperCase())}</span></td>\n <td>${esc(l.preferred_time||\'-\')}</td><td><select onchange="setStatus(\'${l.id}\',this.value)">${\n [\'new\',\'booked\',\'in_progress\',\'completed\',\'lost\'].map(s=>`<option ${s==l.status?\'selected\':\'\'}>${s}</option>`).join(\'\')}</select></td>\n <td>$${esc(l.estimated_value)}</td></tr>\n <tr><td colspan=6>${c?`<details open><summary>Full call transcript A to Z · ${new Date(c.created_at).toLocaleString()}</summary>\n ${c.summary?`<p><b>Summary:</b> ${esc(c.summary)}</p>`:\'\'}<pre>${esc(c.transcript)}</pre>\n ${c.recording_url?`<a href="${esc(c.recording_url)}" target=_blank>Call recording suno</a>`:\'\'}</details>`:\'<small>Transcript backend mein save nahi mila.</small>\'}</td></tr>`}).join(\'\')\n }</tbody></table></div>`;\n}\nasync function setStatus(id,status){await fetch(\'/api/leads/\'+id+\'/status\',{method:\'PATCH\',headers:{\'Content-Type\':\'application/json\'},body:JSON.stringify({status})});load(true)}\nload(true);setInterval(()=>load(false),10000);\n</script></body></html>\n'

@app.get("/", response_class=HTMLResponse)
def dashboard(): return DASH
