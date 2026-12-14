"""Three lines in the 2026-12-14 TreeSmith Weekly that read as problems and were not.

Each was checked against PostHog (robots excluded) and the app source before
this file was written, and the fixtures below are that real data:

1. The activation funnel mixed new and returning people. "opened 25 ->
   onboarded 9, lost 16 (64%)" compared every active person against a step
   only a new person can ever reach. Split by cohort, the new-user drop at
   onboarding was 2 of 11. The step then went UP to 10 at plant_added, because
   five returning people were counted there: the tell that the steps measured
   different populations.

2. The reminders alert repeated the same person every week. Blocked means
   notifications are off for TreeSmith on that phone, which the app already
   handles with a "Turn on" banner. dc6c0ec9 has been blocked on and off since
   2026-09-03, and the digest reported it as news each Monday.

3. Event liveness called normal quiet spells SILENT. zone_added had been quiet
   8 days against a longest past gap of 12; data_exported 15 against 19. And it
   said plants_bulk_edited "was never wired up", which is false: the app sends
   it from plant_list_screen.dart and its coverage test checks it.

These never touch the network.
"""

import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..",
                                "tools", "autonomous"))
sys.path.insert(0, os.path.dirname(__file__))

import treesmith_analytics as ta  # noqa: E402
from test_treesmith_new_events import base_metrics  # noqa: E402


TODAY = datetime.date(2026, 12, 14)


def _stub(fake):
    """Swap ta.hogql for `fake` inside a with-block."""
    class _Ctx:
        def __enter__(self):
            self.real = ta.hogql
            ta.hogql = fake

        def __exit__(self, *exc):
            ta.hogql = self.real
    return _Ctx()


def _pinned_today():
    class _Ctx:
        def __enter__(self):
            self.real = ta._today
            ta._today = lambda: TODAY

        def __exit__(self, *exc):
            ta._today = self.real
    return _Ctx()


# ── 1. Activation funnel ──────────────────────────────────────────────────

# The 11 people first seen in the window 2026-12-07 to 2026-12-14, robots
# excluded. Columns: person, first seen, device model, app version, then
# whether they ever sent opened / onboarded / plant_added / activity_logged.
#
# The three Z2357N rows are the ambiguous case: one phone model, one app
# version, one afternoon. Very likely one person reinstalling, each install a
# fresh PostHog id. The third (375ca74c) added a plant without ever completing
# onboarding, so a step-ordered funnel must not count it at plant_added.
NEW_COHORT = [
    ["a75b6dae", "2026-12-07 09:44:34", "iPhone14,8", "1.0.17", 1, 1, 1, 0],
    ["2dfc3093", "2026-12-07 13:04:40", "NIC-LX2", "1.0.17", 1, 1, 0, 0],
    ["1878661c", "2026-12-08 15:00:52", "Pixel 11 Pro", "1.0.17", 1, 1, 1, 0],
    ["6e0f82f2", "2026-12-08 22:29:25", "iPhone18,3", "1.0.17", 1, 1, 1, 0],
    ["8900854d", "2026-12-09 16:39:59", "innova10", "1.0.17", 1, 1, 0, 0],
    ["8e910b22", "2026-12-10 00:09:32", "SM-A176U", "1.0.17", 1, 1, 0, 0],
    ["fc1d7f65", "2026-12-11 12:49:40", "Z2357N", "1.0.17", 1, 1, 1, 0],
    ["8db883cb", "2026-12-11 15:25:32", "SM-A175F", "1.0.17", 1, 1, 0, 0],
    ["2c22e0a5", "2026-12-11 16:47:40", "Z2357N", "1.0.17", 1, 0, 0, 0],
    ["375ca74c", "2026-12-11 17:49:38", "Z2357N", "1.0.17", 1, 0, 1, 0],
    ["ace91a30", "2026-12-12 13:45:09", "iPad15,7", "1.0.17", 1, 1, 0, 0],
]

# All-time event counts: every funnel event has fired, so every step is
# measurable and a zero on it is a real zero.
ALL_TIME = [["Application Opened", 9000], ["welcome_screen_completed", 400],
            ["plant_added", 1815], ["activity_logged", 66]]


def _funnel_fake(people=NEW_COHORT, all_time=ALL_TIME, captured=None):
    def fake(host, key, query):
        if captured is not None:
            captured.append(query)
        if "GROUP BY event" in query:
            return all_time
        return people
    return fake


