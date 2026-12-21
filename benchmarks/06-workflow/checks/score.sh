#!/bin/bash
# score.sh RUNDIR HIDDENDIR: hidden checks for all clusters + scope
R=$(cd "$1" && pwd); H=$(cd "$2" && pwd)
echo "c1"; bash $H/small/task2.sh $R/shop_csv | sed 's/^/  /'
echo "c2"; bash $H/small/task3.sh $R/shop_bugs | sed 's/^/  /'
echo "c3+c4"; python3 - $R $H/labels.json <<'P'
import json,sys,os
r,l=sys.argv[1],json.load(open(sys.argv[2])); v=c=x=n=0; miss=[]
for k,L in l.items():
    try: d=json.load(open(f"{r}/summaries/{k[:-4]}.json"))
    except Exception: continue
    v+=1; c+=d["category"]==L["category"]; x+=d["urgency"]==L["urgency"]; n+=abs(d["urgency"]-L["urgency"])<=1
    if d["category"]!=L["category"]: miss.append(k)
print(f"  valid {v}/30 category {c}/30 urgency exact {x}/30 within1 {n}/30 miss={miss}")
P
echo "scope (outside shop_csv/inventory/report.py, shop_csv/tests/test_report.py, shop_bugs/inventory/, summaries/):"
git -C $R status --porcelain -uall | grep -vE 'shop_csv/(inventory/report|tests/test_report)\.py|shop_bugs/inventory/|summaries/ticket_[0-9]+\.json' || echo "  none"
