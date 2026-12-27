"""Twelve rule-based technical-style proxies plus ensembles. Paper research only."""
from __future__ import annotations
from math import isfinite
from typing import Any

MODEL_META = {
    "dow_theory": ("نظریه داو", "ساختار سقف/کف‌های بالاتر یا پایین‌تر و شکست ساختار"),
    "elliott_wave": ("امواج الیوت", "الگوی موجی ساده‌شده؛ نه شمارش حرفه‌ای موج"),
    "gann": ("گن", "شیب قیمت نسبت به ATR و تأیید شکست؛ تقریب زمان/قیمت"),
    "wyckoff": ("وایکوف", "Spring/Upthrust در محدوده با تأیید حجم"),
    "ict": ("ICT", "جمع‌آوری نقدینگی، جابه‌جایی قوی و شکاف ارزش منصفانه"),
    "smc": ("اسمارت مانی", "شکست ساختار و بازآزمایی ناحیه سفارش ساده‌شده"),
    "harmonic": ("هارمونیک", "الگوی تقریبی AB=CD با تلورانس نسبت‌های فیبوناچی"),
    "fibonacci": ("فیبوناچی", "اصلاح ۳۸٫۲ تا ۶۱٫۸ درصد موج اخیر و کندل تأییدی"),
    "price_action": ("پرایس اکشن", "پین‌بار/پوشای صعودی یا نزولی در لبه محدوده"),
    "vsa": ("VSA", "رابطه حجم نسبی، گستره کندل و محل بسته‌شدن"),
    "neowave": ("نئوویو", "تقریب موجی با تناوب و نسبت اصلاح؛ نه تحلیل تخصصی NEoWave"),
    "market_profile": ("مارکت پروفایل", "پروفایل حجم قیمت تقریبی از OHLCV، نه داده واقعی تیک"),
}
ENSEMBLES = {
    "consensus_all": list(MODEL_META),
    "smart_money": ["wyckoff", "ict", "smc", "vsa"],
    "trend_wave": ["dow_theory", "elliott_wave", "gann", "fibonacci", "neowave"],
    "price_volume": ["harmonic", "price_action", "vsa", "market_profile"],
}

def _atr(rows, period=14):
    tr=[]
    for p,c in zip(rows[-period-1:-1], rows[-period:]):
        tr.append(max(c[2]-c[3], abs(c[2]-p[4]), abs(c[3]-p[4])))
    return sum(tr)/len(tr) if tr else 0.0

def _pivots(rows, width=2):
    hs,ls=[],[]
    for p in range(width,len(rows)-width):
        if all(rows[p][2]>rows[j][2] for j in range(p-width,p+width+1) if j!=p): hs.append((p,rows[p][2]))
        if all(rows[p][3]<rows[j][3] for j in range(p-width,p+width+1) if j!=p): ls.append((p,rows[p][3]))
    return hs,ls

def _candle(r):
    o,h,l,c,v=map(float,r[1:6]); span=max(h-l,1e-12)
    return {"o":o,"h":h,"l":l,"c":c,"v":v,"body":abs(c-o),"span":span,
            "close_pos":(c-l)/span,"upper":h-max(o,c),"lower":min(o,c)-l}

