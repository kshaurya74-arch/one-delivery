"""Copy a consistent SQLite snapshot into a new installation only."""
import sqlite3
from pathlib import Path
from contextlib import closing
ROOT=Path(__file__).resolve().parent

def import_db(source,destination):
    if destination.exists():raise ValueError('New folder already has a database. No changes made.')
    with closing(sqlite3.connect(source.resolve().as_uri()+'?mode=ro',uri=True)) as old:
        tables={r[0] for r in old.execute("select name from sqlite_master where type='table'")}
        if not {'accounts','parcels','events'}<=tables:raise ValueError('Choose a OneDelivery 1.0 or 2.0 database.')
        destination.touch(exist_ok=False)
        try:
            with closing(sqlite3.connect(destination)) as copy:
                old.backup(copy)
                if copy.execute('pragma quick_check').fetchone()[0]!='ok':raise ValueError('Copy verification failed.')
        except Exception:
            destination.unlink(missing_ok=True)
            raise
if __name__=='__main__':
    from tkinter import Tk,filedialog
    window=Tk()
    window.withdraw()
    src=filedialog.askopenfilename(title='Choose your OLD onedelivery.sqlite3',filetypes=[('Database','*.sqlite3')])
    if src:
        try:
            import_db(Path(src),ROOT/'onedelivery.sqlite3')
            print('Database copied. Your original is unchanged. Now run START.bat.')
        except Exception as e:print(e)
