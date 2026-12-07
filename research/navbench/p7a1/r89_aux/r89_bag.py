import sqlite3,struct,math,json
db="/media/liang/E/navbench-wt/bagviews/nav-20261203-145355/nav-20261203-145355_0.db3"
con=sqlite3.connect(f"file:{db}?mode=ro",uri=True)
tid={n:i for i,n in con.execute("SELECT id,name FROM topics")}
print({n:tid[n] for n in tid if any(k in n for k in ("front_lidar","lio","odom","loc"))})
tmin=con.execute("SELECT MIN(timestamp) FROM messages").fetchone()[0]
lo,hi=int(tmin+330e9),int(tmin+390e9)
for t in ("/front_lidar","/front_lidar/imu","/nexwar_loc/lio/odom"):
    if t in tid:
        n=con.execute("SELECT COUNT(*) FROM messages WHERE topic_id=? AND timestamp>=? AND timestamp<?",(tid[t],lo,hi)).fetchone()[0]
        print(t,"rows in [330,390):",n)
def od(raw):
    sec,nsec=struct.unpack_from("<iI",raw,4); n=struct.unpack_from("<I",raw,12)[0]; off=16+n; off+=(-off)%4
    n2=struct.unpack_from("<I",raw,off)[0]; off+=4+n2; off=4+((off-4+7)//8)*8
    x,y,z,qx,qy,qz,qw=struct.unpack_from("<7d",raw,off); return sec*10**9+nsec,(x,y,z),(qx,qy,qz,qw)
H=[(ts,)+od(bytes(r)) for ts,r in con.execute("SELECT timestamp,data FROM messages WHERE topic_id=? AND timestamp>=? AND timestamp<? ORDER BY timestamp",(tid["/nexwar_loc/lio/odom"],lo,int(hi+2e9)))]
def yaw(q):
    x,y,z,w=q; return math.degrees(math.atan2(2*(w*z+x*y),1-2*(y*y+z*z)))
def rp(q):
    x,y,z,w=q; return (math.degrees(math.atan2(2*(w*x+y*z),1-2*(x*x+y*y))),math.degrees(math.asin(max(-1,min(1,2*(w*y-z*x))))))
s0=H[0][1]
print("hist n",len(H),"first stamp",s0,"pos",H[0][2],"yaw",round(yaw(H[0][3]),2),"roll/pitch",[round(v,2) for v in rp(H[0][3])])
# displacement & yaw change at bag-stamp offsets
for off in (2.5,4.9,6.3,8,11.2,13.5,20,30,40,50,59):
    h=min(H,key=lambda r:abs(r[1]-(s0+off*1e9)))
    print(f" +{off}s pos=({h[2][0]:.2f},{h[2][1]:.2f}) d_from_start={math.hypot(h[2][0]-H[0][2][0],h[2][1]-H[0][2][1]):.2f} yaw={yaw(h[3]):.1f}")
# stamp monotonic / dup
st=[r[1] for r in H]; print("hist stamps nonmono",sum(1 for a,b in zip(st,st[1:]) if b<=a))
json.dump([[r[1],list(r[2]),list(r[3])] for r in H],open("/tmp/claude-1000/s/465347536984/scratchpad/hist.json","w"))
