"""Cyrus weekly NFL projections report: QB passing yards (vs market lines) and RB anytime TD.
Usage:
  python3 -I weekly_props.py project OUTDIR          # download nflverse data, write projections
  python3 -I weekly_props.py report  OUTDIR LINES    # LINES = csv: player,line,over,under (American odds, market prices); also writes latest.js
  python3 -I weekly_props.py grade   OUTDIR LEDGER   # grade past picks in the ledger csv, write record.json (run after project)
  python3 -I weekly_props.py report  OUTDIR LINES    # (see above; uses record.json if present)
  python3 -I weekly_props.py log     OUTDIR LEDGER   # add this week's card to the ledger (latest card before kickoff counts)
  python3 -I weekly_props.py site    OUTDIR SITE_ZIP # unpack the current website (zip from Drive), drop in latest.js, zip it for upload
Method (frozen Oct 2026): prior-games-only QB baseline x opponent pass-defense factor, plus adjustments fitted on
2021-25 QB starts (market-informed: uses the game spread/total). Chance = 50/50 blend of projection and market line,
spread = 30% of mean. RB: shrunk TD rate x (implied team points / team average points), P(1+) = 1 - exp(-lambda).
"""
import sys, os, json, subprocess, datetime as dt
import numpy as np, pandas as pd
from math import erf, sqrt
from zoneinfo import ZoneInfo
CT = ZoneInfo("America/Chicago")
START_WEEK = 8   # public track record starts with 2026 Week 8; earlier weeks are graded as tests
LEDGER_COLS = ["season", "week", "official", "market", "tier", "player", "team", "opp", "kickoff", "kickoff_iso", "pick", "line", "price",
               "fair_odds", "chance", "value", "logged_ct", "stat", "result", "units", "lineup"]

def now_ct():
    return dt.datetime.now(CT).replace(tzinfo=None)

BASE = "https://github.com/nflverse/nflverse-data/releases/download"
GAMES = "https://raw.githubusercontent.com/nflverse/nfldata/master/data/games.csv"
COEF = dict(icpt=-3.93, home=3.98, div=-1.30, indoor=-3.29, top_out=-8.60, spread=1.40, tot=1.45)
DIV = [["LA", "SF", "SEA", "ARI"], ["HOU", "IND", "JAX", "TEN"], ["BAL", "CIN", "CLE", "PIT"], ["BUF", "MIA", "NE", "NYJ"],
       ["CHI", "DET", "GB", "MIN"], ["DAL", "NYG", "PHI", "WAS"], ["ATL", "CAR", "NO", "TB"], ["KC", "LAC", "LV", "DEN"]]
DV = {t: i for i, d in enumerate(DIV) for t in d}

def fetch(url, path):
    if not os.path.exists(path):
        subprocess.run(["curl", "-sSL", "--fail", "-o", path, url], check=True)

def ct_kick(gameday, gametime):
    t = dt.datetime.strptime(f"{gameday} {gametime}", "%Y-%m-%d %H:%M") - dt.timedelta(hours=1)  # schedule is US Eastern
    return t.strftime("%a %b %d, %I:%M %p CT").replace(" 0", " ")

