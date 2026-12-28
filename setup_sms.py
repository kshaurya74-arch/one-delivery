import getpass,json
from pathlib import Path
import verify_sms

def main():
    path=Path(__file__).with_name('settings.json')
    values=json.loads(path.read_text(encoding='utf-8-sig')) if path.exists() else {}
    print('OneDelivery | Twilio Verify setup. Checks the service without sending SMS.')
    sid=input('Account SID (AC...): ').strip()
    token=getpass.getpass('Auth Token (invisible while typing): ').strip()
    service=input('Verify Service SID (VA...): ').strip()
    verify_sms.check_service((sid,token,service))
    values.update(TWILIO_SID=sid,TWILIO_TOKEN=token,TWILIO_VERIFY_SID=service)
    temp=path.with_suffix('.tmp')
    temp.write_text(json.dumps(values,indent=2),encoding='utf-8')
    temp.replace(path)
    print('Twilio accepted the service credentials. Restart START.bat. Delivery still requires a phone test.')
if __name__=='__main__':
    try:main()
    except (verify_sms.SMSFailure,OSError,ValueError) as exc:
        print('Setup failed. Settings unchanged.',exc)
        raise SystemExit(1)
