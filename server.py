"""OneDelivery. Local, single-machine server. Run with Python 3.10+."""
import autosync
import verify_sms
import getpass, hashlib, hmac, json, os, re, secrets, smtplib, sqlite3, ssl, time, webbrowser
from datetime import datetime, timezone, timedelta, date
from email.message import EmailMessage
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from providers import config,sms_enabled,send_sms,track

ROOT = Path(__file__).resolve().parent
IST = timezone(timedelta(hours=5, minutes=30))
STORES = ['Amazon','Flipkart','Meesho','Nykaa','Myntra']
SLOTS = ['10 am – noon','2 – 4 pm','5 – 7 pm']
STAGES = ['Added','At hub','Out for delivery','Delivered']
EMAIL = re.compile(r'[a-z0-9_+.-]{1,64}@[a-z0-9.-]+\.[a-z]{2,24}')
sessions, codes, sends, attempts = {}, {}, [], []
secret = secrets.token_bytes(32)

def setup(path):
    global db
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    autosync.setup(db)
    db.executescript("""
    CREATE TABLE IF NOT EXISTS tickets(id INTEGER PRIMARY KEY, owner TEXT,body TEXT,stamp INTEGER,reply TEXT);
    CREATE TABLE IF NOT EXISTS shifts(owner TEXT PRIMARY KEY,mask INTEGER,capacity INTEGER);
    CREATE TABLE IF NOT EXISTS identities(sub TEXT PRIMARY KEY,email TEXT UNIQUE);
    CREATE TABLE IF NOT EXISTS birthdays(owner TEXT PRIMARY KEY,dob TEXT);
    CREATE TABLE IF NOT EXISTS phones(owner TEXT PRIMARY KEY,phone TEXT UNIQUE);
    CREATE TABLE IF NOT EXISTS receipts(pid INTEGER PRIMARY KEY,label TEXT,day TEXT,amount TEXT,status TEXT);
    CREATE TABLE IF NOT EXISTS profiles(owner TEXT PRIMARY KEY,name TEXT);
    CREATE TABLE IF NOT EXISTS addresses(id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT,label TEXT,address TEXT);
    CREATE TABLE IF NOT EXISTS destination(pid INTEGER PRIMARY KEY,address INTEGER);
    CREATE TABLE IF NOT EXISTS carrier(pid INTEGER PRIMARY KEY,remote TEXT,tag TEXT,slug TEXT,stamp INTEGER);
    CREATE TABLE IF NOT EXISTS accounts(email TEXT PRIMARY KEY, joined INTEGER);
    CREATE TABLE IF NOT EXISTS parcels(
        id INTEGER PRIMARY KEY, owner TEXT, store TEXT, label TEXT, ref TEXT,
        partner TEXT, invite TEXT UNIQUE, expires INTEGER,
        stage INTEGER DEFAULT 0, day TEXT, slot INTEGER, reply TEXT, rev INTEGER DEFAULT 0,
        UNIQUE(owner,store,ref));
    CREATE TABLE IF NOT EXISTS events(pid INTEGER, stamp TEXT, note TEXT);
    """)

def gmail(target, pin, reference):
    message = EmailMessage()
    message['From'] = sender
    message['To'] = target
    message['Subject'] = f'OneDelivery sign-in code [{reference}]'
    message.set_content(f'Your OneDelivery code is {pin}. It expires in five minutes. Never share it. If you did not request this, ignore this message.')
    with smtplib.SMTP_SSL('smtp.gmail.com',465,context=ssl.create_default_context(),timeout=15) as mail:
        mail.login(sender,password)
        mail.send_message(message, from_addr=sender, to_addrs=[target])

class Problem(Exception):
    def __init__(self, message, status=400):
        self.status = status
        super().__init__(message)

def require(ok, message='Check your entries.', status=400):
    if not ok:
        raise Problem(message,status)

def digest(value):
    return hmac.new(secret,value.encode(),hashlib.sha256).digest()

def sms_mode():
    if not sms_enabled():return 'Setup required'
    return 'Twilio Verify' if config('TWILIO_VERIFY_SID') else 'Twilio Messaging'

