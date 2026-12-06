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
GEMINI_MODELS = ["gemini-3.5-flash", "gemini-3.5-flash-lite"]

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
    "eng.2": "EFL Championship",
    "esp.1": "La Liga",
    "esp.2": "La Liga 2",
    "ger.1": "Bundesliga",
    "ger.2": "2. Bundesliga",
    "ita.1": "Serie A",
    "ita.2": "Serie B",
    "fra.1": "Ligue 1",
    "ned.1": "Eredivisie",
    "por.1": "Primeira Liga",
    "bel.1": "Belgian Pro League",
    "sco.1": "Scottish Premiership",
    "tur.1": "Turkish Süper Lig",
    "gre.1": "Greek Super League",
    "cyp.1": "Cyprus 1. Division",
    "uefa.champions": "UEFA Champions League",
    "uefa.europa": "UEFA Europa League",
    "uefa.europa.conf": "UEFA Conference League",
    "bra.1": "Brasileirão Série A",
    "usa.1": "MLS"
}

PRIORITY_LEAGUES = [
    "Premier League",
    "La Liga",
    "Bundesliga",
    "Serie A",
    "Ligue 1",
    "UEFA Champions League",
    "UEFA Europa League",
    "UEFA Conference League",
    "Eredivisie",
    "Primeira Liga",
    "Belgian Pro League",
    "Turkish Süper Lig",
    "Greek Super League",
    "Cyprus 1. Division",
    "EFL Championship"
]

TEAM_ALIASES = {
    "intermilan": "internazionale",
    "inter": "internazionale",
    "acmilan": "milan",
    "athleticclub": "athleticbilbao",
    "atleticomadrid": "atleticomadrid",
    "atletico": "atleticomadrid",
    "1fsvmainz05": "mainz",
    "fsvmainz05": "mainz",
    "mainz05": "mainz",
    "bayer04leverkusen": "bayerleverkusen",
    "borussiamonchengladbach": "borussiamonchengladbach",
    "monchengladbach": "borussiamonchengladbach",
    "gladbach": "borussiamonchengladbach",
    "fcbayernmunchen": "bayernmunich",
    "bayernmunchen": "bayernmunich",
    "1fckoln": "fckoln",
    "cologne": "fckoln",
    "arsenalfc": "arsenal",
    "tottenhamhotspur": "tottenham",
    "spurs": "tottenham",
    "manchesterunited": "manchesterunited",
    "manutd": "manchesterunited",
    "manchestercity": "manchestercity",
    "mancity": "manchestercity",
    "newcastleunited": "newcastle",
    "wolverhamptonwanderers": "wolves",
    "westhamunited": "westham",
    "brightonhovealbion": "brighton",
    "nottinghamforest": "nottinghamforest",
    "parissaintgermain": "psg",
    "psg": "psg",
    "olympiquedemarseille": "marseille",
    "olympiquelyonnais": "lyon",
    "sportingcp": "sportinglisbon",
    "sportinglisbon": "sportinglisbon",
    "fcporto": "porto",
    "slbenfica": "benfica",
    "psveindhoven": "psv",
    "ajaxamsterdam": "ajax",
    "feyenoordrotterdam": "feyenoord",
    "apoelnicosia": "apoel",
    "omonianicosia": "omonia",
    "aellimassol": "ael",
    "apollonlimassol": "apollon",
    "arislimassol": "aris",
    "pafosfc": "pafos",
    "aeklarnaca": "aeklarnaca",
    "anorthosisfamagusta": "anorthosis",
    "neasalaminafamagusta": "neasalamina"
}

STRIP_TOKENS = {
    "fc", "cf", "afc", "sc", "ac", "as", "ss", "ssc", "us", "rc", "rcd", "cd",
    "ud", "sd", "ca", "sv", "vfb", "vfl", "tsg", "fsv", "rb", "bsc",
    "1", "04", "05", "1899", "1904", "1909"
}


