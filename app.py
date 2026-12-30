import hmac, json, os, re, smtplib, sqlite3, ssl, time, urllib.parse, urllib.request, uuid
from email.message import EmailMessage
from flask import Flask, jsonify, redirect, request

app = Flask(__name__, static_folder="public", static_url_path="")
app.config["MAX_CONTENT_LENGTH"] = 20000
env = os.environ.get
URL = env("DATABASE_URL")
ready = False

def run(sql, args=()):
    if URL:
        import psycopg
        with psycopg.connect(URL) as con:
            cur = con.execute(sql.replace("?", "%s"), args)
            return cur.fetchall() if cur.description else []
    con = sqlite3.connect("local.db")
    with con:
        rows = con.execute(sql, args).fetchall()
    con.close()
    return rows

def db(sql, args=()):
    global ready
    if not ready:
        if URL:
            run("CREATE TABLE IF NOT EXISTS inquiries(id TEXT PRIMARY KEY, name TEXT, contact TEXT, message TEXT, created DOUBLE PRECISION, reply TEXT, replied DOUBLE PRECISION)")
            cols = {r[0] for r in run("SELECT column_name FROM information_schema.columns WHERE table_name='inquiries'")}
        else:
            run("CREATE TABLE IF NOT EXISTS inquiries(id TEXT PRIMARY KEY, name TEXT, contact TEXT, message TEXT, created DOUBLE PRECISION, reply TEXT, replied DOUBLE PRECISION)")
            cols = {r[1] for r in run("PRAGMA table_info(inquiries)")}
        for col, kind in (("id", "TEXT"), ("reply", "TEXT"), ("replied", "DOUBLE PRECISION")):
            if col not in cols:
                run("ALTER TABLE inquiries ADD COLUMN " + col + " " + kind)
        for row in run("SELECT rowid, id FROM inquiries WHERE id IS NULL") if not URL else run("SELECT ctid::text, id FROM inquiries WHERE id IS NULL"):
            run("UPDATE inquiries SET id=? WHERE " + ("ctid::text=?" if URL else "rowid=?"), (str(uuid.uuid4()), row[0]))
        run("CREATE UNIQUE INDEX IF NOT EXISTS inquiries_id_idx ON inquiries(id)")
        run("CREATE TABLE IF NOT EXISTS content(k TEXT PRIMARY KEY, v TEXT)")
        run("CREATE TABLE IF NOT EXISTS fails(t DOUBLE PRECISION)")
        ready = True
    return run(sql, args)

def owner_error():
    secret = env("ADMIN_PASSWORD", "")
    if not secret:
        return "not_configured", 503
    if db("SELECT COUNT(*) FROM fails WHERE t > ?", (time.time() - 900,))[0][0] >= 5:
        return "locked", 423
    given = request.headers.get("X-Password", "")
    if hmac.compare_digest(given.encode(), secret.encode()):
        return None
    db("INSERT INTO fails VALUES(?)", (time.time(),))
    return "wrong_password", 401

def send_email(recipient, subject, text):
    user = "".join(env("GMAIL_USER", "").split())
    password = "".join(env("GMAIL_APP_PASSWORD", "").split())
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = user
    msg["To"] = recipient
    msg.set_content(text)
    step = "connect"
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=15, context=ssl.create_default_context()) as s:
            step = "login"
            s.login(user, password)
            step = "send"
            s.send_message(msg)
    except Exception as e:
        app.logger.error("email failed: step=%s exception=%s smtp_code=%s", step, type(e).__name__, getattr(e, "smtp_code", None))
        raise

def send_whatsapp(text):
    q = urllib.parse.urlencode({"phone": env("WHATSAPP_PHONE"), "text": text, "apikey": env("CALLMEBOT_APIKEY")})
    urllib.request.urlopen("https://api.callmebot.com/whatsapp.php?" + q, timeout=8).read()

@app.get("/")
def home():
    return redirect("/index.html")

@app.get("/resume")
def resume():
    return redirect("/resume.pdf")

