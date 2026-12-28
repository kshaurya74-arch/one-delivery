"""Store provider settings locally, without putting tokens in command history."""
import getpass,json,re
from pathlib import Path
folder=Path(__file__).resolve().parent
file=folder/'settings.json'
cfg=json.loads((file if file.exists() else folder/'settings.example.json').read_text(encoding='utf-8-sig'))
print('OneDelivery | Enter to keep existing values. Never share settings.json.')
client=input('Google Web client ID for Gmail import (optional): ').strip()
if client:
    if not client.endswith('.apps.googleusercontent.com'):raise SystemExit('Expected a Google Web client ID.')
    cfg['GOOGLE_CLIENT_ID']=client
if input('Configure Indian mobile OTP using Twilio? [y/N] ').strip().lower()=='y':
    sid=input('Twilio Account SID: ').strip()
    token=getpass.getpass('Twilio Auth Token (hidden): ').strip()
    sender=input('Approved SMS sender number with country code: ').strip()
    if not (re.fullmatch('AC[0-9a-fA-F]{32}',sid) and token and re.fullmatch(r'\+[1-9][0-9]{6,14}',sender)):
        raise SystemExit('Check your provider details. Nothing saved.')
    cfg.pop('TWILIO_VERIFY_SID',None)
    cfg.update(TWILIO_SID=sid,TWILIO_TOKEN=token,TWILIO_FROM=sender)
tmp=file.with_suffix('.tmp')
tmp.write_text(json.dumps(cfg,indent=2),encoding='utf-8')
tmp.replace(file)
print('Saved locally. Restart START.bat. This does not test provider delivery.')
