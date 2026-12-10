#!/usr/bin/env python3
"""
Helper for autonomous Dale to update Linear tickets via Bash.

Usage:
  python3 linear_update.py status DAL-42 "In Progress"
  python3 linear_update.py status DAL-42 "Done"
  python3 linear_update.py comment DAL-42 "Finished implementing. See commit abc123."
  python3 linear_update.py assign DAL-42 benedict
  python3 linear_update.py assign DAL-42 none
  python3 linear_update.py create "Title" --description "<=100 words" --benedict-asked
  python3 linear_update.py expire-stale-backlog [--days 30] [--execute]

create and ask are OFF for autonomous Dale (DEC-363, 2026-12-10). See
creation_refusal() below.
"""

import json
import os
import re
import sys
import urllib.request
import urllib.error

SECRETS_DIR = "/opt/dale/secrets"
GRAPHQL_URL = "https://api.linear.app/graphql"
CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")

# A ticket description is a decision card, not a report. Benedict triages on a
# phone and only needs enough to answer yes/no/later; the evidence belongs in
# the research comment, one scroll below, where it costs nothing to skip.
#
# Measured 2026-08-03: the 48 open tickets held 14,112 words, about 64 minutes
# of reading just to triage the backlog. Tickets written before the Opus 5
# switch had a ~95-word median and were fine; after it the median was ~320.
# The session prompt asked for that ("include which thinking level, which
# metric, why you believe it will move"), so this is a prompt defect the model
# faithfully executed. Prompt text alone is not an enforcement mechanism, the
# same lesson as the duplicate guard below, so the cap lives in code.
MAX_DESCRIPTION_WORDS = 100
RESEARCH_COMMENT_HEADER = "## Research backing"

# Dale no longer opens tickets (DEC-363, Benedict, 2026-12-10). Ticket creation
# on his behalf was judged a failure: of 9 fortnightly GSC review tickets, 2 were
# ever worked; the generation sessions filled the backlog to its cap of 15 on
# 2026-09-17 and Dale then did no work for 12 weeks; and because every comment
# is posted with Benedict's API key, the 30-day expiry sweep read each proposal
# as "touched by a human" and never cleared one. Dale now works only tickets
# Benedict has put in Todo with the Dale label.
#
# create and ask are therefore refused unless BOTH hold:
#   * the caller passes --benedict-asked (an interactive session where Benedict
#     has asked for this ticket in his own words), and
#   * DALE_AUTONOMOUS is not set. dale-runner.sh exports it, so the hourly
#     sessions cannot open a ticket even by passing the flag.
# The same lesson as the backlog cap: a prompt instruction is not enforcement.
CREATE_FLAG = "--benedict-asked"


def creation_refusal(args, environ=None):
    """Return why this create/ask must be refused, or None if it may proceed."""
    environ = os.environ if environ is None else environ
    if environ.get("DALE_AUTONOMOUS"):
        return ("BLOCKED: autonomous Dale does not create tickets (DEC-363).\n"
                "Work only Todo tickets with the Dale label. If you are blocked on one,\n"
                "comment on it, assign it to Benedict, remove the Dale label and move it\n"
                "to Todo. Anything else worth recording goes in the decision log.")
    if CREATE_FLAG not in args:
        return (f"BLOCKED: ticket creation is off (DEC-363). Pass {CREATE_FLAG} only when\n"
                f"Benedict has asked for this ticket in this session.")
    return None


def _guard_creation(args):
    reason = creation_refusal(args)
    if reason:
        print(reason, file=sys.stderr)
        sys.exit(5)
    return [a for a in args if a != CREATE_FLAG]


def _blocklist_path():
    """Resolve state/ticket-blocklist.json via config.json's repo path.

    Falls back to <three-dirs-up>/state/ticket-blocklist.json so the module
    works both on the server (/opt/dale/autonomous/ + /opt/dale/repo/state/)
    and in the dev repo (tools/autonomous/ + state/).
    """
    try:
        with open(CONFIG_PATH) as f:
            repo = json.load(f).get("paths", {}).get("repo")
        if repo:
            candidate = os.path.join(repo, "state", "ticket-blocklist.json")
            if os.path.exists(candidate):
                return candidate
    except (FileNotFoundError, json.JSONDecodeError, KeyError):
        pass
    return os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        "state", "ticket-blocklist.json",
    )