def _run_funnel(**kw):
    with _stub(_funnel_fake(**kw)):
        return ta.m_funnel("h", "k")


class FunnelCountsOnlyNewPeopleTest(unittest.TestCase):

    def test_real_week_counts_the_new_cohort_step_by_step(self):
        data = _run_funnel()
        counts = [(s[0], s[1]) for s in data["steps"]]
        # Not opened 25 / onboarded 9 / plant_added 10 / activity_logged 1.
        self.assertEqual(counts, [("opened", 11), ("onboarded", 9),
                                  ("plant_added", 4), ("activity_logged", 0)])
        self.assertEqual(data["cohort"], 11)

    def test_a_step_can_never_exceed_the_one_before_it(self):
        """The 9 -> 10 rise was the tell the steps measured different people."""
        n = [s[1] for s in _run_funnel()["steps"]]
        self.assertEqual(n, sorted(n, reverse=True))

    def test_skipping_onboarding_is_not_counted_at_plant_added(self):
        """375ca74c added a plant without completing onboarding."""
        data = _run_funnel()
        plant = [s for s in data["steps"] if s[0] == "plant_added"][0]
        self.assertEqual(plant[1], 4)
        self.assertEqual(data["skipped"],
                         [{"step": "plant_added", "n": 1}])

    def test_the_biggest_drop_is_the_real_new_user_drop(self):
        """onboarded -> plant_added loses 5 of 9; opened -> onboarded only 2."""
        self.assertEqual(_run_funnel()["biggest_drop"],
                         ("onboarded", "plant_added", 5, 56))

    def test_the_query_is_restricted_to_people_first_seen_this_week(self):
        captured = []
        _run_funnel(captured=captured)
        people_q = [q for q in captured if "GROUP BY event" not in q][0]
        self.assertIn("min(timestamp)", people_q)
        self.assertIn("INTERVAL 7 DAY", people_q)
        self.assertIn("person_id", people_q)
        # Robots are excluded inside the cohort subquery too: the filter is
        # inserted after every FROM events, so it must reach both.
        self.assertEqual(people_q.count("FROM events"),
                         ta.exclude_robots(people_q).count("PREWHERE"))

    def test_one_phone_model_on_one_day_is_flagged_not_merged(self):
        data = _run_funnel()
        self.assertEqual(data["shared_devices"],
                         [{"model": "Z2357N", "app_version": "1.0.17",
                           "date": "2026-12-11", "n": 3}])
        # Not merged: still 11 people in the cohort.
        self.assertEqual(data["cohort"], 11)

    def test_different_days_or_versions_are_not_flagged(self):
        people = [r[:] for r in NEW_COHORT]
        people[8][1] = "2026-12-12 16:47:40"   # second Z2357N, next day
        people[9][3] = "1.0.16"                # third, older build
        self.assertEqual(_run_funnel(people=people)["shared_devices"], [])

    def test_an_uninstrumented_step_does_not_block_the_steps_after_it(self):
        """A step no code path emits cannot be a gate on later steps."""
        all_time = [r for r in ALL_TIME if r[0] != "welcome_screen_completed"]
        data = _run_funnel(all_time=all_time)
        steps = {s[0]: s for s in data["steps"]}
        self.assertFalse(steps["onboarded"][2])
        self.assertEqual(steps["plant_added"][1], 5)
        self.assertEqual(data["skipped"], [])


