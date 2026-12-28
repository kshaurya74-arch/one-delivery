"""No network or real Google credentials. Run after SETUP-GMAIL.bat."""
import base64,sqlite3,unittest,urllib.parse
from unittest.mock import patch
import autosync as sync
import server
from cryptography.fernet import Fernet

def mail(host,subject,text,stamp=1780000000000):
    return dict(internalDate=str(stamp),payload=dict(mimeType='text/html',headers=[
        dict(name='From',value='Orders <notify@updates.'+host+'>'),dict(name='Subject',value=subject)],
        body=dict(data=base64.urlsafe_b64encode(text.encode()).decode())))

class Tests(unittest.TestCase):
    def setUp(self):
        server.setup(':memory:')
        self.db=server.db
        self.user='one@example.org'
        cfg={'SYNC_KEY':Fernet.generate_key().decode(),'GOOGLE_CLIENT_SECRET':'secret','GOOGLE_CLIENT_ID':'id'}
        mock=patch.object(sync,'config',side_effect=lambda k:cfg.get(k,''))
        mock.start()
        self.addCleanup(mock.stop)
        self.addCleanup(self.db.close)
    def action(self,a,**kw):
        with self.db:return sync.action(self.db,self.user,'session',dict(action=a,**kw))
    def oauth(self,owner):
        url=self.action('mailConnect',origin='http://localhost:8766')['url']
        state=urllib.parse.parse_qs(urllib.parse.urlparse(url).query)['state'][0]
        with patch.object(sync,'exchange',return_value=dict(refresh_token='my-secret-token',access_token='access',scope=sync.SCOPE)),patch.object(sync,'remote',return_value=dict(emailAddress=owner)):
            self.action('mailReturn',state=state,code='test')
            with self.assertRaises(sync.SyncError):self.action('mailReturn',state=state,code='test')
    def test_five_stores(self):
        for host,name in sync.STORES.items():
            order=sync.parse(mail(host,'Order confirmed #1234567-1234567-1234567','Order ID: 1234567-1234567-1234567 <p>Item: Green shirt Qty: 1 Total: ₹1,399.50</p>'))
            self.assertEqual((order['store'],order['amount'],order['label']),(name,'1399.50','Green shirt'))
        self.assertIsNone(sync.parse(mail('myntra.com.fake.org','Order #1234567 shipped','')))
        self.assertIsNone(sync.parse(mail('amazon.in','Order OTP 444444','')))
    def test_wrong_inbox(self):
        with self.assertRaises(sync.SyncError):self.oauth('other@example.org')
        self.assertFalse(sync.info(self.db,self.user)['connected'])
    def test_scan(self):
        self.oauth(self.user)
        row=self.db.execute('select * from sync_account').fetchone()
        self.assertNotIn(b'my-secret-token',row['token'])
        def fake(url,**kw):
            if url.endswith('profile'):return dict(emailAddress=self.user)
            if 'messages?' in url:return dict(messages=[dict(id=i) for i in ('later','first','unknown')])
            if 'later' in url:return mail('myntra.com','Order #123456789 shipped','',1780000000100)
            if 'unknown' in url:return mail('nykaa.com','Order shipped','')
            return mail('myntra.com','Order #123456789 confirmed','Product: Watch Qty: 1 Total: Rs. 800')
        with patch.object(sync,'exchange',return_value=dict(access_token='token')),patch.object(sync,'remote',side_effect=fake):
            self.assertEqual(sync.scan(self.db,row),1)
            self.assertEqual(sync.scan(self.db,row),0)
            receipt=self.db.execute('select * from receipts').fetchone()
            self.assertEqual((receipt['status'],receipt['amount'],receipt['label']),('Shipped','800','Watch'))
            self.assertEqual(len(sync.info(self.db,self.user)['review']),1)
            server.sessions['s']=(self.user,9999999999)
            with self.db:server.execute(dict(action='delete',batch=[[1,0]]),'s')
            with self.db:self.db.execute('delete from sync_seen')
            self.assertEqual(sync.scan(self.db,row),0)
        self.action('mailOff')
        self.assertFalse(sync.info(self.db,self.user)['connected'])
if __name__=='__main__':unittest.main()
