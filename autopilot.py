import os
import sys
import time
import json
import argparse
import datetime
import threading
import http.server
import socketserver
import requests
import feedparser

try:
    from google import genai
    from google.genai import types
    HAS_GENAI = True
except ImportError:
    HAS_GENAI = False

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()

STATE_FILE = "state.json"
INTEL_FILE = "intel_report.json"

RSS_SOURCES = [
    "https://feeds.bbci.co.uk/sport/football/rss.xml",
    "https://www.skysports.com/rss/12040",
    "https://www.espn.com/espn/rss/soccer/news",
    "https://www.theguardian.com/football/rss"
]

# Public Zero-Key ESPN Scoreboard Leagues
ESPN_LEAGUES = {
    "eng.1": "Premier League",
    "esp.1": "La Liga",
    "ger.1": "Bundesliga",
    "ita.1": "Serie A",
    "fra.1": "Ligue 1",
    "uefa.champions": "UEFA Champions League",
    "uefa.europa": "UEFA Europa League"
}


def load_json(path, default):
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return default


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def recalculate_metrics(state):
    slips = state.get("slips", [])
    settled = [s for s in slips if s["status"] in ("WON", "LOST")]
    live = [s for s in slips if s["status"] == "LIVE"]

    active_stakes = round(sum(s["stake"] for s in live), 2)
    available_cash = round(state["metrics"]["available_cash"], 2)
    total_equity = round(available_cash + active_stakes, 2)
    starting = state["meta"]["starting_bankroll"]
    target = state["meta"]["target_bankroll"]

    net_pnl = round(total_equity - starting, 2)
    settled_staked = sum(s["stake"] for s in settled)
    settled_pnl = sum(s.get("pnl", 0.0) for s in settled)
    settled_roi = round((settled_pnl / settled_staked) * 100, 1) if settled_staked > 0 else 0.0
    goal_pct = round(max(0.0, min(100.0, (total_equity / target) * 100)), 1)

    wins = sum(1 for s in settled if s["status"] == "WON")
    losses = sum(1 for s in settled if s["status"] == "LOST")

    sprint_ids = set(state["metrics"]["sprint_challenge"]["slip_ids"])
    sprint_wins = sum(1 for s in slips if s["id"] in sprint_ids and s["status"] == "WON")

    state["metrics"]["total_equity"] = total_equity
    state["metrics"]["active_stakes"] = active_stakes
    state["metrics"]["net_pnl"] = net_pnl
    state["metrics"]["settled_roi_pct"] = settled_roi
    state["metrics"]["goal_progress_pct"] = goal_pct
    state["metrics"]["settled_wins"] = wins
    state["metrics"]["settled_losses"] = losses
    state["metrics"]["sprint_challenge"]["current_wins"] = sprint_wins


def fetch_espn_events(date_yyyymmdd):
    events_out = []
    for code, league_name in ESPN_LEAGUES.items():
        url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{code}/scoreboard?dates={date_yyyymmdd}"
        try:
            resp = requests.get(url, timeout=15).json()
            for ev in resp.get("events", []):
                comp = ev.get("competitions", [{}])[0]
                competitors = comp.get("competitors", [])
                home_obj = next((c for c in competitors if c.get("homeAway") == "home"), {})
                away_obj = next((c for c in competitors if c.get("homeAway") == "away"), {})
                status_obj = ev.get("status", {}).get("type", {})

                home_name = home_obj.get("team", {}).get("displayName", "")
                away_name = away_obj.get("team", {}).get("displayName", "")
                home_score = int(home_obj.get("score", 0) or 0)
                away_score = int(away_obj.get("score", 0) or 0)

                events_out.append({
                    "fixture_id": f"espn:{code}:{ev.get('id')}",
                    "league": league_name,
                    "kickoff_utc": ev.get("date", ""),
                    "home": home_name,
                    "away": away_name,
                    "state": status_obj.get("state", "pre"),  # pre, in, post
                    "detail": status_obj.get("shortDetail", "NS"),
                    "home_score": home_score,
                    "away_score": away_score
                })
        except Exception as exc:
            print(f"[Warn] ESPN fetch failed for {code} ({date_yyyymmdd}): {exc}")
    return events_out