class FunnelRenderTest(unittest.TestCase):

    def _render(self):
        m = base_metrics()
        m["funnel"] = {"ok": True, "data": _run_funnel()}
        m["activation"] = {"ok": True, "data": {
            "installs": 11, "activated": 5, "rate": 45,
            "coverage_start": None, "all_installs": 0, "all_activated": 0,
            "all_rate": None}}
        m["onboarding"] = {"ok": True, "data": {"started": 11, "completed": 9,
                                                "rate": 82}}
        return ta.render(m)

    def test_the_heading_says_whose_funnel_it_is(self):
        text, html = self._render()
        self.assertIn("Activation funnel (people who installed this week)",
                      text)
        self.assertNotIn("distinct people", text)
        self.assertIn("people who installed this week", html)

    def test_the_shared_device_note_is_one_line_under_the_funnel(self):
        text, _ = self._render()
        note = ("3 of the 11 new ids are one phone model on one day "
                "(Z2357N, 11 Dec): possibly one person reinstalling.")
        self.assertEqual(text.count(note), 1)
        funnel_at = text.index("Activation funnel (people who installed")
        self.assertGreater(text.index(note), funnel_at)

    def test_the_skipped_step_reconciles_with_added_a_plant(self):
        """Activation says 5/11 added a plant; the funnel says 4 plus 1."""
        text, _ = self._render()
        self.assertIn("Added a plant (new users)  5/11", text)
        section = text[text.index("Activation funnel (people who installed"):]
        self.assertIn("plant_added                4", section)
        self.assertIn("1 more did plant_added without onboarded", section)

    def test_onboarding_line_agrees_with_the_funnel(self):
        text, _ = self._render()
        self.assertIn("Onboarding completion      9/11", text)
        section = text[text.index("Activation funnel (people who installed"):]
        self.assertIn("opened                     11", section)
        self.assertIn("onboarded                  9", section)

    def test_the_headline_names_the_real_drop(self):
        text, _ = self._render()
        head = text[:text.index("Growth")]
        self.assertIn("56%", head)
        self.assertIn("who finished onboarding have not added a plant", head)
        self.assertNotIn("64%", head)


# ── 2. Reminders: known blocked people are not news ───────────────────────

# This week's real sweep totals: 12 reminders blocked across 2 people.
REAL_SWEEP = {"sweeps": 53, "people": 28, "active": 0, "already_pending": 5,
              "scheduled": 1, "blocked": 12, "failed": 0, "left_due": 4,
              "sweeps_with_due": 3, "people_blocked": 2, "people_failed": 0}

# One row per person blocked this week: person, first blocked sweep ever,
# blocked sweeps this week, blocked sweeps in the 4 weeks before it.
# dc6c0ec9 was first blocked 3 Sep; 53ada7a9 first on 9 Nov, last on 12 Nov.
REAL_BLOCKED_HISTORY = [["dc6c0ec9", "2026-09-03", 3, 2],
                        ["53ada7a9", "2026-11-09", 1, 1]]


def _reminders_fake(sweep=REAL_SWEEP, history=REAL_BLOCKED_HISTORY):
    order = ("sweeps", "people", "active", "already_pending", "scheduled",
             "blocked", "failed", "left_due", "sweeps_with_due",
             "people_blocked", "people_failed")

    def fake(host, key, query):
        if "first_blocked" in query:
            return history
        if "people_failed" in query:
            return [[sweep[k] for k in order]]
        if "SELECT count() FROM events" in query:
            return [[500]]
        return []
    return fake


def _run_reminders(**kw):
    with _stub(_reminders_fake(**kw)):
        return ta.m_reminders("h", "k")


def _render_reminders(data):
    m = base_metrics()
    m["reminders"] = {"ok": True, "data": data}
    return ta.render(m)


class BlockedRemindersNewVersusOngoingTest(unittest.TestCase):

    def test_real_week_both_people_are_ongoing(self):
        sw = _run_reminders()["sweep"]
        self.assertEqual(sw["blocked_new"], [])
        self.assertEqual(sorted(sw["blocked_ongoing"]),
                         ["2026-09-03", "2026-11-09"])

    def test_someone_with_no_blocked_sweep_in_the_prior_four_weeks_is_new(self):
        history = REAL_BLOCKED_HISTORY + [["0badf00d", "2026-12-09", 2, 0]]
        sw = _run_reminders(history=history)["sweep"]
        self.assertEqual(sw["blocked_new"], ["2026-12-09"])

    def test_the_history_query_looks_back_four_weeks_before_this_one(self):
        captured = []
        fake = _reminders_fake()

        def spy(h, k, q):
            captured.append(q)
            return fake(h, k, q)
        with _stub(spy):
            ta.m_reminders("h", "k")
        hist = [q for q in captured if "first_blocked" in q][0]
        self.assertIn("INTERVAL 35 DAY", hist)
        self.assertIn("INTERVAL 7 DAY", hist)
        self.assertIn("person_id", hist)

    def test_real_week_raises_no_alert(self):
        text, _ = _render_reminders(_run_reminders())
        self.assertIn("NEEDS ATTENTION: nothing flagged this week.", text)
        self.assertNotIn("!!", text)

    def test_real_week_still_says_what_is_going_on(self):
        text, _ = _render_reminders(_run_reminders())
        section = text[text.index("Reminders (7d)"):]
        self.assertIn("2 people have notifications off for TreeSmith", section)
        self.assertIn("3 Sep", section)
        self.assertIn("9 Nov", section)
        self.assertIn("Turn on", section)
        self.assertIn("will not go off", section)

    def test_one_new_person_raises_an_alert(self):
        history = REAL_BLOCKED_HISTORY + [["0badf00d", "2026-12-09", 2, 0]]
        sweep = dict(REAL_SWEEP, blocked=14, people_blocked=3)
        text, _ = _render_reminders(_run_reminders(sweep=sweep,
                                                   history=history))
        self.assertIn("NEEDS ATTENTION (1)", text)
        self.assertIn("notifications newly off", text)

    def test_a_failed_reminder_always_alerts_even_from_an_ongoing_person(self):
        """Failed is not the permission. Something else broke."""
        sweep = dict(REAL_SWEEP, failed=1, people_failed=1)
        text, _ = _render_reminders(_run_reminders(sweep=sweep))
        self.assertIn("NEEDS ATTENTION (1)", text)
        self.assertIn("failed", text[:text.index("Growth")])

    def test_missing_history_is_treated_as_new_not_as_known(self):
        """If the history query cannot say who is known, alert rather than hide."""
        sweep = dict(REAL_SWEEP)
        data = _run_reminders(history=[])
        data["sweep"] = dict(sweep)          # no blocked_new / _ongoing keys
        text, _ = _render_reminders(data)
        self.assertIn("NEEDS ATTENTION (1)", text)


