import sys; sys.path.insert(0,'/tmp/research'); from bt import *
from sklearn.ensemble import HistGradientBoostingClassifier as G
from sklearn.linear_model import LogisticRegression
out=[]
for sym in ['BTCUSDT','ETHUSDT']:
    df=load(sym); d=df.resample('5min').agg({'o':'first','h':'max','l':'min','c':'last'}).dropna(); c=d.c
    F=pd.DataFrame(index=d.index)
    for k in (1,2,3,6,12,36,72): F[f'r{k}']=np.log(c/c.shift(k))
    for n in (3,7,14): F[f'rsi{n}']=rsi(c,n)
    F['vol']=np.log(c/c.shift()).rolling(24).std(); F['z']=(c-c.rolling(20).mean())/c.rolling(20).std()
    F['trend']=c/c.rolling(200).mean()-1; F['hr']=d.index.hour; F['rng']=(d.h-d.l)/c
    for H in (1,2,3,4):  # 5,10,15,20 minutes
        y=np.sign(c.shift(-H)-c); ok=F.notna().all(axis=1)&(y!=0)&y.notna()
        yb=(y>0).astype(int)
        A=ok&(d.index<'2023-01-01');B=ok&(d.index>='2023-01-01')&(d.index<'2025-01-01');C=ok&(d.index>='2025-01-01')
        m=G(max_iter=150,learning_rate=0.05,max_depth=4,min_samples_leaf=500).fit(F[A],yb[A])
        for nm,M in (('B',B),('C',C)):
            p=m.predict_proba(F[M])[:,1]; yy=yb[M].values
            # trade only confident side: top 10% most extreme probabilities
            for q in (1.0,0.2,0.05):
                dist=np.abs(p-0.5); thr=np.quantile(dist,1-q); sel=dist>=thr
                pred=(p>0.5)[sel]; w=(pred==yy[sel]).mean(); n=sel.sum()
                out.append((sym,H*5,nm,q,n,round(w,4),round((w*.83-(1-w)),4)))
R=pd.DataFrame(out,columns=['sym','min','set','top_frac','n','win','ev']); print(R.to_string())