# ---------------------------------------------------------
# MODE 1: EVERY 4 HOURS — MULTI-SOURCE WEB INTEL & FIXTURES
# ---------------------------------------------------------
def run_intel_scraper():
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    print(f"[{now_utc.isoformat()}] Running 4-Hour Multi-Source Web Intel Scraper...")

    articles = []
    for url in RSS_SOURCES:
        try:
            feed = feedparser.parse(url)
            for entry in feed.entries[:8]:
                articles.append({
                    "source": feed.feed.get("title", url),
                    "title": entry.get("title", ""),
                    "summary": entry.get("summary", "")[:320],
                    "published": entry.get("published", "")
                })
        except Exception as exc:
            print(f"[Warn] RSS fetch failed for {url}: {exc}")

    real_fixtures = []
    for offset in (0, 1):
        day_str = (now_utc.date() + datetime.timedelta(days=offset)).strftime("%Y%m%d")
        for ev in fetch_espn_events(day_str):
            if ev["state"] == "pre":
                real_fixtures.append(ev)

    intel_payload = {
        "updated_at": now_utc.isoformat(),
        "schedule": "Every 4 hours (00:00, 04:00, 08:00, 12:00, 16:00, 20:00 UTC)",
        "sources_monitored": RSS_SOURCES + ["ESPN Public Soccer Scoreboard API"],
        "news_headlines": articles,
        "verified_fixtures": real_fixtures
    }
    save_json(INTEL_FILE, intel_payload)
    print(f"Saved {len(articles)} news articles and {len(real_fixtures)} verified upcoming fixtures.")


# ---------------------------------------------------------
# MODE 2: EVERY 1 HOUR — LIVE SCORES & AUTO-SETTLEMENT
# ---------------------------------------------------------
def evaluate_leg_result(market, hg, ag):
    m = market.lower()
    if "draw no bet" in m or "dnb" in m:
        if "(1)" in m or "home" in m:
            return "WON" if hg > ag else ("PUSH" if hg == ag else "LOST")
        if "(2)" in m or "away" in m:
            return "WON" if ag > hg else ("PUSH" if hg == ag else "LOST")
        return "WON" if hg != ag else "PUSH"
    if "win (1)" in m or "home win" in m:
        return "WON" if hg > ag else "LOST"
    if "win (2)" in m or "away win" in m:
        return "WON" if ag > hg else "LOST"
    if "over 2.5" in m:
        return "WON" if (hg + ag) > 2 else "LOST"
    if "under 2.5" in m:
        return "WON" if (hg + ag) < 3 else "LOST"
    if "btts yes" in m:
        return "WON" if (hg > 0 and ag > 0) else "LOST"
    return "LOST"


def normalize_team(name):
    return "".join(ch for ch in name.lower() if ch.isalnum())


def run_live_refresh():
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    print(f"[{now_utc.isoformat()}] Running Hourly Live Score Refresh & Auto-Settlement...")
    state = load_json(STATE_FILE, {})

    # Fetch yesterday, today, and tomorrow from public zero-key ESPN scoreboard
    live_events = []
    for offset in (-1, 0, 1):
        day_str = (now_utc.date() + datetime.timedelta(days=offset)).strftime("%Y%m%d")
        live_events.extend(fetch_espn_events(day_str))

    by_id = {ev["fixture_id"]: ev for ev in live_events}
    by_teams = {(normalize_team(ev["home"]), normalize_team(ev["away"])): ev for ev in live_events}

    for slip in state.get("slips", []):
        if slip["status"] != "LIVE":
            continue

        all_ft = True
        slip_lost = False
        effective_odds = 1.0

        for leg in slip["legs"]:
            fid = leg.get("fixture_id", "")
            ev = by_id.get(fid)
            if not ev and " vs " in leg.get("match", ""):
                h_raw, a_raw = leg["match"].split(" vs ", 1)
                ev = by_teams.get((normalize_team(h_raw), normalize_team(a_raw)))

            if not ev:
                all_ft = False
                continue

            hg, ag = ev["home_score"], ev["away_score"]
            leg["live_status"] = ev["detail"]
            leg["score"] = "NS" if ev["state"] == "pre" else f"{hg}-{ag}"

            if ev["state"] != "post":
                all_ft = False
            else:
                outcome = evaluate_leg_result(leg["market"], hg, ag)
                leg["result"] = outcome
                if outcome == "WON":
                    effective_odds *= leg["odds"]
                elif outcome == "PUSH":
                    effective_odds *= 1.0
                else:
                    slip_lost = True

        # RULE-07: Strict Full-Time Settlement Lock
        if slip_lost:
            slip["status"] = "LOST"
            slip["pnl"] = -slip["stake"]
        elif all_ft:
            slip["status"] = "WON"
            payout = round(slip["stake"] * effective_odds, 2)
            slip["potential_return"] = payout
            slip["pnl"] = round(payout - slip["stake"], 2)
            state["metrics"]["available_cash"] = round(state["metrics"]["available_cash"] + payout, 2)
            state["equity_history"].append({
                "cycle": f"C{slip['cycle']}-{slip['id']}",
                "equity": round(state["metrics"]["available_cash"], 2)
            })

    recalculate_metrics(state)
    state["meta"]["last_refresh"] = now_utc.isoformat()
    save_json(STATE_FILE, state)
    print("Hourly Live Refresh completed.")