def ct_iso(gameday, gametime):
    return (dt.datetime.strptime(f"{gameday} {gametime}", "%Y-%m-%d %H:%M") - dt.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")

SLOT_NAMES = {"LT": "LT", "LG": "LG", "C": "C", "RG": "RG", "RT": "RT", "TE": "TE", "RB": "RB", "QB": "QB", "WR": "WR"}
ORD = {1: "1st", 2: "2nd", 3: "3rd", 4: "4th", 5: "5th"}

def missing_starters(out, status, season):
    """Read the ESPN depth chart (nflverse mirror) and the injury report; for each team list the offensive starters
    who are Out or Doubtful and who steps in (and from how deep on the chart). Recorded and stated on every call,
    not weighted: the 2026 season gathers the evidence, and version 2 sets any weights from it.
    Returns team -> dict(items=[...], qb=text for QB calls, rb=text for RB calls, right=bool, left=bool)."""
    try:
        fetch(f"{BASE}/depth_charts/depth_charts_{season}.csv", f"{out}/dc.csv")
        D = pd.read_csv(f"{out}/dc.csv", low_memory=False, usecols=["dt", "team", "player_name", "gsis_id", "pos_grp", "pos_abb", "pos_slot", "pos_rank"])
    except Exception:
        return {}
    D = D[D.dt == D.dt.max()]
    D = D[D.pos_abb.isin(["QB", "RB", "WR", "TE", "LT", "LG", "C", "RG", "RT"]) & ~D.pos_grp.str.contains("D|Special", regex=True)]
    res = {}
    rows = []
    for tm, T in D.groupby("team"):
        items = []; out_slots = set()
        wr_n = 0
        for (slot, pos), S in sorted(T.groupby(["pos_slot", "pos_abb"]), key=lambda x: x[0][0]):
            S = S.sort_values("pos_rank"); chain = list(S.itertuples())
            if not chain: continue
            if pos == "WR": wr_n += 1
            label = f"WR{wr_n}" if pos == "WR" else pos
            st = status.get(chain[0].gsis_id, "")
            if st not in ("Out", "Doubtful"): continue
            fill = next(((i, c) for i, c in enumerate(chain[1:], start=2) if status.get(c.gsis_id, "") not in ("Out", "Doubtful")), None)
            fill_txt = f"{fill[1].player_name} ({ORD.get(fill[0], str(fill[0]))}-string) steps in" if fill else "no listed replacement"
            items.append(dict(team=tm, slot=label, starter=chain[0].player_name, starter_id=chain[0].gsis_id, status=st, fill=(fill[1].player_name if fill else ""), fill_depth=(fill[0] if fill else 0), text=f"{label} {chain[0].player_name} ({st}; {fill_txt})"))
            out_slots.add(label)
        right = {"RG", "RT"} <= out_slots; left = {"LT", "LG"} <= out_slots
        res[tm] = dict(items=items, right=right, left=left,
                       qb="; ".join(i["text"] for i in items if i["slot"] != "QB"),
                       rb="; ".join(i["text"] for i in items if i["slot"] not in ("QB", "RB")))
        rows += items
    pd.DataFrame(rows, columns=["team", "slot", "starter", "starter_id", "status", "fill", "fill_depth", "text"]).to_csv(f"{out}/missing_starters.csv", index=False)
    return res

def lineup_note(team_name, txt, right=False, left=False):
    """One plain sentence for the card: who is missing and who steps in. Recorded, not weighed."""
    if not txt: return ""
    side = " The right side of the line is on backups." if right else (" The left side of the line is on backups." if left else "")
    return f"Lineup: {team_name} {'is' if not team_name.startswith('the ') else 'are'} without {txt}.{side} Cyrus records this but does not yet weigh it."

def project(out):
    os.makedirs(out, exist_ok=True)
    fetch(GAMES, f"{out}/games.csv")
    g = pd.read_csv(f"{out}/games.csv"); g = g[g.game_type == "REG"]
    today = now_ct().strftime("%Y-%m-%d")
    up_all = g[g.home_score.isna() & (g.gameday >= today)]
    season = int(up_all.season.min()); week = int(os.environ.get("CYRUS_WEEK") or up_all[up_all.season == season].week.min())
    UP = up_all[(up_all.season == season) & (up_all.week == week)].copy()
    for y in range(season - 3, season + 1):
        fetch(f"{BASE}/stats_player/stats_player_week_{y}.csv", f"{out}/pw_{y}.csv")
    try:
        fetch(f"{BASE}/injuries/injuries_{season}.csv", f"{out}/inj.csv")
        inj = pd.read_csv(f"{out}/inj.csv"); inj = inj[(inj.week == week) & (inj.game_type == "REG")]
    except Exception:
        inj = pd.DataFrame(columns=["gsis_id", "report_status"])
    status = dict(zip(inj.gsis_id, inj.report_status.fillna("")))
    lineup = missing_starters(out, status, season)   # team -> dict(qb=text, rb=text, flags=...) from the ESPN depth chart vs the injury report
    P = pd.concat([pd.read_csv(f"{out}/pw_{y}.csv", low_memory=False) for y in range(season - 3, season + 1)])
    P = P[P.season_type == "REG"]
    g = g[g.season >= season - 3]
    DONE = g[g.home_score.notna()]
    tp = P.groupby(["game_id", "season", "team", "opponent_team"], as_index=False).agg(yds=("passing_yards", "sum"))
    lg = tp[tp.season == season - 1].yds.mean()
    qs = []
    for _, r in DONE.iterrows():
        qs += [(r.gameday, r.game_id, r.home_team, r.home_qb_id), (r.gameday, r.game_id, r.away_team, r.away_qb_id)]
    QS = pd.DataFrame(qs, columns=["gameday", "game_id", "team", "qb"])
    QS = QS.merge(P[P.position == "QB"][["game_id", "player_id", "passing_yards"]], left_on=["game_id", "qb"], right_on=["game_id", "player_id"]).sort_values("gameday")
    prior_lg = QS.merge(g[["game_id", "season"]], on="game_id").query("season == @season - 1").passing_yards.mean()
    # who actually threw most in each team's latest game this season
    cur = P[(P.season == season) & (P.position == "QB")]
    last_qb = {}
    for t, d in cur.groupby("team"):
        lw = d.week.max(); last_qb[t] = d[d.week == lw].sort_values("attempts").player_id.iloc[-1]
    # defense ranks this season (1 = fewest allowed per game)
    cur_s = P[P.season == season]
    allowed = cur_s.groupby("opponent_team").agg(pyds=("passing_yards", "sum"), ryds=("rushing_yards", "sum"), rtd=("rushing_tds", "sum"), ctd=("receiving_tds", "sum"))
    gp_by = cur_s.groupby("opponent_team").game_id.nunique()
    allowed["pypg"] = allowed.pyds / gp_by; allowed["rypg"] = allowed.ryds / gp_by; allowed["tdpg"] = (allowed.rtd + allowed.ctd) / gp_by
    allowed["pass_rank"] = allowed.pypg.rank(method="min").astype(int); allowed["run_rank"] = allowed.rypg.rank(method="min").astype(int); allowed["td_rank"] = allowed.tdpg.rank(method="min").astype(int)
    allowed.to_csv(f"{out}/defense.csv")
    R = P[(P.season == season) & P.position.isin(["WR", "TE", "RB"])]
    top_t = R.groupby(["team", "player_id", "player_display_name"]).targets.sum().reset_index().sort_values("targets", ascending=False).groupby("team").head(1).set_index("team")
    rows = []
    for _, r in UP.iterrows():
        for home, tm, opp, qb, qbn in ((1, r.home_team, r.away_team, r.home_qb_id, r.home_qb_name), (0, r.away_team, r.home_team, r.away_qb_id, r.away_qb_name)):
            y = QS[QS.qb == qb].passing_yards.values
            if len(y):
                w = 0.5 ** (np.arange(len(y))[::-1] / 8.0); base = (np.sum(w * y) + 4 * prior_lg) / (np.sum(w) + 4)
            else:
                base = prior_lg * 0.85
            th = tp[(tp.opponent_team == opp) & (tp.season == season)].yds; la = tp[(tp.opponent_team == opp) & (tp.season == season - 1)].yds
            fac = ((th.sum() + 0.4 * la.sum() + 6 * lg) / (len(th) + 0.4 * len(la) + 6)) / lg
            spread = r.spread_line if home else -r.spread_line
            tt = top_t.loc[tm] if tm in top_t.index else None
            tstat = status.get(tt.player_id, "") if tt is not None else ""
            indoor = int(str(r.roof) in ("dome", "closed"))
            adj = (COEF["icpt"] + COEF["home"] * home + COEF["div"] * int(DV[tm] == DV[opp]) + COEF["indoor"] * indoor
                   + COEF["top_out"] * int(tstat in ("Out", "Doubtful")) + COEF["spread"] * spread + COEF["tot"] * (r.total_line - 44))
            flags = []
            if status.get(qb, "") in ("Questionable", "Doubtful", "Out"): flags.append(f"QB {status[qb]}")
            if tm in last_qb and last_qb[tm] != qb: flags.append("QB did not start last game")
            if len(y) < 5: flags.append("fewer than 5 starts")
            if tstat == "Questionable": flags.append(f"top target {tt.player_display_name} Questionable")
            if tstat in ("Out", "Doubtful"): flags.append(f"top target {tt.player_display_name} {tstat} (included)")
            hist = QS.merge(g[["game_id", "season", "week", "home_team", "away_team"]], on="game_id")
            hist = hist[(hist.qb == qb) & ((hist.home_team == opp) | (hist.away_team == opp))].sort_values(["season", "week"])
            rows.append(dict(qb=qbn, team=tm, opp=opp, home=home, kickoff=ct_kick(r.gameday, r.gametime), kickoff_iso=ct_iso(r.gameday, r.gametime), starts=len(y), proj=round(base * fac + adj),
                             spread=spread, total=r.total_line, indoor=indoor, divgame=int(DV[tm] == DV[opp]), def_rank=int(allowed.pass_rank.get(opp, 16)), def_ypg=round(float(allowed.pypg.get(opp, lg)), 1),
                             vs_opp="|".join(f"{int(s)}w{int(w)}:{int(v)}" for s, w, v in zip(hist.season, hist.week, hist.passing_yards)), flags="; ".join(flags),
                             lineup=lineup.get(tm, {}).get("qb", ""), line_right=int(lineup.get(tm, {}).get("right", False)), line_left=int(lineup.get(tm, {}).get("left", False))))
    pd.DataFrame(rows).to_csv(f"{out}/qb_proj.csv", index=False)
    # RB anytime TD
    pts = []
    for _, r in DONE[DONE.season == season].iterrows():
        pts += [(r.home_team, r.home_score), (r.away_team, r.away_score)]
    TP = pd.DataFrame(pts, columns=["team", "pts"]).groupby("team").pts.agg(["sum", "count"])
    rb = P[P.position == "RB"].copy(); rb["td"] = rb.rushing_tds.fillna(0) + rb.receiving_tds.fillna(0)
    prev = rb[rb.season == season - 1].groupby("player_id").agg(tdp=("td", "sum"), gp=("td", "size"), carp=("carries", "mean"))
    m = prev[prev.carp >= 10].eval("tdp/gp").mean()
    curb = rb[rb.season == season].groupby(["player_id", "player_display_name", "team"]).agg(td=("td", "sum"), gms=("td", "size"), car=("carries", "mean"), lastwk=("week", "max")).reset_index().merge(prev, on="player_id", how="left")
    team_last = P[P.season == season].groupby("team").week.max()
    out_rb = []
    for _, r in UP.iterrows():
        for home, tm, opp in ((1, r.home_team, r.away_team), (0, r.away_team, r.home_team)):
            spread = r.spread_line if home else -r.spread_line
            implied = r.total_line / 2 + spread / 2
            s, c = TP.loc[tm] if tm in TP.index else (0, 0)
            tavg = (s + 4 * 22.5) / (c + 4)
            leads = curb[(curb.team == tm) & (curb.gms >= 3) & (curb.car >= 9)]
            cands = [(b, "") for _, b in leads.iterrows()]
            # a lead back ruled Out or Doubtful hands the role to the next back by carries: judge him on his games as the lead
            for _, lead in leads.iterrows():
                if status.get(lead.player_id, "") not in ("Out", "Doubtful"): continue
                nxt = curb[(curb.team == tm) & (curb.player_id != lead.player_id) & (curb.car < 9)].sort_values("car", ascending=False)
                nxt = [n for _, n in nxt.iterrows() if status.get(n.player_id, "") not in ("Out", "Doubtful")]
                if not nxt: continue
                n = nxt[0].copy()
                lead_wks = set(rb[(rb.season == season) & (rb.player_id == lead.player_id) & (rb.carries.fillna(0) > 0)].week)
                solo = rb[(rb.season == season) & (rb.player_id == n.player_id) & ~rb.week.isin(lead_wks)]
                if len(solo): n["td"], n["gms"] = solo.td.sum(), len(solo)
                n["fill_in"] = f"fills in for {lead.player_display_name} ({status[lead.player_id]}); {len(solo)} game{'s' if len(solo) != 1 else ''} as the lead back"
                cands.append((n, n["fill_in"]))
            for b, fill in cands:
                st = status.get(b.player_id, "")
                if st in ("Out", "Doubtful"): continue
                prior = m if pd.isna(b.tdp) else (b.tdp + 3 * m) / (b.gp + 3)
                lam = (b.td + 5 * prior) / (b.gms + 5) * implied / tavg
                p = 1 - np.exp(-lam)
                fl = []
                if st: fl.append(st)
                if fill: fl.append(fill)
                elif b.lastwk != team_last.get(tm, b.lastwk): fl.append("missed team's last game")
                h = rb[(rb.player_id == b.player_id) & (rb.opponent_team == opp)].sort_values(["season", "week"])
                out_rb.append(dict(rb=b.player_display_name, team=tm, opp=opp, home=home, kickoff=ct_kick(r.gameday, r.gametime), kickoff_iso=ct_iso(r.gameday, r.gametime), tds=int(b.td), games=int(b.gms),
                                   chance=round(p, 3), fair_odds=(f"{-100*p/(1-p):.0f}" if p > 0.5 else f"+{100*(1-p)/p:.0f}"), implied=round(float(implied), 1), tavg=round(float(tavg), 1),
                                   td_rank=int(allowed.td_rank.get(opp, 16)), td_pg=round(float(allowed.tdpg.get(opp, 1.5)), 2), prior_rate=round(float(prior), 2),
                                   run_rank=int(allowed.run_rank.get(opp, 16)), run_ypg=round(float(allowed.rypg.get(opp, 115)), 1),
                                   vs_opp="|".join(f"{int(s)}w{int(w)}:{int(v)}" for s, w, v in zip(h.season, h.week, h.td)), flags="; ".join(fl),
                                   lineup=lineup.get(tm, {}).get("rb", ""), line_right=int(lineup.get(tm, {}).get("right", False)), line_left=int(lineup.get(tm, {}).get("left", False))))
    pd.DataFrame(out_rb).sort_values("chance", ascending=False).to_csv(f"{out}/rb.csv", index=False)
    meta = dict(season=season, week=week, games=len(UP), injury_rows=len(inj), run_ct=now_ct().strftime("%Y-%m-%d %I:%M %p CT"))
    json.dump(meta, open(f"{out}/meta.json", "w"))
    print(json.dumps(meta)); print(pd.read_csv(f"{out}/qb_proj.csv").to_string(index=False))

def prof(a): return a / 100 if a > 0 else 100 / -a
def cdf(x): return 0.5 * (1 + erf(x / sqrt(2)))

def report(out, lines_path):
    meta = json.load(open(f"{out}/meta.json"))
    Q = pd.read_csv(f"{out}/qb_proj.csv").fillna({"flags": ""}); L = pd.read_csv(lines_path)
    L["key"] = L.player.str.lower().str.replace(r"[^a-z]", "", regex=True); Q["key"] = Q.qb.str.lower().str.replace(r"[^a-z]", "", regex=True)
    M = Q.merge(L, on="key", how="left")
    rows = []
    for _, r in M.iterrows():
        if pd.isna(r.line):
            rows.append(dict(**r[["qb", "team", "opp", "home", "kickoff", "kickoff_iso", "proj", "starts", "spread", "total", "indoor", "divgame", "def_rank", "def_ypg", "vs_opp", "lineup", "line_right", "line_left"]].to_dict(), bet="", chance=np.nan, ev=np.nan, tier="NO LINE", reason=str(r["flags"]))); continue
        mean = (r.proj + r.line) / 2; p = 1 - cdf((r.line - mean) / (0.30 * mean))
        evo = p * prof(r.over) - (1 - p) if not pd.isna(r.over) else -9
        evu = (1 - p) * prof(r.under) - p if not pd.isna(r.under) else -9
        side, ev, ch, pr = ("OVER", evo, p, r.over) if evo >= evu else ("UNDER", evu, 1 - p, r.under)
        f = str(r["flags"])
        if "QB " in f and ("Questionable" in f or "Doubtful" in f or "Out" in f or "did not start" in f): tier = "PASS"
        elif "top target" in f and "Questionable" in f: tier = "RECHECK"
        elif ch < 0.52: tier = "PASS"; f = (f + "; " if f else "") + "chance below 52%"   # a coin flip is not a call, whatever the price
        elif ev >= 0.10 and r.starts >= 20: tier = "STRONG"
        elif ev >= 0.10: tier = "MODERATE"; f = (f + "; " if f else "") + "capped at Moderate: fewer than 20 starts"
        elif ev > 0.03: tier = "MODERATE"
        elif ev > 0: tier = "SLIGHT"
        else: tier = "PASS"
        rows.append(dict(qb=r.qb, team=r.team, opp=r.opp, home=r.home, kickoff=r.kickoff, kickoff_iso=r.kickoff_iso, proj=r.proj, bet=f"{side} {r.line} ({int(pr):+d})",
                         side=side, line=r.line, price=int(pr), chance=round(ch, 3), ev=round(ev, 3), tier=tier, reason=f, p_over=round(p, 3),
                         starts=r.starts, spread=r.spread, total=r.total, indoor=r.indoor, divgame=r.divgame, def_rank=r.def_rank, def_ypg=r.def_ypg, vs_opp=(r.vs_opp if isinstance(r.vs_opp, str) else ""),
                         lineup=(r.lineup if isinstance(r.lineup, str) else ""), line_right=int(r.line_right or 0), line_left=int(r.line_left or 0)))
    for _, l in L[~L.key.isin(Q.key)].iterrows():   # market has a line for a QB the schedule does not list as starter
        rows.append(dict(qb=l.player, team="", opp="", home=np.nan, kickoff="", kickoff_iso="", proj=np.nan, bet=f"line {l.line}", chance=np.nan, ev=np.nan, tier="PASS",
                         reason="market lists this QB but the schedule lists a different starter: starter uncertain"))
    order = {"STRONG": 0, "MODERATE": 1, "SLIGHT": 2, "RECHECK": 3, "PASS": 4, "NO LINE": 5}
    T = pd.DataFrame(rows); T["o"] = T.tier.map(order); T = T.sort_values(["o", "chance"], ascending=[True, False]).drop(columns="o")   # within a tier, highest chance first
    B = rb_card(out)
    T.to_csv(f"{out}/qb_card.csv", index=False)
    rec = json.load(open(f"{out}/record.json")) if os.path.exists(f"{out}/record.json") else None
    web(out, meta, T, B, rec)
    # PDF
    from reportlab.lib.pagesizes import letter, landscape
    from reportlab.lib import colors
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
    ss = getSampleStyleSheet(); H = ParagraphStyle("h", parent=ss["Heading1"], textColor=colors.HexColor("#1F3864"), fontSize=16)
    S = ParagraphStyle("s", parent=ss["BodyText"], fontSize=8.5, leading=11); C = ParagraphStyle("c", parent=S, fontSize=7.8, leading=9.5)
    def tbl(df, cols, heads, w):
        data = [heads] + [[Paragraph(str(v), C) for v in row] for row in df[cols].values.tolist()]
        t = Table(data, colWidths=w, repeatRows=1)
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F3864")), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                               ("FONTSIZE", (0, 0), (-1, 0), 8), ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#BFBFBF")), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
        return t
    T2 = T.copy(); T2["proj"] = T2.proj.map(lambda x: "" if pd.isna(x) else f"{x:.0f}"); T2["chance"] = T2.chance.map(lambda x: "" if pd.isna(x) else f"{x:.0%}"); T2["ev"] = T2.ev.map(lambda x: "" if pd.isna(x) else f"{x:+.2f}")
    B2 = B.head(12).copy(); B2["chance"] = B2.chance.map(lambda x: f"{x:.0%}")
    doc = SimpleDocTemplate(f"{out}/Cyrus_Props_Report_{meta['season']}_W{meta['week']:02d}.pdf", pagesize=landscape(letter), leftMargin=30, rightMargin=30, topMargin=28, bottomMargin=28)
    st = [Paragraph(f"Cyrus NFL Projections Report - {meta['season']} Week {meta['week']}", H)]
    if rec:
        st += [Paragraph(f"<b>Track record</b> ({rec['label']}). Graded picks only; voids (player did not play) are excluded. "
                         "RB rows have no market price, so judge them by hit rate against the expected rate.", S)]
        if rec["rows"]:
            R2 = pd.DataFrame(rec["rows"]); R2["units"] = R2.units.map(lambda x: "" if x is None or pd.isna(x) else f"{x:+.2f}")
            R2["win_pct"] = R2.win_pct.map(lambda x: f"{x:.0%}"); R2["expected_pct"] = R2.expected_pct.map(lambda x: f"{x:.0%}")
            st += [tbl(R2, ["market", "tier", "picks", "wins", "losses", "voids", "win_pct", "expected_pct", "units"],
                       ["Market", "Tier", "Graded", "Right", "Wrong", "Void", "Hit rate", "Expected", "Units (1/call)"], [90, 70, 50, 45, 45, 45, 60, 60, 90]), Spacer(1, 6)]
        for t in rec.get("tests", []):
            st += [Paragraph(t, S)]
    st += [Paragraph(f"Run {meta['run_ct']}. Data: nflverse schedules, player stats and injury report ({meta['injury_rows']} injury rows this week); market lines from public odds pages at run time. "
                    "Model is market-informed and not yet backtested against prop lines: treat every call as a projection with limited confidence, not a recommendation. Check inactives about 90 minutes before kickoff.", S), Spacer(1, 6),
          Paragraph("<b>RB anytime touchdown</b> (tier by chance: 70%+ Strong, 60-70% Moderate, below that Slight; fair odds is the price that matches the chance)", S),
          tbl(B2, ["tier", "rb", "team", "opp", "kickoff", "tds", "games", "chance", "fair_odds", "flags"], ["Tier", "RB", "Team", "Opp", "Kickoff", "TDs", "G", "Chance", "Fair odds", "Flags"], [52, 110, 34, 34, 112, 30, 24, 44, 50, 230]), Spacer(1, 8),
          Paragraph("<b>QB passing yards</b> (chance = 50/50 blend of projection and market line; value = projected edge per unit)", S),
          tbl(T2, ["tier", "qb", "team", "opp", "kickoff", "proj", "bet", "chance", "ev", "reason"], ["Tier", "QB", "Team", "Opp", "Kickoff", "Proj", "Call (price)", "Chance", "Value", "Flags / PASS reason"], [52, 100, 32, 32, 112, 32, 96, 42, 38, 194])]
    doc.build(st)
    print(T.to_string(index=False)); print(B.head(12).to_string(index=False))