def check_blocklist(title, description):
    """Return (pattern, reason) if title+description matches a blocked pattern, else None."""
    try:
        with open(_blocklist_path()) as f:
            blocklist = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return None
    haystack = f"{title}\n{description}".lower()
    for entry in blocklist.get("blocks", []):
        for pattern in entry.get("patterns", []):
            if pattern.lower() in haystack:
                return pattern, entry.get("reason", "(no reason given)")
    return None


def get_token():
    env_path = os.path.join(SECRETS_DIR, "linear.env")
    with open(env_path) as f:
        for line in f:
            line = line.strip()
            if line.startswith("LINEAR_API_TOKEN="):
                return line.split("=", 1)[1]
    raise ValueError("LINEAR_API_TOKEN not found in linear.env")


def graphql(query, variables=None):
    token = get_token()
    body = json.dumps({"query": query, "variables": variables or {}}).encode("utf-8")
    req = urllib.request.Request(GRAPHQL_URL, data=body, method="POST", headers={
        "Authorization": token,
        "Content-Type": "application/json",
        "User-Agent": "dale-autonomous/2.0",
    })
    with urllib.request.urlopen(req, timeout=30) as resp:
        result = json.loads(resp.read().decode())
        if "errors" in result:
            print(f"GraphQL errors: {result['errors']}", file=sys.stderr)
            sys.exit(1)
        return result.get("data")


def load_config():
    with open(CONFIG_PATH) as f:
        return json.load(f)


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


def get_issue_id(identifier):
    """Get internal issue ID from identifier like DAL-42."""
    # Parse team key and number from identifier (e.g. DAL-42)
    parts = identifier.rsplit("-", 1)
    if len(parts) != 2:
        print(f"Invalid identifier format: {identifier}", file=sys.stderr)
        sys.exit(1)
    team_key, number = parts[0], parts[1]

    data = graphql("""
        query($filter: IssueFilter!) {
            issues(filter: $filter, first: 1) {
                nodes { id identifier }
            }
        }
    """, {"filter": {"number": {"eq": int(number)}, "team": {"key": {"eq": team_key}}}})
    if not data or not data["issues"]["nodes"]:
        print(f"Issue {identifier} not found", file=sys.stderr)
        sys.exit(1)
    return data["issues"]["nodes"][0]["id"]


def get_state_id(team_id, state_name):
    """Get the state ID for a given state name on a team."""
    data = graphql("""
        query($teamId: ID!) {
            workflowStates(filter: { team: { id: { eq: $teamId } } }) {
                nodes { id name type }
            }
        }
    """, {"teamId": team_id})
    if not data:
        return None
    for state in data["workflowStates"]["nodes"]:
        if state["name"].lower() == state_name.lower():
            return state["id"]
    return None


def get_user_id(name_or_email):
    """Find a user by name or email."""
    data = graphql("""
        query { users { nodes { id name email } } }
    """)
    if not data:
        return None
    for user in data["users"]["nodes"]:
        if (name_or_email.lower() in (user["name"] or "").lower()
                or name_or_email.lower() in (user["email"] or "").lower()):
            return user["id"]
    return None


def get_label_ids(team_id, label_names):
    """Get label IDs by name."""
    data = graphql("""
        query {
            issueLabels { nodes { id name } }
        }
    """)
    if not data:
        return []
    ids = []
    name_map = {l["name"].lower(): l["id"] for l in data["issueLabels"]["nodes"]}
    for name in label_names:
        lid = name_map.get(name.strip().lower())
        if lid:
            ids.append(lid)
        else:
            print(f"Warning: label '{name}' not found", file=sys.stderr)
    return ids


def cmd_status(args):
    if len(args) < 2:
        print("Usage: linear_update.py status DAL-42 'In Progress'", file=sys.stderr)
        sys.exit(1)
    identifier, state_name = args[0], args[1]

    config = load_config()
    team_name = config.get("linear", {}).get("team", "Dale")
    team_id = get_team_id(team_name)
    issue_id = get_issue_id(identifier)
    state_id = get_state_id(team_id, state_name)

    if not state_id:
        print(f"State '{state_name}' not found", file=sys.stderr)
        sys.exit(1)

    data = graphql("""
        mutation($id: String!, $stateId: String!) {
            issueUpdate(id: $id, input: { stateId: $stateId }) {
                issue { identifier state { name } }
            }
        }
    """, {"id": issue_id, "stateId": state_id})

    issue = data["issueUpdate"]["issue"]
    print(f"{issue['identifier']} -> {issue['state']['name']}")