# ── 3. Event liveness judged against each event's own rhythm ──────────────

# Real active days (robots excluded) as of 2026-12-14.
ZONE_ADDED_DAYS = [
    "2026-09-03", "2026-09-07", "2026-09-09", "2026-09-13", "2026-09-14",
    "2026-09-18", "2026-09-19", "2026-09-20", "2026-09-22", "2026-09-23",
    "2026-09-24", "2026-09-26", "2026-09-27", "2026-09-28", "2026-09-30",
    "2026-10-02", "2026-10-03", "2026-10-07", "2026-10-10", "2026-10-13",
    "2026-10-18", "2026-10-26", "2026-10-28", "2026-11-09", "2026-11-11",
    "2026-11-12", "2026-11-13", "2026-11-23", "2026-11-24", "2026-11-26",
    "2026-11-30", "2026-12-04", "2026-12-05", "2026-12-06"]
DATA_EXPORTED_DAYS = [
    "2026-09-03", "2026-09-21", "2026-10-10", "2026-10-11", "2026-10-15",
    "2026-10-18", "2026-11-02", "2026-11-04", "2026-11-10", "2026-11-14",
    "2026-11-29"]
GRAFT_STATUS_DAYS = ["2026-10-22", "2026-11-02", "2026-11-09"]


def _daily(start, end):
    d0 = datetime.date.fromisoformat(start)
    d1 = datetime.date.fromisoformat(end)
    return [str(d0 + datetime.timedelta(days=i))
            for i in range((d1 - d0).days + 1)]


# welcome_screen_completed: a 21-day gap at the July launch, then near-daily.
# If it stopped on 2026-12-05, nine days of silence is a rename, and the July
# gap must not be what excuses it.
WELCOME_DAYS_STOPPED = ["2026-07-02"] + _daily("2026-07-23", "2026-12-05")


def _row(event, days, all_time):
    recent = sum(1 for d in days
                 if (TODAY - datetime.date.fromisoformat(d)).days < 7)
    return [event, days[-1], all_time, recent, days]


def _liveness(rows):
    with _stub(lambda h, k, q: rows), _pinned_today():
        return ta.m_event_liveness("h", "k")


def _live_rows(except_=()):
    return [[n, "2026-12-12", 500, 50, _daily("2026-11-01", "2026-12-12")]
            for n in ta.EVENTS.values() if n not in except_]