def game(r):
    if not r.team: return ""
    return f"{r.team} vs {r.opp}" if r.home == 1 else f"{r.team} @ {r.opp}"

def rb_card(out):
    B = pd.read_csv(f"{out}/rb.csv", dtype={"fair_odds": str, "vs_opp": str, "lineup": str}).fillna({"flags": "", "vs_opp": "", "lineup": ""})
    B["tier"] = np.where(B.chance >= 0.70, "STRONG", np.where(B.chance >= 0.60, "MODERATE", "SLIGHT"))
    # market anytime-TD price at logging time (td_lines.csv: player,price in American odds), recorded from 2026 Week 16 on;
    # the price is for the record and value only: tiers and chances do not use it
    B["price"] = np.nan; B["value"] = np.nan
    tdp = f"{out}/td_lines.csv"
    if os.path.exists(tdp) and os.path.getsize(tdp) > 0:
        T = pd.read_csv(tdp)
        if len(T) and {"player", "price"} <= set(T.columns):
            T["key"] = T.player.astype(str).str.lower().str.replace(r"[^a-z]", "", regex=True)
            T = T.dropna(subset=["price"]).drop_duplicates("key")
            pm = dict(zip(T.key, pd.to_numeric(T.price, errors="coerce")))
            B["key"] = B.rb.str.lower().str.replace(r"[^a-z]", "", regex=True)
            B["price"] = B.key.map(pm)
            B["value"] = [round(p * prof(pr) - (1 - p), 3) if not pd.isna(pr) else np.nan for p, pr in zip(B.chance, B.price)]
            B = B.drop(columns="key")
    return B


