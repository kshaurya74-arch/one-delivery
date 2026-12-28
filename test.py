"""Integration tests with an isolated database and mock SMTP. No outbound email."""
import http.cookiejar, json, re, threading, urllib.request, urllib.error
from unittest.mock import patch
import server as app
import providers
# Never use real settings or outbound providers in tests.
app.config=lambda key: ''
app.sms_enabled=lambda: False

def client():
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
def call(c, action, status=200, **data):
    req=urllib.request.Request(base+'/api',json.dumps(dict(action=action,**data)).encode(),{'Content-Type':'application/json'})
    try:r=c.open(req,timeout=5)
    except urllib.error.HTTPError as err:r=err
    obj=json.load(r)
    if r.code!=status:raise AssertionError((action,r.code,obj))
    return obj
def sign(c,email):
    receipt=call(c,'send',email=email)
    call(c,'send',429,email=email)
    letter=smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
    assert receipt['recipient']==email and receipt['reference'] in letter['Subject']
    assert letter['To']==email and letter['From']==app.sender
    assert smtp.return_value.__enter__.return_value.send_message.call_args.kwargs==dict(from_addr=app.sender,to_addrs=[email])
    print('Checked recipient:',email)
    pin=re.search('[0-9]{6}',letter.get_content()).group()
    call(c,'verify',400,email=email,pin='bad')
    call(c,'verify',email=email,pin=pin)
    call(c,'verify',400,email=email,pin=pin)
    assert call(c,'read')['email']==email

app.sender='sender@example.org'
app.password='test'
ready=threading.Event()
def run():
    app.setup(':memory:')
    ready.set()
    srv.serve_forever()