def authenticate(action,d,sid,pair=None):
    email = d['email'].lower().strip()
    mobile=bool(re.fullmatch(r'\+91[6-9][0-9]{9}',email))
    if mobile:require(sms_enabled(),'SMS is not configured. Choose email.',503)
    key=(email,'link',sid) if pair else (email,'login')
    if config('ALLOW_USERS'):
        require(email in config('ALLOW_USERS').lower().split(',') or admin(email),'Private deployment. Ask the owner for access.',403)
    require(mobile or EMAIL.fullmatch(email) and len(email)<=240 and '..' not in email,'Enter a valid email address.')
    now = time.time()
    if action=='send':
        sends[:] = [(t,e) for t,e in sends if now-t<3600]
        require(len(sends)<30 and sum(e==email for t,e in sends)<6 and
                not any(e==email and now-t<60 for t,e in sends),'Please wait before requesting another code. Limit of six per address per hour.',429)
        sends.append((now,email))
        provider_sid=None
        pin = f'{secrets.randbelow(1000000):06d}'
        try:
            reference=secrets.token_hex(4).upper()
            if mobile:
                try:
                    if config('TWILIO_VERIFY_SID'):provider_sid=verify_sms.begin(email)
                    else:send_sms(email,pin)
                except verify_sms.SMSFailure as e:raise Problem(str(e),502)
                except Exception:raise Problem('SMS delivery failed. Check sender configuration.',502)
            else:gmail(email,pin,reference)
        except smtplib.SMTPAuthenticationError:
            raise Problem('Gmail rejected the sender credentials. Restart and check the App Password.',502)
        except (OSError,smtplib.SMTPException):
            raise Problem('Gmail could not send the email. Check the address and connection, then retry after one minute.',502)
        if mobile:
            for k in list(codes):
                if k[0]==email:codes.pop(k,None)
        codes[key] = [None if provider_sid else digest(email+pin),time.time()+300,5,provider_sid]
        if not mobile:print(f'Gmail accepted request {reference}',flush=True)
        return dict(recipient=email,reference=reference),None
    entry = codes.get(key)
    require(entry and entry[1]>now and entry[2]>0,'Request a fresh code. The previous one is unavailable.')
    entry[2]-=1
    require(isinstance(d['pin'],str) and re.fullmatch('[0-9]{6}',d['pin']),'Enter the six-digit code.')
    try:
        valid=verify_sms.approved(email,entry[3],d['pin']) if entry[3] else hmac.compare_digest(entry[0],digest(email+d['pin']))
    except verify_sms.SMSFailure as e:raise Problem(str(e),502)
    require(valid,'Incorrect code. Attempts left: '+str(entry[2]))
    del codes[key]
    if pair:
        db.execute('insert into phones values(?,?)',(pair,email))
        return {},None
    if mobile:
        owner=db.execute('select owner from phones where phone=?',(email,)).fetchone()
        if owner:email=owner[0]
    return start_session(email,sid,now)

def start_session(email,sid,now):
    db.execute('INSERT OR IGNORE INTO accounts VALUES(?,?)',(email,int(now)))
    sessions.pop(sid,None)
    token = secrets.token_urlsafe(32)
    sessions[token]=(email,now+28800)
    return {},token

def log(pid,note):
    db.execute('INSERT INTO events VALUES (?,?,?)',(pid,datetime.now(IST).strftime('%d %b %Y · %H:%M'),note))

locations={}
def admin(email):
    return email==globals().get('sender','') and '@' in email