TEAM = {"ARI": "Arizona", "ATL": "Atlanta", "BAL": "Baltimore", "BUF": "Buffalo", "CAR": "Carolina", "CHI": "Chicago", "CIN": "Cincinnati", "CLE": "Cleveland",
        "DAL": "Dallas", "DEN": "Denver", "DET": "Detroit", "GB": "Green Bay", "HOU": "Houston", "IND": "Indianapolis", "JAX": "Jacksonville", "KC": "Kansas City",
        "LA": "the Rams", "LAC": "the Chargers", "LV": "Las Vegas", "MIA": "Miami", "MIN": "Minnesota", "NE": "New England", "NO": "New Orleans", "NYG": "the Giants",
        "NYJ": "the Jets", "PHI": "Philadelphia", "PIT": "Pittsburgh", "SEA": "Seattle", "SF": "San Francisco", "TB": "Tampa Bay", "TEN": "Tennessee", "WAS": "Washington"}
VERDICT = {"STRONG": "Strong projection", "MODERATE": "Moderate projection", "SLIGHT": "Slight lean", "RECHECK": "Waiting on an injury decision", "PASS": "No call", "NO LINE": "No market line yet"}
LEGACY_TIER = {"BEST BET": "STRONG", "BET": "MODERATE", "LEAN": "SLIGHT"}   # tier names used before 2026 Week 8 Friday

def verb(name, sing, plur):
    """Team names that start with 'the' (the Rams) are plural: 'the Rams allow', 'Dallas allows'."""
    return plur if name.startswith("the ") else sing

def cap(text):
    return text[0].upper() + text[1:] if text else text

def ordinal(n):
    n = int(n); return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"

def rank_txt(rank):
    """1 = fewest allowed. Reads naturally from either end of the table."""
    rank = int(rank)
    if rank == 1: return "the fewest in the league"
    if rank == 32: return "the most in the league"
    return f"{ordinal(rank)}-fewest in the league" if rank <= 16 else f"{ordinal(33 - rank)}-most in the league"

def parse_hist(s):
    out = []
    for part in str(s or "").split("|"):
        if ":" in part:
            sw, v = part.split(":"); out.append((sw, float(v)))
    return out[-6:]

