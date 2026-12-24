import hmac, json, os, smtplib, sqlite3, time, urllib.parse, urllib.request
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
        run("CREATE TABLE IF NOT EXISTS inquiries(name TEXT, contact TEXT, message TEXT, created DOUBLE PRECISION)")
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

def send_email(text):
    msg = EmailMessage()
    msg["Subject"] = "Portfolio inquiry"
    msg["From"] = msg["To"] = env("GMAIL_USER")
    msg.set_content(text)
    with smtplib.SMTP("smtp.gmail.com", 587, timeout=8) as s:
        s.starttls()
        s.login(env("GMAIL_USER"), env("GMAIL_APP_PASSWORD"))
        s.send_message(msg)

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
    db("INSERT INTO inquiries VALUES(?,?,?,?)", (name, contact, message, time.time()))
    text = f"Portfolio inquiry\nName: {name}\nContact: {contact}\nMessage: {message}"
    for send in (send_email, send_whatsapp):
        try:
            send(text)
        except Exception as e:
            app.logger.error("%s failed: %s", send.__name__, type(e).__name__)
    return jsonify(ok=True)

@app.get("/api/messages")
def messages():
    error = owner_error()
    if error:
        return jsonify(ok=False, error=error[0]), error[1]
    rows = db("SELECT created,name,contact,message FROM inquiries ORDER BY created DESC LIMIT 100")
    return jsonify([[time.strftime("%Y-%m-%d %H:%M", time.gmtime(r[0])), *r[1:]] for r in rows])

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