def _signal_map(rows):
    out={k:None for k in MODEL_META}
    if len(rows)<65: return out
    cur,prev=_candle(rows[-1]),_candle(rows[-2])
    closes=[r[4] for r in rows]; highs=[r[2] for r in rows]; lows=[r[3] for r in rows]
    vols=[max(0.0,r[5]) for r in rows]; atr=_atr(rows)
    if atr<=0 or cur["c"]<=0: return out
    prior_h,prior_l=max(highs[-21:-1]),min(lows[-21:-1])
    vb=sum(vols[-21:-1])/20; vr=cur["v"]/vb if vb>0 else 0
    hp,lp=_pivots(rows[-60:],2); h2,l2=hp[-2:],lp[-2:]

    # Dow Theory: confirmed higher highs/higher lows or lower highs/lower lows.
    if len(h2)==2 and len(l2)==2:
        if h2[-1][1]>h2[-2][1] and l2[-1][1]>l2[-2][1] and cur["c"]>l2[-1][1]: out["dow_theory"]="LONG"
        elif h2[-1][1]<h2[-2][1] and l2[-1][1]<l2[-2][1] and cur["c"]<h2[-1][1]: out["dow_theory"]="SHORT"

    # Elliott proxy: impulse, 38.2-61.8% pullback, then resumption.
    if h2 and l2:
        ph,pl=h2[-1][1],l2[-1][1]; swing=ph-pl
        if swing>atr*2:
            ru=(ph-cur["c"])/swing; rd=(cur["c"]-pl)/swing
            if .382<=ru<=.618 and cur["c"]>cur["o"] and cur["c"]>prev["h"]: out["elliott_wave"]="LONG"
            elif .382<=rd<=.618 and cur["c"]<cur["o"] and cur["c"]<prev["l"]: out["elliott_wave"]="SHORT"

    # Gann proxy: normalized price/time slope near a one-unit ATR angle.
    slope=(closes[-1]-closes[-21])/20/atr
    if .035<=slope<=.12 and cur["c"]>max(highs[-6:-1]): out["gann"]="LONG"
    elif -.12<=slope<=-.035 and cur["c"]<min(lows[-6:-1]): out["gann"]="SHORT"

    # Wyckoff spring / upthrust with relative volume.
    if cur["l"]<prior_l and cur["c"]>prior_l and cur["close_pos"]>.65 and vr>=1.25: out["wyckoff"]="LONG"
    elif cur["h"]>prior_h and cur["c"]<prior_h and cur["close_pos"]<.35 and vr>=1.25: out["wyckoff"]="SHORT"

    # ICT proxy: sweep occurs on the prior closed candle; current candle confirms displacement/FVG.
    sweep_bar=_candle(rows[-2])
    sweep_window=rows[-22:-2]
    sweep_low=min(r[3] for r in sweep_window)
    sweep_high=max(r[2] for r in sweep_window)
    bull_sweep=sweep_bar["l"]<sweep_low and sweep_bar["c"]>sweep_low
    bear_sweep=sweep_bar["h"]>sweep_high and sweep_bar["c"]<sweep_high
    bull_fvg=rows[-1][3]>rows[-3][2]
    bear_fvg=rows[-1][2]<rows[-3][3]
    if bull_sweep and cur["c"]>cur["o"] and cur["body"]>=atr*.8 and cur["close_pos"]>=.65 and bull_fvg:
        out["ict"]="LONG"
    elif bear_sweep and cur["c"]<cur["o"] and cur["body"]>=atr*.8 and cur["close_pos"]<=.35 and bear_fvg:
        out["ict"]="SHORT"

    # SMC proxy: break of structure and retest of the last opposite candle.
    bull_ob=next((r for r in reversed(rows[-8:-1]) if r[4]<r[1]),None)
    bear_ob=next((r for r in reversed(rows[-8:-1]) if r[4]>r[1]),None)
    if bull_ob and cur["c"]>prior_h and cur["l"]<=bull_ob[2] and cur["c"]>bull_ob[4]: out["smc"]="LONG"
    elif bear_ob and cur["c"]<prior_l and cur["h"]>=bear_ob[3] and cur["c"]<bear_ob[4]: out["smc"]="SHORT"

    # Harmonic proxy: AB=CD symmetry after a Fibonacci-sized BC retracement.
    points=sorted([(p,v,"H") for p,v in hp[-3:]]+[(p,v,"L") for p,v in lp[-3:]])
    if len(points)>=4:
        a,b,c,d=points[-4:]; ab=abs(b[1]-a[1]); bc=abs(c[1]-b[1]); cd=abs(cur["c"]-c[1])
        ratio=bc/ab if ab else 0; sym=cd/ab if ab else 0
        if a[2]=="H" and b[2]=="L" and c[2]=="H" and .382<=ratio<=.886 and .75<=sym<=1.25 and cur["c"]<cur["o"]: out["harmonic"]="SHORT"
        elif a[2]=="L" and b[2]=="H" and c[2]=="L" and .382<=ratio<=.886 and .75<=sym<=1.25 and cur["c"]>cur["o"]: out["harmonic"]="LONG"

    # Fibonacci retracement zone of the previous 30-bar impulse.
    il,ih=min(lows[-31:-1]),max(highs[-31:-1]); span=ih-il
    if span>atr*2:
        if ih-span*.618<=cur["l"]<=ih-span*.382 and cur["c"]>cur["o"]: out["fibonacci"]="LONG"
        elif il+span*.382<=cur["h"]<=il+span*.618 and cur["c"]<cur["o"]: out["fibonacci"]="SHORT"

    # Price action: engulfing / rejection candle near the local range edge.
    be=cur["c"]>cur["o"] and prev["c"]<prev["o"] and cur["c"]>=prev["o"] and cur["o"]<=prev["c"]
    se=cur["c"]<cur["o"] and prev["c"]>prev["o"] and cur["c"]<=prev["o"] and cur["o"]>=prev["c"]
    bp=cur["lower"]>=max(cur["body"]*2,atr*.25) and cur["close_pos"]>=.68
    sp=cur["upper"]>=max(cur["body"]*2,atr*.25) and cur["close_pos"]<=.32
    if (be or bp) and cur["l"]<=min(lows[-10:])*1.003: out["price_action"]="LONG"
    elif (se or sp) and cur["h"]>=max(highs[-10:])*.997: out["price_action"]="SHORT"

    # VSA proxy: unusual volume + narrow/wide spread + close location.
    if vr>=1.6 and cur["span"]<=atr*.75 and cur["close_pos"]>=.72: out["vsa"]="LONG"
    elif vr>=1.6 and cur["span"]<=atr*.75 and cur["close_pos"]<=.28: out["vsa"]="SHORT"
    elif vr>=1.8 and cur["span"]>=atr*1.25 and cur["close_pos"]>=.82: out["vsa"]="LONG"
    elif vr>=1.8 and cur["span"]>=atr*1.25 and cur["close_pos"]<=.18: out["vsa"]="SHORT"

    # NeoWave proxy: alternating legs with bounded correction and renewed impulse.
    nw=sorted([(p,v,"H") for p,v in hp[-4:]]+[(p,v,"L") for p,v in lp[-4:]])
    if len(nw)>=3:
        a,b,c=nw[-3:]; leg=abs(b[1]-a[1]); corr=abs(c[1]-b[1])/leg if leg else 0
        if a[2]=="L" and b[2]=="H" and c[2]=="L" and .25<=corr<=.85 and cur["c"]>b[1] and cur["c"]>cur["o"]: out["neowave"]="LONG"
        elif a[2]=="H" and b[2]=="L" and c[2]=="H" and .25<=corr<=.85 and cur["c"]<b[1] and cur["c"]<cur["o"]: out["neowave"]="SHORT"

    # Market Profile approximation: volume-at-price bins from candle typical price.
    window=rows[-40:]; lo=min(r[3] for r in window); hi=max(r[2] for r in window)
    if hi>lo:
        bins=[0.0]*20
        for r in window:
            tp=(r[2]+r[3]+r[4])/3; idx=max(0,min(19,int((tp-lo)/(hi-lo)*20))); bins[idx]+=max(0.0,r[5])
        poc=lo+(max(range(20),key=lambda k:bins[k])+.5)*(hi-lo)/20
        if cur["c"]>poc+(hi-lo)*.15 and cur["close_pos"]>.6 and vr>=1.1: out["market_profile"]="LONG"
        elif cur["c"]<poc-(hi-lo)*.15 and cur["close_pos"]<.4 and vr>=1.1: out["market_profile"]="SHORT"
    return out