def _rank(items):
    """Sort (weight, text) pairs by weight, strongest first; return the texts."""
    return [t for _, t in sorted(items, key=lambda x: -x[0])]

def _join(parts):
    parts = [p for p in parts if p]
    if not parts: return ""
    if len(parts) == 1: return parts[0]
    return ", and ".join([", ".join(parts[:-1]), parts[-1]]) if len(parts) > 2 else f"{parts[0]}, and {parts[1]}"

def _num(x):
    """7.0 -> '7', 6.5 -> '6.5'."""
    x = float(x); return f"{int(x)}" if x == int(x) else f"{x:.1f}"

def _an(n):
    """'a 24-yard' / 'an 18-yard'."""
    return "an" if str(int(n)).startswith(("8", "11", "18")) else "a"

def _sentence(text):
    text = text.strip()
    return cap(text) + ("" if text.endswith((".", "!", "?")) else ".") if text else ""

def _lineup(r):
    txt = getattr(r, "lineup", ""); txt = txt if isinstance(txt, str) else ""
    return lineup_note(TEAM.get(r.team, r.team), txt, bool(int(getattr(r, "line_right", 0) or 0)), bool(int(getattr(r, "line_left", 0) or 0)))

def explain_qb(r):
    """Analyst-style read on one quarterback row. Every sentence is a template filled with the model's own inputs;
    nothing is written by a language model. Returns dict(verdict, summary, take, pros, cons, history).
    pros/cons are ordered strongest factor first; take is the one-paragraph version the card shows."""
    opp = TEAM.get(r.opp, r.opp); team = TEAM.get(r.team, r.team)
    if r.tier == "NO LINE":
        take = f"Cyrus projects {int(r.proj)} passing yards for {r.qb}, but no market line was posted at update time, so there is nothing to measure it against yet."
        return dict(verdict=VERDICT["NO LINE"], summary=take, take=take, pros=[], cons=[], history=[])
    side = "over" if r.side == "OVER" else "under"; gap = float(r.proj) - float(r.line)
    pros, cons = [], []
    def add(ok, w, text): (pros if ok else cons).append((w, text))
    # 1. projection vs line (the biggest factor by construction)
    big = abs(gap) >= 15
    if big: add(True, abs(gap) / 5, f"Cyrus has him at {int(r.proj)} yards against a {r.line} line, {_an(abs(gap))} {abs(gap):.0f}-yard edge to the {side}")
    elif abs(gap) < 1: add(False, 3.0, f"the projection ({int(r.proj)}) sits right on the line ({r.line})")
    else: add(False, 3 - abs(gap) / 5, f"the projection ({int(r.proj)}) sits only {abs(gap):.0f} yard{'s' if abs(gap) >= 1.5 else ''} from the line ({r.line}), too close to lean on hard")
    # 2. opponent pass defense
    # Opponent defense is the lead factor in every explanation: heaviest weight, always stated, and it opens the take.
    rk = int(r.def_rank); weak = rk >= 21; strong = rk <= 10; dw = 1.0 + abs(rk - 16.5) / 4
    if weak: mtxt = f"{opp} {verb(opp, 'gives', 'give')} up {r.def_ypg:.0f} passing yards a game, {rank_txt(rk)}"; mok = side == "over"; add(mok, dw, mtxt)
    elif strong: mtxt = f"{opp} {verb(opp, 'allows', 'allow')} just {r.def_ypg:.0f} passing yards a game, {rank_txt(rk)}"; mok = side == "under"; add(mok, dw, mtxt)
    else: mtxt = f"{opp} {verb(opp, 'allows', 'allow')} {r.def_ypg:.0f} passing yards a game, {rank_txt(rk)}, middle of the pack"; mok = None; add(False, dw, mtxt)
    matchup = _sentence(f"matchup {'favors the ' + side if mok else ('works against the ' + side if mok is False and (weak or strong) else 'is neutral')}: {mtxt}")
    # 3. game script: spread and total
    sp = float(r.spread)
    if abs(sp) >= 3:
        fav = sp > 0   # spread is this team's margin: positive = favored (same convention as the projection)
        txt = (f"{team} {verb(team, 'is', 'are')} favored by {_num(abs(sp))} (front-running teams throw less late)" if fav
               else f"{team} {verb(team, 'is', 'are')} {_an(abs(sp))} {_num(abs(sp))}-point underdog (trailing teams throw more)")
        add((fav and side == "under") or ((not fav) and side == "over"), abs(sp) / 4, txt)
    tot = float(r.total)
    if tot >= 47 or tot <= 41:
        add((tot >= 47 and side == "over") or (tot <= 41 and side == "under"), abs(tot - 44) / 3,
            f"a {tot:.1f} total says the market expects a {'high' if tot >= 47 else 'low'}-scoring game")
    if int(r.divgame): add(side == "under", 1.0, "it is a division game, where passing yards run lower on average")
    if int(r.indoor): add(side == "over", 0.8, "it is indoors, where passing numbers run a touch higher")
    # 4. injuries and starter status
    f = str(r.reason)
    if "top target" in f and ("Out" in f or "Doubtful" in f): add(side == "under", 2.5, "his top target is Out or Doubtful, which costs a starter about 9 yards on average")
    if "top target" in f and "Questionable" in f: add(False, 2.0, "his top target is Questionable, so this call waits on the final injury report")
    if "QB " in f and ("Questionable" in f or "Doubtful" in f or "Out" in f): add(False, 2.5, "the quarterback himself is on the injury report")
    if "did not start" in f or "starter uncertain" in f: add(False, 3.0, "the schedule and the box score disagree about who starts")
    if "capped at Moderate" in f: add(False, 1.2, f"only {int(r.starts)} starts on record, so Cyrus caps this at Moderate until the history is deeper")
    elif int(r.starts) < 20: add(False, 1.0, f"only {int(r.starts)} starts on record, so the history is thin")
    # 5. history vs this opponent
    hist = parse_hist(r.vs_opp); history = []
    if hist:
        vals = [v for _, v in hist]; over_n = sum(1 for v in vals if v > float(r.line))
        history = [f"{sw.replace('w', ' Wk ')}: {int(v)} yds" for sw, v in hist]
        if over_n == 0: went = f"never went over {r.line}"
        elif over_n == len(vals) and len(vals) > 1: went = f"went over {r.line} every time"
        else: went = f"went over {r.line} {over_n} time{'s' if over_n != 1 else ''}"
        htxt = f"in his last {len(vals)} meeting{'s' if len(vals) > 1 else ''} with {opp} he averaged {sum(vals)/len(vals):.0f} yards and {went}"
        if len(vals) >= 2:
            share = over_n / len(vals)
            if share >= 0.6 or share <= 0.4: add((share >= 0.6 and side == "over") or (share <= 0.4 and side == "under"), 1.5, htxt)
            else: history.append(cap(htxt) + ".")
        else: history.append(cap(htxt) + ".")
    P, C = _rank(pros), _rank(cons)
    Pt, Ct = [t for t in P if t != mtxt], [t for t in C if t != mtxt]   # the take opens with the matchup, so do not repeat it
    ch = int(round(float(r.chance) * 100))
    if r.tier in ("STRONG", "MODERATE", "SLIGHT"):
        summary = f"Cyrus leans {side} {r.line} for {r.qb} ({ch}% chance). {VERDICT[r.tier]}."
        take = ((_sentence(f"the case for the {side} on {r.qb}: {_join(Pt[:2])}") if Pt else _sentence(f"Cyrus leans {side} {r.line} on {r.qb} at {ch}%"))) + " " + matchup
        if Ct: take += " " + _sentence(f"the catch: {Ct[0]}")
        if r.tier == "SLIGHT" and len(Ct) > len(Pt): take += " Most of the visible factors point the other way, which is why this is only a lean."
        if "capped at Moderate" in f: take += f" Only {int(r.starts)} start{'s' if int(r.starts) != 1 else ''} on record, so Cyrus caps this at Moderate until the history is deeper."
    elif r.tier == "RECHECK":
        summary = f"Cyrus leans {side} {r.line} for {r.qb} ({ch}% chance) but is waiting on an injury decision before calling it."
        take = (_sentence(f"Cyrus leans {side} {r.line} on {r.qb}" + (f": {Pt[0]}" if Pt else "")) + " " + _sentence(f"but it is not a call yet: {Ct[0]}" if Ct else "but it is waiting on the injury report")) + " " + matchup
    else:
        summary = f"Not a call this week. Cyrus leans {side} {r.line} for {r.qb}, but only at {ch}%, which is not enough of an edge to publish."
        take = ((_sentence(f"why {r.qb} is off the card: {_join(Ct[:2])}") if Ct else _sentence(f"{r.qb} is off the card"))) + " " + matchup
        take += " " + (_sentence(f"there is a case for the {side} ({Pt[0]}), but at {ch}% it is not enough of an edge to publish") if Pt else _sentence(f"at {ch}% there is not enough of an edge either way to publish"))
    ln = _lineup(r)
    if ln: take += " " + ln
    if r.tier in ("STRONG", "MODERATE", "SLIGHT"):
        # close on the verdict, never on the catch: say why the call stands
        word = {"STRONG": "a Strong call", "MODERATE": "a solid Moderate call", "SLIGHT": "a lean worth noting"}[r.tier]
        edge = (f"{_an(abs(gap))} {abs(gap):.0f}-yard edge to the {side} is a real edge" if abs(gap) >= 10 else f"the projection and the matchup both point to the {side}")
        take += " " + _sentence(f"bottom line: even with the objections, Cyrus still likes the {side} {r.line} on {r.qb} at {ch}%, {word}: {edge}, and that is what the number is built on")
    return dict(verdict=VERDICT[r.tier], summary=summary, take=take, pros=[_sentence(t) for t in P], cons=[_sentence(t) for t in C], history=history, lineup=ln)

