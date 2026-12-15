"""Cyrus game-day scratch check.
Reads the live card (data/latest.js in the site repo), asks ESPN's injury feed for every player whose game has not
kicked off, and marks anyone ruled Out / Doubtful / on IR as "Ruled out before kickoff" on the site. Games already
underway are never touched. The ledger is never touched: grading already voids a player who did not play.

Usage:
  python3 -I scratch_check.py SITE_DIR [--dry-run] [--now 2026-12-13T10:45]
SITE_DIR is a clone of Ibmcleaner/cyrusforgesystems-site (the script edits data/latest.js in place).
Exit code 0 always; the last line printed is a one-line summary for the message to Rob.
"""
import sys, os, json, re, subprocess, datetime as dt
from zoneinfo import ZoneInfo

CT = ZoneInfo("America/Chicago")
ESPN = os.environ.get("CYRUS_ESPN_URL") or "https://site.api.espn.com/apis/site/v2/sports/football/nfl/injuries"
OUT_STATUSES = {"out", "doubtful", "injured reserve", "ir", "suspension", "suspended", "physically unable to perform", "pup", "non-football injury"}
# ESPN abbreviations that differ from nflverse
ABBR = {"LAR": "LA", "WSH": "WAS", "JAC": "JAX"}

def norm(name):
    return re.sub(r"[^a-z]", "", name.lower().replace(" jr", "").replace(" sr", "").replace(" iii", "").replace(" ii", ""))

def fetch_espn(path):
    subprocess.run(["curl", "-sSL", "--fail", "--max-time", "60", "-o", path, ESPN], check=True)
    d = json.load(open(path))
    rows = {}
    for team in d.get("injuries", []):
        abbr = (team.get("abbreviation") or "").upper(); abbr = ABBR.get(abbr, abbr)
        for inj in team.get("injuries", []):
            a = inj.get("athlete", {}) or {}
            nm = a.get("displayName") or a.get("fullName") or ""
            if not nm: continue
            st = (inj.get("status") or "").strip()
            det = inj.get("details", {}) or {}
            rows[(norm(nm), abbr)] = dict(name=nm, team=abbr, status=st, date=inj.get("date", ""), type=det.get("type", ""), detail=inj.get("longComment") or inj.get("shortComment") or "")
    return rows

def main():
    args = sys.argv[1:]
    site = args[0]; dry = "--dry-run" in args
    now = dt.datetime.strptime(args[args.index("--now") + 1], "%Y-%m-%dT%H:%M") if "--now" in args else dt.datetime.now(CT).replace(tzinfo=None)
    path = os.path.join(site, "data", "latest.js")
    s = open(path).read(); head = s[:s.index("{")]; d = json.loads(s[s.index("{"):s.rindex("}") + 1])
    rows = fetch_espn(os.path.join(site, "..", "espn_injuries.json") if os.path.isdir(os.path.join(site, "..")) else "espn_injuries.json")
    print(f"ESPN injury rows: {len(rows)}; card: {d['season']} Week {d['week']} ({d['updated']}); now {now:%a %b %d %I:%M %p} CT")
    stamp = now.strftime("%a %b %d, %I:%M %p CT").replace(" 0", " ")
    def kick(p):
        k = p.get("kickoff_iso")
        if not k:
            # fall back to the card list rows, which carry only the display kickoff; match by player
            return None
        return dt.datetime.strptime(k, "%Y-%m-%dT%H:%M")
    # the card lists (rb/qb) carry display kickoffs only; players[] rows are the source of truth for kickoff_iso when present
    iso = {}
    for p in d.get("players", []):
        if p.get("kickoff_iso"): iso[p["pos"] + ":" + p["name"]] = p["kickoff_iso"]
    def future(pos, name, display):
        k = iso.get(pos + ":" + name)
        if k: return dt.datetime.strptime(k, "%Y-%m-%dT%H:%M") > now
        # parse "Sun Dec 13, 12:00 PM CT"
        try:
            t = dt.datetime.strptime(f"{display.replace(' CT', '')} {now.year}", "%a %b %d, %I:%M %p %Y"); return t > now
        except Exception:
            return False
    pulled, watch = [], []
    for lst, pos in (("rb", "RB"), ("qb", "QB")):
        for r in d.get(lst, []):
            if r.get("tier") in ("PASS", "SCRATCH"): continue
            if not future(pos, r["player"], r.get("kickoff", "")): continue
            team = r.get("game", "").replace(" vs ", " ").replace(" @ ", " ").split(" ")[0]
            e = rows.get((norm(r["player"]), team)) or next((v for (n, t), v in rows.items() if n == norm(r["player"])), None)
            if not e: continue
            st = e["status"].strip().lower()
            if st in OUT_STATUSES:
                pulled.append((pos, r["player"], e))
                r["tier"] = "PASS"; r["note"] = f"Ruled out before kickoff ({e['status']}, ESPN {stamp})"
                r["why"] = f"Ruled out before kickoff: ESPN lists {r['player']} as {e['status']}" + (f" ({e['type']})" if e.get("type") else "") + f" as of {stamp}. Cyrus has withdrawn the call; it will grade as a void, not a loss."
            elif st == "questionable":
                watch.append((pos, r["player"], e))
    names = {(p, n) for p, n, _ in pulled}
    for p in d.get("players", []):
        if (p["pos"], p["name"]) in names:
            e = next(e for pp, n, e in pulled if (pp, n) == (p["pos"], p["name"]))
            p["tier"] = "PASS"
            p["summary"] = f"Ruled out before kickoff. ESPN lists {p['name']} as {e['status']} as of {stamp}; Cyrus has withdrawn the call and it grades as a void."
            p["take"] = p["summary"] + " " + (p.get("take") or "")
    if pulled:
        d.setdefault("passed", []).append(dict(players=", ".join(n for _, n, _ in pulled), count=len(pulled), reason=f"ruled out before kickoff (ESPN, {stamp})."))
        d["scratch_check"] = stamp
    for pos, n, e in pulled: print(f"PULLED  {pos} {n}: {e['status']} {e.get('type','')} (ESPN {e.get('date','')[:16]})")
    for pos, n, e in watch: print(f"WATCH   {pos} {n}: Questionable {e.get('type','')} (ESPN {e.get('date','')[:16]})")
    if pulled and not dry:
        open(path, "w").write(head + json.dumps(d, indent=2) + ";\n")
        print("latest.js updated")
    summary = (f"Scratch check {stamp}: pulled {len(pulled)} ({', '.join(n for _, n, _ in pulled)})" if pulled else f"Scratch check {stamp}: no scratches among upcoming calls") + (f"; still Questionable: {', '.join(n for _, n, _ in watch)}" if watch else "")
    print("SUMMARY: " + summary)

if __name__ == "__main__":
    main()
