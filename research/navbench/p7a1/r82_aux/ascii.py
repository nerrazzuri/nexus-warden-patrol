import sys, numpy as np
n=80; c=(np.arange(n)-n/2+0.5)*0.1
z=np.load(sys.argv[1]); k=np.unpackbits(z["known"],axis=-1)[:,:n*n].reshape(-1,n,n).astype(bool)
o=np.unpackbits(z["occ"],axis=-1)[:,:n*n].reshape(-1,n,n).astype(bool)
fk=k.mean(0); fo=o.mean(0)
rows=[r for r in range(n) if -1.6<c[r]<1.6]; cols=[j for j in range(n) if -1.6<c[j]<1.6][::-1]
print("known freq digit 0-9 (#>=0.95); rows x(+front) ; cols y from +1.55(left) to -1.55(right); B = body footprint |x|<=.465,|y|<=.24")
for r in rows[::-1]:
    s=""
    for j in cols:
        f=fk[r,j]; ch="#" if f>=0.95 else str(int(f*10))
        if abs(c[r])<=0.465 and abs(c[j])<=0.24: ch="B" if f<0.5 else ch.lower()
        s+=ch
    print(f"{c[r]:+.2f} {s}")
print("occ freq >=0.05 marked O")
for r in rows[::-1]:
    print(f"{c[r]:+.2f} "+"".join("O" if fo[r,j]>=0.05 else ("B" if abs(c[r])<=0.465 and abs(c[j])<=0.24 else ".") for j in cols))
