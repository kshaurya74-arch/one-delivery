"""Gmail read-only order synchronisation. Message bodies never enter SQLite."""
import base64, datetime as dt, hashlib, html, json, re, secrets, sqlite3, threading, time
from email.utils import parseaddr
from urllib.parse import urlencode,quote
from urllib.request import Request,urlopen
from urllib.error import HTTPError
from providers import config
try:
    from cryptography.fernet import Fernet
except ImportError:
    Fernet=None

SCOPE='https://www.googleapis.com/auth/gmail.readonly'
BASE='https://gmail.googleapis.com/gmail/v1/users/me/'
STORES={'amazon.in':'Amazon','flipkart.com':'Flipkart','myntra.com':'Myntra','meesho.com':'Meesho','nykaa.com':'Nykaa'}
PENDING={}
TZ=dt.timezone(dt.timedelta(hours=5,minutes=30))
class SyncError(Exception):pass

def setup(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS sync_account(owner TEXT PRIMARY KEY,token BLOB,version TEXT,due INTEGER,last INTEGER DEFAULT 0,note TEXT,paused INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS sync_seen(owner TEXT,mid TEXT,PRIMARY KEY(owner,mid));
    CREATE TABLE IF NOT EXISTS sync_order(pid INTEGER PRIMARY KEY,stamp INTEGER);
    CREATE TABLE IF NOT EXISTS sync_review(owner TEXT,mid TEXT,store TEXT,day TEXT,PRIMARY KEY(owner,mid));
    CREATE TABLE IF NOT EXISTS sync_hidden(owner TEXT,store TEXT,ref TEXT,PRIMARY KEY(owner,store,ref));
    """)

def cipher():
    if not Fernet or not config('GOOGLE_CLIENT_ID') or not config('GOOGLE_CLIENT_SECRET'):return None
    try:return Fernet(config('SYNC_KEY').encode())
    except Exception:return None

def info(db,owner):
    row=db.execute('select last,note,paused from sync_account where owner=?',(owner,)).fetchone()
    return dict(ready=bool(cipher()),connected=bool(row),last=row[0] if row else 0,note=row[1] if row else '',paused=bool(row and row[2]),
        review=[dict(x) for x in db.execute('select mid,store,day from sync_review where owner=? order by day desc limit 20',(owner,))])

def remote(url,form=None,bearer=None):
    h={'Authorization':'Bearer '+bearer} if bearer else {}
    req=Request(url,urlencode(form).encode() if form else None,h)
    try:
        with urlopen(req,timeout=15) as r:return json.load(r)
    except HTTPError as e:
        if e.code in (400,401,403):raise SyncError('Google access needs attention. Check Gmail API permissions and reconnect.') from None
        raise

def exchange(**params):
    return remote('https://oauth2.googleapis.com/token',dict(client_id=config('GOOGLE_CLIENT_ID'),client_secret=config('GOOGLE_CLIENT_SECRET'),**params))

def action(db,owner,sid,d):
    a=d['action']
    if a=='mailOff':
        for table in ('sync_account','sync_review','sync_seen'):
            db.execute('delete from '+table+' where owner=?',(owner,))
        for k in list(PENDING):
            if PENDING[k][0]==sid:PENDING.pop(k,None)
        return {}
    if a=='mailDismiss':
        db.execute('delete from sync_review where owner=? and mid=?',(owner,d['mid']))
        return {}
    if a=='mailNow':
        db.execute("update sync_account set due=0,note='Checking for orders…' where owner=? and paused=0 and last<?",(owner,time.time()-60))
        return {}
    if not cipher():raise SyncError('The owner must run SETUP-GMAIL.bat and restart OneDelivery.')
    if '@' not in owner:raise SyncError('Sign in with your store email first.')
    if a=='mailConnect':
        origin=d['origin']
        if origin not in ['http://localhost:8766','http://127.0.0.1:8766'] and (not config('SYNC_ORIGIN') or config('SYNC_ORIGIN')!=origin or not origin.startswith('https://')):
            raise SyncError('Use http://localhost:8766 or configure your HTTPS origin.')
        callback=origin+'/gmail-return'
        for k in list(PENDING):
            if PENDING[k][1]<time.time() or PENDING[k][0]==sid:PENDING.pop(k,None)
        state=secrets.token_urlsafe(32)
        verifier=secrets.token_urlsafe(48)
        challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
        PENDING[state]=(sid,time.time()+600,callback,verifier)
        return dict(url='https://accounts.google.com/o/oauth2/v2/auth?'+urlencode(dict(client_id=config('GOOGLE_CLIENT_ID'),redirect_uri=callback,response_type='code',scope=SCOPE,access_type='offline',prompt='consent',login_hint=owner,state=state,code_challenge_method='S256',code_challenge=challenge)))
    pending=PENDING.pop(d['state'],None)
    if not pending or pending[0]!=sid or pending[1]<time.time():raise SyncError('Connection expired. Start again.')
    result=exchange(code=d['code'],redirect_uri=pending[2],code_verifier=pending[3],grant_type='authorization_code')
    if not result.get('refresh_token') or SCOPE not in result.get('scope','').split():raise SyncError('Read-only access was not granted. Connect again.')
    profile=remote(BASE+'profile',bearer=result['access_token'])
    if profile['emailAddress'].lower()!=owner:raise SyncError('Choose the same Gmail address you use for OneDelivery.')
    db.execute("insert or replace into sync_account(owner,token,version,due,note) values(?,?,?,0,'Finding your orders…')",(owner,cipher().encrypt(result['refresh_token'].encode()),secrets.token_hex(16)))
    return {}

def body(p):
    if p.get('filename'):return ''
    if p.get('parts'):
        pieces=[body(x) for x in p['parts']]
        return (' '.join(pieces))[:60000]
    if p.get('mimeType') not in ('text/plain','text/html'):return ''
    raw=p.get('body',{}).get('data','')[:100000]
    text=base64.urlsafe_b64decode(raw+'===').decode(errors='replace')
    if p['mimeType']=='text/html':
        text=re.sub(r'(?is)<(script|style)\b.*?</\1>',' ',text)
        text=html.unescape(re.sub('<[^>]*>',' ',text))
    return text[:60000]

def parse(m):
    p=m['payload']
    h={x['name'].lower():x['value'] for x in p.get('headers',[])}
    host=parseaddr(h.get('from',''))[1].lower().split('@')[-1]
    store=next((s for k,s in STORES.items() if host==k or host.endswith('.'+k)),None)
    subject=h.get('subject','')
    if not store or re.search(r'(?i)\botp\b|verification code|password|sign.in|special offer|sale ends',subject):return
    text=' '.join((subject+' '+body(p)+' '+m.get('snippet','')).split())
    status='Unknown'
    rules=[('Cancelled',r'cancelled|canceled'),('Returned',r'return completed|returned'),('Out for delivery','out for delivery'),('Delivered',r'(?<!not )(?<!be )\bdelivered\b'),('Shipped','shipped|dispatched|on the way'),('Ordered','confirmed|placed|ordered|confirmation|thank you for your order')]
    for part in (subject,text):
        status=next((v for v,rx in rules if re.search(rx,part,re.I)),'Unknown')
        if status!='Unknown':break
    ref=''
    for rx in [r'\b(?:order|ord)\s*(?:number|id|no\.?)?\s*[:#–-]*\s*([a-z]{0,5}\d[\w-]{4,47})\b',r'\b(\d{3}-\d{7}-\d{7}|\d{7}-\d{7}-\d{7}|OD\d{10,30})\b']:
        match=re.search(rx,text,re.I|re.ASCII)
        if match:
            ref=match[1].upper().strip('-')
            if sum(c.isdigit() for c in ref)>=5:break
            ref=''
    if status=='Unknown' and not ref:return
    match=re.search(r'(?i)(?:grand total|order total|total paid|amount paid|total amount|total)\s*[:–-]?\s*(?:₹|rs\.?|inr)\s*([\d,]+(?:\.\d{1,2})?)',text)
    amount=match[1].replace(',','') if match else ''
    label=''
    for rx in [r'(?:product|item)(?: name)?\s*:\s*([^|;]{2,60}?)(?=\s+(?:qty|quantity|size|price|mrp|total|amount|order)\b|[|;])',r'(?:ordered|shipped|delivered)\s*[:–-]\s*["“]([^"”]{2,60})["”]']:
        found=re.search(rx,text,re.I)
        if found and not re.search(r'@|\d{9}|otp|address|https?:',found[1],re.I):
            label=found[1].strip();break
    stamp=int(m['internalDate'])
    return dict(store=store,ref=ref,amount=amount,label=label,day=str(dt.datetime.fromtimestamp(stamp/1000,TZ).date()),status=status,stamp=stamp)

def save(db,user,mid,o):
    db.execute('insert or ignore into sync_seen values(?,?)',(user,mid))
    if not o:return 0
    store,ref=o['store'],o['ref']
    if not ref:
        db.execute('insert or ignore into sync_review values(?,?,?,?)',(user,mid,store,o['day']))
        return 0
    if db.execute('select 1 from sync_hidden where owner=? and store=? and ref=?',(user,store,ref)).fetchone():return 0
    label=o['label'] or store+' order'
    cur=db.execute('insert or ignore into parcels(owner,store,ref,label) values(?,?,?,?)',(user,store,ref,label))
    pid=db.execute('select id from parcels where owner=? and store=? and ref=?',(user,store,ref)).fetchone()[0]
    old=db.execute('select r.*,s.stamp from receipts r left join sync_order s on s.pid=r.pid where r.pid=?',(pid,)).fetchone()
    if old:
        earlier=old['day']>o['day'] or (old['stamp'] or 0)>o['stamp']
        if earlier:
            if o['amount'] and not old['amount']:db.execute('update receipts set amount=? where pid=?',(o['amount'],pid))
            if o['label'] and old['label']==store+' order':
                db.execute('update receipts set label=? where pid=?',(label,pid))
                db.execute('update parcels set label=? where id=? and label=?',(label,pid,store+' order'))
            return 0
        if not o['label']:label=old['label']
        if o['status']=='Unknown':o['status']=old['status']
    amount=o['amount'] or (old['amount'] if old else '')
    db.execute('update parcels set label=? where id=? and label=?',(label,pid,store+' order'))
    db.execute('insert or replace into receipts values(?,?,?,?,?)',(pid,label,o['day'],amount,o['status']))
    db.execute('insert or replace into sync_order values(?,?)',(pid,o['stamp']))
    if not old or old['status']!=o['status']:
        db.execute('insert into events values(?,?,?)',(pid,o['day'],'Gmail · '+o['status']))
    return cur.rowcount

def scan(db,row):
    user=row['owner']
    token=cipher().decrypt(row['token']).decode()
    auth=exchange(refresh_token=token,grant_type='refresh_token')['access_token']
    def current():
        return db.execute('select 1 from sync_account where owner=? and version=?',(user,row['version'])).fetchone()
    def get(path):return remote(BASE+path,bearer=auth)
    if get('profile')['emailAddress'].lower()!=user:raise SyncError('Mailbox mismatch. Reconnect Gmail.')
    since='after:'+str(row['last']-172800) if row['last'] else 'newer_than:180d'
    query=since+' {'+' '.join('from:'+k for k in STORES)+'} {subject:order subject:shipped subject:delivered subject:dispatched subject:delivery subject:confirmation} -subject:otp'
    args=dict(q=query,maxResults=100)
    total=0
    for _ in range(5):
        if not current():return
        page=get('messages?'+urlencode(args))
        for m in page.get('messages',[]):
            mid=m['id']
            if not current():return
            if not re.fullmatch('[a-zA-Z0-9_-]+',mid) or db.execute('select 1 from sync_seen where owner=? and mid=?',(user,mid)).fetchone():continue
            try:msg=get('messages/'+quote(mid)+'?format=full')
            except HTTPError as e:
                if e.code==404:continue
                raise
            try:o=parse(msg)
            except (ValueError,KeyError,TypeError,OverflowError):o=None
            with db:
                db.execute('BEGIN IMMEDIATE')
                if not current():return
                total+=save(db,user,mid,o)
        if not page.get('nextPageToken'):break
        args['pageToken']=page['nextPageToken']
    return total

def work(path):
    db=sqlite3.connect(path,timeout=10)
    db.row_factory=sqlite3.Row
    while True:
        try:
            row=db.execute('select * from sync_account where due<=? and paused=0 order by due limit 1',(time.time(),)).fetchone()
            if not row or not cipher():time.sleep(3);continue
            started=int(time.time())
            paused=0
            last=row['last']
            try:
                n=scan(db,row)
                if n is None:continue
                note=f'{n} new orders' if n else 'Up to date'
                last=started
            except SyncError as e:note=str(e);paused=1
            except Exception:note='Sync interrupted. Retrying in 10 minutes. Check your connection or reconnect Gmail.'
            with db:
                db.execute('update sync_account set due=?,last=?,note=?,paused=? where version=?',(int(time.time())+600,last,note,paused,row['version']))
        except Exception:time.sleep(10)

def launch(path):
    if cipher():threading.Thread(target=work,args=(path,),daemon=True).start()
