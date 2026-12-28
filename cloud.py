"""Single-process WSGI entry for HTTPS behind a managed reverse proxy."""
import json, os, sqlite3
from http.cookies import SimpleCookie
from http import HTTPStatus
import server as app
from providers import config
app.sender=config('GMAIL_ADDRESS').lower()
app.password=config('GMAIL_PASSWORD').replace(' ','')
if not app.EMAIL.fullmatch(app.sender) or len(app.password)!=16 or not config('ALLOW_USERS'):
    raise RuntimeError('Configure GMAIL_ADDRESS, GMAIL_PASSWORD and ALLOW_USERS before starting.')
app.setup(os.path.join(os.getenv('DATA_DIR','.'),'onedelivery.sqlite3'))
app.autosync.launch(os.path.join(os.getenv('DATA_DIR','.'),'onedelivery.sqlite3'))
files={'/':('index.html','text/html'),'/mark.svg': ('mark.svg', 'image/svg+xml'), '/shop.js': ('shop.js', 'text/javascript'), '/shop.css': ('shop.css', 'text/css'), '/photo0.webp': ('photo0.webp', 'image/webp'), '/photo1.webp': ('photo1.webp', 'image/webp'), '/photo2.webp': ('photo2.webp', 'image/webp'), '/photo3.webp': ('photo3.webp', 'image/webp'), '/photo4.webp': ('photo4.webp', 'image/webp'), '/photo5.webp': ('photo5.webp', 'image/webp'),'/app.js':('app.js','text/javascript'),'/style.css':('style.css','text/css'),'/inbox.js':('inbox.js','text/javascript'),'/workspace.js':('workspace.js','text/javascript'),'/buddy.png':('buddy.png','image/png'),'/ride.png':('ride.png','image/png'),'/hero.png':('hero.png','image/png')}
def application(env,start):
    route=env['PATH_INFO']
    if route=='/gmail-return':route='/'
    method=env['REQUEST_METHOD']
    status=200
    headers=[('Referrer-Policy','strict-origin'),('Cache-Control','no-store'),('X-Content-Type-Options','nosniff'),('Content-Security-Policy',"default-src 'self'; script-src 'self' https://accounts.google.com/gsi/; connect-src 'self' https://gmail.googleapis.com https://oauth2.googleapis.com https://accounts.google.com/gsi/; frame-src https://accounts.google.com/gsi/; style-src 'self' https://accounts.google.com/gsi/; img-src 'self' data: https://*.googleusercontent.com; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")]
    mime='application/json'
    if method=='GET' and route in files:
        name,mime=files[route]
        body=(app.ROOT/'public'/name).read_bytes()
    elif method=='POST' and route=='/api':
        try:
            app.require(env.get('HTTP_ORIGIN')=='https://'+env['HTTP_HOST'],'Use the HTTPS URL.',403)
            size=int(env.get('CONTENT_LENGTH') or '0')
            app.require(env.get('CONTENT_TYPE')=='application/json' and 0<size<=12000)
            c=SimpleCookie(env.get('HTTP_COOKIE',''))
            with app.db:result,cookie=app.execute(json.loads(env['wsgi.input'].read(size)),c['od1'].value if 'od1' in c else '')
            if cookie is not None:
                headers.append(('Set-Cookie','od1='+cookie+'; Secure; HttpOnly; SameSite=Strict; Path=/; Max-Age='+('28800' if cookie else '0')))
        except app.Problem as e:status,result=e.status,dict(error=str(e))
        except (ValueError,KeyError,TypeError,AttributeError):status,result=400,dict(error='Check your entries.')
        except sqlite3.Error:status,result=500,dict(error='Storage unavailable.')
        body=json.dumps(result).encode()
    else:status,body=404,b'{}'
    start(str(status)+' '+HTTPStatus(status).phrase,headers+[('Content-Type',mime)])
    return [body]
