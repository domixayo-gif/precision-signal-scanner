import os, sys; sys.path.insert(0,os.path.dirname(os.path.abspath(__file__))); from bt import *
def st(sig,res,mask):
    m=(sig!=0)&res.notna()&mask; r=(res[m]*sig[m]); w=int((r>0).sum()); l=int((r<0).sum()); t=int((r==0).sum())
    d=w+l
    if d==0: return (0,0,0,0,0.0,0.0,0.0)
    p=w/d; z=(p-BE)/sqrt(BE*(1-BE)/d); ev=(w*PAY-l)/(d+t)
    return (w,l,t,d,p,ev,z)
rows=[]
for sym in ['BTCUSDT','ETHUSDT','EURUSDT','BNBUSDT']:
    df=load(sym); 
    for tf in ['1m','5m']:
        d=df if tf=='1m' else df.resample('5min').agg({'o':'first','h':'max','l':'min','c':'last'}).dropna()
        S=signals(d)
        for N in ([1,2,3,5] if tf=='1m' else [1,3]):
            res=outcomes(d,S,N)
            P={'A':d.index<'2023-01-01','B':(d.index>='2023-01-01')&(d.index<'2025-01-01'),'C':d.index>='2025-01-01'}
            for k,s in S.items():
                out=[sym,tf,N,k]
                for pk,mk in P.items(): out+=list(st(s,res,mk))
                rows.append(out)
    print(sym,flush=True)
cols=['sym','tf','N','strat']+[f'{x}_{p}' for p in 'ABC' for x in ['w','l','t','d','p','ev','z']]
R=pd.DataFrame(rows,columns=cols); R.to_csv('grid2.csv',index=False)