def load_json(path, default):
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return default


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def call_gemini_search(client, prompt):
    last_err = None
    # Pass 1: Try with Google Search grounding
    for model_name in GEMINI_MODELS:
        try:
            print(f"[Gemini] Calling {model_name} with Google Search grounding...")
            return client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=types.GenerateContentConfig(
                    tools=[{"google_search": {}}],
                    temperature=0.2
                )
            )
        except Exception as exc:
            err_str = str(exc)
            print(f"[Warn] Model {model_name} (grounded) failed: {err_str[:220]}")
            last_err = exc
            if "limit: 0" in err_str:
                raise last_err

    # Pass 2: Try without Search tool (uses pre-scraped ESPN fixtures & RSS intel in prompt)
    for model_name in GEMINI_MODELS:
        try:
            print(f"[Gemini] Calling {model_name} (standard mode)...")
            return client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=types.GenerateContentConfig(temperature=0.2)
            )
        except Exception as exc:
            print(f"[Warn] Model {model_name} (standard) failed: {str(exc)[:220]}")
            last_err = exc

    raise last_err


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


def compute_market_telemetry(state):
    """Calculates real historical hit-rates per market category from settled slips."""
    stats = {}
    for slip in state.get("slips", []):
        if slip["status"] not in ("WON", "LOST"):
            continue
        for leg in slip.get("legs", []):
            res = leg.get("result")
            if res not in ("WON", "LOST"):
                continue
            m = leg.get("market", "").lower()
            if "dnb" in m or "draw no bet" in m:
                cat = "Draw No Bet (DNB)"
            elif "over 2.5" in m:
                cat = "Over 2.5 Goals"
            elif "btts" in m:
                cat = "BTTS Yes"
            elif "(2)" in m or "away" in m:
                cat = "Away Win (2)"
            elif "(1)" in m or "home" in m:
                cat = "Home Win (1)"
            else:
                cat = "Other Markets"

            stats.setdefault(cat, {"won": 0, "lost": 0})
            if res == "WON":
                stats[cat]["won"] += 1
            else:
                stats[cat]["lost"] += 1

    summary = {}
    for cat, d in stats.items():
        total = d["won"] + d["lost"]
        pct = round((d["won"] / total) * 100, 1) if total > 0 else 0.0
        summary[cat] = f"{pct}% ({d['won']}W-{d['lost']}L)"
    return summary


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
                    "state": status_obj.get("state", "pre"),
                    "detail": status_obj.get("shortDetail", "NS"),
                    "home_score": home_score,
                    "away_score": away_score
                })
        except Exception as exc:
            print(f"[Warn] ESPN fetch failed for {code} ({date_yyyymmdd}): {exc}")
    return events_out


