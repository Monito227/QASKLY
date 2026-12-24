import os, json, hashlib, sqlite3, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).parent
PUBLIC = ROOT / "public"
DB_PATH = ROOT / "qaskly.db"
DATABASE_URL = os.environ.get("DATABASE_URL","").strip()

def clean_db_url(url):
    u = url.strip().strip('"').strip("'")
    i = u.find("postgresql://")
    if i>0: u=u[i:]
    if u.startswith("postgres://"):
        u="postgresql://"+u[len("postgres://"):]
    return u

def hash_pw(pw):
    return hashlib.sha256(("qaskly::"+(pw or "")).encode()).hexdigest()

def get_conn():
    import psycopg2
    return psycopg2.connect(clean_db_url(DATABASE_URL), sslmode="require")

def ph():
    return "%s" if DATABASE_URL else "?"

NEON_STMTS = [
    "CREATE TABLE IF NOT EXISTS q_users(id SERIAL PRIMARY KEY, username TEXT UNIQUE NOT NULL, created_at TIMESTAMPTZ DEFAULT now(), is_owner BOOLEAN DEFAULT false, password_hash TEXT DEFAULT '')",
    "ALTER TABLE q_users ADD COLUMN IF NOT EXISTS password_hash TEXT DEFAULT ''",
    "CREATE TABLE IF NOT EXISTS q_walls(id SERIAL PRIMARY KEY, slug TEXT UNIQUE NOT NULL, name TEXT NOT NULL, is_private BOOLEAN DEFAULT false, created_by TEXT, created_at TIMESTAMPTZ DEFAULT now())",
    "CREATE TABLE IF NOT EXISTS q_questions(id SERIAL PRIMARY KEY, wall_id INTEGER REFERENCES q_walls(id), username TEXT, is_public BOOLEAN DEFAULT false, text TEXT NOT NULL, answer TEXT, created_at TIMESTAMPTZ DEFAULT now())",
    "CREATE TABLE IF NOT EXISTS q_chats(id SERIAL PRIMARY KEY, user_a TEXT, user_b TEXT, created_at TIMESTAMPTZ DEFAULT now(), UNIQUE(user_a,user_b))",
    "CREATE TABLE IF NOT EXISTS q_messages(id SERIAL PRIMARY KEY, chat_id INTEGER REFERENCES q_chats(id), sender TEXT, show_identity BOOLEAN DEFAULT false, text TEXT NOT NULL, created_at TIMESTAMPTZ DEFAULT now())",
    "CREATE TABLE IF NOT EXISTS q_settings(key TEXT PRIMARY KEY, value TEXT)",
    "CREATE TABLE IF NOT EXISTS q_reactions(id SERIAL PRIMARY KEY, question_id INTEGER NOT NULL, target TEXT NOT NULL, emoji TEXT NOT NULL, username TEXT NOT NULL, UNIQUE(question_id,target,emoji,username))",
]