def explain_rb(r):
    """Analyst-style read on one running-back row; same rules as explain_qb."""
    opp = TEAM.get(r.opp, r.opp); team = TEAM.get(r.team, r.team)
    ch = float(r.chance); pros, cons = [], []
    def add(ok, w, text): (pros if ok else cons).append((w, text))
    tds, games = int(r.tds), max(int(r.games), 1); rate = tds / games
    f = str(r.flags); fill = "fills in for" in f
    role = "as the lead back" if fill else "this season"
    tdw = f"{tds} TD{'s' if tds != 1 else ''} in {games} game{'s' if games != 1 else ''}"
    if fill:
        # a fill-in starter: the number comes from his games with the starter out, shrunk hard toward the league average
        lead = f.split("fills in for ")[1].split(";")[0]
        add(False, 3.0, f"he steps in for {lead}, and {games} game{'s' if games != 1 else ''} in the lead role is a thin sample, so the number leans on the league average")
    if rate >= 0.6: add(True, min(abs(rate - 0.5) * 8, 6.0 if fill else 99), f"he is finding the end zone {rate:.2f} times a game {role} ({tdw})")
    elif tds == 0: add(False, 4.5, f"he has not scored in {games} game{'s' if games != 1 else ''} {role}")
    else: add(False, abs(rate - 0.5) * 8 + 0.5, f"he has {tdw} {role} ({rate:.2f} a game)")
    pr = float(r.prior_rate)
    if pr >= 0.5: add(True, abs(pr - 0.5) * 6, f"his longer track record is solid ({pr:.2f} TDs a game going back to last season)")
    else: add(False, abs(pr - 0.5) * 6 + 0.3, f"his longer track record is thinner ({pr:.2f} TDs a game going back to last season)")
    # Opponent defense is the lead factor in every explanation: heaviest weight, always stated, and it opens the take.
    rk = int(r.td_rank); dw = 1.0 + abs(rk - 16.5) / 4
    rr = int(getattr(r, "run_rank", 16) or 16); rypg = float(getattr(r, "run_ypg", 0) or 0)
    if rk >= 21: mtxt = f"{opp} {verb(opp, 'gives', 'give')} up {r.td_pg:.1f} rushing-and-receiving TDs a game to backs, {rank_txt(rk)}"; mok = True
    elif rk <= 10: mtxt = f"{opp} {verb(opp, 'allows', 'allow')} just {r.td_pg:.1f} rushing-and-receiving TDs a game, {rank_txt(rk)}"; mok = False
    else: mtxt = f"{opp} {verb(opp, 'allows', 'allow')} {r.td_pg:.1f} TDs a game, {rank_txt(rk)}, middle of the pack"; mok = None
    # run defense (yards) is a separate question from touchdowns allowed; say so when the two disagree
    if rypg:
        runtxt = f"{rypg:.0f} rushing yards a game ({rank_txt(rr)})"
        if rk >= 21 and rr <= 10: mtxt += f"; they stop the run between the 20s ({runtxt}) but give up scores near the goal line"
        elif rk <= 10 and rr >= 21: mtxt += f"; they give up yards on the ground ({runtxt}) but tighten up in the red zone"
        else: mtxt += f"; against the run they allow {runtxt}"
    add(bool(mok), dw, mtxt)
    matchup = _sentence(f"matchup {'favors him' if mok else ('works against him' if mok is False else 'is neutral')}: {mtxt}")
    imp = float(r.implied)
    if imp >= 24: add(True, (imp - 22) / 2, f"the market expects {team} to score about {imp:.0f} points (their season average is {r.tavg:.0f})")
    elif imp <= 20: add(False, (22 - imp) / 2, f"the market only has {team} at about {imp:.0f} points (fewer team points, fewer scoring chances)")
    if "Questionable" in f: add(False, 3.0, "he is listed Questionable, so check the final injury report before kickoff")
    if "missed" in f: add(False, 2.5, "he missed his team's last game, so his workload this week is less certain")
    hist = parse_hist(r.vs_opp); history = []
    if hist:
        vals = [v for _, v in hist]; scored = sum(1 for v in vals if v >= 1)
        history = [f"{sw.replace('w', ' Wk ')}: {int(v)} TD" for sw, v in hist]
        htxt = f"he has scored in {scored} of his last {len(vals)} meeting{'s' if len(vals) > 1 else ''} with {opp}"
        if len(vals) >= 2: add(scored / len(vals) >= 0.5, 1.5, htxt)
        else: history.append(cap(htxt) + ".")
    P, C = _rank(pros), _rank(cons)
    Pt, Ct = [t for t in P if t != mtxt], [t for t in C if t != mtxt]   # the take opens with the matchup, so do not repeat it
    pct = int(round(ch * 100))
    if r.tier in ("STRONG", "MODERATE"):
        summary = f"Cyrus gives {r.rb} a {pct}% chance to score. {VERDICT[r.tier]}."
        take = ((_sentence(f"the case for {r.rb}: {_join(Pt[:2])}") if Pt else _sentence(f"Cyrus gives {r.rb} a {pct}% chance to score"))) + " " + matchup
        take = (take + " " + (_sentence(f"the catch: {Ct[0]}") if Ct else ("" if mok is False else "Cyrus sees little working against him this week."))).strip()
    elif ch >= 0.5:
        summary = f"Cyrus gives {r.rb} a {pct}% chance to score: better than even, but not enough for a confident call."
        take = ((_sentence(f"why {r.rb} is off the card: {_join(Ct[:2])}") if Ct else _sentence(f"{r.rb} is off the card"))) + " " + matchup
        take += " " + (_sentence(f"in his favor, {Pt[0]}, but at {pct}% that is better than a coin flip, not a call") if Pt else _sentence(f"at {pct}% that is better than a coin flip, not a call"))
    else:
        summary = f"Cyrus gives {r.rb} a {pct}% chance to score, which is below even money. Not a call this week."
        take = ((_sentence(f"why {r.rb} is off the card: {_join(Ct[:2])}") if Ct else _sentence(f"why {r.rb} is off the card: nothing stands out against him, but the inputs only add up to {pct}%"))) + " " + matchup
        take += " " + (_sentence(f"in his favor, {Pt[0]}, but Cyrus still has him below even money at {pct}%") if Pt else _sentence(f"Cyrus has him below even money at {pct}%"))
    tier = r.tier if ch >= 0.5 else "PASS"
    ln = _lineup(r)
    if ln: take += " " + ln
    if r.tier in ("STRONG", "MODERATE"):
        # close on the verdict, never on the catch: say why the call stands
        word = {"STRONG": "a Strong call", "MODERATE": "a solid Moderate call"}[r.tier]
        carry = (f"the scoring rate carries it ({tdw}) and the goal-line work is his" if rate >= 0.6 else ("the team is expected to score and he gets the goal-line work" if imp >= 22 else "the goal-line work is his"))
        take += " " + _sentence(f"bottom line: even with that, Cyrus still sees {r.rb} as {word} at {pct}%: {carry}")
    return dict(verdict=VERDICT[tier], summary=summary, take=take, pros=[_sentence(t) for t in P], cons=[_sentence(t) for t in C], history=history, lineup=ln)