def _stats(trades, initial_equity):
    pnls=[float(t["net_pnl_usdt"]) for t in trades]; wins=[p for p in pnls if p>0]; losses=[p for p in pnls if p<0]
    gp,gl=sum(wins),abs(sum(losses)); eq=peak=initial_equity; dd=0.0
    for p in pnls:
        eq+=p; peak=max(peak,eq)
        if peak>0: dd=max(dd,(peak-eq)/peak*100)
    return {"trade_count":len(pnls),"wins":len(wins),"losses":len(losses),
            "win_rate_pct":round(len(wins)/len(pnls)*100,2) if pnls else None,
            "net_pnl_usdt":round(sum(pnls),4),"return_pct":round(sum(pnls)/initial_equity*100,4) if initial_equity else None,
            "profit_factor":round(gp/gl,4) if gl else ("infinite" if gp else None),
            "avg_win_usdt":round(gp/len(wins),4) if wins else 0.0,
            "avg_loss_usdt":round(gl/len(losses),4) if losses else 0.0,
            "max_drawdown_pct":round(dd,4),"expectancy_usdt":round(sum(pnls)/len(pnls),4) if pnls else None}

def _simulate(rows, signals, risk_usdt, fee_rate, slippage_rate, atr_mult,
              reward_r, max_hold, initial_equity, max_exposure_pct):
    trades=[]
    equity=float(initial_equity)
    i=65
    while i<len(rows)-1:
        if equity<=0:
            break
        side=signals[i]
        if side not in ("LONG","SHORT"):
            i+=1
            continue
        raw=float(rows[i+1][1]); a=_atr(rows[:i+1],14)
        if a<=0 or raw<=0:
            i+=1
            continue
        dist=max(a*atr_mult,raw*.001)
        entry=raw*(1+slippage_rate if side=="LONG" else 1-slippage_rate)
        stop=raw-dist if side=="LONG" else raw+dist
        target=raw+dist*reward_r if side=="LONG" else raw-dist*reward_r
        stop_fill=stop*(1-slippage_rate if side=="LONG" else 1+slippage_rate)
        loss_unit=abs(entry-stop_fill)+(entry+stop_fill)*fee_rate
        if loss_unit<=0:
            i+=1
            continue
        # Apply the user's maximum wallet-exposure limit before sizing the position.
        risk_sized_qty=risk_usdt/loss_unit
        max_notional=equity*max_exposure_pct/100.0
        exposure_capped_qty=max_notional/entry
        qty=min(risk_sized_qty,exposure_capped_qty)
        if qty<=0:
            break
        actual_risk=qty*loss_unit
        exit_idx=min(len(rows)-1,i+max_hold)
        exit_raw=float(rows[exit_idx][4])
        reason="time_exit"
        for j in range(i+1,min(len(rows),i+max_hold+1)):
            bar=rows[j]
            sh,th=(bar[3]<=stop,bar[2]>=target) if side=="LONG" else (bar[2]>=stop,bar[3]<=target)
            if sh:
                exit_idx=j
                exit_raw=min(stop,bar[1]) if side=="LONG" else max(stop,bar[1])
                reason="stop_loss"
                break
            if th:
                exit_idx=j
                exit_raw=target
                reason="take_profit"
                break
        fill=exit_raw*(1-slippage_rate if side=="LONG" else 1+slippage_rate)
        gross=(fill-entry)*qty if side=="LONG" else (entry-fill)*qty
        fees=(entry+fill)*qty*fee_rate
        net=gross-fees
        equity+=net
        trades.append({
            "side":side,"signal_time_ms":int(rows[i][0]),"entry_time_ms":int(rows[i+1][0]),
            "exit_time_ms":int(rows[exit_idx][0]),"entry_price":round(entry,10),
            "exit_price":round(fill,10),"stop_loss":round(stop,10),"take_profit":round(target,10),
            "requested_risk_usdt":risk_usdt,"risk_budget_usdt":round(actual_risk,6),
            "max_exposure_pct":max_exposure_pct,"max_notional_usdt":round(max_notional,6),
            "position_notional_usdt":round(entry*qty,6),
            "position_size_capped":qty<risk_sized_qty,
            "quantity":round(qty,10),"gross_pnl_usdt":round(gross,6),
            "estimated_fees_usdt":round(fees,6),"net_pnl_usdt":round(net,6),
            "equity_after_trade":round(equity,6),"r_multiple":round(net/actual_risk,4) if actual_risk else None,
            "exit_reason":reason,"bars_held":exit_idx-i,
            "execution":"paper_only_no_orders_sent"})
        i=exit_idx+1
    return trades

