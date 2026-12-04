#!/usr/bin/env python3
"""Daily digest email for Dale.

Runs once daily (22:00 UTC = 6am AWST). Compiles:
  1. Waiting on you: open tickets Benedict has to act on, oldest first
  2. Outcome verdicts: tickets graded 28 days on against the metric they named
  3. Linear activity (last 24h): completed, created, in-progress tickets
  4. Traffic dashboard: Plausible + GSC via traffic_report.py
  5. Session summaries: aggregated token/cost from all session logs today
  6. Focus tracker: current reflection level

Also writes data/business-snapshot.json, the "what is true now" state the
/admin page renders. The email is a flow report; the snapshot is the stock.

Usage: python3 daily-digest.py [--dry-run]
"""

import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPT_DIR)
import access_log  # noqa: E402  (needs SCRIPT_DIR on the path first)

CONFIG_PATH = os.path.join(SCRIPT_DIR, "config.json")
SECRETS_DIR = "/opt/dale/secrets"
LOG_DIR = os.path.join(SCRIPT_DIR, "logs")

GRAPHQL_URL = "https://api.linear.app/graphql"


def log(msg):
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    line = f"{ts} daily-digest: {msg}\n"
    os.makedirs(LOG_DIR, exist_ok=True)
    with open(os.path.join(LOG_DIR, "cron.log"), "a") as f:
        f.write(line)


def load_config():
    with open(CONFIG_PATH) as f:
        return json.load(f)


def get_linear_token():
    env_path = os.path.join(SECRETS_DIR, "linear.env")
    with open(env_path) as f:
        for line in f:
            line = line.strip()
            if line.startswith("LINEAR_API_TOKEN="):
                return line.split("=", 1)[1]
    raise ValueError("LINEAR_API_TOKEN not found")


def graphql(query, variables=None):
    """Make a GraphQL request to Linear API."""
    import urllib.request
    import urllib.error

    token = get_linear_token()
    body = json.dumps({"query": query, "variables": variables or {}}).encode("utf-8")

    req = urllib.request.Request(GRAPHQL_URL, data=body, method="POST", headers={
        "Authorization": token,
        "Content-Type": "application/json",
        "User-Agent": "dale-daily-digest/1.0",
    })

    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            result = json.loads(resp.read().decode())
            if "errors" in result:
                log(f"GraphQL errors: {result['errors']}")
                return None
            return result.get("data")
    except Exception as e:
        log(f"Linear API error: {e}")
        return None


def get_team_id(team_name):
    data = graphql("""
        query($name: String!) {
            teams(filter: { name: { eq: $name } }) {
                nodes { id }
            }
        }
    """, {"name": team_name})
    if not data or not data["teams"]["nodes"]:
        return None
    return data["teams"]["nodes"][0]["id"]


def update_engagement_stamp(team_id, since_iso, data_dir):
    """Stamp {data}/benedict-engagement.json if a human (any non-Dale actor)
    touched Linear in the window: issue history events or comments.

    The engagement gate (check-weekly-update.py) reads this stamp; without
    it Dale strikes after GRACE_DAYS of silence from Benedict.
    """
    # Paginated. This used to take a single `first: 50` page, and a page is not
    # the window: if more than 50 issues were touched since `since_iso`, the
    # human activity could sit on issue 51 and be invisible. The consequence is
    # asymmetric and bad -- an unseen signal reads as "no sign of Benedict",
    # which is what makes Dale strike (DEC-226).
    nodes = []
    cursor = None
    for _ in range(40):
        data = graphql("""
            query($teamId: ID!, $since: DateTimeOrDuration!, $after: String) {
                issues(
                    filter: {
                        team: { id: { eq: $teamId } }
                        updatedAt: { gt: $since }
                    }
                    first: 50
                    after: $after
                ) {
                    nodes {
                        history(first: 25) {
                            nodes { createdAt actor { name } }
                        }
                        comments(first: 10) {
                            nodes { createdAt user { name } }
                        }
                    }
                    pageInfo { hasNextPage endCursor }
                }
            }
        """, {"teamId": team_id, "since": since_iso, "after": cursor})
        if not data or not data.get("issues"):
            break
        page = data["issues"]
        nodes.extend(page.get("nodes", []))
        info = page.get("pageInfo") or {}
        if not info.get("hasNextPage") or not info.get("endCursor"):
            break
        cursor = info["endCursor"]

    if not nodes:
        return False

    latest_human = None
    for issue in nodes:
        events = [(e.get("createdAt"), (e.get("actor") or {}).get("name"))
                  for e in issue.get("history", {}).get("nodes", [])]
        events += [(c.get("createdAt"), (c.get("user") or {}).get("name"))
                   for c in issue.get("comments", {}).get("nodes", [])]
        for created_at, name in events:
            if not created_at or created_at < since_iso:
                continue
            if not name or name.strip().lower() == "dale":
                continue
            if latest_human is None or created_at > latest_human:
                latest_human = created_at

    if not latest_human:
        return False

    path = os.path.join(data_dir, "benedict-engagement.json")
    try:
        with open(path, "w") as f:
            json.dump({
                "last_seen": latest_human[:10],
                "source": "linear",
                "stamped_at": datetime.now(timezone.utc).isoformat(),
            }, f, indent=2)
        log(f"Engagement stamp updated: human Linear activity at {latest_human}")
        return True
    except IOError as e:
        log(f"Warning: could not write engagement stamp: {e}")
        return False


