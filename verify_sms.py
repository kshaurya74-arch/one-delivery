"""Twilio Verify integration. Credentials never go to the browser."""
import base64, json, re, urllib.request, urllib.parse, urllib.error
from providers import config

class SMSFailure(Exception):
    pass

def request(path='',fields=None,credentials=None):
    account,token,service=credentials or tuple(config(k) for k in ('TWILIO_SID','TWILIO_TOKEN','TWILIO_VERIFY_SID'))
    if not (re.fullmatch('AC[0-9a-fA-F]{32}',account) and token and re.fullmatch('VA[0-9a-fA-F]{32}',service)):
        raise SMSFailure('Check the AC account SID, Auth Token and VA service SID.')
    auth=base64.b64encode((account+':'+token).encode()).decode()
    url='https://verify.twilio.com/v2/Services/'+service+path
    data=urllib.parse.urlencode(fields).encode() if fields else None
    try:
        req=urllib.request.Request(url,data,{'Authorization':'Basic '+auth})
        with urllib.request.urlopen(req,timeout=15) as response:
            return json.load(response)
    except urllib.error.HTTPError as e:
        try:code=int(json.load(e)['code'])
        except Exception:code=e.code
        reason={401:'Account credentials rejected.',403:'Check SMS geographic permissions and account limits.',404:'Check the service ID or request a fresh code.',429:'Too many requests. Wait before retrying.'}.get(e.code,'Check the destination, trial limits and Verify logs.')
        raise SMSFailure('Twilio '+str(code)+'. '+reason) from None
    except (ValueError,OSError):
        raise SMSFailure('Cannot reach Twilio Verify. Check the network and retry.') from None

def check_service(credentials):
    r=request(credentials=credentials)
    if r.get('sid')!=credentials[2] or r.get('account_sid')!=credentials[0]:
        raise SMSFailure('Service does not match this account.')
    if r.get('code_length')!=6:raise SMSFailure('Set the Verify service code length to 6 and retry.')

def begin(number):
    r=request('/Verifications',dict(To=number,Channel='sms'))
    if r.get('status')!='pending' or r.get('to')!=number or not re.fullmatch('VE[0-9a-fA-F]{32}',r.get('sid','')):
        raise SMSFailure('Verify did not accept this request. Check Twilio logs.')
    return r['sid']

def approved(number,verification,pin):
    r=request('/VerificationCheck',dict(VerificationSid=verification,Code=pin))
    return r.get('status')=='approved' and r.get('sid')==verification and r.get('to')==number