def extra(d,email,action):
    if action=='admin':
        require(admin(email),'Administrator only.',403)
        counts={k:db.execute('select count(*) from '+k).fetchone()[0] for k in ('accounts','parcels')}
        counts['delivered']=db.execute('select count(*) from parcels where stage=3').fetchone()[0]
        counts['pending']=db.execute("select count(*) from parcels where reply='Pending' and stage<3").fetchone()[0]
        counts['stores']={store:db.execute('select count(*) from parcels where store=?',(store,)).fetchone()[0] for store in STORES}
        return counts
    if action=='profile':
        name=d['name'].strip()
        require(1<=len(name)<=50)
        db.execute('insert or replace into profiles values(?,?)',(email,name))
        return {}
    if action=='address':
        label,addr=d['title'].strip(),d['address'].strip()
        require(1<=len(label)<=18 and 5<=len(addr)<=180,'Enter a label and full address.')
        db.execute('insert into addresses(owner,label,address) values(?,?,?)',(email,label,addr))
        return {}
    if action=='forget':
        db.execute('delete from addresses where owner=? and id=?',(email,d['id']))
        return {}
    p=db.execute('select * from parcels where id=?',(d['id'],)).fetchone()
    require(p is not None,'Parcel unavailable.',404)
    if action=='gps':
        require(p['partner']==email and p['stage']==2,'Location sharing is only available while out for delivery.',403)
        if d.get('stop'):locations.pop(p['id'],None)
        else:
            lat,lng=float(d['lat']),float(d['lng'])
            require(-90<=lat<=90 and -180<=lng<=180)
            locations[p['id']]=(email,round(lat,5),round(lng,5),int(time.time()))
        return {}
    require(email==p['owner'],'Customer only.',403)
    if action=='assign':
        if d['address']:
            require(db.execute('select 1 from addresses where id=? and owner=?',(d['address'],email)).fetchone())
        db.execute('insert or replace into destination values(?,?)',(p['id'],d['address'] or None))
        return {}
    if action=='track':
        require(config('AFTERSHIP_KEY'),'AfterShip key required. See SETUP.txt.',503)
        old=db.execute('select * from carrier where pid=?',(p['id'],)).fetchone()
        require(not old or time.time()-old['stamp']>=60,'Please wait a minute between lookups.',429)
        try:remote,tag,slug=track(p['ref'],old['remote'] if old else None)
        except Exception:raise Problem('Lookup failed. Check your AfterShip key, courier selection and tracking ID.',502)
        db.execute('insert or replace into carrier values(?,?,?,?,?)',(p['id'],remote,tag,slug,int(time.time())))
        if not old or old['tag']!=tag:log(p['id'],'AfterShip · '+tag)
        return {}

def more(p,row):
    loc=locations.get(p['id'])
    if loc and row['partner']==loc[0] and row['stage']==2 and time.time()-loc[3]<60:
        p['loc']=loc[1:]
    address=db.execute('select a.id,a.label,a.address from addresses a join destination d on a.id=d.address where d.pid=? and a.owner=?',(p['id'],row['owner'])).fetchone()
    if address and row['stage']<3:p['destination']=dict(address)
    carrier=db.execute('select tag,slug,stamp from carrier where pid=?',(p['id'],)).fetchone()
    if carrier:p['carrier']=dict(carrier)

def google_signin(d,sid):
    client=config('GOOGLE_CLIENT_ID')
    require(client,'Google login is not configured.',503)
    try:
        from google.oauth2 import id_token
        from google.auth.transport.requests import Request
        info=id_token.verify_oauth2_token(d['credential'],Request(),client)
    except ImportError:
        raise Problem('Run the Google setup command in the upgrade guide.',503)
    except Exception:
        raise Problem('Google could not verify your account. Try email OTP.',401)
    email=info.get('email','').lower()
    require(info.get('email_verified') is True and EMAIL.fullmatch(email) and
            (email.endswith('@gmail.com') or info.get('hd')),'Use email OTP for this account.',403)
    require(not config('ALLOW_USERS') or email in config('ALLOW_USERS').lower().split(',') or admin(email),'Private deployment.',403)
    sub=info['sub']
    previous=db.execute('SELECT * FROM identities WHERE sub=? OR email=?',(sub,email)).fetchall()
    require(not previous or (len(previous)==1 and previous[0]['email']==email and previous[0]['sub']==sub),'Use email OTP for this account.',403)
    db.execute('insert or ignore into identities values(?,?)',(sub,email))
    return start_session(email,sid,time.time())

def availability(person):
    row=db.execute('select mask,capacity from shifts where owner=?',(person,)).fetchone()
    return dict(row) if row else dict(mask=7,capacity=50)

def slot_allowed(person,day,slot,exclude):
    if not person:return True
    shift=availability(person)
    used=db.execute("""select id from parcels where partner=? and day=? and slot=?
                      and stage<3 and (reply='Accepted' or reply='Pending')""",(person,day,slot))
    return bool(shift['mask'] & (1<<slot)) and sum(r[0] not in exclude for r in used)<shift['capacity']