def get_recent_activity(team_id, since_iso):
    """Fetch tickets completed/created in last 24h + currently in progress."""

    # Completed tickets: fetch all Done, filter by completedAt in Python
    completed_data = graphql("""
        query($teamId: ID!) {
            issues(
                filter: {
                    team: { id: { eq: $teamId } }
                    state: { type: { eq: "completed" } }
                }
                orderBy: updatedAt
                first: 50
            ) {
                nodes {
                    identifier title
                    completedAt
                    labels { nodes { name } }
                    comments(first: 3) {
                        nodes { body user { name } }
                    }
                }
            }
        }
    """, {"teamId": team_id})

    completed = []
    if completed_data and completed_data.get("issues"):
        for i in completed_data["issues"]["nodes"]:
            completed_at = i.get("completedAt", "")
            if completed_at and completed_at >= since_iso:
                summary = ""
                for c in i.get("comments", {}).get("nodes", []):
                    if c.get("user", {}).get("name", "").lower() == "dale":
                        summary = (c.get("body") or "")[:150]
                completed.append({
                    "id": i["identifier"],
                    "title": i["title"],
                    "summary": summary,
                })

    # Created tickets: fetch all Backlog, filter by createdAt in Python
    created_data = graphql("""
        query($teamId: ID!) {
            issues(
                filter: {
                    team: { id: { eq: $teamId } }
                    state: { type: { eq: "backlog" } }
                }
                orderBy: createdAt
                first: 50
            ) {
                nodes {
                    identifier title
                    description
                    createdAt
                    labels { nodes { name } }
                }
            }
        }
    """, {"teamId": team_id})

    created = []
    if created_data and created_data.get("issues"):
        for i in created_data["issues"]["nodes"]:
            created_at = i.get("createdAt", "")
            if created_at and created_at >= since_iso:
                desc = (i.get("description") or "")[:150]
                labels = [l["name"] for l in i.get("labels", {}).get("nodes", [])]
                created.append({
                    "id": i["identifier"],
                    "title": i["title"],
                    "description": desc,
                    "labels": labels,
                })

    # In Progress tickets
    in_progress_data = graphql("""
        query($teamId: ID!) {
            issues(
                filter: {
                    team: { id: { eq: $teamId } }
                    state: { type: { eq: "started" } }
                }
                first: 20
            ) {
                nodes {
                    identifier title
                    assignee { name }
                }
            }
        }
    """, {"teamId": team_id})

    in_progress = []
    if in_progress_data and in_progress_data.get("issues"):
        for i in in_progress_data["issues"]["nodes"]:
            assignee = (i.get("assignee") or {}).get("name", "")
            in_progress.append({
                "id": i["identifier"],
                "title": i["title"],
                "assignee": assignee,
            })

    return completed, created, in_progress


# A ticket waits on Benedict when it is assigned to him, or when its Cost line
# puts him in an action position. Both halves are needed: DAL-177 sat in Todo
# for 101 days assigned to him with nothing surfacing it, and plenty of
# unassigned tickets still end "Dale drafts, Benedict sends".
BENEDICT_ACTION_RE = re.compile(
    r"Benedict\s*(?:must|:|'s\b|only\b|"
    r"sends?|submits?|approves?|implements?|verifies|picks?|does|reviews?|"
    r"answers?|pastes?|opens?|confirms?|signs?)"
    r"|Blocked on (?:you|Benedict)",
    re.IGNORECASE,
)


def get_waiting_on_benedict(team_id):
    """Open tickets that cannot move without Benedict, oldest first.

    Age is measured from creation, which is the number that matters: the
    complaint this answers is not "what is assigned to me" (Linear shows that)
    but "how long has it been sitting there", which nothing showed.
    """
    nodes = []
    cursor = None
    for _ in range(20):
        data = graphql("""
            query($teamId: ID!, $after: String) {
                issues(
                    filter: {
                        team: { id: { eq: $teamId } }
                        state: { type: { in: ["backlog", "unstarted", "started"] } }
                    }
                    first: 50
                    after: $after
                ) {
                    nodes {
                        identifier title description createdAt
                        state { name }
                        assignee { name }
                    }
                    pageInfo { hasNextPage endCursor }
                }
            }
        """, {"teamId": team_id, "after": cursor})
        if not data or not data.get("issues"):
            break
        page = data["issues"]
        nodes.extend(page.get("nodes", []))
        info = page.get("pageInfo") or {}
        if not info.get("hasNextPage") or not info.get("endCursor"):
            break
        cursor = info["endCursor"]

    today = datetime.now(timezone.utc).date()
    waiting = []
    for n in nodes:
        assignee = (n.get("assignee") or {}).get("name") or ""
        description = n.get("description") or ""
        assigned = "benedict" in assignee.lower()
        asked = bool(BENEDICT_ACTION_RE.search(description))
        if not (assigned or asked):
            continue
        try:
            created = datetime.strptime(
                n["createdAt"][:10], "%Y-%m-%d").date()
            days = (today - created).days
        except (KeyError, ValueError):
            days = None
        waiting.append({
            "id": n["identifier"],
            "title": n["title"],
            "state": (n.get("state") or {}).get("name", ""),
            "days": days,
            "assigned": assigned,
            "source": "linear",
        })

    return sort_by_age(waiting)


def sort_by_age(rows):
    """Oldest first, undated last."""
    return sorted(rows, key=lambda w: (w["days"] is None, -(w["days"] or 0)))


# Action notes in the register are prose, not titles, and run long. Trim for the
# list; the full text stays on the nursery section of /admin.
NURSERY_ACTION_MAXLEN = 90


def get_nursery_actions(data_dir, today=None):
    """Open nursery-register actions that are Benedict's move.

    "What is blocked on me" is one question, not two. The oldest answer to it is
    not in Linear at all: Fruit Tree Lane has owed a reply since 2026-03-28,
    older than any ticket on the board.

    Deliberately a direct field read rather than a call into
    `admin_view.build_nursery_model`. That function does CRM sorting and status
    aggregation this does not need, and the two modules deploy to different
    trees (/opt/dale/autonomous/ vs /opt/dale/scrapers/). `open_action` is a
    plain field, so nothing is being forked.

    Dale-owned actions are excluded: they are Dale's work, not Benedict's.
    """
    today = today or datetime.now(timezone.utc).date()
    path = os.path.join(data_dir, "nursery-contacts.json")
    try:
        with open(path) as f:
            register = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError) as e:
        log(f"Warning: nursery register unreadable, no nursery actions: {e}")
        return []

    rows = []
    for n in register.get("nurseries") or []:
        action = n.get("open_action") or {}
        what = (action.get("what") or "").strip()
        if not what:
            continue
        if (action.get("owner") or "").strip().lower() != "benedict":
            continue

        days = None
        since = str(action.get("since") or "")[:10]
        if since:
            try:
                days = (today - datetime.strptime(since, "%Y-%m-%d").date()).days
            except ValueError:
                days = None

        if len(what) > NURSERY_ACTION_MAXLEN:
            what = what[:NURSERY_ACTION_MAXLEN].rstrip() + "..."

        rows.append({
            "id": n.get("name") or n.get("key", ""),
            "title": what,
            "state": n.get("status", ""),
            "days": days,
            "assigned": True,
            "source": "nursery",
        })

    return sort_by_age(rows)