# ---------------------------------------------------------
# MODE 3: DAILY AT 10:00 EET (08:00 UTC) — AUTO BET PLACEMENT
# ---------------------------------------------------------
def run_daily_bet_placement():
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    print(f"[{now_utc.isoformat()}] Running Daily 10:00 EET Auto-Bet Engine...")
    state = load_json(STATE_FILE, {})
    intel = load_json(INTEL_FILE, {"verified_fixtures": [], "news_headlines": []})

    active_slips = [s for s in state.get("slips", []) if s["status"] == "LIVE"]
    if active_slips:
        print(f"Active slips still in play ({len(active_slips)}). Skipping new cycle per RULE-10.")
        return

    if state["metrics"]["available_cash"] < 10.00:
        print("Insufficient available cash (< €10.00). Skipping.")
        return

    fixtures = intel.get("verified_fixtures", [])
    if len(fixtures) < 7:
        print("Refreshing fixture list via zero-key ESPN API...")
        run_intel_scraper()
        intel = load_json(INTEL_FILE, {"verified_fixtures": [], "news_headlines": []})
        fixtures = intel.get("verified_fixtures", [])
        if len(fixtures) < 7:
            print("Fewer than 7 verified fixtures available. Aborting per RULE-14 (Zero Fabrication).")
            return

    if not GEMINI_API_KEY or not HAS_GENAI:
        print("GEMINI_API_KEY not set. Set GEMINI_API_KEY (free from Google AI Studio) to enable AI slip generation.")
        return

    valid_ids = {f["fixture_id"]: f for f in fixtures}
    next_cycle = state["meta"]["current_cycle"] + 1
    existing_nums = [int(s["id"].split("-")[1]) for s in state["slips"] if "-" in s["id"]]
    next_num = max(existing_nums, default=17) + 1

    client = genai.Client(api_key=GEMINI_API_KEY)
    prompt = f"""
    You are the AI Sports Betting Paper Trader operating under strict rules RULE-01 through RULE-17.
    Use Google Search to check real current European market odds (Novibet / major bookmakers) and confirmed team news/injuries for the verified fixtures below.

    CRITICAL CONSTRAINTS:
    1. RULE-14 (ZERO FABRICATION): You MUST ONLY select matches from `verified_fixtures` below using their exact string `fixture_id`. Do NOT invent any match or ID.
    2. RULE-13 & RULE-16: Generate exactly 2 slips using 7 DISTINCT fixtures (no overlapping matches between slips):
       - Slip 1 (id: "SLIP-{next_num}", type: "3-Fold Core", stake: 5.00): 3 legs, combined odds between 4.20 and 5.10.
       - Slip 2 (id: "SLIP-{next_num + 1}", type: "4-Fold Value", stake: 5.00): 4 legs, combined odds between 7.50 and 9.20.
    3. RULE-16 & RULE-17 MARKET FORMATS: Use ONLY these exact market strings:
       - "<Home Team> Win (1)"
       - "<Away Team> Win (2)"
       - "<Home Team> Draw No Bet (1 DNB)"
       - "<Away Team> Draw No Bet (2 DNB)"
       - "Over 2.5 Goals"
       - "BTTS Yes"
       NEVER use 'Win & Over 1.5', NEVER use 'Team Over 1.5', and NEVER pick midweek Cyprus derbies.

    Verified Fixtures:
    {json.dumps(fixtures, ensure_ascii=False)}

    Latest 4-Hour Web Intel Headlines:
    {json.dumps(intel.get("news_headlines", [])[:20], ensure_ascii=False)}

    Return ONLY valid JSON matching this schema (no markdown fences):
    {{
      "slips": [
        {{
          "id": "SLIP-{next_num}",
          "type": "3-Fold Core",
          "stake": 5.0,
          "rationale": "Concise tactical & injury rationale",
          "legs": [
            {{
              "fixture_id": "espn:eng.1:123456",
              "market": "Home Team Win (1)",
              "odds": 1.65
            }}
          ]
        }}
      ]
    }}
    """

    response = client.models.generate_content(
        model="gemini-2.5-pro",
        contents=prompt,
        config=types.GenerateContentConfig(
            tools=[{"google_search": {}}],
            temperature=0.2
        )
    )

    raw_text = response.text.strip()
    if raw_text.startswith("```"):
        raw_text = raw_text.split("\n", 1)[1].rsplit("```", 1)[0].strip()

    parsed = json.loads(raw_text)
    used_fids = set()
    accepted_slips = []

    for idx, raw_slip in enumerate(parsed.get("slips", [])[:2]):
        built_legs = []
        total_odds = 1.0
        valid_slip = True
        for leg in raw_slip.get("legs", []):
            fid = leg.get("fixture_id")
            if fid not in valid_ids or fid in used_fids:
                valid_slip = False
                break
            used_fids.add(fid)
            fx = valid_ids[fid]
            odds = round(float(leg["odds"]), 2)
            total_odds *= odds
            built_legs.append({
                "fixture_id": fid,
                "league": fx["league"],
                "kickoff": fx["kickoff_utc"],
                "match": f"{fx['home']} vs {fx['away']}",
                "market": leg["market"],
                "odds": odds,
                "live_status": "NOT STARTED",
                "score": "NS",
                "result": "PENDING"
            })

        if valid_slip and len(built_legs) in (3, 4):
            total_odds = round(total_odds, 2)
            slip_id = f"SLIP-{next_num + idx}"
            date_tag = now_utc.strftime("%d%m")
            suffix = "A" if idx == 0 else "B"
            accepted_slips.append({
                "id": slip_id,
                "code": f"#S{next_num + idx}-{date_tag}{suffix}",
                "cycle": next_cycle,
                "type": raw_slip.get("type", f"{len(built_legs)}-Fold"),
                "stake": 5.00,
                "total_odds": total_odds,
                "potential_return": round(5.00 * total_odds, 2),
                "status": "LIVE",
                "locked": True,
                "pnl": 0.00,
                "created_at": now_utc.isoformat(),
                "rationale": raw_slip.get("rationale", "Autopilot 10:00 EET verified selection."),
                "legs": built_legs
            })

    if len(accepted_slips) == 2:
        for s in reversed(accepted_slips):
            state["slips"].insert(0, s)
            state["metrics"]["available_cash"] = round(state["metrics"]["available_cash"] - s["stake"], 2)
        state["meta"]["current_cycle"] = next_cycle
        recalculate_metrics(state)
        state["meta"]["last_refresh"] = now_utc.isoformat()
        save_json(STATE_FILE, state)
        print(f"Locked Cycle {next_cycle} slips successfully!")
    else:
        print("Validation failed (fixture ID mismatch or incomplete legs). No slips placed per RULE-14.")