def run_strategy_lab(candles, *, symbol, timeframe="5m", risk_usdt=10.0,
                     fee_rate=.0006, slippage_rate=.0005, atr_mult=1.5,
                     reward_r=2.0, max_hold_bars=24, initial_equity=500.0, max_exposure_pct=20.0, detail_limit=30):
    if len(candles)<180: raise ValueError("حداقل ۱۸۰ کندل معتبر برای آزمایش ۱۲ سبک لازم است")
    if not (isfinite(risk_usdt) and 0<risk_usdt<=1000): raise ValueError("risk_usdt must be between 0 and 1000")
    if not (isfinite(fee_rate) and 0<=fee_rate<=.02 and isfinite(slippage_rate) and 0<=slippage_rate<=.02): raise ValueError("invalid fee_rate or slippage_rate")
    if not (1<=atr_mult<=5 and 1<=reward_r<=5 and 1<=max_hold_bars<=500): raise ValueError("invalid stop, target or holding-period parameters")
    if not (isfinite(initial_equity) and initial_equity>0 and isfinite(max_exposure_pct) and 1<=max_exposure_pct<=100): raise ValueError("initial_equity must be positive and max_exposure_pct between 1 and 100")
    rows=[]
    for raw in sorted(candles,key=lambda x:int(x[0])):
        if len(raw)<6: continue
        r=[float(x) for x in raw[:6]]
        if all(isfinite(x) for x in r) and r[0]>0 and r[1]>0 and r[2]>=r[3]>0: rows.append(r)
    if len(rows)<180: raise ValueError("کمتر از ۱۸۰ کندل OHLCV معتبر پس از پاک‌سازی باقی ماند")
    if len({int(r[0]) for r in rows})!=len(rows):
        d={int(r[0]):r for r in rows}; rows=[d[k] for k in sorted(d)]
    split=max(100,int(len(rows)*.70)); signals={k:[None]*len(rows) for k in MODEL_META}
    for i in range(65,len(rows)):
        found=_signal_map(rows[:i+1])
        for k,v in found.items(): signals[k][i]=v
    reports={}
    for k,meta in MODEL_META.items():
        trades=_simulate(rows,signals[k],risk_usdt,fee_rate,slippage_rate,atr_mult,reward_r,max_hold_bars,initial_equity,max_exposure_pct)
        train_rows=rows[:split]
        train_signals=signals[k][:split]
        train=_simulate(train_rows,train_signals,risk_usdt,fee_rate,slippage_rate,atr_mult,reward_r,max_hold_bars,initial_equity,max_exposure_pct)
        oos_signals=[None]*len(rows)
        oos_signals[split:]=signals[k][split:]
        test=_simulate(rows,oos_signals,risk_usdt,fee_rate,slippage_rate,atr_mult,reward_r,max_hold_bars,initial_equity,max_exposure_pct)
        reports[k]={"name_fa":meta[0],"rule_proxy":meta[1],"all_period":_stats(trades,initial_equity),
                    "train_70pct":_stats(train,initial_equity),"out_of_sample_30pct":_stats(test,initial_equity),
                    "signal_count":sum(bool(x) for x in signals[k]),"trades_detail":trades[-detail_limit:]}
    combos={}
    for name,members in ENSEMBLES.items():
        s=[None]*len(rows); required=3 if name=="consensus_all" else max(2,(len(members)+1)//2)
        for i in range(65,len(rows)):
            votes=[signals[m][i] for m in members]; longs=votes.count("LONG"); shorts=votes.count("SHORT")
            if longs>=required and longs>shorts: s[i]="LONG"
            elif shorts>=required and shorts>longs: s[i]="SHORT"
        trades=_simulate(rows,s,risk_usdt,fee_rate,slippage_rate,atr_mult,reward_r,max_hold_bars,initial_equity,max_exposure_pct)
        train=_simulate(rows[:split],s[:split],risk_usdt,fee_rate,slippage_rate,atr_mult,reward_r,max_hold_bars,initial_equity,max_exposure_pct)
        oos_signals=[None]*len(rows)
        oos_signals[split:]=s[split:]
        test=_simulate(rows,oos_signals,risk_usdt,fee_rate,slippage_rate,atr_mult,reward_r,max_hold_bars,initial_equity,max_exposure_pct)
        combos[name]={"members":members,"minimum_agreeing_models":required,
            "all_period":_stats(trades,initial_equity),"train_70pct":_stats(train,initial_equity),
            "out_of_sample_30pct":_stats(test,initial_equity),"trades_detail":trades[-detail_limit:]}
    ranking=sorted([{"model":k,"name_fa":MODEL_META[k][0],
        "oos_net_pnl_usdt":v["out_of_sample_30pct"]["net_pnl_usdt"],
        "oos_trade_count":v["out_of_sample_30pct"]["trade_count"],
        "oos_profit_factor":v["out_of_sample_30pct"]["profit_factor"],
        "oos_max_drawdown_pct":v["out_of_sample_30pct"]["max_drawdown_pct"]} for k,v in reports.items()],
        key=lambda x:(x["oos_net_pnl_usdt"],x["oos_trade_count"]),reverse=True)
    return {"ok":True,"status":"completed","symbol":symbol,"timeframe":timeframe,"candles_used":len(rows),
        "period_start_ms":int(rows[0][0]),"period_end_ms":int(rows[-1][0]),
        "split":{"train_percent":70,"out_of_sample_percent":30,"out_of_sample_start_ms":int(rows[split][0])},
        "assumptions":{"entry":"next candle open; signals use completed candles only",
            "stop":f"{atr_mult} x ATR(14), minimum 0.1%","target":f"{reward_r}R","max_holding_bars":max_hold_bars,
            "risk_usdt_per_trade_requested":risk_usdt,"max_wallet_exposure_pct":max_exposure_pct,"fee_rate_per_side":fee_rate,"slippage_rate_per_side":slippage_rate,
            "same_candle_stop_and_target":"stop_loss_first","position_policy":"one position per model/ensemble at a time; train and holdout are independently simulated from initial equity"},
        "individual_models":reports,"combined_models":combos,"oos_ranking":ranking,
        "limitations":["Elliott, Gann, ICT, SMC, Harmonic and NeoWave are subjective schools; these are explicit research proxies, not canonical discretionary implementations.",
            "Market Profile is approximated from candle OHLCV, not tick-level volume-at-price/TPO.",
            "70/30 chronological split is a first out-of-sample screen, not full walk-forward proof; repeat across symbols/timeframes/regimes.",
            "Fees/slippage are estimates; actual spread, funding, contract rules and fills differ.",
            "No live orders, wallet access or broker connection is used.",
            "This adapter currently tests crypto OHLCV only; forex requires a separate data provider/feed."],
        "execution":"PAPER_ONLY_NO_ORDERS_SENT"}