# The site rebuilds nightly at about 00:35 UTC and this digest runs at 22:00
# UTC, so a healthy index.html is roughly 21 hours old when it is read here and
# one missed night makes it roughly 45. 30 separates those cleanly.
STALE_PUBLISH_HOURS = 30
DASHBOARD_DIR = "/opt/dale/dashboard"

# The one published artefact we invite other people to reuse (DAL-254): CC BY 4.0,
# raw JSON beside the page, cited by whoever picks it up. Its builder is wired
# non-fatal into run-all-scrapers.sh, which is correct (one dead builder must not
# take the site down) and has a consequence: a failed build leaves the previous
# file in place, still being served, still being cited.
#
# 2 days rather than 1 because one missed night is real and survivable, and an
# alarm set at the noise floor is one nobody reads (DEC-323).
DATASET_SLUG = "shipping-reachability.json"
DATASET_STALE_DAYS = 2


IMAGE_CHECK_STALE_DAYS = 8


def get_image_advisory_status(data_dir, now=None):
    """(critical, problems) from the weekly Docker image security check.

    image_advisories.py emails when it finds something, but a weekly cron that
    stops running sends nothing, which reads exactly like a clean week. So the
    digest checks that it ran recently, and repeats an affected advisory daily
    until the image is updated (Plausible sat on a published RCE fix for four
    and a half months before it was mined on, 2026-09-25)."""
    now = now or datetime.now(timezone.utc)
    path = os.path.join(data_dir, "image-advisories.json")
    try:
        with open(path) as f:
            status = json.load(f)
        checked = datetime.fromisoformat(status["checked_at"])
    except (OSError, ValueError, KeyError) as e:
        return [], [f"Docker image security check has no readable result ({e})."]
    critical, problems = [], []
    age = (now - checked).days
    if age > IMAGE_CHECK_STALE_DAYS:
        problems.append(f"Docker image security check last ran {age} days ago.")
    for f in status.get("findings", []):
        if f.get("severity") == "affected":
            critical.append(f"SECURITY: {f.get('container')}: {f.get('detail')}")
        elif f.get("severity") == "error":
            problems.append(f"Docker image check, {f.get('container')}: {f.get('detail')}")
    return critical, problems


def get_dataset_freshness(dashboard_dir=DASHBOARD_DIR, today=None):
    """Is the published shipping-reachability dataset as fresh as it claims?

    Two independent lags, because they fail for different reasons and only one
    of them is visible from the file's own `generated` date:

      build lag  = today - generated. The builder did not run.
      data lag   = generated - window.last_day. The builder ran fine over stale
                   inputs, so `generated` advances every night while the stock
                   behind it is frozen. This is the worse of the two: the page
                   reads as rebuilt today and is not.

    Returns {"problems": [...], "generated": str|None}. Report only. `generated`
    is returned even when healthy so the digest can print the date it checked:
    a check that only ever speaks when something is broken is a check you cannot
    tell is still running (DEC-339).
    """
    path = os.path.join(dashboard_dir, DATASET_SLUG)
    try:
        with open(path) as f:
            data = json.load(f)
    except (FileNotFoundError, OSError, json.JSONDecodeError) as e:
        return {"problems": [
            f"Published dataset {DATASET_SLUG} unreadable: {e}. "
            "The page invites reuse under CC BY and cannot be checked."], "generated": None}

    try:
        generated = datetime.strptime(data["generated"], "%Y-%m-%d").date()
        last_day = datetime.strptime(data["window"]["last_day"], "%Y-%m-%d").date()
    except (KeyError, TypeError, ValueError) as e:
        return {"problems": [
            f"Published dataset {DATASET_SLUG} has no readable dates: {e}."], "generated": None}

    today = today or datetime.now(timezone.utc).date()
    problems = []

    build_lag = (today - generated).days
    if build_lag > DATASET_STALE_DAYS:
        problems.append(
            f"Shipping-reachability dataset last built {data['generated']} "
            f"({build_lag} days ago). The nightly builder has stopped and the "
            "published CC BY page is serving old numbers.")

    data_lag = (generated - last_day).days
    if data_lag > DATASET_STALE_DAYS:
        problems.append(
            f"Shipping-reachability dataset was built {data['generated']} but "
            f"its newest nursery data is {data['window']['last_day']} "
            f"({data_lag} days earlier). The build is running over frozen inputs.")

    return {"problems": problems, "generated": data["generated"]}


CURATION_FAILURE_NIGHTS = 2
CURATION_STALE_DAYS = 2


def get_curation_promotion_status(data_dir, now=None):
    """Problems from the nightly variety-fold promotion (promote-curation.sh).

    Benedict's folds on /admin/varieties/review only queue; promote_curation.py
    applies them at 23:30 UTC and reverts if the suite fails. From 2026-08-20
    it failed every night (the goldens read the live curation file) and 138
    folds sat unapplied for 53 nights, because the only alarm was rows staying
    "Queued for tonight" on a page nobody had reason to revisit.

    One failed night is tolerated: the queue retries, and a fold queued during
    a transient red suite should not page anyone. Two in a row is a stuck queue.
    """
    now = now or datetime.now(timezone.utc)
    path = os.path.join(data_dir, "promote-curation.json")
    try:
        with open(path) as f:
            status = json.load(f)
        ran = datetime.fromisoformat(status["ran_at"].replace("Z", "+00:00"))
    except (OSError, ValueError, KeyError) as e:
        return [f"Variety fold promotion has no readable result ({e})."]
    problems = []
    age = (now - ran).days
    if age > CURATION_STALE_DAYS:
        problems.append(f"Variety fold promotion last ran {age} days ago.")
    fails = status.get("consecutive_failures") or 0
    if fails >= CURATION_FAILURE_NIGHTS:
        since = (status.get("failing_since") or "")[:10]
        queued = status.get("queued")
        problems.append(
            f"Variety folds failed to apply {fails} nights running (since {since}); "
            f"{queued if queued is not None else 'unknown number of'} still queued. "
            "See /opt/dale/autonomous/logs/promote-curation.log.")
    return problems