def workspace(d,email,action):
    if action=='shift':
        mask,cap=d['mask'],d['capacity']
        require(type(mask)==type(cap)==int and 0<=mask<=7 and 1<=cap<=50)
        db.execute('insert or replace into shifts values(?,?,?)',(email,mask,cap))
    elif action=='ticket':
        body=d['body'].strip()
        require(5<=len(body)<=500,'Please give 5–500 characters of detail.')
        db.execute("insert into tickets(owner,body,stamp) values(?,?,?)",(email,body,int(time.time())))
    elif action=='resolve':
        require(admin(email),'Admin access required.',403)
        answer=d['answer'].strip()
        require(1<=len(answer)<=500)
        require(db.execute('update tickets set reply=? where id=? and reply is null',(answer,d['id'])).rowcount,'Ticket already closed.',409)
    elif action=='queue':
        require(admin(email),'Admin access required.',403)
        return dict(tickets=[dict(x) for x in db.execute('select id,body,stamp from tickets where reply is null order by id')])
    elif action=='signoutOthers':
        for token,(who,_) in list(sessions.items()):
            if who==email and token!=d['current']:sessions.pop(token,None)
    return {}

def details(action,d,email,sid,today):
    if action in ('pairSend','pairVerify'):
        require('@' in email,'Sign in with email first.')
        number=d['number'].strip()
        require(re.fullmatch(r'\+91[6-9][0-9]{9}',number),'Use a 10-digit Indian mobile number.')
        require(not db.execute('select 1 from accounts where email=?',(number,)).fetchone()
                and not db.execute('select 1 from phones where phone=? or owner=?',(number,email)).fetchone(),
                'Already registered. Existing accounts cannot be merged.',409)
        return authenticate('send' if action=='pairSend' else 'verify',dict(email=number,pin=d.get('pin','')),sid,email)
    if action=='unpair':
        db.execute('delete from phones where owner=?',(email,))
        for key,(who,_) in list(sessions.items()):
            if who==email and key!=sid:sessions.pop(key,None)
        return {},None
    if action=='welcome':
        name=d['name'].strip()
        dob=d.get('dob','')
        require(1<=len(name)<=50,'Please enter your name.')
        if dob:require(date(1900,1,1)<=date.fromisoformat(dob)<=today,'Choose a valid birth date.')
        db.execute('insert or replace into profiles values(?,?)',(email,name))
        db.execute('insert or replace into birthdays values(?,?)',(email,dob))
        return {},None
    if action=='import':
        require(d['account']==email,'Your account changed. Reopen the import.',409)
        orders=d['orders']
        require(isinstance(orders,list) and 1<=len(orders)<=20)
        created=updated=0
        for o in orders:
            store,ref,label=o['store'],o['ref'].strip().upper(),o['label'].strip()
            require(store in STORES and re.fullmatch('[A-Z0-9_-]{3,48}',ref) and 1<=len(label)<=60,'Check the item and order number.')
            status=o['status']
            require(status in ['Ordered','Shipped','Out for delivery','Delivered','Cancelled','Returned','Unknown'])
            amount=o['amount'].strip()
            require(not amount or re.fullmatch(r'[0-9]{1,8}(?:\.[0-9]{1,2})?',amount),'Enter a valid rupee amount.')
            day=o['day']
            if day:require(date(2000,1,1)<=date.fromisoformat(day)<=today,'Check your email date.')
            cur=db.execute('insert or ignore into parcels(owner,store,ref,label) values(?,?,?,?)',(email,store,ref,label))
            pid=db.execute('select id from parcels where owner=? and store=? and ref=?',(email,store,ref)).fetchone()[0]
            if cur.rowcount:created+=1
            else:updated+=1
            old=db.execute('select * from receipts where pid=?',(pid,)).fetchone()
            if old and old['day'] and old['day']>day:continue
            if old and not amount:amount=old['amount']
            if old and status=='Unknown':status=old['status']
            db.execute('insert or replace into receipts values(?,?,?,?,?)',(pid,label,day,amount,status))
            if not old or old['status']!=status:log(pid,'Customer import · '+status)
        return dict(created=created,updated=updated),None