with app.HTTPServer(('127.0.0.1',0),app.Handler) as srv,patch('server.smtplib.SMTP_SSL') as smtp:
    base='http://127.0.0.1:'+str(srv.server_port)
    threading.Thread(target=run,daemon=True).start()
    ready.wait(5)
    a,b,c=client(),client(),client()
    for route in ['/','/style.css','/app.js','/shop.js','/shop.css','/mark.svg'] + [f'/photo{i}.webp' for i in range(6)]:assert a.open(base+route).status==200
    call(c,'add',401)
    sign(a,'buyer@example.org')
    sign(b,'partner@example.org')
    call(b,'admin',403)
    app.sender='buyer@example.org'
    assert call(a,'admin')['accounts']==2
    call(a,'profile',name='Shopper')
    call(a,'address',title='Home',address='Address test')
    assert call(a,'read')['name']=='Shopper'
    assert not call(b,'read')['addresses']
    for store in app.STORES:call(a,'add',store=store,label='Shoes',ref='ABC123')
    call(a,'add',409,store='Amazon',label='Shoes',ref='ABC123')
    call(a,'assign',id=1,address=1)
    call(b,'assign',403,id=1,address=1)
    call(a,'track',503,id=1)
    with patch.object(app,'config',return_value='test'),patch.object(app,'track',return_value=('remote','InTransit','demo')):
        call(a,'track',id=1)
        call(a,'track',429,id=1)
    x=call(a,'read')
    assert x['parcels'][-1]['carrier']['tag']=='InTransit'
    assert len(x['parcels'])==5 and not call(b,'read')['parcels']
    call(b,'address',title='Private',address='Not for sharing')
    call(a,'book',400,batch=[[1,0]],day=x['tomorrow'],slot=2,address=2)
    call(a,'book',409,batch=[[1,0],[2,3]],day=x['tomorrow'],slot=2)
    assert not any(p['day'] for p in call(a,'read')['parcels'])
    call(a,'book',batch=[[1,0],[2,0]],day=x['tomorrow'],slot=2)
    call(b,'delete',403,batch=[[1,1]])
    token=call(a,'invite',batch=[[1,1]])['invite']
    call(b,'join',invite=token)
    call(b,'join',400,invite=token)
    call(b,'reply',batch=[[1,3]],reply='Accepted')
    assert call(a,'read')['parcels'][-1]['reply']=='Accepted'
    call(a,'book',batch=[[1,4]],day=x['tomorrow'],slot=1)
    call(b,'advance',409,batch=[[1,4]])
    call(b,'reply',batch=[[1,5]],reply='Accepted')
    assert call(b,'read')['parcels'][0]['destination']['label']=='Home'
    call(b,'gps',403,id=1,lat=0,lng=0)
    for rev in (6,7):call(b,'advance',batch=[[1,rev]])
    call(a,'gps',403,id=1,lat=0,lng=0)
    call(b,'gps',id=1,lat=12,lng=33)
    assert call(a,'read')['parcels'][-1]['loc'][:2]==[12,33]
    call(b,'gps',id=1,stop=True)
    assert 'loc' not in call(a,'read')['parcels'][-1]
    call(b,'gps',id=1,lat=12,lng=33)
    call(b,'advance',batch=[[1,8]])
    assert 'loc' not in call(a,'read')['parcels'][-1]
    call(a,'forget',id=1)
    with patch.object(app,'sms_enabled',return_value=True),patch.object(app,'send_sms') as mocked:
        number='+919876543210'
        call(c,'send',email=number)
        call(c,'verify',email=number,pin=mocked.call_args.args[1])
        assert call(c,'read')['email']==number
    assert call(a,'read')['parcels'][-1]['stage']==3
    call(a,'cancel',batch=[[2,1]])
    call(a,'delete',batch=[[1,9]])
    assert not call(b,'read')['parcels']
    call(a,'ticket',body='Missing item')
    call(c,'queue',403)
    ticket=call(a,'queue')['tickets'][0]
    call(b,'resolve',403,id=ticket['id'],answer='unauthorized')
    call(a,'resolve',id=ticket['id'],answer='We have checked.')
    assert call(a,'read')['tickets'][0]['reply']=='We have checked.'
    assert call(c,'read')['tickets']==[]
    call(b,'shift',mask=1,capacity=1)
    for pid in [3,4]:
        token=call(a,'invite',batch=[[pid,0]])['invite']
        call(b,'join',invite=token)
    call(a,'book',409,batch=[[3,2]],day=x['tomorrow'],slot=2)
    call(a,'book',409,batch=[[3,2],[4,2]],day=x['tomorrow'],slot=0)
    call(a,'book',batch=[[3,2]],day=x['tomorrow'],slot=0)
    call(a,'google',503,credential='unconfigured')
    assert not call(a,'read')['onboarded']
    call(a,'welcome',400,name='Test',dob='2999-02-03')
    call(a,'welcome',name='Test',dob='2000-02-03')
    assert call(a,'read')['onboarded'] and not call(b,'read')['dob']
    o=dict(store='Myntra',ref='7000-1234',label='Shoes',day='2026-01-01',status='Shipped',amount='1499.50')
    payload=dict(account='buyer@example.org',orders=[o])
    call(b,'import',409,**payload)
    assert call(a,'import',**payload)['created']==1
    assert call(a,'import',**payload)['created']==0
    item=call(a,'read')['parcels'][0]
    assert item['receipt']['amount']=='1499.50'
    invite=call(a,'invite',batch=[[item['id'],0]])['invite']
    call(b,'join',invite=invite)
    assert 'receipt' not in call(b,'read')['parcels'][0]
    with patch.object(app,'sms_enabled',return_value=True),patch.object(app,'send_sms') as mocked:
        phone='+919111111111'
        call(a,'pairSend',number=phone)
        pin=mocked.call_args.args[1]
        call(b,'pairVerify',400,number=phone,pin=pin)
        call(a,'pairVerify',number=phone,pin=pin)
        assert call(a,'read')['phone']==phone
        app.sends.clear()
        other=client()
        call(other,'send',email=phone)
        call(other,'verify',email=phone,pin=mocked.call_args.args[1])
        assert call(other,'read')['email']=='buyer@example.org'
        call(a,'unpair')
        assert not call(other,'read')['email']
    import verify_sms
    number='+919222222222'
    ref='VE'+'0'*32
    with patch.object(app,'sms_enabled',return_value=True),patch.object(app,'config',side_effect=lambda k:'VA'+'1'*32 if k=='TWILIO_VERIFY_SID' else ''),patch.object(verify_sms,'request') as req:
        req.return_value=dict(status='pending',sid=ref,to=number)
        call(a,'pairSend',number=number)
        req.assert_called_with('/Verifications',dict(To=number,Channel='sms'))
        call(a,'pairVerify',400,number=number,pin='000000')
        req.return_value=dict(status='approved',sid=ref,to=number)
        call(a,'pairVerify',number=number,pin='123456')
        req.assert_called_with('/VerificationCheck',dict(VerificationSid=ref,Code='123456'))
        app.sends.clear()
        req.return_value=dict(status='pending',sid=ref,to=number)
        new=client()
        call(new,'send',email=number)
        req.return_value=dict(status='approved',sid=ref,to=number)
        call(new,'verify',email=number,pin='123456')
        assert call(new,'read')['email']=='buyer@example.org'
        call(new,'verify',400,email=number,pin='123456')
        call(a,'unpair')
        assert not call(new,'read')['email']
    call(a,'logout')
    assert not call(a,'read')['email']
    srv.shutdown()
print('PASS - API, account linking, mock SMS Verify and email tests')