def get_pipeline_health(data_dir, dashboard_dir=DASHBOARD_DIR, now=None):
    """Is the treestock publishing pipeline actually alive?

    On 12 and 13 August 2026 it was not. Heritage Fruit Trees began serving 503s,
    the nightly run aborted on that scraper, and the site sat two days stale
    while this digest reported traffic, tickets and subscribers as though
    nothing had happened. The failure was detected correctly on both nights and
    written to data/scraper-health/. It simply never reached the one report
    Benedict reads (DEC-293).

    Two independent questions, because the failures worth catching answer them
    differently: did tonight's scrape work (health records), and did anything
    get published (index.html mtime). A run can fail every scraper and still
    publish yesterday's pages, and it can scrape perfectly and publish nothing,
    which is precisely what happened here.

    Reads the JSONL directly instead of importing stocklib.scrape_health,
    because this module deploys to /opt/dale/autonomous and stocklib ships to
    /opt/dale/scrapers, so the import would not resolve at runtime (same
    reasoning as get_nursery_actions). It summarises only. Grading streaks and
    403/429 stays in detect_scrape_anomalies.py rather than being forked here.

    Two severities, because they need different volumes. A site that is not
    publishing is the business being off the air and belongs in the subject
    line. Individual nurseries failing is worth showing but not worth shouting:
    Heritage could be 503 for weeks, and a subject that cries every morning for
    a fortnight is one Benedict correctly learns to ignore, which is how this
    class of bug comes back. detect_scrape_anomalies.py already emails
    per-nursery failures separately.
    """
    now = now or datetime.now(timezone.utc)
    today = now.strftime("%Y-%m-%d")
    health = {
        "ok": True,
        "problems": [],
        "critical": [],
        "headline": None,
        "nurseries_ok": 0,
        "nurseries_failed": [],
        "published_age_hours": None,
        "published_at": None,
    }

    path = os.path.join(data_dir, "scraper-health", f"{today}.jsonl")
    records = []
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except (FileNotFoundError, OSError) as e:
        log(f"Warning: scrape-health unreadable ({e}); reporting as no scrape")

    if not records:
        health["critical"].append(
            f"No scrape recorded for {today}. The nightly run did not reach any nursery.")
        health["headline"] = "treestock scrape did not run"
    else:
        # Re-runs append, so the last record for a nursery is the live one.
        latest = {r["nursery"]: r for r in records if r.get("nursery")}
        failed = sorted(n for n, r in latest.items() if not r.get("ok"))
        health["nurseries_ok"] = len(latest) - len(failed)
        health["nurseries_failed"] = failed
        if failed:
            health["problems"].append(
                f"{len(failed)} of {len(latest)} nurseries failed to scrape: "
                + ", ".join(failed))

    index_path = os.path.join(dashboard_dir, "index.html")
    try:
        mtime = datetime.fromtimestamp(os.path.getmtime(index_path), timezone.utc)
        age_h = (now - mtime).total_seconds() / 3600.0
        health["published_age_hours"] = round(age_h, 1)
        health["published_at"] = mtime.strftime("%Y-%m-%d %H:%M UTC")
        if age_h > STALE_PUBLISH_HOURS:
            health["critical"].append(
                f"Site last published {age_h:.0f}h ago ({health['published_at']}). "
                "Nothing has gone live since.")
            health["headline"] = "treestock not publishing"
    except OSError as e:
        health["critical"].append(f"Published site unreadable at {index_path}: {e}")
        health["headline"] = "treestock not publishing"

    # A problem, not critical. index.html can be publishing perfectly while this
    # one non-fatal builder is dead, so the check above cannot see it, and a
    # dataset going stale is not the business being off the air.
    dataset = get_dataset_freshness(dashboard_dir, now.date())
    health["dataset_generated"] = dataset["generated"]
    health["problems"].extend(dataset["problems"])

    # Not treestock's pipeline, but this block is the one report Benedict reads.
    sec_critical, sec_problems = get_image_advisory_status(data_dir, now)
    health["critical"].extend(sec_critical)
    health["problems"].extend(sec_problems)
    if sec_critical and not health["headline"]:
        health["headline"] = "security advisory affects a running service"

    # Not critical: a stuck fold queue leaves duplicate variety pages up, it does
    # not take the site down.
    health["problems"].extend(get_curation_promotion_status(data_dir, now))

    # Critical items are problems too; they just also escape into the subject.
    health["problems"] = health["critical"] + health["problems"]
    health["ok"] = not health["problems"]
    return health


def _pipeline_html(health):
    """Loud when broken, one quiet line when not. This section exists because
    a silent digest is what let two dead nights pass unnoticed."""
    if health["ok"]:
        age = health["published_age_hours"]
        age_txt = f", published {age:.0f}h ago" if age is not None else ""
        gen = health.get("dataset_generated")
        gen_txt = f", dataset built {gen}" if gen else ""
        return ("<h3>Pipeline</h3>"
                f"<p style='color:#2e7d32'>treestock healthy: "
                f"{health['nurseries_ok']} nurseries scraped{age_txt}{gen_txt}.</p>")

    items = "".join(f"<li>{p}</li>" for p in health["problems"])
    return (
        "<h3 style='color:#c62828'>Pipeline BROKEN</h3>"
        "<div style='border-left:4px solid #c62828;padding:8px 12px;background:#fff5f5'>"
        f"<ul style='margin:0'>{items}</ul></div>"
    )


def _pipeline_text(health):
    lines = ["== Pipeline =="]
    if health["ok"]:
        age = health["published_age_hours"]
        age_txt = f", published {age:.0f}h ago" if age is not None else ""
        gen = health.get("dataset_generated")
        gen_txt = f", dataset built {gen}" if gen else ""
        lines.append(
            f"  treestock healthy: {health['nurseries_ok']} nurseries scraped{age_txt}{gen_txt}.")
    else:
        lines.append("  BROKEN:")
        for p in health["problems"]:
            lines.append(f"    (!) {p}")
    return lines


def run_outcome_loop(dry_run=False):
    """Stamp baselines for yesterday's completions, then settle anything due.

    Each step is isolated: a PostHog outage that breaks `record` must not stop
    `verdict` from settling a treestock ticket, and neither can stop the email.
    """
    import subprocess

    script = os.path.join(SCRIPT_DIR, "ticket_outcomes.py")
    for step in ("record", "verdict"):
        cmd = ["python3", script, step]
        if dry_run:
            cmd.append("--dry-run")
        try:
            proc = subprocess.run(cmd, timeout=300, capture_output=True, text=True)
            if proc.returncode == 0:
                log(f"outcomes {step}: {(proc.stdout or '').strip()[:200]}")
            else:
                log(f"outcomes {step} failed ({proc.returncode}): "
                    f"{(proc.stderr or '').strip()[:200]}")
        except Exception as e:  # noqa: BLE001
            log(f"outcomes {step} raised: {e}")