def _is_meaningful_comment(body):
    """Reject empty or placeholder comment bodies (e.g. "", "-", "Dale: -", "...").

    A 2026-04-27 autonomous session posted "Dale: -" comments to DAL-167,
    DAL-169, DAL-171. The cmd_comment path had no validation, so a body of
    "-" was prefixed and posted as if it were real content.
    """
    stripped = body.strip()
    if stripped.startswith("Dale:"):
        stripped = stripped[len("Dale:"):].strip()
    if not stripped:
        return False
    if not any(c.isalnum() for c in stripped):
        return False
    return True


def cmd_comment(args):
    if len(args) < 2:
        print("Usage: linear_update.py comment DAL-42 'Comment text'", file=sys.stderr)
        sys.exit(1)
    identifier, body = args[0], args[1]

    if not _is_meaningful_comment(body):
        print(
            f"Refusing to post empty/placeholder comment to {identifier}: {body!r}",
            file=sys.stderr,
        )
        sys.exit(2)

    issue_id = get_issue_id(identifier)

    # Always prefix Dale's comments so they're distinguishable from Benedict's
    if not body.startswith("Dale:"):
        body = f"Dale: {body}"

    data = graphql("""
        mutation($issueId: String!, $body: String!) {
            commentCreate(input: { issueId: $issueId, body: $body }) {
                comment { id }
            }
        }
    """, {"issueId": issue_id, "body": body})
    print(f"Comment added to {identifier}")


def cmd_assign(args):
    if len(args) < 2:
        print("Usage: linear_update.py assign DAL-42 benedict|none", file=sys.stderr)
        sys.exit(1)
    identifier, assignee = args[0], args[1]
    issue_id = get_issue_id(identifier)

    if assignee.lower() == "none":
        graphql("""
            mutation($id: String!) {
                issueUpdate(id: $id, input: { assigneeId: null }) {
                    issue { identifier }
                }
            }
        """, {"id": issue_id})
        print(f"{identifier} -> unassigned")
    else:
        user_id = get_user_id(assignee)
        if not user_id:
            print(f"User '{assignee}' not found", file=sys.stderr)
            sys.exit(1)
        graphql("""
            mutation($id: String!, $userId: String!) {
                issueUpdate(id: $id, input: { assigneeId: $userId }) {
                    issue { identifier assignee { name } }
                }
            }
        """, {"id": issue_id, "userId": user_id})
        print(f"{identifier} -> assigned to {assignee}")


# Words that carry no distinguishing signal in a Dale ticket title. Site names
# stay in deliberately: "treestock" vs "treesmith" is a real distinction.
TITLE_STOPWORDS = frozenset("""
a an and the to for of on in at by with from is are be into via
add adds new update updates fix fixes make dale ticket
""".split())

# Overlap coefficient, not Jaccard: a short title fully contained in a longer
# one is a duplicate even though the union is large. DAL-220 vs DAL-236 scores
# 0.42 by Jaccard (missed) and 0.71 by overlap (caught).
DUPLICATE_THRESHOLD = 0.7
MIN_SHARED_TOKENS = 3  # keeps two-word titles from colliding on one common word


def _title_tokens(title):
    """Lowercase alphanumeric content words in a title."""
    words = re.findall(r"[a-z0-9]+", (title or "").lower())
    return {w for w in words if w not in TITLE_STOPWORDS}


def title_overlap(a, b):
    """0.0 to 1.0: how much of the shorter title's content the two share."""
    ta, tb = _title_tokens(a), _title_tokens(b)
    if not ta or not tb:
        return 0.0
    shared = ta & tb
    if len(shared) < MIN_SHARED_TOKENS:
        return 0.0
    return len(shared) / min(len(ta), len(tb))


def find_similar_titles(title, existing, threshold=DUPLICATE_THRESHOLD):
    """Existing tickets whose titles overlap `title`, worst offender first.

    `existing` is an iterable of (identifier, title) pairs.
    """
    matches = [
        (identifier, other, score)
        for identifier, other in existing
        if (score := title_overlap(title, other)) >= threshold
    ]
    return sorted(matches, key=lambda m: m[2], reverse=True)


def count_description_words(text):
    """Word count for the cap, ignoring markdown that is not prose.

    Link targets, code fences and heading/bullet markers are formatting rather
    than something Benedict reads, so they should not eat the budget.
    """
    if not text:
        return 0
    text = re.sub(r"```.*?```", " ", text, flags=re.DOTALL)      # code blocks
    text = re.sub(r"`[^`]*`", " ", text)                          # inline code
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)          # keep link text
    text = re.sub(r"<[^>]+>", " ", text)                          # bare urls/html
    text = re.sub(r"^[\s>#*\-+|]+", " ", text, flags=re.MULTILINE)
    return len(text.split())


