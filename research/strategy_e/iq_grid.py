import sys,glob,os; sys.path.insert(0,'/tmp/research'); from bt import *
def st(sig,res,mask):
    m=(sig!=0)&res.notna()&mask; r=(res[m]*sig[m]); w=int((r>0).sum()); l=int((r<0).sum()); t=int((r==0).sum()); d=w+l
    return (w,l,t)
rows=[]
for f in sorted(glob.glob('/tmp/iq/data/*.csv')):
    a=os.path.basename(f)[:-4]
    try: df=pd.read_csv(f)
    except Exception: continue
    if len(df)<1000: continue
    df['t']=pd.to_datetime(df['from'],unit='s'); df=df.set_index('t').sort_index().rename(columns={'open':'o','high':'h','low':'l','close':'c'})[['o','h','l','c']]
    grp='OTC' if a.endswith('OTC') else 'REG'
    cut=df.index[0]+(df.index[-1]-df.index[0])*0.65
    for tf,Ns in (('1min',[1,2,3,5]),('5min',[1,2,3,4]),('15min',[1,2])):
        d=df if tf=='1min' else df.resample(tf).agg({'o':'first','h':'max','l':'min','c':'last'}).dropna()
        S=signals(d)
        P={'A':d.index<cut,'B':d.index>=cut}
        for N in Ns:
            res=outcomes(d,S,N)
            for k,s in S.items():
                for pk,mk in P.items(): rows.append((a,grp,tf,N,k,pk)+st(s,res,mk))
R=pd.DataFrame(rows,columns=['asset','grp','tf','N','strat','per','w','l','t']); R.to_csv('/tmp/research/iq_grid.csv',index=False); print(len(R))