# ---------------------------------------------------------
# MODE 4: LOCAL 1-CLICK 24/7 DAEMON + WEB DASHBOARD SERVER
# ---------------------------------------------------------
def run_local_daemon():
    PORT = 8080
    handler = http.server.SimpleHTTPRequestHandler
    httpd = socketserver.TCPServer(("", PORT), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    print(f"============================================================")
    print(f" AI BETTING AUTOPILOT 24/7 RUNNING AT http://localhost:{PORT}")
    print(f" - Every 1h (:00): Live Score Refresh & Auto-Settlement")
    print(f" - Every 4h: Multi-Source Web Intel & Fixtures Scan")
    print(f" - Daily 10:00 EET (08:00 UTC): Auto 3-Fold & 4-Fold Bets")
    print(f"============================================================")

    run_intel_scraper()
    run_live_refresh()

    last_hour = -1
    while True:
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        if now_utc.minute == 0 and now_utc.hour != last_hour:
            last_hour = now_utc.hour
            if now_utc.hour % 4 == 0:
                run_intel_scraper()
            run_live_refresh()
            if now_utc.hour == 8:  # 10:00 AM Cyprus (EET)
                run_daily_bet_placement()
        time.sleep(20)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["live", "intel", "bet", "daemon"], default="daemon")
    args = parser.parse_args()

    if args.mode == "live":
        run_live_refresh()
    elif args.mode == "intel":
        run_intel_scraper()
    elif args.mode == "bet":
        run_daily_bet_placement()
    else:
        run_local_daemon()