def init_db():
    if DATABASE_URL:
        try:
            c=get_conn(); cur=c.cursor()
            for s in NEON_STMTS:
                cur.execute(s)
            # v3 limpieza total pedida por el dueño: cuentas, muros (excepto principal recreado), preguntas, respuestas, chats, reacciones
            cur.execute("SELECT value FROM q_settings WHERE key='v3_clean_reset'")
            if not cur.fetchone():
                cur.execute("DELETE FROM q_reactions")
                cur.execute("DELETE FROM q_messages")
                cur.execute("DELETE FROM q_chats")
                cur.execute("DELETE FROM q_questions")
                cur.execute("DELETE FROM q_walls")
                cur.execute("DELETE FROM q_users")
                cur.execute("INSERT INTO q_settings(key,value) VALUES('v3_clean_reset','1') ON CONFLICT(key) DO UPDATE SET value='1'")
            cur.execute("INSERT INTO q_walls(slug,name,is_private,created_by) VALUES('principal','Principal',false,'system') ON CONFLICT(slug) DO NOTHING")
            cur.execute("INSERT INTO q_settings(key,value) VALUES('show_brand','1') ON CONFLICT(key) DO NOTHING")
            cur.execute("INSERT INTO q_settings(key,value) VALUES('owner_sees_identity','1') ON CONFLICT(key) DO NOTHING")
            c.commit(); c.close(); return
        except Exception as e:
            print("Neon init failed, fallback sqlite:", e)
    conn=sqlite3.connect(DB_PATH); cur=conn.cursor()
    stmts=[
        "CREATE TABLE IF NOT EXISTS q_users(id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP, is_owner INTEGER DEFAULT 0, password_hash TEXT DEFAULT '')",
        "CREATE TABLE IF NOT EXISTS q_walls(id INTEGER PRIMARY KEY AUTOINCREMENT, slug TEXT UNIQUE NOT NULL, name TEXT NOT NULL, is_private INTEGER DEFAULT 0, created_by TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS q_questions(id INTEGER PRIMARY KEY AUTOINCREMENT, wall_id INTEGER, username TEXT, is_public INTEGER DEFAULT 0, text TEXT NOT NULL, answer TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS q_chats(id INTEGER PRIMARY KEY AUTOINCREMENT, user_a TEXT, user_b TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(user_a,user_b))",
        "CREATE TABLE IF NOT EXISTS q_messages(id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER, sender TEXT, show_identity INTEGER DEFAULT 0, text TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP)",
        "CREATE TABLE IF NOT EXISTS q_settings(key TEXT PRIMARY KEY, value TEXT)",
        "CREATE TABLE IF NOT EXISTS q_reactions(id INTEGER PRIMARY KEY AUTOINCREMENT, question_id INTEGER NOT NULL, target TEXT NOT NULL, emoji TEXT NOT NULL, username TEXT NOT NULL, UNIQUE(question_id,target,emoji,username))",
    ]
    for s in stmts: cur.execute(s)
    try:
        cols=[r[1] for r in cur.execute("PRAGMA table_info(q_users)").fetchall()]
        if "password_hash" not in cols:
            cur.execute("ALTER TABLE q_users ADD COLUMN password_hash TEXT DEFAULT ''")
    except Exception: pass
    _ex = cur.execute("SELECT value FROM q_settings WHERE key='v3_clean_reset'").fetchone()
    if not _ex:
        cur.execute("DELETE FROM q_reactions"); cur.execute("DELETE FROM q_messages"); cur.execute("DELETE FROM q_chats")
        cur.execute("DELETE FROM q_questions"); cur.execute("DELETE FROM q_walls"); cur.execute("DELETE FROM q_users")
        cur.execute("INSERT OR IGNORE INTO q_settings VALUES('v3_clean_reset','1')")
    cur.execute("INSERT OR IGNORE INTO q_walls(slug,name,is_private,created_by) VALUES('principal','Principal',0,'system')")
    cur.execute("INSERT OR IGNORE INTO q_settings VALUES('show_brand','1')")
    cur.execute("INSERT OR IGNORE INTO q_settings VALUES('owner_sees_identity','1')")
    conn.commit(); conn.close()

def rows(sql, params=(), one=False):
    if DATABASE_URL:
        c=get_conn(); cur=c.cursor()
        try:
            cur.execute(sql, params)
            if cur.description is None:
                c.commit(); return [] if not one else None
            cols=[d[0] for d in cur.description]
            data=[dict(zip(cols,r)) for r in cur.fetchall()]
            c.commit(); return data[0] if one and data else (data if not one else None)
        finally: c.close()
    else:
        conn=sqlite3.connect(DB_PATH); conn.row_factory=sqlite3.Row; cur=conn.cursor()
        cur.execute(sql, params)
        if cur.description is None:
            conn.commit(); conn.close(); return [] if not one else None
        data=[dict(r) for r in cur.fetchall()]; conn.commit(); conn.close()
        return data[0] if one and data else (data if not one else None)

def norm_bool(v):
    return 1 if v in (True,1,"1","true","on") else 0
def bool_for_db(raw):
    return (True if raw else False) if DATABASE_URL else raw
def is_owner_check(uname):
    if not uname: return False
    u=rows(f"SELECT username,is_owner FROM q_users WHERE username={ph()}",(uname,),one=True)
    return bool(u and u.get("is_owner"))