def load_outcomes():
    """Verdicts settled since yesterday, plus what is still pending.

    Returns (recent, summary). Never raises: the outcome loop is a reporting
    nicety and must not be able to take the digest down with it.
    """
    try:
        sys.path.insert(0, SCRIPT_DIR)
        import ticket_outcomes
        store = ticket_outcomes.load_store()
        return (ticket_outcomes.recent_verdicts(store, days=1),
                ticket_outcomes.pending_summary(store))
    except Exception as e:  # noqa: BLE001
        log(f"Warning: could not load ticket outcomes: {e}")
        return [], {"awaiting": 0, "ungraded": 0, "next_due": None}


def aggregate_sessions(since):
    """Read all session-*.json files modified since the cutoff."""
    logs_dir = Path(LOG_DIR)
    sessions = []
    total_tokens_in = 0
    total_tokens_out = 0
    total_cost = 0.0
    total_turns = 0
    total_duration_s = 0

    for f in sorted(logs_dir.glob("session-*.json")):
        try:
            mtime = datetime.fromtimestamp(f.stat().st_mtime, tz=timezone.utc)
            if mtime < since:
                continue
            with open(f) as fh:
                data = json.load(fh)
            usage = data.get("usage", {})
            tokens_in = usage.get("input_tokens", 0) + usage.get("cache_read_input_tokens", 0)
            tokens_out = usage.get("output_tokens", 0)
            cost = data.get("total_cost_usd", 0) or 0
            turns = data.get("num_turns", 0)
            duration = (data.get("duration_ms", 0) or 0) / 1000

            total_tokens_in += tokens_in
            total_tokens_out += tokens_out
            total_cost += cost
            total_turns += turns
            total_duration_s += duration
            sessions.append(f.name)
        except (json.JSONDecodeError, OSError):
            continue

    return {
        "count": len(sessions),
        "files": sessions,
        "tokens_in": total_tokens_in,
        "tokens_out": total_tokens_out,
        "cost_usd": round(total_cost, 2),
        "turns": total_turns,
        "duration_min": round(total_duration_s / 60, 1),
    }


def get_subscriber_stats():
    """Read subscriber data and return stats for the digest."""
    import sqlite3

    subs_path = "/opt/dale/data/subscribers.json"
    watches_db = "/opt/dale/data/variety_watches.db"

    stats = {
        "total_subscribers": 0,
        "variety_watch_count": 0,
        "variety_watch_emails": 0,
        "variety_watches": {},
    }

    # Read subscribers.json
    try:
        with open(subs_path) as f:
            subs = json.load(f)
        stats["total_subscribers"] = len(subs)
    except (FileNotFoundError, json.JSONDecodeError):
        pass

    # Read variety_watches.db
    try:
        con = sqlite3.connect(watches_db)
        rows = con.execute(
            "SELECT variety_title, COUNT(*) as cnt FROM watches GROUP BY variety_slug ORDER BY cnt DESC"
        ).fetchall()
        emails = con.execute("SELECT COUNT(DISTINCT email) FROM watches").fetchone()[0]
        con.close()
        stats["variety_watch_count"] = sum(r[1] for r in rows)
        stats["variety_watch_emails"] = emails
        stats["variety_watches"] = {r[0]: r[1] for r in rows}
    except Exception:
        pass

    return stats


def load_focus_summary(repo_dir):
    """Read focus tracker and compute a one-line summary."""
    tracker_path = os.path.join(repo_dir, "state", "focus-tracker.json")
    try:
        with open(tracker_path) as f:
            tracker = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return "Focus tracker not available."

    session_log = tracker.get("session_log", [])
    if not session_log:
        return "No session data in focus tracker yet."

    # Count categories in recent sessions
    recent = session_log[-5:]
    cat_counts = {}
    for entry in recent:
        for cat in entry.get("categories_worked", []):
            cat_counts[cat] = cat_counts.get(cat, 0) + 1

    if not cat_counts:
        return "No category data recorded."

    top = sorted(cat_counts.items(), key=lambda x: -x[1])
    top_str = ", ".join(f"{c} ({n}x)" for c, n in top[:3])
    return f"Top focus areas (last {len(recent)} sessions): {top_str}"


STALE_DAYS = 30  # past this, a ticket waiting on Benedict is called out in red


def _age_label(days):
    if days is None:
        return ""
    return f"{days}d"


def _waiting_html(waiting):
    """Tickets that cannot move without Benedict, oldest first."""
    parts = ["<h3>Waiting on you</h3>"]
    if not waiting:
        parts.append("<p style='color: #888;'>Nothing is blocked on you.</p>")
        return "\n".join(parts)

    stale = sum(1 for w in waiting if (w["days"] or 0) >= STALE_DAYS)
    parts.append(
        f"<p style='font-size:0.9em;color:#555'>{len(waiting)} ticket(s), "
        f"{stale} over {STALE_DAYS} days old.</p>"
    )
    parts.append("<ul>")
    for w in waiting:
        days = w["days"] or 0
        colour = "#b91c1c" if days >= STALE_DAYS else "#6b7280"
        weight = "700" if days >= STALE_DAYS else "400"
        tag = ""
        if w.get("source") == "nursery":
            tag = " <span style='color:#9ca3af;font-size:0.85em'>[nursery]</span>"
        parts.append(
            f"<li><span style='color:{colour};font-weight:{weight}'>"
            f"{_age_label(w['days'])}</span> &mdash; <strong>{w['id']}</strong>: "
            f"{w['title']} <span style='color:#9ca3af'>[{w['state']}]</span>{tag}</li>"
        )
    parts.append("</ul>")
    return "\n".join(parts)


