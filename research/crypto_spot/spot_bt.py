import sys, glob, numpy as np, pandas as pd
FEE=0.001; SLIP=0.0002; RT=2*(FEE+SLIP)
def load(sym):
    fs=sorted(glob.glob(f'/tmp/data/{sym}-1m-*.csv')); out=[]
    for f in fs:
        d=pd.read_csv(f,header=None,usecols=[0,1,2,3,4],names=['t','o','h','l','c'])
        out.append(d)
    d=pd.concat(out); t=d.t.astype('int64'); t=t.where(t<1e14,t//1000)
    d.index=pd.to_datetime(t,unit='ms'); return d.drop(columns='t')
def bars(d,rule):
    return d.resample(rule).agg({'o':'first','h':'max','l':'min','c':'last'}).dropna()
def rsi(c,n):
    d=c.diff(); u=d.clip(lower=0).ewm(alpha=1/n,adjust=False).mean(); w=(-d.clip(upper=0)).ewm(alpha=1/n,adjust=False).mean()
    return 100-100/(1+u/w.replace(0,np.nan))
def run(b,entry,exitf,maxhold):
    """entry: bool array (signal on bar i close -> buy next open). exitf: bool array exit signal at close -> sell next open."""
    o=b.o.values; n=len(b); rets=[];times=[]; i=0
    while i<n-2:
        if entry[i]:
            e=o[i+1]; j=i+1
            while j<n-2 and not exitf[j] and j-i<maxhold: j+=1
            x=o[j+1]; rets.append(x/e-1-RT); times.append(b.index[i]); i=j+1
        else: i+=1
    return pd.Series(rets,index=pd.DatetimeIndex(times))
def strat(b,name,p):
    c=b.c; 
    if name=='rsi_rev':
        n,th,sma,mh=p; r=rsi(c,n); tr=(c>c.rolling(sma).mean()) if sma else True
        return ((r<th)&tr).values,(r>50).values,mh
    if name=='donch':
        n,m=p; hi=b.h.rolling(n).max().shift(1); lo=b.l.rolling(m).min().shift(1)
        return (c>hi).values,(c<lo).values,10**9
    if name=='ema':
        f,s=p; ef=c.ewm(span=f,adjust=False).mean(); es=c.ewm(span=s,adjust=False).mean()
        return ((ef>es)&(ef.shift()<=es.shift())).values,(ef<es).values,10**9
    if name=='dip_trend':  # buy N% drop in k bars while above long SMA, exit after mh bars
        k,pct,sma,mh=p; ch=c/c.shift(k)-1; return ((ch<-pct)&(c>c.rolling(sma).mean())).values,np.zeros(len(c),bool),mh
P={'A':('2021','2022'),'B':('2023','2024'),'C':('2025','2025')}
def summ(s):
    return len(s), s.mean()*100 if len(s) else np.nan, s.sum()*100 if len(s) else 0
if __name__=='__main__':
    grid=[]
    for tf in ['5min','15min','1h','4h']:
        for name,ps in [('rsi_rev',[(n,th,sma,mh) for n in (2,3,5) for th in (5,10,20) for sma in (0,200) for mh in (12,48)]),
                        ('donch',[(20,10),(55,20),(100,50)]),('ema',[(12,26),(20,50),(50,200)]),
                        ('dip_trend',[(k,pc,200,mh) for k in (3,12) for pc in (0.01,0.02,0.04) for mh in (12,48)])]:
            grid.append((tf,name,ps))
    rows=[]
    for sym in ['BTCUSDT','ETHUSDT']:
        d=load(sym)
        for tf in ['5min','15min','1h','4h']:
            b=bars(d,tf)
            for t2,name,ps in grid:
                if t2!=tf: continue
                for p in ps:
                    en,ex,mh=strat(b,name,p); s=run(b,en,ex,mh)
                    r=dict(sym=sym,tf=tf,name=name,p=str(p))
                    for k,(a,z) in P.items():
                        n,m,t=summ(s[a:z]); r[k+'_n']=n; r[k+'_avg%']=round(m,3); r[k+'_tot%']=round(t,1)
                    rows.append(r)
        print(sym,'done',flush=True)
    df=pd.DataFrame(rows); df.to_csv('/home/user/work/spot_grid.csv',index=False)
    print(df.describe().T[['mean']])
