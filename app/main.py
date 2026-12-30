import asyncio, json, os, time, hmac, hashlib, secrets
from contextlib import asynccontextmanager
from pathlib import Path
import httpx, websockets
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi import Request
from . import db
from .engine import LogisticModel, feature_vector, make_samples, walk_forward

ROOT=Path(__file__).resolve().parent.parent
GAMMA=os.getenv('GAMMA_API','https://gamma-api.polymarket.com')
CLOB=os.getenv('CLOB_API','https://clob.polymarket.com')
BINANCE_WS=os.getenv('BINANCE_WS','wss://stream.binance.com:9443/ws/btcusdt@kline_1m')
BINANCE_REST=os.getenv('BINANCE_REST','https://data-api.binance.vision/api/v3/klines')
THRESHOLD=float(os.getenv('STRONG_THRESHOLD','0.65'))
model=LogisticModel.from_dict(db.load_model()) if False else LogisticModel()
state={"price":None,"market":None,"signal":None,"opening_signal":None,"updated":None,"feed":"connecting","model_ready":False,"model_metrics":None,"threshold":THRESHOLD,"history_count":0,"prediction_mode":"opening + continuous","data_warning":"Training labels use Binance BTCUSDT spot candles as a proxy; they are not Polymarket oracle outcomes."}
clients=set(); chart_history=[]; candles=[]; last_logged_minute=None; opening_logged_bucket=None; last_signal_key=None

async def market_discovery(bucket=None):
    now=int(time.time()); bucket=bucket or now-(now%900); slug=f"btc-updown-15m-{bucket}"
    try:
        async with httpx.AsyncClient(timeout=8) as c:
            r=await c.get(f"{GAMMA}/events",params={"slug":slug}); r.raise_for_status(); data=r.json()
        if not data: return None
        event=data[0]; markets=event.get('markets') or []
        if not markets: return None
        m=markets[0]; outcomes=m.get('outcomes'); tokens=m.get('clobTokenIds')
        if isinstance(outcomes,str): outcomes=json.loads(outcomes)
        if isinstance(tokens,str): tokens=json.loads(tokens)
        token_map={str(o).lower():tokens[i] for i,o in enumerate(outcomes or []) if i<len(tokens or [])}
        return {"question":m.get('question') or event.get('title'),"slug":slug,"end_date":m.get('endDate'),"start_date":m.get('startDate'),"up_token":token_map.get('up'),"down_token":token_map.get('down'),"active":m.get('active'),"closed":m.get('closed'),"accepting_orders":m.get('acceptingOrders'),"description":m.get('description') or event.get('description')}
    except Exception as e: return {"error":str(e)[:180],"slug":slug}

async def clob_price(token):
    if not token: return None
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            r=await c.get(f"{CLOB}/price",params={"token_id":token,"side":"BUY"}); r.raise_for_status(); return float(r.json().get('price'))
    except Exception: return None

async def broadcast():
    payload=json.dumps({"state":state,"history":chart_history[-180:],"predictions":db.recent_predictions(20),"stats":db.prediction_stats()})
    dead=[]
    for ws in list(clients):
        try: await ws.send_text(payload)
        except Exception: dead.append(ws)
    for ws in dead: clients.discard(ws)

def current_signal():
    global model
    if not model.ready or len(candles)<35: return {"direction":"WAIT","p_up":None,"confidence":None,"strong":False,"reason":"Sync historical candles and train the model before live predictions.","features":{}}
    now_ms=int(time.time()*1000); bucket=now_ms-(now_ms%900000)
    start_rows=[r for r in candles if int(r[0])==bucket]
    if start_rows: strike=float(start_rows[0][1])
    else:
        prior=[r for r in candles if int(r[0])<bucket]
        strike=float(prior[-1][4]) if prior else float(candles[-1][1])
    elapsed=max(0,min(15,(now_ms-bucket)/60000))
    vec=feature_vector(candles,strike,elapsed)
    if vec is None: return {"direction":"WAIT","p_up":None,"confidence":None,"strong":False,"reason":"Collecting enough 1-minute history.","features":{}}
    p=float(model.predict_proba([vec])[0]); conf=max(p,1-p); direction='UP' if p>=0.5 else 'DOWN'
    if conf < 0.52: direction='WAIT'
    strong=direction!='WAIT' and conf>=THRESHOLD
    return {"direction":direction,"p_up":round(p,4),"confidence":round(conf,4),"strong":strong,"strength":"STRONG" if strong else ("WATCH" if direction!='WAIT' else "NO EDGE"),"reason":f"Model probability UP {p:.1%}; {15-elapsed:.1f} minutes remaining. Strong-signal threshold {THRESHOLD:.0%}.","features":{name:float(value) for name,value in zip(__import__('app.engine',fromlist=['FEATURES']).FEATURES,vec)},"elapsed_minute":elapsed,"strike_proxy":strike,"model_samples":model.samples}