def cmd_create(args):
    args = _guard_creation(args)
    if not args:
        print("Usage: linear_update.py create 'Title' [--description '...'] [--research '...'] "
              "[--labels 'SEO,Tech'] [--priority 3] [--allow-duplicate]",
              file=sys.stderr)
        sys.exit(1)

    title = args[0]
    description = ""
    research = ""
    labels_str = ""
    priority = 3  # Normal
    allow_duplicate = False

    i = 1
    while i < len(args):
        if args[i] == "--description" and i + 1 < len(args):
            description = args[i + 1]
            i += 2
        elif args[i] == "--research" and i + 1 < len(args):
            research = args[i + 1]
            i += 2
        elif args[i] == "--labels" and i + 1 < len(args):
            labels_str = args[i + 1]
            i += 2
        elif args[i] == "--priority" and i + 1 < len(args):
            priority = int(args[i + 1])
            i += 2
        elif args[i] == "--allow-duplicate":
            allow_duplicate = True
            i += 1
        else:
            i += 1

    # Length cap. There is deliberately no override flag: every long ticket has
    # felt justified to whoever wrote it, which is exactly how the backlog got
    # to 64 minutes of reading. The detail is not lost, it moves to --research.
    words = count_description_words(description)
    if words > MAX_DESCRIPTION_WORDS:
        print(
            f"BLOCKED: description is {words} words, the cap is {MAX_DESCRIPTION_WORDS}.\n"
            f"\n"
            f"A ticket description is a decision card, not a report. Benedict triages\n"
            f"on his phone and needs only enough to answer yes/no/later:\n"
            f"\n"
            f"  <one sentence: what you will actually do>\n"
            f"\n"
            f"  **Why now:** <the single strongest number, 1-2 sentences>\n"
            f"\n"
            f"  **Cost:** <$ and time> · <Dale autonomous | Benedict must: X>\n"
            f"\n"
            f"  `L2 · treesmith_downloads`\n"
            f"\n"
            f"Move the evidence, workings, alternatives and prior-ticket history into\n"
            f"--research. It is posted as the first comment, one scroll below the\n"
            f"description, so nothing is lost and nothing is forced on the reader.",
            file=sys.stderr,
        )
        sys.exit(4)

    # Hard block on prospects/topics Benedict has explicitly closed out.
    # See state/ticket-blocklist.json. This cannot be bypassed by rewording.
    blocked = check_blocklist(title, description + "\n" + research)
    if blocked:
        pattern, reason = blocked
        print(
            f"BLOCKED: ticket title/description contains '{pattern}'.\n"
            f"Reason: {reason}\n"
            f"If you believe this is a mistake, ask Benedict to edit state/ticket-blocklist.json.",
            file=sys.stderr,
        )
        sys.exit(2)

    config = load_config()
    team_name = config.get("linear", {}).get("team", "Dale")
    max_backlog = config.get("linear", {}).get("max_backlog", 20)
    team_id = get_team_id(team_name)

    # Check backlog count. get_issues_by_state raises on API failure rather
    # than returning [], so a broken poll can no longer read as "empty backlog,
    # room for more".
    from linear_poller import get_issues_by_state
    backlog = get_issues_by_state(team_id, "backlog")
    if len(backlog) >= max_backlog:
        print(
            f"BLOCKED: backlog is full ({len(backlog)}/{max_backlog}).\n"
            f"\n"
            f"The cap is Benedict's (2026-08-06). A backlog he has not triaged is\n"
            f"not a plan, and 30 open proposals is past the point where anyone can\n"
            f"hold them in their head.\n"
            f"\n"
            f"Do NOT work around this by rewording, splitting, or waiting an hour.\n"
            f"The queue is full until Benedict triages it or the 30-day expiry\n"
            f"sweep clears untouched proposals. If what you have found genuinely\n"
            f"beats something already in the backlog, say so on that ticket\n"
            f"instead of opening another.",
            file=sys.stderr,
        )
        sys.exit(1)

    # Duplicate guard. The session prompt already tells Dale to read every
    # backlog title first, but on 2026-07-27 it created 13 tickets in three
    # minutes, three of them duplicates of tickets four days old. Prompt-level
    # instructions are not an enforcement mechanism, so check here too.
    if not allow_duplicate:
        open_titles = [(i["identifier"], i["title"]) for i in backlog]
        for state_type in ("unstarted", "started"):
            open_titles += [(i["identifier"], i["title"])
                            for i in get_issues_by_state(team_id, state_type)]
        matches = find_similar_titles(title, open_titles)
        if matches:
            print(f"BLOCKED: '{title}' looks like a duplicate of an existing ticket:", file=sys.stderr)
            for identifier, existing, score in matches:
                print(f"  {identifier} (overlap {score:.0%}): {existing}", file=sys.stderr)
            print(
                "\nWork the existing ticket, or update its description, instead of opening a new one.\n"
                "If this really is distinct work, re-run with --allow-duplicate and say why in the "
                "description.",
                file=sys.stderr,
            )
            sys.exit(3)

    # Get backlog state ID
    state_id = get_state_id(team_id, "Backlog")

    variables = {
        "teamId": team_id,
        "title": title,
        "stateId": state_id,
        "priority": priority,
    }

    mutation_input = "teamId: $teamId, title: $title, stateId: $stateId, priority: $priority"
    var_types = "$teamId: String!, $title: String!, $stateId: String!, $priority: Int!"

    if description:
        variables["description"] = description
        mutation_input += ", description: $description"
        var_types += ", $description: String!"

    # Always add "Dale" label to tickets created by autonomous Dale
    label_names = ["Dale"]
    if labels_str:
        label_names += [l.strip() for l in labels_str.split(",")]
    label_ids = get_label_ids(team_id, label_names)
    if label_ids:
        variables["labelIds"] = label_ids
        mutation_input += ", labelIds: $labelIds"
        var_types += ", $labelIds: [String!]!"

    data = graphql(f"""
        mutation({var_types}) {{
            issueCreate(input: {{ {mutation_input} }}) {{
                issue {{ id identifier title state {{ name }} }}
            }}
        }}
    """, variables)

    issue = data["issueCreate"]["issue"]
    print(f"Created {issue['identifier']}: {issue['title']} [{issue['state']['name']}]")

    # The evidence goes one scroll below the decision, not into it.
    if research:
        body = research if research.lstrip().startswith("#") else \
            f"{RESEARCH_COMMENT_HEADER}\n\n{research}"
        graphql("""
            mutation($issueId: String!, $body: String!) {
                commentCreate(input: { issueId: $issueId, body: $body }) {
                    comment { id }
                }
            }
        """, {"issueId": issue["id"], "body": body})
        print(f"Research comment added ({count_description_words(research)} words)")

    print(f"Backlog: {len(backlog) + 1}/{max_backlog}")