def _outcomes_html(recent, summary):
    """Verdicts on tickets that named a metric, 28 days after they shipped."""
    parts = ["<h3>Outcome verdicts</h3>"]
    if recent:
        parts.append("<ul>")
        for r in recent:
            v = r["verdict"]
            base = r["baseline"]
            label = {
                "moved": ("moved", "#047857"),
                "declined": ("went the wrong way", "#b91c1c"),
                "flat": ("did not move", "#92400e"),
                "too-small": ("too small to call", "#6b7280"),
            }.get(v["call"], (v["call"], "#6b7280"))
            pct = f" ({v['pct']:+.1f}%)" if v.get("pct") is not None else ""
            parts.append(
                f"<li><strong>{r['ticket']}</strong>: <code>{r['metric']}</code> "
                f"{base['value']} &rarr; {v['value']} {base['unit']}{pct} &mdash; "
                f"<span style='color:{label[1]};font-weight:600'>{label[0]}</span></li>"
            )
        parts.append("</ul>")
    else:
        parts.append("<p style='color: #888;'>No verdicts came due today.</p>")

    bits = [f"{summary['awaiting']} awaiting a verdict"]
    if summary.get("next_due"):
        bits.append(f"next due {summary['next_due']}")
    if summary.get("ungraded"):
        bits.append(f"{summary['ungraded']} shipped without a readable metric")
    parts.append(
        f"<p style='font-size:0.85em;color:#6b7280'>{' · '.join(bits)}</p>"
    )
    return "\n".join(parts)


def write_business_snapshot(data_dir, *, waiting, outcomes, completed, created,
                            in_progress, subscriber_stats, session_stats):
    """Write the state of the business to disk for the /admin view.

    The digest answers "what happened yesterday". This answers "what is true
    now", which is the question 30 daily emails cannot be reconstructed into.
    Written by the digest rather than by /admin so there is exactly one place
    the numbers come from, and the email and the page can never disagree.

    Never raises: /admin degrades to "no snapshot yet", the email still sends.
    """
    recent_verdicts, verdict_summary = outcomes
    snapshot = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "waiting_on_benedict": waiting,
        "verdicts_recent": recent_verdicts,
        "verdicts_summary": verdict_summary,
        "tickets": {
            "completed_24h": len(completed),
            "created_24h": len(created),
            "in_progress": len(in_progress),
        },
        "subscribers": {
            "total": subscriber_stats.get("total_subscribers", 0),
            "variety_watches": subscriber_stats.get("variety_watch_count", 0),
            "variety_watch_emails": subscriber_stats.get("variety_watch_emails", 0),
        },
        "sessions_24h": {
            "count": session_stats.get("count", 0),
            "cost_usd": session_stats.get("cost_usd", 0),
            "duration_min": session_stats.get("duration_min", 0),
        },
    }

    # Fold in the traffic numbers the traffic report already computed, so the
    # page reads one file.
    try:
        with open(os.path.join(data_dir, "traffic_report.json")) as f:
            traffic = json.load(f)
        snapshot["traffic"] = {
            "generated_at": traffic.get("generated_at"),
            "sites": [
                {
                    "site": s.get("site"),
                    "month_visitors": (s.get("month") or {}).get("visitors"),
                    "month_change": s.get("month_change"),
                    "week_visitors": (s.get("week") or {}).get("visitors"),
                    "week_change": s.get("week_change"),
                }
                for s in traffic.get("plausible", [])
            ],
        }
    except (FileNotFoundError, json.JSONDecodeError, OSError) as e:
        log(f"Warning: traffic numbers missing from snapshot: {e}")

    try:
        os.makedirs(data_dir, exist_ok=True)
        path = os.path.join(data_dir, "business-snapshot.json")
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(snapshot, f, indent=2)
        os.replace(tmp, path)
        log(f"Business snapshot written to {path}")
    except OSError as e:
        log(f"Warning: could not write business snapshot: {e}")


# Mirrors the path convention in tools/scrapers/digest_archive.py, which reads
# these files back for /admin/digest. Deliberately not an import: that module
# lives in the other deploy tree (/opt/dale/scrapers), and the digest email must
# not be able to fail on a cross-tree import. tests/test_digest_archive.py
# asserts the two halves still agree on the path.
DIGESTS_DIRNAME = "digests"


def write_digest_archive(data_dir, today, html):
    """Save the digest body so /admin/digest can serve it later.

    The email is the notification; this is the record. Stored as the raw
    fragment build_digest_html returns, so the admin chrome can change without
    rewriting history.

    Never raises: a full disk must not stop the digest going out.
    """
    try:
        archive_dir = os.path.join(data_dir, DIGESTS_DIRNAME)
        os.makedirs(archive_dir, exist_ok=True)
        path = os.path.join(archive_dir, f"{today}.html")
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(html)
        os.replace(tmp, path)
        log(f"Digest archived to {path}")
    except OSError as e:
        log(f"Warning: could not archive digest: {e}")


def build_digest_html(completed, created, in_progress, session_stats,
                      traffic_html, focus_summary, subscriber_stats, today,
                      resend_html="", waiting=None, outcomes=None,
                      pipeline=None, access=None):
    """Build the HTML email body."""
    parts = [f"<h2>Dale Daily Digest &mdash; {today}</h2>"]

    # A broken pipeline outranks everything, including Benedict's queue: if the
    # site is not publishing, no other number in this email is worth acting on.
    # When healthy it drops to one line below the queue so it costs no attention.
    if pipeline is not None and not pipeline["ok"]:
        parts.append(_pipeline_html(pipeline))

    # Benedict's queue and the outcome verdicts lead. Everything below them is
    # a record of what happened; these two are the only parts that ask anything
    # of the reader, and the digest is read on a phone.
    parts.append(_waiting_html(waiting or []))

    if pipeline is not None and pipeline["ok"]:
        parts.append(_pipeline_html(pipeline))
    if access:
        parts.append(access_log.render_html(access))
    if outcomes is not None:
        parts.append(_outcomes_html(*outcomes))

    # Traffic dashboard
    if traffic_html:
        parts.append(traffic_html)

    # Email delivery report (Sundays)
    if resend_html:
        parts.append(resend_html)

    # Completed
    parts.append("<h3>Completed (last 24h)</h3>")
    if completed:
        parts.append("<ul>")
        for t in completed:
            summary = f" &mdash; {t['summary']}" if t["summary"] else ""
            parts.append(f"<li><strong>{t['id']}</strong>: {t['title']}{summary}</li>")
        parts.append("</ul>")
    else:
        parts.append("<p style='color: #888;'>No tickets completed.</p>")

    # Proposed
    parts.append("<h3>Proposed (last 24h)</h3>")
    if created:
        parts.append("<ul>")
        for t in created:
            labels = f" [{', '.join(t['labels'])}]" if t["labels"] else ""
            desc = f" &mdash; {t['description']}" if t["description"] else ""
            parts.append(f"<li><strong>{t['id']}</strong>: {t['title']}{labels}{desc}</li>")
        parts.append("</ul>")
    else:
        parts.append("<p style='color: #888;'>No new tickets proposed.</p>")

    # In Progress
    if in_progress:
        parts.append("<h3>In Progress</h3>")
        parts.append("<ul>")
        for t in in_progress:
            assignee = f" (assigned: {t['assignee']})" if t["assignee"] else ""
            parts.append(f"<li><strong>{t['id']}</strong>: {t['title']}{assignee}</li>")
        parts.append("</ul>")

    # Session stats
    s = session_stats
    if s["count"] > 0:
        parts.append("<h3>Sessions</h3>")
        parts.append(
            f"<p>{s['count']} session(s) | {s['duration_min']} min total | "
            f"{s['tokens_in'] + s['tokens_out']:,} tokens | ${s['cost_usd']:.2f} USD</p>"
        )
    else:
        parts.append("<h3>Sessions</h3>")
        parts.append("<p style='color: #888;'>No sessions ran in the last 24 hours.</p>")

    # Focus tracker
    parts.append(f"<h3>Focus Tracker</h3>")
    parts.append(f"<p>{focus_summary}</p>")

    # Subscriber stats
    ss = subscriber_stats
    parts.append("<h3>Subscribers</h3>")
    parts.append(
        f"<p>{ss['total_subscribers']} subscribers | "
        f"{ss['variety_watch_count']} variety watches ({ss['variety_watch_emails']} users)</p>"
    )
    if ss["variety_watches"]:
        vw = ", ".join(f"{t} ({n})" for t, n in list(ss["variety_watches"].items())[:10])
        parts.append(f"<p style='font-size:0.9em;color:#555'>Varieties: {vw}</p>")

    parts.append(
        '<p style="color: #888; font-size: 12px;">Autonomous Dale &mdash; '
        '<a href="https://github.com/bjnoel/Dale">repo</a></p>'
    )

    return "\n".join(parts)