def record_signal(sig):
    global last_logged_minute, opening_logged_bucket
    if sig.get('p_up') is None: return
    now=int(time.time()); bucket=now-(now%900); minute=int((now-bucket)//60)
    if opening_logged_bucket!=bucket and minute==0:
        opening_logged_bucket=bucket
        db.log_prediction({"created_at":time.time(),"market_start":bucket,"market_end":bucket+900,"asof_time":now,"elapsed_minute":0,"direction":sig['direction'],"p_up":sig['p_up'],"confidence":sig['confidence'],"strong":sig['strong'],"model_version":"zhorp-logit-v2","market_slug":state.get('market',{}).get('slug'),"features":sig.get('features',{})})
        state['opening_signal']=sig.copy()
    if last_logged_minute!=(bucket,minute):
        last_logged_minute=(bucket,minute)
        db.log_prediction({"created_at":time.time(),"market_start":bucket,"market_end":bucket+900,"asof_time":now,"elapsed_minute":sig.get('elapsed_minute',minute),"direction":sig['direction'],"p_up":sig['p_up'],"confidence":sig['confidence'],"strong":sig['strong'],"model_version":"zhorp-logit-v2","market_slug":state.get('market',{}).get('slug'),"features":sig.get('features',{})})

async def price_worker():
    global candles
    while True:
        try:
            async with websockets.connect(BINANCE_WS,ping_interval=20,close_timeout=5) as ws:
                state['feed']='connected'
                async for raw in ws:
                    msg=json.loads(raw); d=msg.get('data',msg); k=d.get('k')
                    if not k: continue
                    row=(int(k['t']),float(k['o']),float(k['h']),float(k['l']),float(k['c']),float(k['v']),int(k['T']),float(k.get('q',0)),float(k.get('V',0)))
                    state['price']=row[4]; state['updated']=time.time()
                    if candles and candles[-1][0]==row[0]: candles[-1]=row
                    elif not candles or row[0]>candles[-1][0]: candles.append(row)
                    candles=candles[-5000:]
                    if k.get('x'): db.upsert_candle(row)
                    sig=current_signal(); state['signal']=sig; record_signal(sig)
                    chart_history.append({"t":row[0]/1000,"price":row[4]}); del chart_history[:-180]
                    await broadcast()
        except Exception as e:
            state['feed']='reconnecting'; state['feed_error']=str(e)[:180]; await asyncio.sleep(3)


async def fallback_price_worker():
    """REST fallback keeps the dashboard live if Binance's websocket is blocked."""
    global candles
    async with httpx.AsyncClient(timeout=10) as client:
        while True:
            try:
                # Only use REST when the websocket has not delivered a recent tick.
                if state.get('updated') is None or time.time()-state['updated']>20:
                    r=await client.get(BINANCE_REST,params={"symbol":"BTCUSDT","interval":"1m","limit":3})
                    r.raise_for_status()
                    for x in r.json():
                        row=(int(x[0]),float(x[1]),float(x[2]),float(x[3]),float(x[4]),float(x[5]),int(x[6]),float(x[7]),float(x[9]))
                        if candles and candles[-1][0]==row[0]: candles[-1]=row
                        elif not candles or row[0]>candles[-1][0]: candles.append(row)
                        if int(time.time()*1000)>=row[6]: db.upsert_candle(row)
                        state['price']=row[4]; state['updated']=time.time()
                        chart_history.append({"t":row[0]/1000,"price":row[4]}); del chart_history[:-180]
                    candles=candles[-5000:]
                    state['feed']='connected (REST fallback)'
                    state['signal']=current_signal()
                    record_signal(state['signal'])
                    await broadcast()
            except Exception as e:
                state['feed']='reconnecting'
                state['feed_error']=f"Binance REST fallback: {str(e)[:140]}"
            await asyncio.sleep(5)


async def bootstrap_worker():
    """Populate history and train once on first boot; retry if upstream is temporarily unavailable."""
    global model
    await asyncio.sleep(2)
    while True:
        try:
            count=db.candle_count()
            if count<5000:
                state['bootstrap_status']="Downloading historical BTC candles…"
                await broadcast()
                result=await sync_history(30)
                state['history_count']=result['stored_candles']
            if not model.ready and db.candle_count()>=5000:
                state['bootstrap_status']="Training model and running walk-forward validation…"
                await broadcast()
                result=await asyncio.to_thread(train_and_backtest)
                model=LogisticModel.from_dict(db.load_model())
                state['model_ready']=model.ready
                state['model_metrics']=result['metrics']
                state['history_count']=db.candle_count()
            state['bootstrap_status']="Ready" if model.ready else "Historical data loaded; model needs more samples."
            await broadcast()
            return
        except Exception as e:
            state['bootstrap_status']=f"Automatic setup retry: {str(e)[:180]}"
            state['bootstrap_error']=str(e)[:250]
            await broadcast()
            await asyncio.sleep(60)

async def market_worker():
    while True:
        bucket=int(time.time())-(int(time.time())%900)
        state['market']=await market_discovery(bucket)
        m=state['market'] or {}
        up,down=await asyncio.gather(clob_price(m.get('up_token')),clob_price(m.get('down_token')))
        state['market_prices']={"up":up,"down":down}
        await broadcast(); await asyncio.sleep(8)

async def settlement_worker():
    """Record actual Gamma winner only after Gamma marks the prior market closed."""
    while True:
        now=int(time.time()); bucket=now-(now%900)-900
        try:
            m=await market_discovery(bucket)
            # Do not infer a result from spot price. Gamma's resolved outcome prices are authoritative here.
            if m and m.get('closed'):
                async with httpx.AsyncClient(timeout=8) as c:
                    r=await c.get(f"{GAMMA}/events",params={"slug":m['slug']}); r.raise_for_status(); ev=r.json()[0]
                mk=(ev.get('markets') or [{}])[0]; outs=mk.get('outcomes'); prices=mk.get('outcomePrices')
                if isinstance(outs,str): outs=json.loads(outs)
                if isinstance(prices,str): prices=json.loads(prices)
                if outs and prices and len(outs)==len(prices):
                    winner=str(outs[max(range(len(prices)),key=lambda i:float(prices[i]))]).upper()
                    if winner in ('UP','DOWN'): db.mark_outcome(bucket,winner,'Polymarket Gamma resolved outcome')
        except Exception: pass
        await asyncio.sleep(30)

async def sync_history(days=30):
    global candles
    now=int(time.time()*1000); start=now-days*86400000; cursor=start; all_rows=[]
    async with httpx.AsyncClient(timeout=20) as c:
        while cursor<now:
            r=await c.get(BINANCE_REST,params={"symbol":"BTCUSDT","interval":"1m","startTime":cursor,"endTime":now,"limit":1000}); r.raise_for_status(); data=r.json()
            if not data: break
            for x in data:
                all_rows.append((int(x[0]),float(x[1]),float(x[2]),float(x[3]),float(x[4]),float(x[5]),int(x[6]),float(x[7]),float(x[9])))
            nxt=int(data[-1][0])+60000
            if nxt<=cursor: break
            cursor=nxt
            if len(data)<1000: break
            await asyncio.sleep(0.08)
    db.bulk_upsert(all_rows)
    candles=db.get_candles(limit=5000)
    chart_history.clear()
    chart_history.extend({"t":r[0]/1000,"price":r[4]} for r in candles[-180:])
    state['price']=candles[-1][4] if candles else state.get('price')
    state['history_count']=db.candle_count()
    state['updated']=time.time() if candles else state.get('updated')
    return {"downloaded":len(all_rows),"stored_candles":db.candle_count(),"days_requested":days}

def train_and_backtest():
    rows=db.get_candles(); X,y,groups=make_samples(rows)
    if len(y)<500: raise ValueError(f"Only {len(y)} training examples. Sync more history; at least 500 are required.")
    metrics=walk_forward(X,y,groups,THRESHOLD)
    # Final live model trains on all available historical examples after out-of-sample evaluation.
    final=LogisticModel.fit(X,y,epochs=300)
    db.save_model(final.to_dict(),metrics)
    return {"metrics":metrics,"samples":len(y),"markets":len(set(groups.tolist())),"trained_at":final.trained_at}

@asynccontextmanager
async def lifespan(app):
    global model,candles
    db.init_db(); model=LogisticModel.from_dict(db.load_model()); state['model_ready']=model.ready; state['model_metrics']=db.load_metrics(); state['history_count']=db.candle_count()
    candles=db.get_candles(limit=5000); chart_history.extend({"t":r[0]/1000,"price":r[4]} for r in candles[-180:])
    tasks=[asyncio.create_task(price_worker()),asyncio.create_task(fallback_price_worker()),asyncio.create_task(market_worker()),asyncio.create_task(settlement_worker()),asyncio.create_task(bootstrap_worker())]
    yield
    for t in tasks: t.cancel()

app=FastAPI(title='zhorp.bot',lifespan=lifespan)

AUTH_PASSWORD=os.getenv("ZHORP_PASSWORD","")
AUTH_SECRET=os.getenv("ZHORP_SECRET","")
SESSION_SECONDS=60*60*24*7

def session_token(expiry):
    payload=str(expiry)
    sig=hmac.new(AUTH_SECRET.encode(),payload.encode(),hashlib.sha256).hexdigest()
    return payload+"."+sig

def valid_session(token):
    if not AUTH_PASSWORD or not AUTH_SECRET or not token: return False
    try:
        expiry,sig=token.split(".",1)
        if int(expiry)<int(time.time()): return False
        expected=hmac.new(AUTH_SECRET.encode(),expiry.encode(),hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig,expected)
    except Exception: return False

LOGIN_HTML="""<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="theme-color" content="#070a10"><title>zhorp.bot login</title><style>*{box-sizing:border-box}body{margin:0;min-height:100vh;display:grid;place-items:center;background:#070a10;color:#f5f7fb;font:16px system-ui}.card{width:min(90vw,380px);padding:28px;border:1px solid #263041;border-radius:18px;background:#101722}h1{margin:0 0 8px}p{color:#aab4c3}input,button{width:100%;padding:14px;border-radius:10px;font:inherit}input{margin:16px 0;background:#080d15;border:1px solid #344256;color:white}button{border:0;background:#36e0a0;color:#07120e;font-weight:700}#err{color:#ff8585;min-height:24px}</style></head><body><form class="card" id="login"><h1>zhorp.bot</h1><p>Sign in to your private dashboard.</p><input id="password" type="password" autocomplete="current-password" placeholder="Dashboard password" required><button>Sign in</button><p id="err"></p></form><script>document.querySelector('#login').addEventListener('submit',async e=>{e.preventDefault();const r=await fetch('/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({password:document.querySelector('#password').value})});if(r.ok)location.href='/';else document.querySelector('#err').textContent=r.status===503?'Server login is not configured.':'Incorrect password.'})</script></body></html>"""


@app.middleware("http")
async def require_login(request: Request, call_next):
    path=request.url.path
    if path in ("/login","/health") or path.startswith("/static/"):
        return await call_next(request)
    if not AUTH_PASSWORD or not AUTH_SECRET:
        return JSONResponse({"detail":"Server authentication is not configured. Set ZHORP_PASSWORD and ZHORP_SECRET."},status_code=503)
    if not valid_session(request.cookies.get("zhorp_session")):
        if path=="/": return RedirectResponse("/login",status_code=303)
        return JSONResponse({"detail":"Authentication required"},status_code=401)
    return await call_next(request)

@app.get("/login")
async def login_page(): return HTMLResponse(LOGIN_HTML)

@app.post("/login")
async def login(request: Request):
    if not AUTH_PASSWORD or not AUTH_SECRET:
        return JSONResponse({"detail":"Authentication is not configured"},status_code=503)
    try: supplied=(await request.json()).get("password","")
    except Exception: supplied=""
    if not isinstance(supplied,str) or not secrets.compare_digest(supplied,AUTH_PASSWORD):
        return JSONResponse({"detail":"Invalid password"},status_code=401)
    response=JSONResponse({"ok":True})
    response.set_cookie("zhorp_session",session_token(int(time.time())+SESSION_SECONDS),httponly=True,secure=request.url.scheme=="https",samesite="strict",max_age=SESSION_SECONDS,path="/")
    return response

@app.get("/health")
async def health(): return {"ok":True}

app.mount('/static',StaticFiles(directory=ROOT/'static'),name='static')
@app.get('/')
async def home(): return HTMLResponse((ROOT/'static'/'index.html').read_text())
@app.get('/api/state')
async def get_state(): return {"state":state,"history":chart_history[-180:],"predictions":db.recent_predictions(20),"stats":db.prediction_stats()}
@app.get('/api/metrics')
async def metrics(): return {"model":state.get('model_metrics'),"stats":db.prediction_stats(),"history_count":db.candle_count()}
@app.post('/api/history/sync')
async def history_sync(days:int=30):
    if days<2 or days>90: raise HTTPException(400,'days must be between 2 and 90')
    try:
        result=await sync_history(days); state['history_count']=result['stored_candles']; await broadcast(); return result
    except Exception as e: raise HTTPException(502,f'Historical data sync failed: {str(e)[:250]}')
@app.post('/api/train')
async def train():
    global model
    try:
        result=await asyncio.to_thread(train_and_backtest)
        model=LogisticModel.from_dict(db.load_model()); state['model_ready']=model.ready; state['model_metrics']=result['metrics']; state['history_count']=db.candle_count(); await broadcast(); return result
    except Exception as e: raise HTTPException(400,str(e))
@app.get('/api/backtest')
async def backtest(): return {"metrics":state.get('model_metrics'),"stats":db.prediction_stats(),"threshold":THRESHOLD}
@app.websocket('/ws')
async def socket(ws:WebSocket):
    if not valid_session(ws.cookies.get('zhorp_session')):
        await ws.close(code=4401); return
    await ws.accept(); clients.add(ws)
    try:
        await ws.send_json({"state":state,"history":chart_history[-180:],"predictions":db.recent_predictions(20),"stats":db.prediction_stats()})
        while True: await ws.receive_text()
    except WebSocketDisconnect: clients.discard(ws)