MAX_OPEN_QUESTIONS = 5


def cmd_ask(args):
    """Open a question for Benedict as a Linear ticket, not a line in a text file.

    Benedict, 2026-08-10: "Can we convert questions for benedict to tickets
    instead of me needing to look through a text file?"

    Deliberately NOT cmd_create with different flags:

    * It lands in **Todo assigned to Benedict**, never Backlog, so it does not
      consume one of the 15 backlog slots. A question is a thing he owes an
      answer to, not a proposal awaiting triage, and the two queues should not
      compete for the same cap.
    * It gets the **Question** label and NOT the Dale label, so linear_poller.py
      leaves it alone (poller takes Dale-labelled or unassigned). A question Dale
      picks up and "works" is a question that never got asked.
    * There is no duplicate guard and no 100-word cap. A question needs enough
      context to be answerable from a phone, and the decision-card format is for
      work proposals. Keep it short anyway.

    The cap here is on OPEN QUESTIONS, not the backlog: CLAUDE.md has always said
    never ask more than 5 at once, and that was previously an instruction with
    nothing enforcing it. Now it is enforced, for the same reason the backlog cap
    lives in code rather than in a prompt.
    """
    args = _guard_creation(args)
    if not args:
        print("Usage: linear_update.py ask 'Question title' [--description '...'] "
              "[--research '...'] [--labels 'Track A'] [--priority 2]", file=sys.stderr)
        sys.exit(1)

    title = args[0]
    description = research = labels_str = ""
    priority = 2  # High: a question blocking Dale outranks most proposals.

    i = 1
    while i < len(args):
        if args[i] == "--description" and i + 1 < len(args):
            description, i = args[i + 1], i + 2
        elif args[i] == "--research" and i + 1 < len(args):
            research, i = args[i + 1], i + 2
        elif args[i] == "--labels" and i + 1 < len(args):
            labels_str, i = args[i + 1], i + 2
        elif args[i] == "--priority" and i + 1 < len(args):
            priority, i = int(args[i + 1]), i + 2
        else:
            i += 1

    config = load_config()
    team_name = config.get("linear", {}).get("team", "Dale")
    team_id = get_team_id(team_name)

    from linear_poller import get_issues_by_state
    open_questions = []
    for state_type in ("unstarted", "started"):
        for issue in get_issues_by_state(team_id, state_type):
            labels = [l["name"] for l in issue.get("labels", {}).get("nodes", [])] \
                if isinstance(issue.get("labels"), dict) else issue.get("labels", [])
            if "Question" in (labels or []):
                open_questions.append(issue)

    if len(open_questions) >= MAX_OPEN_QUESTIONS:
        print(
            f"BLOCKED: {len(open_questions)} questions are already open, the cap is "
            f"{MAX_OPEN_QUESTIONS}.\n\n"
            f"CLAUDE.md: never ask more than 5 questions at once. He answers async from a\n"
            f"phone, so a sixth does not get answered faster, it makes the first five less\n"
            f"likely to be. Open questions:\n"
            + "\n".join(f"  {q['identifier']}: {q['title']}" for q in open_questions)
            + "\n\nAnswer, withdraw or fold one of those in before asking another.",
            file=sys.stderr,
        )
        sys.exit(1)

    state_id = get_state_id(team_id, "Todo")
    benedict_id = get_user_id("Benedict")

    variables = {
        "teamId": team_id, "title": title, "stateId": state_id,
        "priority": priority, "assigneeId": benedict_id,
    }
    mutation_input = ("teamId: $teamId, title: $title, stateId: $stateId, "
                      "priority: $priority, assigneeId: $assigneeId")
    var_types = ("$teamId: String!, $title: String!, $stateId: String!, "
                 "$priority: Int!, $assigneeId: String!")

    if description:
        variables["description"] = description
        mutation_input += ", description: $description"
        var_types += ", $description: String!"

    label_names = ["Question"] + \
        ([l.strip() for l in labels_str.split(",")] if labels_str else [])
    label_ids = get_label_ids(team_id, label_names)
    if label_ids:
        variables["labelIds"] = label_ids
        mutation_input += ", labelIds: $labelIds"
        var_types += ", $labelIds: [String!]!"

    data = graphql(f"""
        mutation({var_types}) {{
            issueCreate(input: {{ {mutation_input} }}) {{
                issue {{ id identifier title state {{ name }} }}
            }}
        }}
    """, variables)

    issue = data["issueCreate"]["issue"]
    print(f"Asked {issue['identifier']}: {issue['title']} [{issue['state']['name']}, Benedict]")

    if research:
        body = research if research.lstrip().startswith("#") else \
            f"{RESEARCH_COMMENT_HEADER}\n\n{research}"
        graphql("""
            mutation($issueId: String!, $body: String!) {
                commentCreate(input: { issueId: $issueId, body: $body }) {
                    comment { id }
                }
            }
        """, {"issueId": issue["id"], "body": body})
        print("Research comment added")

    print(f"Open questions: {len(open_questions) + 1}/{MAX_OPEN_QUESTIONS}")