def build_digest_text(completed, created, in_progress, session_stats,
                      traffic_text, focus_summary, subscriber_stats, today,
                      resend_text="", waiting=None, outcomes=None,
                      pipeline=None, access=None):
    """Build the plaintext email body."""
    lines = [f"Dale Daily Digest -- {today}", ""]

    if pipeline is not None and not pipeline["ok"]:
        lines.extend(_pipeline_text(pipeline))
        lines.append("")

    lines.append("== Waiting on you ==")
    if waiting:
        stale = sum(1 for w in waiting if (w["days"] or 0) >= STALE_DAYS)
        lines.append(f"  {len(waiting)} ticket(s), {stale} over {STALE_DAYS} days old.")
        for w in waiting:
            flag = " (!)" if (w["days"] or 0) >= STALE_DAYS else ""
            tag = " [nursery]" if w.get("source") == "nursery" else ""
            lines.append(
                f"  {_age_label(w['days']):>5}{flag} {w['id']}: {w['title']} "
                f"[{w['state']}]{tag}")
    else:
        lines.append("  Nothing is blocked on you.")
    lines.append("")

    if pipeline is not None and pipeline["ok"]:
        lines.extend(_pipeline_text(pipeline))
        lines.append("")

    if access:
        access_lines = access_log.render_lines(access)
        if access_lines:
            lines.extend(access_lines)
            lines.append("")

    if outcomes is not None:
        recent, summary = outcomes
        lines.append("== Outcome verdicts ==")
        if recent:
            for r in recent:
                v, base = r["verdict"], r["baseline"]
                pct = f" ({v['pct']:+.1f}%)" if v.get("pct") is not None else ""
                lines.append(
                    f"  {r['ticket']}: {r['metric']} {base['value']} -> "
                    f"{v['value']} {base['unit']}{pct} -- {v['call']}")
        else:
            lines.append("  No verdicts came due today.")
        bits = [f"{summary['awaiting']} awaiting"]
        if summary.get("next_due"):
            bits.append(f"next due {summary['next_due']}")
        if summary.get("ungraded"):
            bits.append(f"{summary['ungraded']} with no readable metric")
        lines.append(f"  ({', '.join(bits)})")
        lines.append("")

    if traffic_text:
        lines.append(traffic_text)
        lines.append("")

    if resend_text:
        lines.append(resend_text)
        lines.append("")

    lines.append("== Completed (last 24h) ==")
    if completed:
        for t in completed:
            summary = f" -- {t['summary']}" if t["summary"] else ""
            lines.append(f"  {t['id']}: {t['title']}{summary}")
    else:
        lines.append("  No tickets completed.")
    lines.append("")

    lines.append("== Proposed (last 24h) ==")
    if created:
        for t in created:
            lines.append(f"  {t['id']}: {t['title']}")
    else:
        lines.append("  No new tickets proposed.")
    lines.append("")

    if in_progress:
        lines.append("== In Progress ==")
        for t in in_progress:
            lines.append(f"  {t['id']}: {t['title']}")
        lines.append("")

    s = session_stats
    lines.append("== Sessions ==")
    if s["count"] > 0:
        lines.append(
            f"  {s['count']} session(s) | {s['duration_min']} min | "
            f"{s['tokens_in'] + s['tokens_out']:,} tokens | ${s['cost_usd']:.2f}"
        )
    else:
        lines.append("  No sessions ran.")
    lines.append("")

    lines.append(f"Focus: {focus_summary}")
    lines.append("")

    ss = subscriber_stats
    lines.append("== Subscribers ==")
    lines.append(
        f"  {ss['total_subscribers']} subscribers | "
        f"{ss['variety_watch_count']} variety watches"
    )
    if ss["variety_watches"]:
        vw = ", ".join(f"{t} ({n})" for t, n in list(ss["variety_watches"].items())[:10])
        lines.append(f"  Varieties: {vw}")

    return "\n".join(lines)


