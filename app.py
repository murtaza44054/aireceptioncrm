import os, re, sqlite3, uuid
from datetime import datetime, timezone
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse

DB = os.getenv("DB_PATH", "/tmp/aireception.db" if os.getenv("VERCEL") else "aireception.db")
app = FastAPI(title="AIReceptionCRM")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

def db():
    c = sqlite3.connect(DB); c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE IF NOT EXISTS leads(id TEXT PRIMARY KEY,name TEXT,phone TEXT,address TEXT,
      service TEXT,issue TEXT,urgency TEXT,status TEXT,preferred_time TEXT,estimated_value REAL,created_at TEXT)""")
    c.execute("""CREATE TABLE IF NOT EXISTS call_logs(id TEXT PRIMARY KEY,lead_id TEXT,provider_call_id TEXT UNIQUE,
      caller_phone TEXT,transcript TEXT,summary TEXT,recording_url TEXT,created_at TEXT)""")
    return c

def now(): return datetime.now(timezone.utc).isoformat()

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
def health(): return {"status":"ok","service":"AIReceptionCRM"}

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
    lead_id = str(uuid.uuid4())
    c.execute("INSERT INTO leads VALUES (?,?,?,?,?,?,?,?,?,?,?)",
              (lead_id,name,phone,address,service,transcript or summary,urgency,"booked",when,value,now()))
    c.execute("INSERT INTO call_logs VALUES (?,?,?,?,?,?,?,?)",
              (str(uuid.uuid4()),lead_id,call_id,caller,transcript,summary,recording,now()))
    c.commit(); c.close()
    return {"received": True, "lead_id": lead_id, "urgency": urgency}

DASH = """<!doctype html><html><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>
<title>AIReceptionCRM</title><style>body{font-family:Arial;background:#071827;color:#eef6fb;margin:0}header{background:linear-gradient(90deg,#0b2a44,#075e75);padding:24px}main{max-width:1000px;margin:auto;padding:20px}.card{background:#0d2438;border:1px solid #1d425f;border-radius:14px;padding:16px;margin:14px 0}.badge{padding:3px 9px;border-radius:20px;background:#2563eb}.emergency{background:#dc2626}.high{background:#d97706}pre{white-space:pre-wrap;background:#081b2c;padding:12px;border-radius:10px}a{color:#67e8f9}button{background:#22d3ee;border:0;padding:9px 14px;border-radius:8px;font-weight:bold}</style></head>
<body><header><h1>AIReceptionCRM</h1><p>AI Voice Receptionist + CRM · RapidFlow Plumbing</p></header><main>
<button onclick=load()>Refresh</button> <span id=live></span><div id=stats></div><div id=list></div></main>
<script>
async function load(){try{let [leads,logs]=await Promise.all([fetch('/api/leads').then(r=>r.json()),fetch('/api/call-logs').then(r=>r.json())]);
live.textContent=' Live database connected';stats.innerHTML='<div class=card><b>'+leads.length+'</b> Total Leads · <b>'+leads.filter(x=>x.urgency=='emergency').length+'</b> Emergencies</div>';
list.innerHTML=leads.length?leads.map(l=>{let c=logs.find(x=>x.lead_id==l.id);return `<div class=card><h3>${l.name} <span class='badge ${l.urgency}'>${l.urgency.toUpperCase()}</span></h3>
<p>${l.phone}<br>${l.service} · ${l.preferred_time||''} · $${l.estimated_value}<br>${l.address||''}</p>
${c?`<details open><summary><b>Full call transcript A to Z</b> · ${new Date(c.created_at).toLocaleString()}</summary>
${c.summary?'<p><b>Summary:</b> '+c.summary+'</p>':''}<pre>${c.transcript.replace(/</g,'&lt;')}</pre>
${c.recording_url?`<a href='${c.recording_url}' target=_blank>Call recording suno</a>`:''}</details>`:''}</div>`}).join('')
:'<div class=card>Abhi koi lead nahi hai. Jab asli call aayegi, lead aur full transcript yahan khud nazar aayega.</div>';
}catch(e){live.textContent=' Backend offline'}}
load();setInterval(load,10000);
</script></body></html>"""

@app.get("/", response_class=HTMLResponse)
def dashboard(): return DASH