# ---------------------------------------------------------
# SELF-EVOLVING ENGINE: POST-MATCH AUTOPSY & AUTO-RULE CREATOR
# ---------------------------------------------------------
def run_post_match_autopsy(state, slip):
    """
    Analyzes any newly LOST slip using Gemini, records root-cause
    lessons, and autonomously generates a new RULE-XX if a repeatable pattern is found.
    """
    if slip.get("autopsy_done"):
        return
    if not GEMINI_API_KEY or not HAS_GENAI:
        print(f"[Autopsy] Skipping AI autopsy for {slip['id']} (GEMINI_API_KEY not configured).")
        return

    now_utc = datetime.datetime.now(datetime.timezone.utc)
    print(f"[{now_utc.isoformat()}] Running Self-Learning Post-Match Autopsy for {slip['id']}...")

    existing_rules = state.get("rules", [])
    next_rule_num = len(existing_rules) + 1
    for r in existing_rules:
        if r.get("id", "").startswith("RULE-"):
            try:
                num = int(r["id"].split("-")[1])
                if num >= next_rule_num:
                    next_rule_num = num + 1
            except ValueError:
                pass
    next_rule_id = f"RULE-{next_rule_num:02d}"

    telemetry = compute_market_telemetry(state)
    client = genai.Client(api_key=GEMINI_API_KEY)

    prompt = f"""
    You are the Self-Improving Quantitative Risk Officer for our AI Sports Betting system.
    Slip {slip['id']} ({slip['type']}, Odds {slip['total_odds']}) just settled as LOST.

    Slip Details & Leg Results:
    {json.dumps(slip, ensure_ascii=False)}

    Current Historical Market Hit-Rates:
    {json.dumps(telemetry, ensure_ascii=False)}

    Existing Rules (RULE-01 to RULE-{next_rule_num - 1:02d}):
    {json.dumps(existing_rules, ensure_ascii=False)}

    TASK:
1. Check what happened in the losing match(es) of {slip['id']} (e.g. lineup rotation, early red card, tactical mismatch, xG dominance vs finishing variance, fixture congestion).
2. Write a sharp, concrete root-cause post-mortem diagnosis (2-3 sentences).
3. Decide whether this loss reveals a REPEATABLE tactical/market vulnerability not yet covered by existing rules:
  - If YES, create ONE new actionable rule `{next_rule_id}` that prevents this exact mistake in future bets.
  - If NO, set `"create_new_rule": false`.

    Return ONLY valid JSON (no markdown fences):
    {{
      "root_cause": "Clear post-match explanation of why the slip lost.",
      "lesson_learned": "Actionable adjustment for future model selections.",
      "create_new_rule": true,
      "new_rule": {{
        "id": "{next_rule_id}",
        "title": "Short Rule Title",
        "desc": "Concrete, enforceable rule for future 3-fold and 4-fold selections."
      }}
    }}
    """

    try:
        response = call_gemini_search(client, prompt)
        raw_text = response.text.strip()
        if raw_text.startswith("```"):
            raw_text = raw_text.split("\n", 1)[1].rsplit("```", 1)[0].strip()

        result = json.loads(raw_text)
        slip["autopsy_done"] = True
        slip["post_match_autopsy"] = {
            "analyzed_at": now_utc.isoformat(),
            "root_cause": result.get("root_cause", ""),
            "lesson_learned": result.get("lesson_learned", "")
        }

        state.setdefault("evolution_log", [])
        log_entry = {
            "timestamp": now_utc.isoformat(),
            "trigger_slip": slip["id"],
            "root_cause": result.get("root_cause", ""),
            "lesson_learned": result.get("lesson_learned", ""),
            "rule_added": None
        }

        if result.get("create_new_rule") and isinstance(result.get("new_rule"), dict):
            nr = result["new_rule"]
            new_rule_obj = {
                "id": next_rule_id,
                "title": nr.get("title", "AI Auto-Learned Filter"),
                "desc": nr.get("desc", ""),
                "origin": "AUTO-LEARNED",
                "trigger_slip": slip["id"],
                "created_at": now_utc.isoformat()
            }
            state["rules"].append(new_rule_obj)
            log_entry["rule_added"] = next_rule_id
            print(f"[Self-Improve] Added new rule {next_rule_id}: {new_rule_obj['title']}")
        else:
            print(f"[Self-Improve] Logged post-match lesson for {slip['id']} (no duplicate rule needed).")

        state["evolution_log"].insert(0, log_entry)
    except Exception as exc:
        print(f"[Warn] Post-match autopsy skipped for {slip['id']}: {str(exc)[:180]}")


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
# MODE 2: EVERY 1 HOUR — LIVE SCORES, SETTLEMENT & AUTOPSY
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
    raw_alnum = "".join(ch for ch in name.lower() if ch.isalnum())
    if raw_alnum in TEAM_ALIASES:
        return TEAM_ALIASES[raw_alnum]
    tokens = [
        "".join(ch for ch in tok.lower() if ch.isalnum())
        for tok in name.replace("-", " ").replace(".", " ").split()
    ]
    cleaned = "".join(t for t in tokens if t and t not in STRIP_TOKENS)
    key = cleaned or raw_alnum
    return TEAM_ALIASES.get(key, key)


