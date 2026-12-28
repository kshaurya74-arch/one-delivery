import json,getpass
from pathlib import Path
from cryptography.fernet import Fernet
root=Path(__file__).parent
f=root/'settings.json'
cfg=json.loads((f if f.exists() else root/'settings.example.json').read_text(encoding='utf-8-sig'))
print('Use a Google Web application client. Set this exact authorised redirect URI:')
print('http://localhost:8766/gmail-return')
if input('Select a downloaded Google Web client JSON file? [Y/n] ').lower()!='n':
    from tkinter import Tk,filedialog
    window=Tk()
    window.withdraw()
    src=filedialog.askopenfilename(title='Choose Google OAuth Web client JSON',filetypes=[('Client JSON','*.json')])
    if not src:raise SystemExit('Cancelled. No settings changed.')
    web=json.loads(Path(src).read_text(encoding='utf-8-sig')).get('web',{})
    if 'http://localhost:8766/gmail-return' not in web.get('redirect_uris',[]):
        raise SystemExit('Add the exact redirect URI in Google Cloud, save, and download the Web client JSON again.')
    cid=web.get('client_id','')
    secret=web.get('client_secret','')
else:
    cid=input('Google client ID (Enter keeps existing ID): ').strip() or cfg.get('GOOGLE_CLIENT_ID','')
    secret=getpass.getpass('Google Web client secret (hidden, not your Gmail password): ').strip()
if not cid.endswith('.apps.googleusercontent.com'):raise SystemExit('Check your Web client ID.')
if not secret:raise SystemExit('No changes saved.')
cfg.update(GOOGLE_CLIENT_ID=cid,GOOGLE_CLIENT_SECRET=secret)
if not cfg.get('SYNC_KEY'):cfg['SYNC_KEY']=Fernet.generate_key().decode()
Fernet(cfg['SYNC_KEY'].encode())
tmp=f.with_suffix('.tmp')
tmp.write_text(json.dumps(cfg,indent=2),encoding='utf-8')
tmp.replace(f)
print('Saved locally. Restart OneDelivery. Open http://localhost:8766/ and select Connect Gmail.')