def cmd_archive_stale(args):
    """Archive Done/Cancelled/Duplicate issues older than --days (default 30).

    Default mode is dry-run; pass --execute to actually archive.

    Safe because:
    - linear_poller.py reads completed/cancelled with includeArchived:true and a
      90-day updatedAt window, so archived recent tickets still appear in the
      session prompt for duplicate prevention.
    - Duplicate prevention also lives in state/ticket-blocklist.json (DEC-103).
    - Archived issues remain readable via Linear API and UI.
    """
    from datetime import datetime, timedelta, timezone

    days = 30
    execute = False
    i = 0
    while i < len(args):
        if args[i] == "--days" and i + 1 < len(args):
            days = int(args[i + 1])
            i += 2
        elif args[i] == "--execute":
            execute = True
            i += 1
        else:
            i += 1

    config = load_config()
    team_name = config.get("linear", {}).get("team", "Dale")
    team_id = get_team_id(team_name)
    if not team_id:
        print(f"Team '{team_name}' not found", file=sys.stderr)
        sys.exit(1)

    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S.000Z")

    issues = []
    cursor = None
    while True:
        data = graphql("""
            query($teamId: ID!, $cutoff: DateTimeOrDuration!, $after: String) {
                issues(
                    filter: {
                        team: { id: { eq: $teamId } }
                        state: { type: { in: ["completed", "canceled"] } }
                        updatedAt: { lt: $cutoff }
                    }
                    first: 100
                    after: $after
                ) {
                    nodes {
                        id
                        identifier
                        title
                        updatedAt
                        archivedAt
                        state { name }
                    }
                    pageInfo { hasNextPage endCursor }
                }
            }
        """, {"teamId": team_id, "cutoff": cutoff, "after": cursor})
        page = data["issues"]
        for n in page["nodes"]:
            if n["archivedAt"] is None:
                issues.append(n)
        if not page["pageInfo"]["hasNextPage"]:
            break
        cursor = page["pageInfo"]["endCursor"]

    by_state = {}
    for it in issues:
        by_state.setdefault(it["state"]["name"], []).append(it)

    print(f"Team: {team_name}")
    print(f"Cutoff: {cutoff} ({days} days ago)")
    print(f"Stale Done/Cancelled/Duplicate: {len(issues)}")
    for sname, items in sorted(by_state.items()):
        print(f"  {sname}: {len(items)}")

    if not execute:
        print("DRY RUN. Pass --execute to archive.")
        return

    if not issues:
        print("Nothing to archive.")
        return

    ok = 0
    for it in issues:
        result = graphql("""
            mutation($id: String!) { issueArchive(id: $id) { success } }
        """, {"id": it["id"]})
        if result["issueArchive"]["success"]:
            ok += 1
        else:
            print(f"FAIL: {it['identifier']}", file=sys.stderr)
    print(f"Archived {ok}/{len(issues)}")