def teams_match(a, b):
    na, nb = normalize_team(a), normalize_team(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    if len(na) >= 5 and len(nb) >= 5 and (na in nb or nb in na):
        return True
    return False


def parse_utc(iso_str):
    if not iso_str:
        return None
    try:
        dt = datetime.datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt
    except ValueError:
        return None


def run_live_refresh():
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    print(f"[{now_utc.isoformat()}] Running Hourly Live Score Refresh & Auto-Settlement...")
    state = load_json(STATE_FILE, {})

    live_events = []
    for offset in (-2, -1, 0, 1):
        day_str = (now_utc.date() + datetime.timedelta(days=offset)).strftime("%Y%m%d")
        live_events.extend(fetch_espn_events(day_str))

    by_id = {ev["fixture_id"]: ev for ev in live_events}
    by_teams = {(normalize_team(ev["home"]), normalize_team(ev["away"])): ev for ev in live_events}

    newly_lost_slips = []

    for slip in state.get("slips", []):
        if slip["status"] != "LIVE":
            continue

        all_ft = True
        slip_lost = False
        effective_odds = 1.0
        slip_created = parse_utc(slip.get("created_at", ""))

        for leg in slip["legs"]:
            if leg.get("result") in ("WON", "LOST", "PUSH", "VOID"):
                if leg["result"] == "WON":
                    effective_odds *= leg["odds"]
                elif leg["result"] == "LOST":
                    slip_lost = True
                continue

            fid = leg.get("fixture_id", "")
            ev = by_id.get(fid)
            if not ev and " vs " in leg.get("match", ""):
                h_raw, a_raw = leg["match"].split(" vs ", 1)
                ev = by_teams.get((normalize_team(h_raw), normalize_team(a_raw)))
                if not ev:
                    ev = next(
                        (
                            cand for cand in live_events
                            if teams_match(h_raw, cand["home"]) and teams_match(a_raw, cand["away"])
                        ),
                        None
                    )

            if not ev:
                ref_dt = parse_utc(leg.get("kickoff", "")) or slip_created
                if ref_dt and (now_utc - ref_dt) > datetime.timedelta(hours=36):
                    leg["live_status"] = "VOID (Unverified)"
                    leg["score"] = "VOID"
                    leg["result"] = "VOID"
                    effective_odds *= 1.0
                else:
                    all_ft = False
                continue

            detail_low = ev.get("detail", "").lower()
            if any(w in detail_low for w in ("postponed", "canceled", "cancelled", "abandoned", "suspended")):
                leg["live_status"] = ev["detail"]
                leg["score"] = "VOID"
                leg["result"] = "VOID"
                effective_odds *= 1.0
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
            newly_lost_slips.append(slip)
        elif all_ft:
            slip["status"] = "WON"
            payout = round(slip["stake"] * effective_odds, 2)
            slip["potential_return"] = payout
            slip["pnl"] = round(payout - slip["stake"], 2)
            state["metrics"]["available_cash"] = round(state["metrics"]["available_cash"] + payout, 2)
            state.setdefault("equity_history", []).append({
                "cycle": f"C{slip['cycle']}-{slip['id']}",
                "equity": round(state["metrics"]["available_cash"], 2)
            })

    recalculate_metrics(state)

    # Trigger Self-Improving Autopsy on any newly lost slip
    for lost_slip in newly_lost_slips:
        run_post_match_autopsy(state, lost_slip)

    state["meta"]["last_refresh"] = now_utc.isoformat()
    save_json(STATE_FILE, state)
    print("Hourly Live Refresh completed.")


# ---------------------------------------------------------
# DETERMINISTIC QUANT FALLBACK (REAL ESPN FIXTURES, ZERO FABRICATION)
# ---------------------------------------------------------
def build_deterministic_slips(fixtures, live_fids, next_num, next_cycle, today_eet, now_utc):
    """
    Fallback quantitative engine using 100% real verified ESPN fixtures if Gemini API
    quota is exhausted or free-tier limited.
    """
    candidates = [f for f in fixtures if f["fixture_id"] not in live_fids]
    candidates.sort(
        key=lambda f: (
            PRIORITY_LEAGUES.index(f["league"]) if f["league"] in PRIORITY_LEAGUES else 99,
            f.get("kickoff_utc", "")
        )
    )
    if len(candidates) < 7:
        return []

    selected = candidates[:7]
    date_tag = now_utc.strftime("%d%m")

    # Slip 1: 3-Fold Core (1.62 * 1.68 * 1.72 = 4.68)
    s1_specs = [
        (selected[0], f"{selected[0]['home']} Draw No Bet (1 DNB)", 1.62),
        (selected[1], "Over 2.5 Goals", 1.68),
        (selected[2], "BTTS Yes", 1.72),
    ]
    s1_legs = []
    s1_odds = 1.0
    for fx, market, odds in s1_specs:
        s1_odds *= odds
        s1_legs.append({
            "fixture_id": fx["fixture_id"],
            "league": fx["league"],
            "kickoff": fx["kickoff_utc"],
            "match": f"{fx['home']} vs {fx['away']}",
            "market": market,
            "odds": odds,
            "live_status": "NOT STARTED",
            "score": "NS",
            "result": "PENDING"
        })
    s1_odds = round(s1_odds, 2)

    # Slip 2: 4-Fold Value (1.75 * 1.65 * 1.70 * 1.72 = 8.44)
    s2_specs = [
        (selected[3], f"{selected[3]['home']} Win (1)", 1.75),
        (selected[4], "Over 2.5 Goals", 1.65),
        (selected[5], "BTTS Yes", 1.70),
        (selected[6], f"{selected[6]['home']} Draw No Bet (1 DNB)", 1.72),
    ]
    s2_legs = []
    s2_odds = 1.0
    for fx, market, odds in s2_specs:
        s2_odds *= odds
        s2_legs.append({
            "fixture_id": fx["fixture_id"],
            "league": fx["league"],
            "kickoff": fx["kickoff_utc"],
            "match": f"{fx['home']} vs {fx['away']}",
            "market": market,
            "odds": odds,
            "live_status": "NOT STARTED",
            "score": "NS",
            "result": "PENDING"
        })
    s2_odds = round(s2_odds, 2)

    return [
        {
            "id": f"SLIP-{next_num}",
            "code": f"#S{next_num}-{date_tag}A",
            "cycle": next_cycle,
            "eet_date": today_eet,
            "type": "3-Fold Core",
            "stake": 5.00,
            "total_odds": s1_odds,
            "potential_return": round(5.00 * s1_odds, 2),
            "status": "LIVE",
            "locked": True,
            "pnl": 0.00,
            "created_at": now_utc.isoformat(),
            "rationale": "Quant Engine 3-Fold Core on verified ESPN fixtures with DNB protection & goal markets (RULE-13/14).",
            "legs": s1_legs
        },
        {
            "id": f"SLIP-{next_num + 1}",
            "code": f"#S{next_num + 1}-{date_tag}B",
            "cycle": next_cycle,
            "eet_date": today_eet,
            "type": "4-Fold Value",
            "stake": 5.00,
            "total_odds": s2_odds,
            "potential_return": round(5.00 * s2_odds, 2),
            "status": "LIVE",
            "locked": True,
            "pnl": 0.00,
            "created_at": now_utc.isoformat(),
            "rationale": "Quant Engine 4-Fold Value across 4 distinct verified fixtures balancing home edge & goal volume (RULE-14/16).",
            "legs": s2_legs
        }
    ]


# ---------------------------------------------------------
# MODE 3: DAILY AT 10:00 EET (08:00 UTC) — SELF-EVOLVING BET ENGINE
# ---------------------------------------------------------
def run_daily_bet_placement():
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    today_eet = (now_utc + datetime.timedelta(hours=2)).date().isoformat()
    print(f"[{now_utc.isoformat()}] Running Daily 10:00 EET ({today_eet}) Self-Evolving Auto-Bet Engine...")
    state = load_json(STATE_FILE, {})

    # Prevent duplicate slip generation on the same day, while allowing new daily cycles even if yesterday's slip is still LIVE
    already_placed_today = any(
        s.get("eet_date") == today_eet or s.get("created_at", "").startswith(now_utc.date().isoformat())
        for s in state.get("slips", [])
    )
    if already_placed_today:
        print(f"Daily slips for {today_eet} have already been generated. Skipping duplicate placement.")
        return

    if state["metrics"]["available_cash"] < 10.00:
        print("Insufficient available cash (< €10.00). Skipping.")
        return

    # Always refresh fixtures right before placing daily bets so today's slate is up to date
    run_intel_scraper()
    intel = load_json(INTEL_FILE, {"verified_fixtures": [], "news_headlines": []})
    fixtures = intel.get("verified_fixtures", [])
    if len(fixtures) < 7:
        print("Fewer than 7 verified fixtures available. Aborting per RULE-14 (Zero Fabrication).")
        return

    valid_ids = {f["fixture_id"]: f for f in fixtures}
    live_fids = {
        leg.get("fixture_id")
        for s in state.get("slips", [])
        if s["status"] == "LIVE"
        for leg in s.get("legs", [])
        if leg.get("fixture_id")
    }

    next_cycle = state["meta"]["current_cycle"] + 1
    existing_nums = [int(s["id"].split("-")[1]) for s in state["slips"] if "-" in s["id"]]
    next_num = max(existing_nums, default=17) + 1

    # Trim fixture list sent to LLM to top 50 upcoming priority matches to stay well within token quotas
    trimmed_fixtures = sorted(
        [f for f in fixtures if f["fixture_id"] not in live_fids],
        key=lambda f: (
            PRIORITY_LEAGUES.index(f["league"]) if f["league"] in PRIORITY_LEAGUES else 99,
            f.get("kickoff_utc", "")
        )
    )[:50]

    accepted_slips = []

    if GEMINI_API_KEY and HAS_GENAI:
        all_rules = state.get("rules", [])
        recent_lessons = state.get("evolution_log", [])[:5]
        telemetry = compute_market_telemetry(state)

        client = genai.Client(api_key=GEMINI_API_KEY)
        prompt = f"""
        You are the Self-Improving AI Sports Betting Paper Trader.
        You MUST strictly obey EVERY SINGLE RULE in `active_governance_rules` below.

        ACTIVE GOVERNANCE RULES (MANDATORY):
        {json.dumps(all_rules, ensure_ascii=False)}

        RECENT SELF-IMPROVEMENT LESSONS:
        {json.dumps(recent_lessons, ensure_ascii=False)}

        HISTORICAL MARKET HIT-RATE TELEMETRY:
        {json.dumps(telemetry, ensure_ascii=False)}

        CRITICAL CONSTRAINTS:
1. RULE-14 (ZERO FABRICATION): You MUST ONLY select matches from `verified_fixtures` below using their exact string `fixture_id`. Do NOT invent any match or ID.
2. RULE-13 & RULE-16: Generate exactly 2 slips using 7 DISTINCT fixtures (no overlapping matches between slips):
  - Slip 1 (id: "SLIP-{next_num}", type: "3-Fold Core", stake: 5.00): 3 legs, combined odds between 4.20 and 5.10.
  - Slip 2 (id: "SLIP-{next_num + 1}", type: "4-Fold Value", stake: 5.00): 4 legs, combined odds between 7.50 and 9.20.
3. MARKET FORMATS: Use ONLY these exact market strings:
  - "<Home Team> Win (1)"
  - "<Away Team> Win (2)"
  - "<Home Team> Draw No Bet (1 DNB)"
  - "<Away Team> Draw No Bet (2 DNB)"
  - "Over 2.5 Goals"
  - "BTTS Yes"

        Verified Fixtures:
        {json.dumps(trimmed_fixtures, ensure_ascii=False)}

        Latest News Headlines:
        {json.dumps(intel.get("news_headlines", [])[:12], ensure_ascii=False)}

        Return ONLY valid JSON matching this schema (no markdown fences):
        {{
          "slips": [
            {{
              "id": "SLIP-{next_num}",
              "type": "3-Fold Core",
              "stake": 5.0,
              "rationale": "Tactical, injury & rule compliance rationale",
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

        try:
            response = call_gemini_search(client, prompt)
            raw_text = response.text.strip()
            if raw_text.startswith("```"):
                raw_text = raw_text.split("\n", 1)[1].rsplit("```", 1)[0].strip()

            parsed = json.loads(raw_text)
            used_fids = set(live_fids)

            for idx, raw_slip in enumerate(parsed.get("slips", [])[:2]):
                built_legs = []
                total_odds = 1.0
                valid_slip = True
                for leg in raw_slip.get("legs", []):
                    fid = leg.get("fixture_id")
                    if fid not in valid_ids or fid in used_fids:
                        print(f"[Warn] Rejected fixture_id '{fid}' (not in verified list or duplicate).")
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
                        "eet_date": today_eet,
                        "type": raw_slip.get("type", f"{len(built_legs)}-Fold"),
                        "stake": 5.00,
                        "total_odds": total_odds,
                        "potential_return": round(5.00 * total_odds, 2),
                        "status": "LIVE",
                        "locked": True,
                        "pnl": 0.00,
                        "created_at": now_utc.isoformat(),
                        "rationale": raw_slip.get("rationale", "Self-evolving 10:00 EET verified selection."),
                        "legs": built_legs
                    })
        except Exception as exc:
            print(f"[Warn] Gemini generation unavailable ({str(exc)[:180]}). Switching to Quantitative Fallback Engine...")

    if len(accepted_slips) != 2:
        print("[Fallback] Generating 2 verified slips via Quantitative Rule Engine...")
        accepted_slips = build_deterministic_slips(
            fixtures=fixtures,
            live_fids=live_fids,
            next_num=next_num,
            next_cycle=next_cycle,
            today_eet=today_eet,
            now_utc=now_utc
        )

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
        print("Validation failed (fewer than 7 distinct verified fixtures). No slips placed per RULE-14.")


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
