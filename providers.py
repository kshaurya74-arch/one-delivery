"""Optional external services. All credentials stay on the server."""
import base64,json,os,re,urllib.parse,urllib.request
from pathlib import Path

path=Path(__file__).with_name('settings.json')
settings=json.loads(path.read_text(encoding='utf-8-sig')) if path.exists() else {}
def config(key):
    return os.getenv(key,settings.get(key,'')).strip()

def sms_enabled():
    return bool(config('TWILIO_SID') and config('TWILIO_TOKEN') and (config('TWILIO_VERIFY_SID') or config('TWILIO_FROM')))

def send_sms(number,pin):
    sid=config('TWILIO_SID')
    if not re.fullmatch(r'AC[a-fA-F0-9]{32}',sid):raise ValueError
    auth=base64.b64encode((sid+':'+config('TWILIO_TOKEN')).encode()).decode()
    body=urllib.parse.urlencode(dict(To=number,From=config('TWILIO_FROM'),Body=f'Your OneDelivery login code is {pin}. Valid for 5 minutes. Do not share it.')).encode()
    req=urllib.request.Request(f'https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json',body,{'Authorization':'Basic '+auth})
    with urllib.request.urlopen(req,timeout=12) as r:
        if r.status!=201:raise ValueError

def track(ref,remote_id):
    url='https://api.aftership.com/tracking/2026-07/trackings'
    if remote_id:url+='/'+urllib.parse.quote(remote_id,safe='')
    body=None if remote_id else json.dumps(dict(tracking_number=ref)).encode()
    req=urllib.request.Request(url,body,{'as-api-key':config('AFTERSHIP_KEY'),'Content-Type':'application/json'})
    with urllib.request.urlopen(req,timeout=15) as r:
        data=json.load(r)['data']
    item=data.get('tracking',data)
    if str(item['tracking_number']).upper()!=ref:raise ValueError
    return item['id'],str(item.get('tag') or 'Pending'),str(item.get('slug') or 'Detecting')