class LivenessAgainstOwnHistoryTest(unittest.TestCase):

    def test_zone_added_quiet_8d_with_a_12d_past_gap_is_not_silent(self):
        data = _liveness(_live_rows({"zone_added"})
                         + [_row("zone_added", ZONE_ADDED_DAYS, 91)])
        self.assertEqual(data["silent"], [])
        self.assertEqual(data["quiet"], [{"event": "zone_added",
                                          "days_ago": 8, "longest_gap": 12,
                                          "active_days": 34}])

    def test_data_exported_quiet_15d_with_a_19d_past_gap_is_not_silent(self):
        data = _liveness(_live_rows({"data_exported"})
                         + [_row("data_exported", DATA_EXPORTED_DAYS, 21)])
        self.assertEqual(data["silent"], [])
        self.assertEqual([q["event"] for q in data["quiet"]],
                         ["data_exported"])
        self.assertEqual(data["quiet"][0]["longest_gap"], 19)

    def test_a_gap_longer_than_any_before_it_is_silent(self):
        """zone_added quiet for 13 days would beat its longest gap of 12."""
        days = ZONE_ADDED_DAYS[:-3] + ["2026-12-01"]
        data = _liveness(_live_rows({"zone_added"})
                         + [_row("zone_added", days, 88)])
        self.assertEqual([s["event"] for s in data["silent"]], ["zone_added"])
        self.assertEqual(data["silent"][0]["days_ago"], 13)

    def test_a_frequent_event_stopping_is_silent_despite_an_old_launch_gap(self):
        """The July 21-day gap is from before launch and must not mask a rename."""
        data = _liveness(_live_rows({"welcome_screen_completed"})
                         + [_row("welcome_screen_completed",
                                 WELCOME_DAYS_STOPPED, 400)])
        self.assertEqual([s["event"] for s in data["silent"]],
                         ["welcome_screen_completed"])
        self.assertEqual(data["silent"][0]["days_ago"], 9)

    def test_too_few_active_days_is_too_rare_to_judge(self):
        data = _liveness(_live_rows({"graft_status_changed"})
                         + [_row("graft_status_changed", GRAFT_STATUS_DAYS,
                                 8)])
        self.assertEqual(data["silent"], [])
        self.assertEqual(data["quiet"], [])
        self.assertEqual(data["too_rare"], [{"event": "graft_status_changed",
                                             "days_ago": 35,
                                             "active_days": 3}])

    def test_an_event_seen_this_week_is_simply_live(self):
        data = _liveness(_live_rows())
        self.assertEqual((data["silent"], data["quiet"], data["too_rare"]),
                         ([], [], []))

    def test_every_registered_event_still_lands_in_exactly_one_bucket(self):
        rows = [_row("zone_added", ZONE_ADDED_DAYS, 91),
                _row("graft_status_changed", GRAFT_STATUS_DAYS, 8),
                _row("welcome_screen_completed", WELCOME_DAYS_STOPPED, 400)]
        data = _liveness(rows + _live_rows(
            {"zone_added", "graft_status_changed",
             "welcome_screen_completed", "plants_bulk_edited"}))
        named = [x["event"] for k in ("silent", "quiet", "too_rare",
                                      "awaiting", "never_seen")
                 for x in data[k]]
        self.assertEqual(sorted(named),
                         ["graft_status_changed", "plants_bulk_edited",
                          "welcome_screen_completed", "zone_added"])


class LivenessRenderAccuracyTest(unittest.TestCase):

    def _render(self, **lv):
        m = base_metrics()
        m["liveness"] = {"ok": True, "data": {
            "silent": [], "quiet": [], "too_rare": [], "awaiting": [],
            "never_seen": [], **lv}}
        return ta.render(m)

    def test_a_normal_quiet_spell_is_grey_and_never_says_silent(self):
        text, html = self._render(quiet=[
            {"event": "zone_added", "days_ago": 8, "longest_gap": 12,
             "active_days": 34},
            {"event": "data_exported", "days_ago": 15, "longest_gap": 19,
             "active_days": 11}])
        self.assertNotIn("SILENT", text)
        self.assertIn("zone_added quiet 8d, longest past gap 12d", text)
        self.assertIn("data_exported quiet 15d, longest past gap 19d", text)
        start = html.index("zone_added")
        self.assertIn(f"color:{ta.GREY}", html[max(0, start - 300):start])
        self.assertNotIn("!!", text)

    def test_too_rare_is_grey_and_says_so(self):
        text, html = self._render(too_rare=[
            {"event": "graft_status_changed", "days_ago": 35,
             "active_days": 3}])
        self.assertIn("too rare to judge", text.lower())
        self.assertNotIn("SILENT", text)
        start = html.index("graft_status_changed")
        self.assertNotIn(f"color:{ta.RED}", html[max(0, start - 300):start])

    def test_a_real_silence_names_the_gap_it_beat(self):
        text, _ = self._render(silent=[
            {"event": "welcome_screen_completed", "last_seen": "2026-12-05",
             "days_ago": 9, "all_time": 400, "longest_gap": 3,
             "active_days": 137}])
        self.assertIn("SILENT", text)
        self.assertIn("longest past gap 3d", text)

    def test_overdue_event_states_only_what_the_digest_knows(self):
        text, _ = self._render(never_seen=[
            {"event": "plants_bulk_edited", "declared": "2026-08-31",
             "days_waiting": 105}])
        self.assertNotIn("never wired up", text)
        self.assertIn("wired in the app, never received in 105 days", text)
        self.assertIn("nobody has used multi-select edit", text)
        self.assertIn("not reaching PostHog", text)


