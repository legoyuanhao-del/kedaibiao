"""One-shot voucher export; atomic claim and existing credit ledger in one transaction."""
import csv, hashlib, hmac, io, os, re, secrets, stat, time, uuid
from pathlib import Path
from fastapi import HTTPException
from app.core.config import DATA_DIR
from app.core.database import get_db
from app.services.credit_ledger import adjust_credits

ALPHABET = 'ABCDEFGHJKMNPQRSTUVWXYZ23456789'
INVALID = {'code':'VOUCHER_INVALID','message':'卡密无效、已使用或已过期'}

def secret():
    configured = os.environ.get('BLIH_VOUCHER_HMAC_KEY')
    if configured:
        if len(configured) < 32:raise HTTPException(503, {'code':'VOUCHER_CONFIG_UNAVAILABLE'})
        return configured.encode()
    target = DATA_DIR / '.redemption-key'
    if not target.exists():
        tmp = DATA_DIR / ('.redemption-key-' + secrets.token_hex(12))
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, 'wb') as f:f.write(secrets.token_bytes(32));f.flush();os.fsync(f.fileno())
            try:os.link(tmp, target) # atomic create, readers never see a partially written key
            except FileExistsError:pass
        finally:tmp.unlink(missing_ok=True)
    info = target.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
        raise HTTPException(503, {'code':'VOUCHER_CONFIG_UNSAFE'})
    key = target.read_bytes()
    if len(key) != 32:raise HTTPException(503, {'code':'VOUCHER_CONFIG_UNAVAILABLE'})
    return key

def hashed(key, purpose, value):
    return hmac.new(key, (purpose+':'+value).encode(), hashlib.sha256).hexdigest()

def normalize(code):
    return re.sub(r'[\s-]', '', code).upper()

def create_batch(name, note, credits, quantity, expires_at, actor):
    if expires_at is not None and expires_at <= time.time():raise HTTPException(422,'有效期必须晚于当前时间')
    key=secret();batch=str(uuid.uuid4());codes=[]
    with get_db() as db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('INSERT INTO redemption_batches(id,name,note,credits_amount,quantity,expires_at,created_by) VALUES(?,?,?,?,?,?,?)',(batch,name,note,credits,quantity,expires_at,actor))
        for _ in range(quantity):
            plain=''.join(secrets.choice(ALPHABET) for _ in range(16))
            formatted='-'.join(plain[i:i+4] for i in range(0,16,4));mask=plain[:4]+'-****-'+plain[-4:]
            db.execute('INSERT INTO redemption_codes(id,batch_id,code_hash,code_mask,credits_amount) VALUES(?,?,?,?,?)',(str(uuid.uuid4()),batch,hashed(key,'voucher',plain),mask,credits))
            codes.append(formatted)
    output=io.StringIO();writer=csv.writer(output);writer.writerow(['code','credits_amount']);writer.writerows((c,credits) for c in codes)
    return {'batch_id':batch,'codes':codes,'csv':output.getvalue(),'message':'明文卡密仅本次返回，请立即下载并妥善保存。'}

def batches():
    with get_db() as db:
        rows=db.execute('''SELECT b.*,sum(c.status='redeemed') AS redeemed,sum(c.status='voided') AS voided
            FROM redemption_batches b JOIN redemption_codes c ON c.batch_id=b.id GROUP BY b.id ORDER BY b.created_at DESC,b.id DESC LIMIT 100''').fetchall()
    return {'items':rows}

def batch_codes(batch_id):
    with get_db() as db:
        rows=db.execute('SELECT id,code_mask,credits_amount,status,redeemed_by,redeemed_at,voided_at FROM redemption_codes WHERE batch_id=? ORDER BY id',(batch_id,)).fetchall()
    return {'items':rows}

def void(batch_id, code_id=None):
    with get_db() as db:
        db.execute('BEGIN IMMEDIATE')
        changed=db.execute("UPDATE redemption_codes SET status='voided',voided_at=CURRENT_TIMESTAMP WHERE batch_id=? AND status='active' AND (? IS NULL OR id=?)",(batch_id,code_id,code_id)).rowcount
    return {'voided':changed}

def redeem(code, user_id, address, now=None):
    key=secret();plain=normalize(code)
    subjects=[('user',hashed(key,'user',str(user_id))),('ip',hashed(key,'ip',address))]
    error=None;result=None
    with get_db() as db:
        db.execute('BEGIN IMMEDIATE')
        now=time.time() if now is None else now
        # Old expired lock counters are disposable, unlike redeemed card/ledger records.
        db.execute('DELETE FROM redemption_failures WHERE window_start<? AND locked_until<?',(now-86400,now))
        rows=[db.execute('SELECT * FROM redemption_failures WHERE dimension=? AND subject_hash=?',s).fetchone() for s in subjects]
        if any(r and r['locked_until']>now for r in rows):
            error=HTTPException(429,{'code':'VOUCHER_RATE_LIMIT','message':'尝试次数过多，请 15 分钟后再试。'})
        else:
            row=db.execute('''SELECT c.*,b.expires_at FROM redemption_codes c JOIN redemption_batches b ON b.id=c.batch_id WHERE c.code_hash=?''',(hashed(key,'voucher',plain),)).fetchone()
            if (not re.fullmatch('['+ALPHABET+']{16}',plain) or not row or row['status']!='active'
                    or (row['expires_at'] is not None and row['expires_at']<=now)):
                locked=False
                for s,r in zip(subjects,rows):
                    count=r['failures']+1 if r and r['window_start']>now-600 else 1
                    start=r['window_start'] if count>1 else now;until=now+900 if count>=5 else 0
                    locked=locked or until>now
                    db.execute('INSERT INTO redemption_failures VALUES(?,?,?,?,?) ON CONFLICT(dimension,subject_hash) DO UPDATE SET window_start=excluded.window_start,failures=excluded.failures,locked_until=excluded.locked_until',(*s,start,count,until))
                error=HTTPException(429 if locked else 400,{'code':'VOUCHER_RATE_LIMIT','message':'尝试次数过多，请 15 分钟后再试。'} if locked else INVALID)
            else:
                changed=db.execute("UPDATE redemption_codes SET status='redeemed',redeemed_by=?,redeemed_at=CURRENT_TIMESTAMP WHERE id=? AND status='active'",(user_id,row['id']))
                if changed.rowcount != 1:raise RuntimeError('voucher atomic claim failed')
                result=adjust_credits(db,user_id=user_id,amount=row['credits_amount'],billing_key=f"voucher:{row['id']}",note=f"卡密兑换（{row['code_mask']}）")
    # Raise only AFTER committing failure counters. Ledger errors instead roll back claim+credit.
    if error:raise error
    return {'ok':True,**result}
