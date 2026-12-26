import sys,glob,os; sys.path.insert(0,'/tmp/research'); sys.path.insert(0,'/home/user/precision-signal-scanner'); from bt import *
from order_expiry import calculate_raw_expiry
rows=[]
for f in sorted(glob.glob('/tmp/iq/data/*.csv')):
    a=os.path.basename(f)[:-4]
    if a.endswith('OTC'): continue
    df=pd.read_csv(f); 
    if len(df)<1000: continue
    df['t']=df['from'].astype('int64'); df=df.set_index('t').sort_index()
    o=df.open; c=df.close
    d5=df.copy(); d5.index=pd.to_datetime(d5.index,unit='s'); d5=d5.rename(columns={'open':'o','high':'h','low':'l','close':'c'})
    d5=d5.resample('5min').agg({'o':'first','h':'max','l':'min','c':'last'}).dropna()
    S=signals(d5); cut=d5.index[0]+(d5.index[-1]-d5.index[0])*0.65
    for k in ['bb20_2.5_rev','bb20_2.5_rsi','bb20_2_rev','bb20_2_rsi']:
        s=S[k]; s=s[s!=0]
        for target in (15,20):
          for delay in (15,):
            for T,dirn in s.items():
                ts=int(T.timestamp())+300   # bar close
                ent=ts+delay; ex=calculate_raw_expiry(ent,target)
                if ts not in o.index or (ex-60) not in c.index: continue
                e=o.loc[ts]; x=c.loc[ex-60]; r=np.sign(x-e)*dirn
                rows.append((a,k,target,(ex-ts)//60,'A' if T<cut else 'B',r))
R=pd.DataFrame(rows,columns=['asset','strat','target','real_min','per','r'])
print(R.groupby(['target','real_min']).size())
def agg(g):
    w=(g.r>0).sum();l=(g.r<0).sum();t=(g.r==0).sum(); return pd.Series({'n':w+l,'p':w/max(w+l,1),'ev':(w*.83-l)/max(w+l+t,1)})
print(R.groupby(['strat','target','per']).apply(agg).round(3).unstack('per'))
print('--- exact 20-minute subset only (target 20)')
S20=R[(R.target==20)&(R.real_min==20)]
print(S20.groupby(['strat','per']).apply(agg).round(3).unstack('per'))
print('by asset, bb20_2_rsi, exact20:'); print(S20[S20.strat=='bb20_2_rsi'].groupby('asset').apply(agg).round(3))
print('--- bb20_2_rsi by real expiry minute')
X=R[R.strat=='bb20_2_rsi']
print(X.groupby(['target','real_min','per']).apply(agg).round(3).unstack('per'))
