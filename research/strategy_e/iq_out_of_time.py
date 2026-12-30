import sys,glob,os; sys.path.insert(0,'/tmp/research'); sys.path.insert(0,'/home/user/precision-signal-scanner'); from bt import *
from order_expiry import calculate_raw_expiry
old0=int(pd.read_csv('/tmp/iq/data/EURUSD.csv')['from'].min())
print('old window starts',pd.to_datetime(old0,unit='s'))
rows=[]
for f in sorted(glob.glob('/tmp/iq2/data/*.csv')):
    a=os.path.basename(f)[:-4]; df=pd.read_csv(f); df['t']=df['from'].astype('int64'); df=df.set_index('t').sort_index()
    print(a,pd.to_datetime(df.index[0],unit='s'),len(df))
    o=df.open; c=df.close
    d5=df.copy(); d5.index=pd.to_datetime(d5.index,unit='s'); d5=d5.rename(columns={'open':'o','high':'h','low':'l','close':'c'})
    d5=d5.resample('5min').agg({'o':'first','h':'max','l':'min','c':'last'}).dropna(); S=signals(d5)
    for k in ['bb20_2_rsi','bb20_2.5_rsi','bb20_2_rev','bb20_2.5_rev']:
        s=S[k]; s=s[s!=0]
        for T,dirn in s.items():
            ts=int(T.timestamp())+300; ex=calculate_raw_expiry(ts+15,15)
            if ts not in o.index or (ex-60) not in c.index: continue
            r=np.sign(c.loc[ex-60]-o.loc[ts])*dirn
            rows.append((a,k,(ex-ts)//60,'NEW_before' if ts<old0 else 'OLD_selection',r))
R=pd.DataFrame(rows,columns=['asset','strat','real_min','per','r'])
def agg(g):
    w=(g.r>0).sum();l=(g.r<0).sum();t=(g.r==0).sum(); n=w+l
    return pd.Series({'n':n,'p':w/max(n,1),'ev':(w*.83-l)/max(n+t,1),'z':((w/max(n,1))-1/1.83)/np.sqrt(1/1.83*(1-1/1.83)/max(n,1))})
print(R.groupby(['strat','per']).apply(agg).round(3))
print(R[R.strat=='bb20_2_rsi'].groupby(['real_min','per']).apply(agg).round(3))