@app.post("/api/inquiry")
def inquiry():
    d = request.get_json(silent=True)
    if not isinstance(d, dict):
        return jsonify(ok=False), 400
    name, contact, message = (str(d.get(k, "")).strip() for k in ("name", "contact", "message"))
    if not (name and contact and message) or len(name) > 100 or len(contact) > 100 or len(message) > 1000:
        return jsonify(ok=False), 400
    if db("SELECT COUNT(*) FROM inquiries WHERE created > ?", (time.time() - 3600,))[0][0] >= 20:
        return jsonify(ok=False), 429
    db("INSERT INTO inquiries(id,name,contact,message,created) VALUES(?,?,?,?,?)", (str(uuid.uuid4()), name, contact, message, time.time()))
    text = f"Portfolio inquiry\nName: {name}\nContact: {contact}\nMessage: {message}"
    try:
        send_email(contact, "Portfolio inquiry", text)
    except Exception:
        pass
    try:
        send_whatsapp(text)
    except Exception as e:
        app.logger.error("send_whatsapp failed: %s", type(e).__name__)
    return jsonify(ok=True)

@app.get("/api/messages")
def messages():
    error = owner_error()
    if error:
        return jsonify(ok=False, error=error[0]), error[1]
    rows = db("SELECT id,created,name,contact,message,reply,replied FROM inquiries ORDER BY created DESC LIMIT 100")
    return jsonify([{"id": r[0], "created": time.strftime("%Y-%m-%d %H:%M", time.gmtime(r[1])), "name": r[2], "contact": r[3], "message": r[4], "reply": r[5], "replied": time.strftime("%Y-%m-%d %H:%M", time.gmtime(r[6])) if r[6] else None} for r in rows])

def email_contact(value):
    return bool(re.fullmatch(r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+", value))

def phone_contact(value):
    digits = re.sub(r"\D", "", value)
    if len(digits) == 10:
        digits = "91" + digits
    if len(digits) == 12 and digits.startswith("91"):
        return "+" + digits
    if value.strip().startswith("+") and 7 <= len(digits) <= 15:
        return "+" + digits
    return None

@app.post("/api/reply")
def reply():
    error = owner_error()
    if error:
        return jsonify(ok=False, error=error[0]), error[1]
    d = request.get_json(silent=True)
    if not isinstance(d, dict) or set(d) != {"id", "reply"} or not isinstance(d["id"], str) or not isinstance(d["reply"], str):
        return jsonify(ok=False, error="Provide only an inquiry id and reply text."), 400
    inquiry_id, text = d["id"].strip(), d["reply"].strip()
    if not inquiry_id or not text or len(text) > 1000:
        return jsonify(ok=False, error="Reply must contain 1 to 1000 characters."), 400
    rows = db("SELECT contact FROM inquiries WHERE id=?", (inquiry_id,))
    if not rows:
        return jsonify(ok=False, error="Inquiry not found."), 404
    contact = rows[0][0]
    now = time.time()
    if email_contact(contact):
        try:
            send_email(contact, "Reply to your portfolio inquiry", text)
        except Exception:
            return jsonify(ok=False, error="Email could not be sent. Check SMTP settings and try again."), 502
        db("UPDATE inquiries SET reply=?, replied=? WHERE id=?", (text, now, inquiry_id))
        return jsonify(ok=True, status="Sent", replied=time.strftime("%Y-%m-%d %H:%M", time.gmtime(now)))
    number = phone_contact(contact)
    if number:
        db("UPDATE inquiries SET reply=?, replied=? WHERE id=?", (text, now, inquiry_id))
        return jsonify(ok=True, status="Opened", phone=number, text=text, replied=time.strftime("%Y-%m-%d %H:%M", time.gmtime(now)))
    return jsonify(ok=False, error="No valid email or phone."), 400

@app.get("/api/content")
def get_content():
    rows = db("SELECT v FROM content WHERE k='page'")
    return jsonify(json.loads(rows[0][0]) if rows else {})

@app.post("/api/content")
def save_content():
    error = owner_error()
    if error:
        return jsonify(ok=False, error=error[0]), error[1]
    d = request.get_json(silent=True)
    if not isinstance(d, dict):
        return jsonify(ok=False), 400
    db("INSERT INTO content VALUES('page', ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v", (json.dumps(d),))
    return jsonify(ok=True)