def web(out, meta, T, B, rec=None):
    """Write latest.js for the website's NFL Predictor page (cyrusforgesystems.com/cyrus/nfl-predictor/)."""
    run = dt.datetime.strptime(meta["run_ct"], "%Y-%m-%d %I:%M %p CT")
    rb = [dict(tier=r.tier, player=r.rb, game=game(r), kickoff=r.kickoff, chance=int(round(r.chance * 100)), note=str(r.flags), why=explain_rb(r)["take"])
          for r in B[B.chance >= 0.50].head(12).itertuples()]
    shown = T[T.tier.isin(["STRONG", "MODERATE", "SLIGHT", "RECHECK"])]
    qb = [dict(tier=r.tier, player=r.qb, game=game(r), kickoff=r.kickoff, pick=f"{r.side.capitalize()} {r.line}", line=float(r.line),
               projection=int(r.proj), chance=int(round(r.chance * 100)),
               note=(str(r.reason).split("top target ")[-1] if r.tier == "RECHECK" else ""), why=explain_qb(r)["take"]) for r in shown.itertuples()]
    P = T[T.tier == "PASS"]
    unsettled = P[P.reason.str.contains("QB |starter uncertain|did not start", regex=True)]
    novalue = P[~P.index.isin(unsettled.index)]
    passed = []
    if len(unsettled): passed.append(dict(players=", ".join(unsettled.qb), count=len(unsettled), reason="the starting quarterback isn't settled, so Cyrus won't make a call."))
    if len(novalue): passed.append(dict(players=", ".join(novalue.qb), count=len(novalue), reason="Cyrus's projection is too close to the market line to make a call."))
    players = []
    for r in T.itertuples():
        if not r.team: continue
        e = explain_qb(r)
        players.append(dict(name=r.qb, pos="QB", team=r.team, opp=r.opp, opp_name=TEAM.get(r.opp, r.opp), game=game(r), kickoff=r.kickoff, tier=r.tier,
                            projection=(int(r.proj) if not pd.isna(r.proj) else None), line=(float(getattr(r, "line", np.nan)) if not pd.isna(getattr(r, "line", np.nan)) else None),
                            side=(r.side.capitalize() if isinstance(getattr(r, "side", None), str) else None), chance=(int(round(r.chance * 100)) if not pd.isna(r.chance) else None), **e))
    for r in B.itertuples():
        e = explain_rb(r)
        players.append(dict(name=r.rb, pos="RB", team=r.team, opp=r.opp, opp_name=TEAM.get(r.opp, r.opp), game=game(r), kickoff=r.kickoff, tier=(r.tier if r.chance >= 0.5 else "PASS"),
                            projection=None, line=None, side=None, chance=int(round(r.chance * 100)), **e))
    data = dict(season=int(meta["season"]), week=int(meta["week"]), updated=run.strftime("%a %b %d, %I:%M %p CT").replace(" 0", " "), sample=False,
                next_update=["Wed 6:45 PM CT", "Fri 6:45 PM CT", "Sat 6:45 PM CT"], rb=rb, qb=qb, passed=passed, record=rec, players=players)
    with open(f"{out}/latest.js", "w") as f:
        f.write("// This week's Cyrus card, written by weekly_props.py. Times are Central.\n")
        f.write("window.CYRUS_DATA = " + json.dumps(data, indent=2) + ";\n")
    print(f"latest.js: {len(rb)} RB, {len(qb)} QB shown, {sum(p['count'] for p in passed)} passed, {len(players)} players searchable")

def load_ledger(path):
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        return pd.DataFrame(columns=LEDGER_COLS)
    L = pd.read_csv(path, dtype=str).fillna("")
    for c in LEDGER_COLS:
        if c not in L.columns: L[c] = ""
    L = L[LEDGER_COLS].copy()
    # Google Sheets may reformat values on import/export: normalize them back
    L["kickoff_iso"] = L.kickoff_iso.map(lambda x: pd.to_datetime(x).strftime("%Y-%m-%dT%H:%M") if str(x).strip() else "")
    for c in ["season", "week", "official"]:
        L[c] = L[c].map(lambda x: str(int(float(x))) if str(x).strip() else "")
    L["result"] = L.result.str.strip().str.upper()
    L["tier"] = L.tier.str.strip().str.upper().map(lambda t: LEGACY_TIER.get(t, t))
    return L

def num(x):
    try: return float(x)
    except (TypeError, ValueError): return np.nan

def summarize(L, season):
    """Season-to-date record from the official (Week 8+) graded rows, by market and tier."""
    L = L[(L.season.astype(str) == str(season))]
    G = L[(L.official == "1") & L.result.isin(["WIN", "LOSS", "VOID"])]
    rows = []
    for (mk, tier), d in G.groupby(["market", "tier"], sort=False):
        dd = d[d.result != "VOID"]
        if not len(dd) and not len(d): continue
        w = int((dd.result == "WIN").sum()); l = int((dd.result == "LOSS").sum())
        u = dd.units.map(num).sum() if dd.units.map(num).notna().any() else None
        rows.append(dict(market=mk, tier=tier, picks=len(dd), wins=w, losses=l, voids=int((d.result == "VOID").sum()),
                         win_pct=(w / len(dd) if len(dd) else 0.0), expected_pct=(dd.chance.map(num).mean() if len(dd) else 0.0),
                         units=(round(float(u), 2) if u is not None else None)))
    order = {"STRONG": 0, "MODERATE": 1, "SLIGHT": 2, "RECHECK": 3}
    rows.sort(key=lambda r: (r["market"] != "RB TD", order.get(r["tier"], 9)))
    weeks = sorted(set(G.week.astype(int)))
    label = ((f"{season} Week {min(weeks)}" if len(weeks) == 1 else f"{season} Weeks {min(weeks)}-{max(weeks)}") if weeks else f"starts with {season} Week {START_WEEK}; no official week graded yet")
    tests = []
    T = L[(L.official != "1") & L.result.isin(["WIN", "LOSS"])]
    for wk, d in T.groupby("week"):
        parts = []
        for mk, m in d.groupby("market"):
            sel = m[m.tier.isin(["STRONG", "MODERATE"])]
            if len(sel): parts.append(f"{mk} Strong + Moderate {int((sel.result == 'WIN').sum())}-{int((sel.result == 'LOSS').sum())}")
        if parts: tests.append(f"Test week {wk} (before the public record): " + "; ".join(parts) + ".")
    return dict(season=int(season), start_week=START_WEEK, through_week=(max(weeks) if weeks else None), label=label, rows=rows, tests=tests)