def get_state_id_by_type(team_id, state_type):
    """First workflow state of a given type. Safer than matching on name:
    Linear's cancelled state is spelled "Canceled" by default but is renameable,
    and a rename must not silently turn this command into a no-op."""
    data = graphql("""
        query($teamId: ID!) {
            workflowStates(filter: { team: { id: { eq: $teamId } } }) {
                nodes { id name type position }
            }
        }
    """, {"teamId": team_id})
    if not data:
        return None, None
    states = [s for s in data["workflowStates"]["nodes"] if s["type"] == state_type]
    if not states:
        return None, None
    states.sort(key=lambda s: s.get("position", 0))
    return states[0]["id"], states[0]["name"]


def _touched_by_human(issue):
    """True if anyone other than Dale has commented on or edited this ticket.

    The point of the expiry sweep is to clear proposals Benedict never got to,
    not to overrule ones he consciously parked. Any human touch means he has
    seen it and chosen to leave it, so it survives. Same signal the digest's
    engagement stamp uses.
    """
    actors = [(c.get("user") or {}).get("name")
              for c in issue.get("comments", {}).get("nodes", [])]
    actors += [(h.get("actor") or {}).get("name")
               for h in issue.get("history", {}).get("nodes", [])]
    return any(a and a.strip().lower() != "dale" for a in actors)


