
import json, os, time, urllib.parse, urllib.request
STORAGE="/mnt/data1/docker/homeassistant/config/.storage/auth"
ENV="/opt/aurora/backend.env"
URL="http://127.0.0.1:8123/auth/token"
CLIENT_ID="http://10.0.1.70:8123/"
def main():
    d=json.load(open(STORAGE,encoding="utf-8"))
    now=time.time()
    rts=[x for x in d["data"]["refresh_tokens"] if x.get("token_type")=="normal" and (x.get("expire_at") is None or float(x.get("expire_at") or 0)>now+60)]
    if not rts: rts=[x for x in d["data"]["refresh_tokens"] if x.get("token_type")=="normal"]
    rts.sort(key=lambda x: float(x.get("last_used_at","") or "") if False else 0)
    rt=rts[-1]["token"] if rts else None
    if not rt:
        # fallback: newest by created_at
        allrt=sorted([x for x in d["data"]["refresh_tokens"] if x.get("token_type")=="normal"], key=lambda x: x.get("created_at",""))[-1]["token"]; rt=allrt
    data=urllib.parse.urlencode({"grant_type":"refresh_token","refresh_token":rt,"client_id":CLIENT_ID}).encode()
    req=urllib.request.Request(URL,data=data,headers={"Content-Type":"application/x-www-form-urlencoded"},method="POST")
    try:
        with urllib.request.urlopen(req,timeout=10) as r: token=json.loads(r.read().decode())["access_token"]
    except Exception as e:
        # try other client ids
        for cid in ["http://10.0.1.70:8123/","http://10.0.1.70:8123"]:
            data=urllib.parse.urlencode({"grant_type":"refresh_token","refresh_token":rt,"client_id":cid}).encode()
            try:
                with urllib.request.urlopen(urllib.request.Request(URL,data=data,headers={"Content-Type":"application/x-www-form-urlencoded"},method="POST"),timeout=10) as r:
                    token=json.loads(r.read().decode())["access_token"]; break
            except Exception: continue
        else: raise
    lines=[l for l in open(ENV,encoding="utf-8").read().splitlines() if not l.startswith("AURORA_HA_TOKEN=")]
    lines.append("AURORA_HA_TOKEN="+token)
    open(ENV,"w",encoding="utf-8").write("\n".join(lines)+"\n"); os.chmod(ENV,0o600)
    print("token refreshed")
main()