def grade(out, ledger_path):
    meta = json.load(open(f"{out}/meta.json")); season = meta["season"]
    L = load_ledger(ledger_path)
    P = pd.read_csv(f"{out}/pw_{season}.csv", low_memory=False); P = P[P.season_type == "REG"].copy()
    P["key"] = P.player_display_name.str.lower().str.replace(r"[^a-z]", "", regex=True)
    P["td"] = P.rushing_tds.fillna(0) + P.receiving_tds.fillna(0)
    played = set(zip(P.week, P.team))
    now = now_ct(); n = 0; done = []
    for i, r in L[L.result == ""].iterrows():
        if str(r.season) != str(season) or not r.kickoff_iso: continue
        if dt.datetime.strptime(r.kickoff_iso, "%Y-%m-%dT%H:%M") > now - dt.timedelta(hours=12): continue
        wk = int(r.week)
        if (wk, r.team) not in played: continue          # stats for that game are not posted yet
        key = "".join(ch for ch in r.player.lower() if ch.isalpha())
        m = P[(P.week == wk) & (P.key == key)]
        if not len(m):
            L.loc[i, ["stat", "result", "units"]] = ["", "VOID", "0"]; n += 1
            done.append(f"Wk {wk} {r.market} {r.tier}: {r.player} {r.pick} -> did not play (VOID)"); continue
        if r.market == "RB TD":
            tds = int(m.td.sum()); won = tds >= 1
            u = (f"{prof(float(r.price)) if won else -1:.3f}" if str(r.price).strip() not in ("", "nan") else "")
            L.loc[i, ["stat", "result", "units"]] = [str(tds), "WIN" if won else "LOSS", u]
            done.append(f"Wk {wk} {r.market} {r.tier}: {r.player} {r.pick} -> {tds} TD ({'WIN' if tds >= 1 else 'LOSS'})")
        else:
            yds = float(m.passing_yards.sum()); line = float(r.line)
            win = yds > line if r.pick.startswith("Over") else yds < line
            L.loc[i, ["stat", "result", "units"]] = [f"{yds:.0f}", "WIN" if win else "LOSS", f"{prof(float(r.price)) if win else -1:.3f}"]
            done.append(f"Wk {wk} {r.market} {r.tier}: {r.player} {r.pick} -> {yds:.0f} yds ({'WIN' if win else 'LOSS'})")
        n += 1
    L.to_csv(ledger_path, index=False)
    rec = summarize(L, season)
    json.dump(rec, open(f"{out}/record.json", "w"), indent=2)
    print(f"graded {n} picks; record: {rec['label']}")
    for d in done: print("  " + d)
    print(pd.DataFrame(rec["rows"]).to_string(index=False) if rec["rows"] else "(no official graded picks yet)")
    for t in rec["tests"]: print(t)

def log(out, ledger_path):
    """Add this run's card. The latest card before kickoff counts: rows for games not yet started are replaced."""
    meta = json.load(open(f"{out}/meta.json")); season, week = meta["season"], meta["week"]
    L = load_ledger(ledger_path); now = now_ct(); stamp = now.strftime("%Y-%m-%d %I:%M %p CT")
    def future(iso): return bool(iso) and dt.datetime.strptime(iso, "%Y-%m-%dT%H:%M") > now
    same = (L.season.astype(str) == str(season)) & (L.week.astype(str) == str(week)) & (L.result == "")
    L = L[~(same & L.kickoff_iso.map(future).astype(bool))]
    new = []
    T = pd.read_csv(f"{out}/qb_card.csv").fillna("")
    for r in T[T.tier.isin(["STRONG", "MODERATE", "SLIGHT", "RECHECK"])].itertuples():
        if not future(r.kickoff_iso): continue
        new.append(dict(market="QB YDS", tier=r.tier, player=r.qb, team=r.team, opp=r.opp, kickoff=r.kickoff, kickoff_iso=r.kickoff_iso,
                        pick=f"{r.side.capitalize()} {r.line}", line=str(r.line), price=str(int(r.price)), fair_odds="", chance=str(r.chance), value=f"{r.ev:+.2f}", lineup=(r.lineup if isinstance(r.lineup, str) else "")))
    B = rb_card(out)
    for r in B[B.chance >= 0.50].head(12).itertuples():
        if not future(r.kickoff_iso): continue
        new.append(dict(market="RB TD", tier=r.tier, player=r.rb, team=r.team, opp=r.opp, kickoff=r.kickoff, kickoff_iso=r.kickoff_iso,
                        pick="Anytime TD", line="", price=("" if pd.isna(r.price) else str(int(r.price))), fair_odds=str(r.fair_odds), chance=str(r.chance),
                        value=("" if pd.isna(r.value) else f"{r.value:+.2f}"), lineup=(r.lineup if isinstance(r.lineup, str) else "")))
    for d in new:
        d.update(season=str(season), week=str(week), official=("1" if week >= START_WEEK else "0"), logged_ct=stamp, stat="", result="", units="")
    L = pd.concat([L, pd.DataFrame(new, columns=LEDGER_COLS)], ignore_index=True)
    L = L.sort_values(["season", "week", "market", "kickoff_iso", "player"], key=lambda c: c.astype(str)).reset_index(drop=True)
    L.to_csv(ledger_path, index=False)
    print(f"logged {len(new)} picks for {season} Week {week}; ledger now {len(L)} rows")

def site(out, pkg):
    """Unpack the current website (zip or tgz from Google Drive), drop in this week's latest.js, zip it for Cloudflare upload."""
    import shutil, tarfile, zipfile
    meta = json.load(open(f"{out}/meta.json"))
    d = f"{out}/site"
    shutil.rmtree(d, ignore_errors=True); os.makedirs(d)
    if zipfile.is_zipfile(pkg):
        with zipfile.ZipFile(pkg) as zf:
            for m in zf.infolist():
                if m.filename.startswith("__MACOSX") or ".." in m.filename: continue
                zf.extract(m, d)
    else:
        with tarfile.open(pkg) as t:
            try: t.extractall(d, filter="data")
            except TypeError: t.extractall(d)
    # if the zip has a single top-level folder, use its contents
    top = [n for n in os.listdir(d) if not n.startswith(".")]
    if len(top) == 1 and os.path.isdir(f"{d}/{top[0]}") and not os.path.exists(f"{d}/index.html"):
        inner = f"{d}/{top[0]}"
        for n in os.listdir(inner): shutil.move(f"{inner}/{n}", d)
        os.rmdir(inner)
    assert os.path.exists(f"{d}/index.html"), "site package has no index.html"
    os.makedirs(f"{d}/data", exist_ok=True); shutil.copy(f"{out}/latest.js", f"{d}/data/latest.js")
    z = f"{out}/CyrusForge_Site_{meta['season']}_W{meta['week']:02d}.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, _, files in os.walk(d):
            for fn in files:
                full = os.path.join(root, fn); zf.write(full, os.path.relpath(full, d))
    print("site zip:", z, "files:", sum(len(f) for _, _, f in os.walk(d)))

if __name__ == "__main__":
    if sys.argv[1] == "project": project(sys.argv[2])
    elif sys.argv[1] == "report": report(sys.argv[2], sys.argv[3])
    elif sys.argv[1] == "grade": grade(sys.argv[2], sys.argv[3])
    elif sys.argv[1] == "log": log(sys.argv[2], sys.argv[3])
    else: site(sys.argv[2], sys.argv[3])