def execute(d,sid):
    action=d['action']
    now=time.time()
    for pid in [k for k,v in locations.items() if now-v[3]>=60]:locations.pop(pid,None)
    for key in [k for k,v in codes.items() if now>=v[1]]:codes.pop(key,None)
    for key in [k for k,v in sessions.items() if now>=v[1]]:sessions.pop(key,None)
    if action=='google':return google_signin(d,sid)
    if action in ('send','verify'):
        return authenticate(action,d,sid)
    if action=='logout':
        for pid,loc in list(locations.items()):
            if loc[0]==sessions.get(sid,(None,))[0]:locations.pop(pid,None)
        sessions.pop(sid,None)
        return {},''
    email, expiry = sessions.get(sid,(None,0))
    today=datetime.now(IST).date()
    if action=='read' and expiry<=time.time():
        return {'email':None,'sms':sms_enabled(),'smsMode':sms_mode(),'google':config('GOOGLE_CLIENT_ID')},None
    require(expiry>time.time(),'Sign in again.',401)
    if action in ('mailConnect','mailReturn','mailOff','mailDismiss','mailNow'):
        try:return autosync.action(db,email,sid,d),None
        except autosync.SyncError as e:raise Problem(str(e))
        except (OSError,KeyError,ValueError):raise Problem('Gmail connection failed. Check setup and retry.',502)
    if action in ('pairSend','pairVerify','unpair','welcome','import'):
        return details(action,d,email,sid,today)
    if action in ('shift','ticket','resolve','queue','signoutOthers'):
        d['current']=sid
        return workspace(d,email,action),None
    if action in ('admin','address','profile','assign','forget','track','gps'):
        return extra(d,email,action),None
    if action=='read':
        tickets=[dict(x) for x in db.execute('select id,body,reply,stamp from tickets where owner=? order by id desc',(email,))]
        birth=db.execute('select dob from birthdays where owner=?',(email,)).fetchone()
        phone=db.execute('select phone from phones where owner=?',(email,)).fetchone()
        profile=db.execute('select name from profiles where owner=?',(email,)).fetchone()
        addresses=[dict(a) for a in db.execute('select id,label,address from addresses where owner=?',(email,))]
        parcels=[]
        for row in db.execute('SELECT * FROM parcels WHERE owner=? OR partner=? ORDER BY id DESC',(email,email)):
            p={k:row[k] for k in ('id','store','label','ref','stage','day','slot','reply','rev')}
            p.update(mine=row['owner']==email,linked=bool(row['partner']),events=[list(e) for e in db.execute('SELECT stamp,note FROM events WHERE pid=? ORDER BY rowid DESC',(row['id'],))])
            if row['partner']:p['windows']=availability(row['partner'])['mask']
            if p['mine']:
                receipt=db.execute('select label,day,amount,status from receipts where pid=?',(p['id'],)).fetchone()
                if receipt:p['receipt']=dict(receipt)
            more(p,row)
            parcels.append(p)
        return dict(email=email,mail=autosync.info(db,email),phone=phone[0] if phone else '',dob=birth[0] if birth else '',onboarded=bool(birth and profile),google=config('GOOGLE_CLIENT_ID'),sms=sms_enabled(),smsMode=sms_mode(),tickets=tickets,shift=availability(email),admin=admin(email),tracking=bool(config('AFTERSHIP_KEY')),name=profile[0] if profile else '',addresses=addresses,parcels=parcels,stores=STORES,slots=SLOTS,stages=STAGES,today=str(today),tomorrow=str(today+timedelta(days=1))),None
    if action=='add':
        store,label,ref=d['store'],d['label'].strip(),d['ref'].strip().upper()
        require(store in STORES and 1<=len(label)<=60 and re.fullmatch('[A-Z0-9_-]{3,48}',ref),'Enter an item and a 3–48 character reference using letters, numbers, underscores or dashes.')
        cur=db.execute('INSERT OR IGNORE INTO parcels(owner,store,label,ref) VALUES (?,?,?,?)',(email,store,label,ref))
        require(cur.rowcount,'This reference is already saved for that store.',409)
        log(cur.lastrowid,'Added by customer')
        return {},None
    if action=='join':
        now=time.time()
        attempts[:]=[t for t in attempts if now-t<60]
        require(len(attempts)<20,'Please wait a minute.',429)
        attempts.append(now)
        row=db.execute('SELECT * FROM parcels WHERE invite=? AND expires>?',(digest(d['invite'].strip()),now)).fetchone()
        require(row and row['owner']!=email and not row['partner'],'Invalid or expired invitation. Use a separate account.')
        db.execute('UPDATE parcels SET partner=?,invite=NULL,rev=rev+1 WHERE id=?',(email,row['id']))
        log(row['id'],'Partner joined with invitation')
        return {},None
    batch=d['batch']
    require(1<=len(batch)<=50 and (action=='book' or len(batch)==1))
    result={}
    for pid,rev in batch:
        require(type(pid)==int and type(rev)==int)
        row=db.execute('SELECT * FROM parcels WHERE id=?',(pid,)).fetchone()
        require(row and row['owner' if action in ('book','cancel','invite','unlink','delete') else 'partner']==email,'Access denied.',403)
        require(rev==row['rev'],'This parcel changed. Refresh and retry.',409)
        def change(sql,*args):
            db.execute('UPDATE parcels SET '+sql+', rev=rev+1 WHERE id=?',(*args,pid))
        if action in ('delete','unlink') or (action=='advance' and row['stage']==2):locations.pop(pid,None)
        if action=='delete':
            db.execute('insert or ignore into sync_hidden values(?,?,?)',(email,row['store'],row['ref']))
            db.execute('delete from sync_order where pid=?',(pid,))
            db.execute('delete from receipts where pid=?',(pid,))
            db.execute('delete from destination where pid=?',(pid,))
            db.execute('delete from carrier where pid=?',(pid,))
            db.execute('DELETE FROM events WHERE pid=?',(pid,))
            db.execute('DELETE FROM parcels WHERE id=?',(pid,))
            continue
        require(row['stage']<3,'Already delivered.')
        if action=='invite':
            require(not row['partner'],'Already paired.')
            code=secrets.token_urlsafe(16)
            change('invite=?,expires=?',digest(code),time.time()+86400)
            result['invite']=code
            note='Private invitation created'
        elif action=='unlink':
            change("partner=NULL,invite=NULL,reply=CASE WHEN day IS NULL THEN NULL ELSE 'Pending' END")
            note='Partner access removed'
        elif action=='book':
            day,slot=date.fromisoformat(d['day']),d['slot']
            require(row['stage']<2 and today<day<=today+timedelta(days=30) and type(slot)==int and slot in range(3),'Choose a day within the next 30 days.')
            require(slot_allowed(row['partner'],str(day),slot,{pid}),'A partner is unavailable or at capacity. Choose another window.',409)
            if d.get('address'):
                require(db.execute('select 1 from addresses where id=? and owner=?',(d['address'],email)).fetchone(),'Choose your own saved address.')
                db.execute('insert or replace into destination values(?,?)',(pid,d['address']))
            change("day=?,slot=?,reply='Pending'",str(day),slot)
            note='Requested '+str(day)+' · '+SLOTS[slot]
        elif action=='cancel':
            require(row['stage']<2 and row['day'])
            change('day=NULL,slot=NULL,reply=NULL')
            note='Request cancelled'
        elif action=='reply':
            require(row['stage']<2 and row['day'] and row['day']>=str(today) and d['reply'] in ('Accepted','Declined'),'Check the requested date.')
            if d['reply']=='Accepted' and row['reply']!='Accepted':
                require(slot_allowed(email,row['day'],row['slot'],{pid}),'This window is unavailable. Check your shift and capacity.',409)
            change('reply=?',d['reply'])
            note='Partner · '+d['reply']
        elif action=='advance':
            require(row['stage']!=1 or not row['day'] or row['reply']=='Accepted','Accept the slot or ask the customer to cancel it first.')
            change('stage=stage+1')
            note='Partner · '+STAGES[row['stage']+1]
        else:raise Problem('Unknown action.')
        log(pid,note)
    return result,None