def cmd_expire_stale_backlog(args):
    """Cancel Backlog tickets Benedict never triaged within N days.

    A proposal that has sat untouched for a month is not a plan, it is clutter
    that makes the real queue harder to read. Cancelling is reversible in one
    click and the ticket keeps all its research, so the cost of being wrong is
    close to zero; the cost of an unreadable backlog was measured at 64 minutes
    of triage (docs/ticket-format.md).

    Dry run by default. Pass --execute to actually cancel.
    """
    from datetime import datetime, timedelta, timezone

    config = load_config()
    days = config.get("linear", {}).get("stale_backlog_days", 30)
    execute = False
    i = 0
    while i < len(args):
        if args[i] == "--days" and i + 1 < len(args):
            days = int(args[i + 1])
            i += 2
        elif args[i] == "--execute":
            execute = True
            i += 1
        else:
            i += 1

    team_name = config.get("linear", {}).get("team", "Dale")
    team_id = get_team_id(team_name)
    if not team_id:
        print(f"Team '{team_name}' not found", file=sys.stderr)
        sys.exit(1)

    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime(
        "%Y-%m-%dT%H:%M:%S.000Z")

    issues = []
    cursor = None
    while True:
        data = graphql("""
            query($teamId: ID!, $cutoff: DateTimeOrDuration!, $after: String) {
                issues(
                    filter: {
                        team: { id: { eq: $teamId } }
                        state: { type: { eq: "backlog" } }
                        createdAt: { lt: $cutoff }
                    }
                    first: 50
                    after: $after
                ) {
                    nodes {
                        id identifier title createdAt
                        assignee { name }
                        comments(first: 20) { nodes { user { name } } }
                        history(first: 20) { nodes { actor { name } } }
                    }
                    pageInfo { hasNextPage endCursor }
                }
            }
        """, {"teamId": team_id, "cutoff": cutoff, "after": cursor})
        page = data["issues"]
        issues.extend(page["nodes"])
        if not page["pageInfo"]["hasNextPage"]:
            break
        cursor = page["pageInfo"]["endCursor"]

    expiring, spared = [], []
    for it in issues:
        if _touched_by_human(it):
            spared.append(it)
        else:
            expiring.append(it)

    print(f"Team: {team_name}")
    print(f"Backlog tickets created before {cutoff[:10]} ({days} days): {len(issues)}")
    print(f"  untouched, will cancel: {len(expiring)}")
    print(f"  touched by a human, keeping: {len(spared)}")
    for it in expiring:
        print(f"    CANCEL  {it['identifier']}: {it['title'][:70]}")
    for it in spared:
        print(f"    keep    {it['identifier']}: {it['title'][:70]}")

    if not execute:
        print("\nDRY RUN. Pass --execute to cancel.")
        return
    if not expiring:
        print("Nothing to cancel.")
        return

    state_id, state_name = get_state_id_by_type(team_id, "canceled")
    if not state_id:
        print("No cancelled-type workflow state on this team", file=sys.stderr)
        sys.exit(1)

    note = (
        f"Dale: Auto-cancelled after {days} days in Backlog with no triage.\n\n"
        f"Not a judgement on the idea. The backlog is capped so it stays "
        f"readable, and an untouched proposal is occupying a slot a fresher one "
        f"could use. Everything here (description, research comment) is intact. "
        f"Move it back to Backlog or Todo to revive it."
    )

    ok = 0
    for it in expiring:
        try:
            graphql("""
                mutation($issueId: String!, $body: String!) {
                    commentCreate(input: { issueId: $issueId, body: $body }) {
                        comment { id }
                    }
                }
            """, {"issueId": it["id"], "body": note})
            graphql("""
                mutation($id: String!, $stateId: String!) {
                    issueUpdate(id: $id, input: { stateId: $stateId }) {
                        issue { identifier }
                    }
                }
            """, {"id": it["id"], "stateId": state_id})
            ok += 1
        except SystemExit:
            print(f"FAIL: {it['identifier']}", file=sys.stderr)
    print(f"Cancelled {ok}/{len(expiring)} to '{state_name}'")


def cmd_label(args):
    """Add or remove a label from an issue."""
    if len(args) < 3 or args[0] not in ("add", "remove"):
        print("Usage: linear_update.py label add|remove DAL-42 'Label Name'", file=sys.stderr)
        sys.exit(1)
    action, identifier, label_name = args[0], args[1], args[2]
    issue_id = get_issue_id(identifier)

    config = load_config()
    team_name = config.get("linear", {}).get("team", "Dale")
    team_id = get_team_id(team_name)
    label_ids = get_label_ids(team_id, [label_name])
    if not label_ids:
        print(f"Label '{label_name}' not found", file=sys.stderr)
        sys.exit(1)
    label_id = label_ids[0]

    # Get current labels on the issue
    data = graphql("""
        query($id: String!) {
            issue(id: $id) { labels { nodes { id name } } }
        }
    """, {"id": issue_id})
    current_ids = [l["id"] for l in data["issue"]["labels"]["nodes"]]

    if action == "add":
        if label_id in current_ids:
            print(f"{identifier} already has label '{label_name}'")
            return
        new_ids = current_ids + [label_id]
    else:  # remove
        if label_id not in current_ids:
            print(f"{identifier} doesn't have label '{label_name}'")
            return
        new_ids = [lid for lid in current_ids if lid != label_id]

    graphql("""
        mutation($id: String!, $labelIds: [String!]!) {
            issueUpdate(id: $id, input: { labelIds: $labelIds }) {
                issue { identifier labels { nodes { name } } }
            }
        }
    """, {"id": issue_id, "labelIds": new_ids})
    print(f"{identifier}: {'added' if action == 'add' else 'removed'} label '{label_name}'")


COMMANDS = {
    "status": cmd_status,
    "comment": cmd_comment,
    "assign": cmd_assign,
    "create": cmd_create,
    "ask": cmd_ask,
    "label": cmd_label,
    "archive-stale": cmd_archive_stale,
    "expire-stale-backlog": cmd_expire_stale_backlog,
}


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        print(f"Usage: linear_update.py <{'|'.join(COMMANDS.keys())}> ...", file=sys.stderr)
        sys.exit(1)

    COMMANDS[sys.argv[1]](sys.argv[2:])


if __name__ == "__main__":
    main()
