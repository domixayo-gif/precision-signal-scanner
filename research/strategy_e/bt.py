import os, glob, numpy as np, pandas as pd, itertools, sys, json
from math import erf, sqrt
DATA_DIR=os.getenv('DATA_DIR','/tmp/data')
PAY=0.83; BE=1/(1+PAY)
def load(sym):
    fs=sorted(glob.glob(f'{DATA_DIR}/{sym}-1m-*.csv'))
    df=pd.concat([pd.read_csv(f,header=None,usecols=[0,1,2,3,4],names=['t','o','h','l','c']) for f in fs])
    df['t']=pd.to_datetime(np.where(df.t>1e14,df.t//1000,df.t),unit='ms'); return df.set_index('t').sort_index()
def rsi(c,n):
    d=c.diff(); u=d.clip(lower=0).ewm(alpha=1/n,adjust=False).mean(); dn=(-d.clip(upper=0)).ewm(alpha=1/n,adjust=False).mean()
    return 100-100/(1+u/dn)
def ema(c,n): return c.ewm(span=n,adjust=False).mean()
def signals(df):
    c,o,h,l=df.c,df.o,df.h,df.l; S={}
    sma200=c.rolling(200).mean()
    for n,lo in [(2,5),(2,10),(3,10)]:
        r=rsi(c,n); S[f'rsi{n}_{lo}_trend']=(((r<lo)&(c>sma200)).astype(int)-((r>100-lo)&(c<sma200)).astype(int))
        S[f'rsi{n}_{lo}_plain']=((r<lo).astype(int)-(r>100-lo).astype(int))
    for n,lo in [(7,25),(14,30),(14,20)]:
        r=rsi(c,n); S[f'rsi{n}_{lo}']=((r<lo).astype(int)-(r>100-lo).astype(int))
    for n,k in [(20,2),(20,2.5),(20,3)]:
        m=c.rolling(n).mean(); s=c.rolling(n).std()
        up,dn=m+k*s,m-k*s
        S[f'bb{n}_{k}_rev']=((c<dn).astype(int)-(c>up).astype(int))
        r=rsi(c,14); S[f'bb{n}_{k}_rsi']=(((c<dn)&(r<30)).astype(int)-((c>up)&(r>70)).astype(int))
        S[f'bb{n}_{k}_brk']=-S[f'bb{n}_{k}_rev']
    ll=l.rolling(14).min(); hh=h.rolling(14).max(); k=100*(c-ll)/(hh-ll); d=k.rolling(3).mean()
    S['stoch_xup']=(((k.shift()<d.shift())&(k>d)&(k<20)).astype(int)-((k.shift()>d.shift())&(k<d)&(k>80)).astype(int))
    wr=-100*(hh-c)/(hh-ll); S['willr']=((wr<-90).astype(int)-(wr>-10).astype(int))
    mac=ema(c,12)-ema(c,26); sig=ema(mac,9)
    S['macd_x']=(((mac.shift()<sig.shift())&(mac>sig)).astype(int)-((mac.shift()>sig.shift())&(mac<sig)).astype(int))
    e5,e20,e50=ema(c,5),ema(c,20),ema(c,50)
    S['ema5_20x']=(((e5.shift()<e20.shift())&(e5>e20)).astype(int)-((e5.shift()>e20.shift())&(e5<e20)).astype(int))
    up_t=(e20>e50); dn_t=(e20<e50)
    S['ema_pullback']=(((c<e20)&(c.shift()>=e20.shift())&up_t).astype(int)-((c>e20)&(c.shift()<=e20.shift())&dn_t).astype(int))
    body=(c-o); bs=body.shift()
    S['engulf']=(((bs<0)&(body>0)&(c>o.shift())&(o<c.shift())).astype(int)-((bs>0)&(body<0)&(c<o.shift())&(o>c.shift())).astype(int))
    rng=(h-l).replace(0,np.nan)
    S['pin']=(((np.minimum(o,c)-l)/rng>0.66).astype(int)-((h-np.maximum(o,c))/rng>0.66).astype(int))
    for n in (3,4,5):
        dn_run=(body<0).rolling(n).sum()==n; up_run=(body>0).rolling(n).sum()==n
        S[f'run{n}_rev']=dn_run.astype(int)-up_run.astype(int); S[f'run{n}_mom']=-S[f'run{n}_rev']
    don=h.rolling(20).max().shift(); dol=l.rolling(20).min().shift()
    S['donch_brk']=((c>don).astype(int)-(c<dol).astype(int))
    S['donch_fade']=-S['donch_brk']
    return S
def outcomes(df,S,N):
    # entry next open, exit close N bars after entry bar open => close of bar t+N
    entry=df.o.shift(-1); exitp=df.c.shift(-N)
    res=np.sign(exitp-entry)
    return res
def stats(sig,res,mask=None):
    m=(sig!=0)&res.notna()
    if mask is not None:m&=mask
    r=(res[m]*sig[m]); n=int((r!=0).sum()); w=int((r>0).sum())
    if n==0:return 0,0,0.0,0.0
    p=w/n; z=(p-BE)/sqrt(BE*(1-BE)/n); ev=(w*PAY-(n-w))/n
    return n,w,p,ev,z