def main():
    dry_run = "--dry-run" in sys.argv
    log("=== Starting daily digest ===")

    config = load_config()
    repo_dir = config.get("paths", {}).get("repo", "/opt/dale/repo")
    team_name = config.get("linear", {}).get("team", "Dale")
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    since = datetime.now(timezone.utc) - timedelta(hours=24)
    since_iso = since.isoformat()

    # 1. Linear activity
    team_id = get_team_id(team_name)
    waiting = []
    if team_id:
        completed, created, in_progress = get_recent_activity(team_id, since_iso)
        log(f"Linear: {len(completed)} completed, {len(created)} created, {len(in_progress)} in progress")
        try:
            update_engagement_stamp(
                team_id, since_iso,
                config.get("paths", {}).get("data", "/opt/dale/data"))
        except Exception as e:
            log(f"Warning: engagement stamp check failed: {e}")
        try:
            waiting = get_waiting_on_benedict(team_id)
            log(f"Waiting on Benedict: {len(waiting)} ticket(s)")
        except Exception as e:
            log(f"Warning: waiting-on-Benedict query failed: {e}")
    else:
        log("Warning: could not find Linear team")
        completed, created, in_progress = [], [], []

    # The nursery register holds open actions too, and the oldest thing blocked
    # on Benedict lives there rather than in Linear. Merge before anything
    # renders so the email and /admin show the same one list.
    nursery_actions = get_nursery_actions(
        config.get("paths", {}).get("data", "/opt/dale/data"))
    if nursery_actions:
        log(f"Waiting on Benedict: +{len(nursery_actions)} nursery action(s)")
    waiting = sort_by_age(waiting + nursery_actions)

    # 1b. Outcome loop. Run inline rather than as its own cron entry: the
    # baseline must be stamped before the digest reports it, and "before" is a
    # guarantee here and only a hope in a crontab. Failures are logged and
    # ignored; a broken metric reader must not stop the email.
    run_outcome_loop(dry_run=dry_run)
    outcomes = load_outcomes()

    # 2. Traffic report (generate fresh; GSC only on Sundays)
    traffic_html, traffic_text = "", ""
    is_sunday = datetime.now(timezone.utc).weekday() == 6
    try:
        import subprocess
        traffic_script = os.path.join(SCRIPT_DIR, "traffic_report.py")
        traffic_cmd = ["python3", traffic_script, "--output", "/opt/dale/data/traffic_report.json"]
        if not is_sunday:
            traffic_cmd.append("--skip-gsc")
        subprocess.run(traffic_cmd, timeout=120, capture_output=True)
        # Import the rendering function from notify.py
        sys.path.insert(0, SCRIPT_DIR)
        from notify import load_traffic_report
        traffic_html, traffic_text = load_traffic_report()
    except Exception as e:
        log(f"Warning: traffic report failed: {e}")

    # 2b. Resend email delivery report (Sundays only — generated by cron before this runs)
    resend_html, resend_text = "", ""
    if is_sunday:
        try:
            sys.path.insert(0, SCRIPT_DIR)
            from notify import load_resend_report
            resend_html, resend_text = load_resend_report()
            if resend_html:
                log("Resend report loaded for Sunday digest")
        except Exception as e:
            log(f"Warning: resend report load failed: {e}")

    # 3. Session summaries
    session_stats = aggregate_sessions(since)
    log(f"Sessions: {session_stats['count']} in last 24h, ${session_stats['cost_usd']:.2f}")

    # 4. Focus tracker
    focus_summary = load_focus_summary(repo_dir)

    # 4a. A security warning is repeated daily from a weekly result, so confirm it
    # still holds first. On any failure the saved warning stands.
    if not dry_run:
        try:
            import image_advisories
            image_advisories.recheck_if_affected()
        except Exception as e:
            log(f"Warning: image advisory recheck failed: {e}")

    # 4b. Publishing pipeline. Wrapped because a broken health reader must not
    # stop the email: this section exists to make silence impossible, so it
    # cannot itself become a new way for the digest not to arrive.
    pipeline = None
    try:
        pipeline = get_pipeline_health(
            config.get("paths", {}).get("data", "/opt/dale/data"))
        if pipeline["ok"]:
            log(f"Pipeline healthy: {pipeline['nurseries_ok']} nurseries, "
                f"published {pipeline['published_age_hours']}h ago")
        else:
            log(f"Pipeline BROKEN: {'; '.join(pipeline['problems'])}")
    except Exception as e:
        log(f"Warning: pipeline health check failed: {e}")

    # 4c. Origin access log (DAL-294). Report only. Wrapped for the same reason
    # as the pipeline check: a summary of who fetched what must never be the
    # reason the email does not arrive.
    access = None
    try:
        access = access_log.collect()
        log(f"Access log: {access['total']} origin requests in 24h")
    except Exception as e:
        log(f"Warning: access log summary failed: {e}")

    # 5. Subscriber stats
    subscriber_stats = get_subscriber_stats()
    log(f"Subscribers: {subscriber_stats['total_subscribers']} total, "
        f"{subscriber_stats['variety_watch_count']} variety watches")

    # 6. Business snapshot for the always-on /admin view. Same numbers as the
    # email, written to disk so there is a surface to pull rather than 30 emails
    # to reconstruct from.
    if not dry_run:
        write_business_snapshot(
            config.get("paths", {}).get("data", "/opt/dale/data"),
            waiting=waiting, outcomes=outcomes, completed=completed,
            created=created, in_progress=in_progress,
            subscriber_stats=subscriber_stats, session_stats=session_stats,
        )

    # Build email
    html = build_digest_html(completed, created, in_progress, session_stats,
                             traffic_html, focus_summary, subscriber_stats, today,
                             resend_html=resend_html, waiting=waiting,
                             outcomes=outcomes, pipeline=pipeline, access=access)
    text = build_digest_text(completed, created, in_progress, session_stats,
                             traffic_text, focus_summary, subscriber_stats, today,
                             resend_text=resend_text, waiting=waiting,
                             outcomes=outcomes, pipeline=pipeline, access=access)

    if dry_run:
        print("=== HTML ===")
        print(html)
        print("\n=== TEXT ===")
        print(text)
        log("Dry run complete")
        return

    # Archive before sending: if Resend is down, the digest is still readable at
    # /admin/digest, which is the case the archive most needs to cover.
    write_digest_archive(
        config.get("paths", {}).get("data", "/opt/dale/data"), today, html
    )

    # Send via notify.py's send_email
    sys.path.insert(0, SCRIPT_DIR)
    from notify import send_email

    # A broken pipeline goes in the subject. The digest is triaged on a phone
    # from the notification, and the failure this reports is one where every
    # other line of the email reads normal.
    subject = f"Dale Daily Digest -- {today}"
    if pipeline is not None and pipeline.get("headline"):
        subject = f"(!) {pipeline['headline']} -- {subject}"
    success = send_email(subject, html, text)
    if success:
        log("Digest email sent")
    else:
        log("Failed to send digest email")

    log("=== Daily digest complete ===")


if __name__ == "__main__":
    main()