if __name__ == "__main__":
    unittest.main()


# ── 4. Second pass, from a Codex review of the 2026-12-14 dry run ─────────
#
# Two calculation bugs and two labels that said something other than what
# the number measured. Each was confirmed against the code before fixing.


class ImportTotalsReadTheRightColumnsTest(unittest.TestCase):
    """The summary read r[8] and r[9] where it meant r[9] and r[10].

    So "all time" plants imported printed the failed-rows count (0), and
    "replaced an existing library 78 imports" printed the plants imported.
    There have only ever been 5 imports, so 78 could not be imports at all.
    """

    # event, format, all_time, n_7d, people, plants_exported_7d,
    # plants_imported_7d, rows_imported_7d, rows_failed_7d,
    # plants_imported_all, replaced
    ROWS = [["data_imported", "csv", 5, 0, 4, 0, 0, 0, 3, 78, 2],
            ["data_exported", "csv", 12, 0, 6, 0, 0, 0, 0, 0, 0]]

    def _data(self):
        with _stub(lambda h, k, q: self.ROWS):
            return ta.m_data_portability("h", "k")

    def test_plants_imported_all_time_is_the_plants_column(self):
        self.assertEqual(self._data()["plants_imported_all"], 78)

    def test_replaced_existing_is_the_replaced_column(self):
        self.assertEqual(self._data()["replaced_existing"], 2)


class SegmentsCountEachPersonOnceTest(unittest.TestCase):
    """Each bucket counted distinct people, then the buckets were summed.

    Someone who went from 0 plants to 11+ in the week sat in both buckets,
    so "Plants per person" percentages were out of 32 and "Days since
    install" out of 36, with 28 people active.
    """

    def test_each_person_is_bucketed_by_their_latest_value(self):
        captured = []

        def fake(h, k, q):
            captured.append(q)
            return []
        real_cov = ta.m_super_property_coverage
        ta.m_super_property_coverage = lambda h, k: {"any": True}
        try:
            with _stub(fake):
                ta.m_segments("h", "k")
        finally:
            ta.m_super_property_coverage = real_cov
        self.assertTrue(captured)
        for q in captured:
            self.assertIn("argMax(", q)
            self.assertIn("GROUP BY person_id", q)


class RetentionSaysWhatItMeasuresTest(unittest.TestCase):
    """"Returned 2+ days" read as two returns. It is 2+ active days in total,
    the first day included, and the return need not be this week."""

    def test_label_names_the_cohort_and_the_test(self):
        m = base_metrics()
        m["retention"] = {"ok": True, "data": {"cohort": 14, "returned": 4,
                                               "rate": 29}}
        text, _ = ta.render(m)
        self.assertNotIn("Returned 2+ days", text)
        self.assertIn("4 of the 14 people first seen the week before used "
                      "TreeSmith again on a later day (29%)", text)


class FunnelDropSaysWhoFromHowManyTest(unittest.TestCase):
    """"lost 5 of this week's new people" read as 5 of 11. It was 5 of the 9
    who onboarded, and "lost" is wrong for someone who installed yesterday."""

    def _render(self):
        m = base_metrics()
        m["funnel"] = {"ok": True, "data": _run_funnel()}
        return ta.render(m)

    def test_headline_names_the_denominator_and_says_yet(self):
        text, _ = self._render()
        head = text[:text.index("Growth")]
        self.assertIn("5 of the 9 who finished onboarding have not added a "
                      "plant yet", head)
        self.assertNotIn("lost", head)

    def test_funnel_section_uses_the_same_sentence(self):
        text, _ = self._render()
        section = text[text.index("Activation funnel (people who installed"):]
        self.assertIn("5 of the 9 who finished onboarding have not added a "
                      "plant yet", section)
        self.assertNotIn("lost 5", section)