class Handler(BaseHTTPRequestHandler):
    def respond(self,status,body,mime='application/json',cookie=None):
        self.send_response(status)
        self.send_header('Content-Type',mime+'; charset=utf-8')
        self.send_header('Referrer-Policy','strict-origin')
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self' https://accounts.google.com/gsi/; connect-src 'self' https://gmail.googleapis.com https://oauth2.googleapis.com https://accounts.google.com/gsi/; frame-src https://accounts.google.com/gsi/; style-src 'self' https://accounts.google.com/gsi/; img-src 'self' data: https://*.googleusercontent.com; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if cookie is not None:
            self.send_header('Set-Cookie','od1='+cookie+'; HttpOnly; SameSite=Strict; Path=/; Max-Age='+('28800' if cookie else '0'))
        self.end_headers()
        self.wfile.write(body)
    def log_request(self,code='-',size='-'):
        self.log_message('%s %s',self.command,code)
    def do_GET(self):
        if self.path.split('?')[0]=='/gmail-return':
            self.path='/'
        routes={'/inbox.js':('inbox.js','text/javascript'),'/workspace.js':('workspace.js','text/javascript'),'/buddy.png':('buddy.png','image/png'),'/ride.png':('ride.png','image/png'),'/hero.png':('hero.png','image/png'),'/':('index.html','text/html'),'/mark.svg': ('mark.svg', 'image/svg+xml'), '/shop.js': ('shop.js', 'text/javascript'), '/shop.css': ('shop.css', 'text/css'), '/photo0.webp': ('photo0.webp', 'image/webp'), '/photo1.webp': ('photo1.webp', 'image/webp'), '/photo2.webp': ('photo2.webp', 'image/webp'), '/photo3.webp': ('photo3.webp', 'image/webp'), '/photo4.webp': ('photo4.webp', 'image/webp'), '/photo5.webp': ('photo5.webp', 'image/webp'),'/app.js':('app.js','text/javascript'),'/style.css':('style.css','text/css')}
        if self.path not in routes:return self.respond(404,b'{}')
        file,mime=routes[self.path]
        self.respond(200,(ROOT/'public'/file).read_bytes(),mime)
    def do_POST(self):
        status,cookie=200,None
        try:
            host=self.headers.get('Host')
            require(host in ('127.0.0.1:'+str(self.server.server_port),'localhost:'+str(self.server.server_port)) and self.headers.get('Origin','http://'+host)=='http://'+host,'Open the local address.',403)
            require(self.path=='/api' and self.headers.get('Content-Type')=='application/json')
            n=int(self.headers['Content-Length'])
            require(0<n<=12000)
            c=SimpleCookie(self.headers.get('Cookie',''))
            with db:
                result,cookie=execute(json.loads(self.rfile.read(n)),c['od1'].value if 'od1' in c else '')
        except Problem as e:status,result=e.status,dict(error=str(e))
        except (ValueError,KeyError,TypeError,AttributeError):status,result=400,dict(error='Check the submitted information.')
        except sqlite3.Error:status,result=500,dict(error='Storage unavailable. Check the project folder.')
        self.respond(status,json.dumps(result).encode(),cookie=cookie)

