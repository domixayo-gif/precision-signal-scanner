import sys; sys.path.insert(0,__import__('os').path.dirname(__import__('os').path.abspath(__file__))); from bt import *
import glob
rows=[]
for f in sorted(glob.glob('/tmp/d1s/*.csv')):
    sym=f.split('/')[-1].split('-')[0]
    df=pd.read_csv(f,header=None,usecols=[0,1,4],names=['t','o','c'],dtype={'t':'int64','o':'float64','c':'float64'})
    t=df.t.values; t=np.where(t>1e14,t//1000,t)//1000  # seconds
    idx=pd.to_datetime(t,unit='s'); s=pd.Series(df.o.values,index=idx); s=s[~s.index.duplicated()]
    full=s.reindex(pd.date_range(s.index[0].ceil('5min'),s.index[-1],freq='1s')).ffill()
    c5=full.iloc[299::300] # price at last second of each 5min? use close ≈ open of next second
    c5=full.resample('5min').last(); sma=c5.rolling(200).mean(); r=rsi(c5,3)
    for name,sig in [('trend',((r<10)&(c5>sma)).astype(int)-((r>90)&(c5<sma)).astype(int)),('plain',(r<10).astype(int)-(r>90).astype(int))]:
        sg=sig[sig!=0]; 
        for d in [0,5,10,20,30,60]:
            et=sg.index+pd.Timedelta(seconds=300+d); xt=et+pd.Timedelta(seconds=300)
            e=full.reindex(et).values; x=full.reindex(xt).values; ok=~np.isnan(e)&~np.isnan(x)
            rr=np.sign(x-e)[ok]*sg.values[ok]; rows.append((sym,name,d,(rr>0).sum(),(rr<0).sum()))
R=pd.DataFrame(rows,columns=['sym','strat','delay','w','l']).groupby(['sym','strat','delay']).sum()
R['n']=R.w+R.l; R['p']=R.w/R.n
for pay in (0.8,0.83,0.86): R[f'ev{pay}']=(R.w*pay-R.l)/R.n
print(R.round(4))