class H(BaseHTTPRequestHandler):
    def log_message(self,*a): pass
    def send_json(self,obj,code=200):
        b=json.dumps(obj,ensure_ascii=False,default=str).encode()
        self.send_response(code); self.send_header("Content-Type","application/json; charset=utf-8"); self.send_header("Content-Length",str(len(b))); self.end_headers(); self.wfile.write(b)
    def read_json(self):
        l=int(self.headers.get("Content-Length",0) or 0)
        if l==0: return {}
        return json.loads(self.rfile.read(l).decode() or "{}")
    def do_GET(self):
        p=urllib.parse.urlparse(self.path)
        if p.path.startswith("/api/"):
            q=urllib.parse.parse_qs(p.query)
            try:
                if p.path=="/api/walls":
                    return self.send_json(rows("SELECT * FROM q_walls ORDER BY id"))
                if p.path=="/api/questions":
                    wall=(q.get("wall",["principal"])[0])
                    s=rows(f"SELECT * FROM q_settings WHERE key={ph()}",("show_brand",),one=True)
                    _owner_req=(q.get("owner",[""])[0] or "").strip().lower()
                    _see_row=rows(f"SELECT * FROM q_settings WHERE key={ph()}",("owner_sees_identity",),one=True)
                    _owner_sees = is_owner_check(_owner_req) and bool(_see_row) and _see_row.get("value")=="1"
                    w=rows(f"SELECT * FROM q_walls WHERE slug={ph()}",(wall,),one=True)
                    if not w: return self.send_json({"error":"muro no existe"},404)
                    qs=rows(f"SELECT q.id,q.wall_id,q.username,q.is_public,q.text,q.answer,q.created_at FROM q_questions q WHERE q.wall_id={ph()} ORDER BY q.id DESC",(w["id"],))
                    for x in qs:
                        _revealed = bool(_owner_sees and not x.get("is_public") and x.get("username"))
                        x["display_name"]= x["username"] if (x.get("is_public") or _revealed) else "Anónimo"
                        x["revealed"]=_revealed
                        x["show_brand"]=(s or {}).get("value","1")=="1"
                        x["reactions"]={}; x["answer_reactions"]={}
                    try:
                        recs=rows("SELECT question_id,target,emoji,COUNT(*) c FROM q_reactions GROUP BY question_id,target,emoji")
                        for r in recs:
                            bucket="answer_reactions" if r.get("target")=="respuesta" else "reactions"
                            qmap=next((y for y in qs if y["id"]==r["question_id"]),None)
                            if qmap: qmap[bucket][r["emoji"]]=r["c"]
                    except Exception: pass
                    return self.send_json({"wall":w,"settings":s,"questions":qs})
                if p.path=="/api/admin/authors":
                    owner=(q.get("owner",[""])[0])
                    if not is_owner_check(owner): return self.send_json({"error":"solo dueño"},403)
                    s=rows(f"SELECT * FROM q_settings WHERE key={ph()}",("owner_sees_identity",),one=True)
                    if not s or s.get("value")!="1":
                        return self.send_json({"owner_sees_identity":False,"questions":[]})
                    qs=rows("SELECT q.id,q.username,q.is_public,q.text,q.answer,q.created_at,w.name wall_name FROM q_questions q LEFT JOIN q_walls w ON w.id=q.wall_id ORDER BY q.id DESC")
                    return self.send_json({"owner_sees_identity":True,"questions":qs})
                if p.path=="/api/admin/chats":
                    owner=(q.get("owner",[""])[0])
                    if not is_owner_check(owner): return self.send_json({"error":"solo dueño"},403)
                    chats=rows("SELECT * FROM q_chats ORDER BY id DESC")
                    for c in chats:
                        msgs=rows(f"SELECT * FROM q_messages WHERE chat_id={ph()} ORDER BY id",(c["id"],))
                        c["messages"]=msgs; c["last"]=msgs[-1]["text"] if msgs else ""
                    return self.send_json({"chats":chats})
                if p.path=="/api/settings":
                    s=rows("SELECT * FROM q_settings")
                    return self.send_json({r["key"]:r["value"] for r in s})
                if p.path=="/api/chat/messages":
                    chat_id=q.get("chat_id",["0"])[0]
                    msgs=rows(f"SELECT * FROM q_messages WHERE chat_id={ph()} ORDER BY id",(int(chat_id),))
                    for m in msgs: m["display_sender"]= m["sender"] if m.get("show_identity") else "Anónimo"
                    return self.send_json(msgs)
                if p.path=="/api/me":
                    uname=q.get("username",[""])[0]
                    u=rows(f"SELECT username,is_owner,created_at FROM q_users WHERE username={ph()}",(uname,),one=True)
                    return self.send_json(u or {"exists":False})
            except Exception as e:
                return self.send_json({"error":str(e)},500)
            return self.send_json({"error":"not found"},404)
        rel=p.path.lstrip("/") or "index.html"
        fp=(PUBLIC/rel)
        if fp.is_file():
            data=fp.read_bytes()
            ct="text/html; charset=utf-8" if fp.suffix==".html" else "application/octet-stream"
            self.send_response(200); self.send_header("Content-Type",ct); self.send_header("Content-Length",str(len(data))); self.end_headers(); self.wfile.write(data); return
        fp=PUBLIC/"index.html"
        if fp.exists():
            data=fp.read_bytes(); self.send_response(200); self.send_header("Content-Type","text/html; charset=utf-8"); self.send_header("Content-Length",str(len(data))); self.end_headers(); self.wfile.write(data); return
        self.send_response(404); self.end_headers()
    def do_POST(self):
        p=urllib.parse.urlparse(self.path)
        try: body=self.read_json()
        except: body={}
        try:
            if p.path=="/api/register":
                uname=(body.get("username") or "").strip().lower()
                pw=(body.get("password") or "")
                if not uname: return self.send_json({"error":"pon un usuario"},400)
                if len(pw)<4: return self.send_json({"error":"contraseña mínimo 4 letras"},400)
                existing=rows(f"SELECT * FROM q_users WHERE username={ph()}",(uname,),one=True)
                if existing: return self.send_json({"error":"ese usuario ya existe, inicia sesión"},409)
                count=rows("SELECT COUNT(*) c FROM q_users",one=True)
                is_owner_raw=1 if (count and count.get("c",0)==0) else 0
                rows(f"INSERT INTO q_users(username,is_owner,password_hash) VALUES({ph()},{ph()},{ph()})",(uname,bool_for_db(is_owner_raw),hash_pw(pw)))
                u=rows(f"SELECT username,is_owner FROM q_users WHERE username={ph()}",(uname,),one=True)
                return self.send_json(u or {"username":uname,"is_owner":bool(is_owner_raw)})
            if p.path=="/api/login":
                uname=(body.get("username") or "").strip().lower(); pw=(body.get("password") or "")
                u=rows(f"SELECT username,is_owner,password_hash FROM q_users WHERE username={ph()}",(uname,),one=True)
                if not u: return self.send_json({"error":"usuario no existe"},404)
                if (u.get("password_hash") or "") != hash_pw(pw): return self.send_json({"error":"contraseña incorrecta"},401)
                return self.send_json({"username":u["username"],"is_owner":u.get("is_owner")})
            if p.path=="/api/walls":
                slug=(body.get("slug") or "").strip().lower().replace(" ","-")
                name=(body.get("name") or slug).strip()
                priv_raw=norm_bool(body.get("is_private")); priv=bool_for_db(priv_raw)
                by=(body.get("created_by") or "").strip().lower()
                if not slug: return self.send_json({"error":"pon nombre"},400)
                upsert = f"INSERT INTO q_walls(slug,name,is_private,created_by) VALUES({ph()},{ph()},{ph()},{ph()}) ON CONFLICT(slug) DO NOTHING" if DATABASE_URL else f"INSERT OR IGNORE INTO q_walls(slug,name,is_private,created_by) VALUES({ph()},{ph()},{ph()},{ph()})"
                rows(upsert,(slug,name,priv,by))
                return self.send_json(rows(f"SELECT * FROM q_walls WHERE slug={ph()}",(slug,),one=True))
            if p.path=="/api/questions":
                wall_slug=body.get("wall","principal"); uname=(body.get("username") or "").strip().lower()
                pub_raw=norm_bool(body.get("is_public")); pub=bool_for_db(pub_raw); txt=(body.get("text") or "").strip()
                if not txt: return self.send_json({"error":"escribe la pregunta"},400)
                w=rows(f"SELECT * FROM q_walls WHERE slug={ph()}",(wall_slug,),one=True)
                if not w: return self.send_json({"error":"muro no existe"},404)
                rows(f"INSERT INTO q_questions(wall_id,username,is_public,text) VALUES({ph()},{ph()},{ph()},{ph()})",(w["id"],uname,pub,txt))
                return self.send_json({"ok":True})
            if p.path=="/api/react":
                qid=int(body.get("question_id",0)); target=body.get("target","pregunta"); emoji=body.get("emoji","❤️"); uname=(body.get("username") or "").strip().lower()
                if not uname: return self.send_json({"error":"entra primero"},400)
                if emoji not in ("❤️","😂","🔥","👍"): return self.send_json({"error":"emoji invalido"},400)
                if target not in ("pregunta","respuesta"): target="pregunta"
                exists=rows(f"SELECT id FROM q_reactions WHERE question_id={ph()} AND target={ph()} AND emoji={ph()} AND username={ph()}",(qid,target,emoji,uname),one=True)
                if exists: rows(f"DELETE FROM q_reactions WHERE id={ph()}",(exists["id"],))
                else: rows(f"INSERT INTO q_reactions(question_id,target,emoji,username) VALUES({ph()},{ph()},{ph()},{ph()})",(qid,target,emoji,uname))
                return self.send_json({"ok":True})
            if p.path=="/api/answer":
                qid=int(body.get("id",0)); ans=(body.get("answer") or "").strip(); owner=(body.get("owner") or "").strip().lower()
                if not is_owner_check(owner): return self.send_json({"error":"solo dueño"},403)
                rows(f"UPDATE q_questions SET answer={ph()} WHERE id={ph()}",(ans,qid))
                return self.send_json({"ok":True})
            # --- BORRAR (solo dueño) ---
            if p.path=="/api/admin/delete-question":
                owner=(body.get("owner") or "").strip().lower()
                if not is_owner_check(owner): return self.send_json({"error":"solo dueño"},403)
                qid=int(body.get("id",0))
                rows(f"DELETE FROM q_reactions WHERE question_id={ph()}",(qid,))
                rows(f"DELETE FROM q_questions WHERE id={ph()}",(qid,))
                return self.send_json({"ok":True})
            if p.path=="/api/admin/delete-answer":
                owner=(body.get("owner") or "").strip().lower()
                if not is_owner_check(owner): return self.send_json({"error":"solo dueño"},403)
                qid=int(body.get("id",0))
                rows(f"UPDATE q_questions SET answer=NULL WHERE id={ph()}",(qid,))
                rows(f"DELETE FROM q_reactions WHERE question_id={ph()} AND target='respuesta'",())
                return self.send_json({"ok":True})
            if p.path=="/api/admin/delete-wall":
                owner=(body.get("owner") or "").strip().lower()
                if not is_owner_check(owner): return self.send_json({"error":"solo dueño"},403)
                slug=(body.get("slug") or "").strip().lower()
                if slug=="principal": return self.send_json({"error":"el mural principal no se borra"},400)
                w=rows(f"SELECT * FROM q_walls WHERE slug={ph()}",(slug,),one=True)
                if not w: return self.send_json({"error":"no existe"},404)
                qids=rows(f"SELECT id FROM q_questions WHERE wall_id={ph()}",(w["id"],))
                for qq in qids:
                    rows(f"DELETE FROM q_reactions WHERE question_id={ph()}",(qq["id"],))
                rows(f"DELETE FROM q_questions WHERE wall_id={ph()}",(w["id"],))
                rows(f"DELETE FROM q_walls WHERE id={ph()}",(w["id"],))
                return self.send_json({"ok":True})
            if p.path=="/api/admin/delete-chat":
                owner=(body.get("owner") or "").strip().lower()
                if not is_owner_check(owner): return self.send_json({"error":"solo dueño"},403)
                cid=int(body.get("chat_id",0))
                rows(f"DELETE FROM q_messages WHERE chat_id={ph()}",(cid,))
                rows(f"DELETE FROM q_chats WHERE id={ph()}",(cid,))
                return self.send_json({"ok":True})
            if p.path=="/api/settings":
                owner=(body.get("owner") or "").strip().lower()
                if not is_owner_check(owner): return self.send_json({"error":"solo dueño"},403)
                for k in ("show_brand","owner_sees_identity"):
                    if k in body:
                        v="1" if norm_bool(body[k]) else "0"
                        if DATABASE_URL:
                            rows(f"INSERT INTO q_settings(key,value) VALUES({ph()},{ph()}) ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value",(k,v))
                        else:
                            rows(f"INSERT INTO q_settings(key,value) VALUES({ph()},{ph()},{ph()}) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(k,v)) if False else rows(f"INSERT INTO q_settings(key,value) VALUES({ph()},{ph()}) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(k,v))
                return self.send_json({"ok":True})
            if p.path=="/api/chat/open-by-question":
                qid=int(body.get("question_id",0)); me=(body.get("me") or "").strip().lower()
                if not me: return self.send_json({"error":"entra primero"},400)
                q=rows(f"SELECT * FROM q_questions WHERE id={ph()}",(qid,),one=True)
                if not q or not q.get("username"): return self.send_json({"error":"sin autor"},404)
                peer=q["username"].lower()
                if peer==me: return self.send_json({"id":0,"peer":peer,"peer_public":peer})
                x,y=sorted([me,peer])
                upsert = f"INSERT INTO q_chats(user_a,user_b) VALUES({ph()},{ph()}) ON CONFLICT(user_a,user_b) DO NOTHING" if DATABASE_URL else f"INSERT OR IGNORE INTO q_chats(user_a,user_b) VALUES({ph()},{ph()})"
                rows(upsert,(x,y))
                ch=rows(f"SELECT * FROM q_chats WHERE user_a={ph()} AND user_b={ph()}",(x,y),one=True)
                return self.send_json({"id":ch["id"] if ch else 0,"peer":peer,"peer_public": peer if q.get("is_public") else "Anónimo"})
            if p.path=="/api/chat/open":
                a=(body.get("a") or "").strip().lower(); b=(body.get("b") or "").strip().lower()
                if not a or not b: return self.send_json({"error":"faltan usuarios"},400)
                x,y=sorted([a,b])
                upsert = f"INSERT INTO q_chats(user_a,user_b) VALUES({ph()},{ph()}) ON CONFLICT(user_a,user_b) DO NOTHING" if DATABASE_URL else f"INSERT OR IGNORE INTO q_chats(user_a,user_b) VALUES({ph()},{ph()})"
                rows(upsert,(x,y))
                ch=rows(f"SELECT * FROM q_chats WHERE user_a={ph()} AND user_b={ph()}",(x,y),one=True)
                return self.send_json(ch)
            if p.path=="/api/chat/send":
                cid=int(body.get("chat_id",0)); sender=(body.get("sender") or "").strip().lower(); txt=(body.get("text") or "").strip()
                show_raw=norm_bool(body.get("show_identity")); show=bool_for_db(show_raw)
                if not txt: return self.send_json({"error":"escribe algo"},400)
                rows(f"INSERT INTO q_messages(chat_id,sender,show_identity,text) VALUES({ph()},{ph()},{ph()},{ph()})",(cid,sender,show,txt))
                return self.send_json({"ok":True})
        except Exception as e:
            return self.send_json({"error":str(e)},500)
        return self.send_json({"error":"not found"},404)

if __name__=="__main__":
    init_db()
    port=int(os.environ.get("PORT","10000"))
    ThreadingHTTPServer(("0.0.0.0",port),H).serve_forever()
