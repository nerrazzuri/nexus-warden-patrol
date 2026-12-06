import json, sys, os, hashlib
sys.path.insert(0, os.path.dirname(__file__))
import manifest as M
R = "/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221"
M.MAPS = {"M1120-mapkf(研究线 PATROL3-1120/NARROW-1120)": f"{R}/1120/mapkf/out",
          "INDOOR-LC-1127": f"{R}/1127/maps/indoor-lc", "OFFICE-c40221-3": f"{R}/site/maps/office-c40221/3"}
M.main()