if __name__=='__main__':
    print('OneDelivery | Gmail sender setup. No secrets are saved to disk.')
    sender=input('Sender Gmail address: ').strip().lower()
    if not EMAIL.fullmatch(sender):raise SystemExit('Invalid sender address.')
    password=getpass.getpass('Google App Password (hidden): ').replace(' ','')
    if len(password)!=16 or not password.isascii():raise SystemExit('Enter a 16-character Google App Password.')
    print('Checking the Gmail sender before opening the site...')
    try:
        with smtplib.SMTP_SSL('smtp.gmail.com',465,context=ssl.create_default_context(),timeout=15) as connection:
            connection.login(sender,password)
    except smtplib.SMTPAuthenticationError:
        raise SystemExit('Google rejected sign-in. Check your sender address and generate an App Password for that same account.')
    except (OSError,smtplib.SMTPException):
        raise SystemExit('Cannot reach Gmail. Check your internet connection and SMTP access.')
    setup(ROOT/'onedelivery.sqlite3')
    autosync.launch(ROOT/'onedelivery.sqlite3')
    with HTTPServer(('127.0.0.1',8766),Handler) as server:
        print('Open http://localhost:8766/   Stop with Ctrl+C')
        webbrowser.open('http://localhost:8766/')
        try:server.serve_forever()
        except KeyboardInterrupt:pass
