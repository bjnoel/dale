"""
Nursery registry -- one record per nursery, the single source of truth for
which states each nursery ships to, its display name, and any local-delivery
restriction.

Previously these lived as three parallel dicts in shipping.py (SHIPPING_MAP,
NURSERY_NAMES, LOCAL_DELIVERY), all keyed by the same nursery key and required
to stay in sync by hand -- adding a nursery meant editing three places. Here a
nursery is one Nursery record; the three dicts are *derived* from the list, so
they cannot drift. shipping.py is now a thin re-export shim, so the ~15 callers
that do `from shipping import SHIPPING_MAP, ...` keep working unchanged.

Scope note: the per-platform scrape config (domain, store id, category/tag
filters) still lives in each scraper's own NURSERIES dict. Folding that in (and
having scrapers select their nurseries from here by platform) is a follow-up;
it touches network-bound scraper code that can't be verified offline, so it is
deliberately not part of this change.

Verified by tests/test_registry.py (the derived dicts are pinned to the exact
pre-refactor values) and the golden SEO net.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Nursery:
    key: str
    name: str
    ships_to: tuple[str, ...]                 # state codes this nursery ships to
    local_delivery: dict | None = None        # {"area": ..., "state": ...} or None
    location: str = ""                        # town/suburb + state, for display
    note: str = ""                            # provenance / shipping caveats
    # Set only while a human has read a closure off the nursery's own site.
    # Shortens the dormancy rule from STALE_AFTER_DAYS to one day and replaces
    # the generic "we have not been able to reach them" banner on the nursery
    # page. Stops mattering the day a scrape succeeds again (stocklib.snapshots).
    dormant_note: str = ""
    # States in ships_to that are only served in occasional windows (Daleys
    # opens WA "a few times each year"). Still counted as shippable for
    # filtering; this only stops a report telling a nursery it ships there
    # any day of the year.
    seasonal_states: tuple[str, ...] = ()
    # The nursery's own homepage, for "visit nursery" links and as the
    # fallback when a product has no URL. Lives here, never in a builder's own
    # dict: build_variety_pages kept a hand-typed copy from 2026-03-15 that
    # drifted to three wrong domains (two of them dead) before it was removed.
    homepage: str = ""


# Verified via nursery websites March 2026. Quarantine states (WA, TAS, NT)
# require special permits; many QLD/eastern nurseries won't ship there.
NURSERIES: list[Nursery] = [
    Nursery("daleys", "Daleys Fruit Trees",
            ("NSW", "VIC", "QLD", "SA", "WA", "ACT"),
            location="Kyogle, NSW",
            note="WA: seasonal window + extra fee",
            seasonal_states=("WA",),
            homepage="https://www.daleysfruit.com.au"),
    Nursery("ross-creek", "Ross Creek Tropicals",
            ("NSW", "VIC", "QLD", "SA", "ACT"),
            location="Gympie, QLD",
            note="Verified 2026-06-15: ships QLD/NSW/VIC/SA/ACT (homepage banner). "
                 "No WA/NT/TAS ($10 refund fee on those).",
            homepage="https://www.rosscreektropicals.com.au"),
    Nursery("ladybird", "Ladybird Nursery",
            ("NSW", "VIC", "QLD", "ACT"),
            location="Kallangur, QLD",
            note="Confirmed 2026-03-16: QLD/NSW/VIC/ACT only (not WA/NT/TAS)",
            homepage="https://ladybirdnursery.com.au"),
    Nursery("fruitopia", "Fruitopia",
            ("NSW", "VIC", "QLD", "SA", "ACT"),
            location="Brisbane/Gold Coast, QLD",
            note="QLD-based. Verified 2026-06-15 (per-product policy): ships "
                 "QLD/NSW/ACT/VIC/SA, not WA/TAS/NT.",
            homepage="https://fruitopianursery.com.au"),
    Nursery("primal-fruits", "Primal Fruits Perth",
            ("WA",),
            local_delivery={"area": "Perth metro", "state": "WA"},
            location="Parkwood, WA",
            note="WA-based, local only",
            homepage="https://primalfruits.com.au"),
    Nursery("guildford", "Guildford Garden Centre",
            ("WA",),
            local_delivery={"area": "Perth metro", "state": "WA"},
            location="Guildford, WA",
            note="WA-based, Perth metro",
            homepage="https://guildfordgardencentre.com.au"),
    Nursery("fruit-salad-trees", "Fruit Salad Trees",
            ("NSW", "VIC", "QLD", "SA", "WA", "TAS", "ACT"),
            location="Emmaville, NSW",
            note="WA+TAS: 1st Tue/month",
            homepage="https://www.fruitsaladtrees.com"),
    Nursery("diggers", "The Diggers Club",
            ("NSW", "VIC", "QLD", "SA", "WA", "TAS", "NT", "ACT"),
            location="Dromana, VIC",
            note="Ships nationwide",
            homepage="https://www.diggers.com.au"),
    Nursery("all-season-plants-wa", "All Season Plants WA",
            ("WA",),
            local_delivery={"area": "Perth (pickup)", "state": "WA"},
            location="Perth, WA",
            note="WA-based, pickup only (Perth)",
            homepage="https://allseasonplantswa.com.au"),
    Nursery("ausnurseries", "Aus Nurseries",
            ("NSW", "VIC", "QLD", "SA", "ACT"),
            location="Australia",
            note="Does not ship to WA, NT, or TAS",
            # Their own password page, 2026-09-23: "closed for a holiday break ...
            # our online store will reopen on 20 October 2026". Every URL, including
            # products.json, serves HTTP 401 from 2026-09-20.
            dormant_note=(
                'Aus Nurseries has closed its online store for a holiday break and '
                'says it will reopen on 20 October 2026. The stock below is the last '
                'we recorded before they closed and is kept for reference, not as '
                'current availability.'
            ),
            homepage="https://www.ausnurseries.com"),
    Nursery("fruit-tree-cottage", "Fruit Tree Cottage",
            ("NSW", "VIC", "QLD", "SA", "ACT"),
            location="Forest Glen, QLD",
            note="Does not ship to WA, NT, or TAS",
            homepage="https://www.fruittreecottage.com.au"),
    Nursery("heritage-fruit-trees", "Heritage Fruit Trees",
            ("NSW", "VIC", "QLD", "SA", "ACT"),
            location="Beaufort, VIC",
            note="VIC-based. No WA/TAS: accreditation discontinued (Mar 2026).",
            # Their own holding page, 2026-08-24: "Online plant sales for 2026 have
            # finished". Every URL serves HTTP 503. Without this the generic banner
            # would say only that we cannot reach them, which reads like our fault.
            dormant_note=(
                'Heritage Fruit Trees has closed online sales for 2026 and their '
                'store is currently offline. The stock below is the last we recorded '
                'and is kept for reference, not as current availability. They are '
                'running an on-farm clearance at Beaufort, VIC from Saturday 29 '
                'August 2026. We expect their catalogue back for the 2027 bare-root '
                'season.'
            ),
            homepage="https://www.heritagefruittrees.com.au"),
    Nursery("perth-mobile-nursery", "Perth Mobile Nursery",
            ("WA",),
            local_delivery={"area": "Perth metro", "state": "WA"},
            location="Perth, WA",
            note="WA-based, Perth metro delivery only",
            homepage="https://www.perthmobilenursery.com.au"),
    Nursery("yalca-fruit-trees", "Yalca Fruit Trees",
            ("NSW", "VIC", "QLD", "ACT"),
            location="Yalca, VIC",
            note="Does not ship to WA, SA, NT, or TAS (SA excluded per policy, "
                 "verified 2026-06-15). Seasonal: late June to Sep 15 only.",
            homepage="https://www.yalcafruittrees.com.au"),
    Nursery("forever-seeds", "Forever Seeds",
            ("NSW", "VIC", "QLD", "SA", "NT", "ACT"),
            location="NSW",
            note="NSW-based. Plants/bulbs not sent to WA or TAS (seeds ship "
                 "anywhere). NT served. Verified 2026-06-15.",
            homepage="https://forever-seeds.myshopify.com"),
    Nursery("garden-express", "Garden Express",
            ("NSW", "VIC", "QLD", "SA", "WA", "TAS", "NT", "ACT"),
            location="VIC",
            note="Ships nationwide; quarantine surcharge for WA/NT/TAS.",
            homepage="https://gardenexpress.com.au"),
    Nursery("plantnet", "PlantNet",
            ("NSW", "VIC", "QLD", "ACT"),
            location="Balhannah, SA",
            note="Online shop does not ship to NT/TAS/SA/WA (state plant quarantine, "
                 "verified 2026-06-15). TAS/WA buyers directed to retail stockists.",
            homepage="https://plantnet.com.au"),
    Nursery("fruit-tree-lane", "Fruit Tree Lane",
            ("NSW", "VIC", "QLD", "SA", "ACT"),
            location="Helidon, QLD",
            note="QLD-based (Helidon). Does not ship to WA, NT, or TAS (quarantine).",
            homepage="https://fruittreelane.com.au"),
    Nursery("engalls", "Engall's Nursery",
            ("NSW", "VIC", "QLD", "ACT"),
            location="Dural, NSW",
            note="NSW-based (Dural). Does not ship to WA, NT, TAS. SA paused "
                 "(Red Imported Fire Ants emergency order, verified 2026-06-15; "
                 "bulk-only via SA stockist).",
            homepage="https://www.engalls.com.au"),
    Nursery("rayners", "Rayners Orchard",
            ("VIC",),
            local_delivery={"area": "Victoria", "state": "VIC"},
            location="Yarra Valley, VIC",
            note="VIC-based (Yarra Valley). Delivers within Victoria only; interstate only for bulk orders (50+).",
            homepage="https://www.raynersorchard.com.au"),
    Nursery("garden-world", "Garden World",
            ("VIC",),
            local_delivery={"area": "Melbourne metro", "state": "VIC"},
            location="Braeside, VIC",
            note="VIC-based (Braeside). Melbourne metro delivery (in-house vans) + in-store pickup; no interstate (no WA/NT/TAS).",
            homepage="https://gardenworld.au"),
    Nursery("diacos", "Diaco's Garden Nursery",
            ("VIC",),
            local_delivery={"area": "Melbourne metro", "state": "VIC"},
            location="Heatherton, VIC",
            note="VIC-based (Heatherton + other Melbourne stores). Melbourne metro delivery + in-store pickup; no interstate (no WA/NT/TAS).",
            homepage="https://diacos.com.au"),
    Nursery("wild-garden-organics", "Wild Garden Organics",
            ("QLD", "NSW", "VIC", "SA", "ACT"),
            location="QLD",
            note="QLD-based (Ecwid). Rare grafted tropicals. No WA/NT/TAS via "
                 "standard checkout (biosecurity; ships there on request for "
                 "~$300+). Free shipping over $170. Verified 2026-06-20.",
            homepage="https://wildgardenorganics.com.au"),
    Nursery("st-clements-citrus", "St Clements Citrus",
            ("WA",),
            local_delivery={"area": "Perth metro", "state": "WA"},
            location="High Wycombe, WA",
            note="High Wycombe, Perth WA (Wix since 2026-10-25, www.stclementscitrus.com). "
                 "Citrus specialist (yuzu, Buddha's hand, blood lime, citron), now also "
                 "mango, avocado, stone fruit and figs. Delivers to Perth, Rockingham, "
                 "Midland, Yanchep and Kalamunda only, flat $30. Verified 2026-10-26.",
            # Their own shop, 2026-12-10: every category page says "We don't have
            # any products to show here right now" and the store sitemap 404s
            # (empty since 2026-11-25). Stuart told Benedict on 2026-10-26 they
            # would reopen properly after relocating in the new year.
            dormant_note=(
                'St Clements Citrus has taken its online shop down while the nursery '
                'relocates, and plans to reopen in the new year. The stock below is the '
                'last we recorded and is kept for reference, not as current availability.'
            ),
            homepage="https://www.stclementscitrus.com"),
    Nursery("the-heritage-nursery", "The Heritage Nursery",
            ("ACT",),
            local_delivery={"area": "ACT + Queanbeyan", "state": "ACT"},
            location="Yarralumla, ACT",
            note="Canberra garden centre (Shopify). Local delivery (ACT + "
                 "Queanbeyan, from $90) + click-and-collect only; no interstate "
                 "post. Distinct from Heritage Fruit Trees (VIC). Verified 2026-06-20.",
            homepage="https://heritagenursery.com.au"),
    # REMOVED 2026-08-27 at the nursery's request, DO NOT RE-ADD.
    # Heaven On Earth Fruit Trees replied to our touch-1 email the same day
    # demanding removal and threatening to report us to Consumer Affairs. We
    # honour opt-outs immediately and unconditionally, exactly as with Beewise
    # (DEC-198), without arguing the legal point. Their key is also in
    # state/ticket-blocklist.json so no future session can propose re-adding
    # them. Only their explicit written permission reverses this.
    Nursery("all-rare-herbs", "All Rare Herbs",
            ("QLD", "NSW", "VIC", "SA", "ACT"),
            location="Australia",
            note="Online only, location not published (WooCommerce). Changed "
                 "hands and moved from Mapleton QLD during 2025-26; the nursery "
                 "asked us to list it as 'Australia' (2026-07-27). Herb "
                 "specialist with a rare-fruit "
                 "branch (miracle fruit, acerola, vanilla, coffee, cocoa). No "
                 "plants to WA/TAS/NT (site only lists WA/TAS; NT confirmed "
                 "excluded by the nursery directly, Benedict 2026-07-23). A few "
                 "products are stricter (some also exclude SA, two are "
                 "QLD-only), per-product rules not modelled at nursery level.",
            homepage="https://allrareherbs.com.au"),
    Nursery("perrys", "Perry's Fruit & Nut Nursery",
            ("SA",),
            local_delivery={"area": "Adelaide (pickup)", "state": "SA"},
            location="McLaren Flat, SA",
            note="Added 2026-08-27, our first South Australian nursery. SA-only "
                 "is the CONSERVATIVE reading, not a verified policy: the site "
                 "publishes no shipping, postage or delivery page anywhere "
                 "(checked /shop, /contact, /our-story, /q-and-a), lists shop "
                 "hours Wed-Sun 10-4, tells buyers to 'verify stock before "
                 "travelling', and describes itself as providing Adelaide with "
                 "fruit trees. Reads as an in-store nursery with an online "
                 "catalogue. Erring SA-only never tells an eastern-states buyer "
                 "something is purchasable when it is not; widen it only once "
                 "Benedict has asked them.",
            homepage="https://perrysfruitnursery.com.au"),
    Nursery("growthyme", "Grow Thyme Nursery",
            ("QLD", "NSW", "VIC", "SA", "ACT"),
            location="QLD",
            note="Added 2026-11-23 at the nursery's own request (Shopify). "
                 "Shipping policy: 'We currently ship to QLD, NSW, VIC and SA. "
                 "Due to quarantine restrictions we don't send to WA, NT or "
                 "TAS'; the site banner adds ACT. Location not published; QLD "
                 "inferred from a 'Qld Only' line and a Brisbane tag. Some "
                 "lines are QLD-only, per-product rules not modelled. Verified "
                 "2026-11-23.",
            homepage="https://growthymenursery.com.au"),
]

_BY_KEY: dict[str, Nursery] = {n.key: n for n in NURSERIES}

# Derived lookups -- kept for backward compatibility with the shipping.py API.
SHIPPING_MAP: dict[str, list[str]] = {n.key: list(n.ships_to) for n in NURSERIES}
NURSERY_NAMES: dict[str, str] = {n.key: n.name for n in NURSERIES}
LOCAL_DELIVERY: dict[str, dict] = {n.key: n.local_delivery for n in NURSERIES if n.local_delivery}
NURSERY_HOMEPAGES: dict[str, str] = {n.key: n.homepage for n in NURSERIES if n.homepage}
SEASONAL_STATES: dict[str, list[str]] = {n.key: list(n.seasonal_states) for n in NURSERIES
                                         if n.seasonal_states}

# Quarantine states that are hard to ship to.
QUARANTINE_STATES = ["WA", "NT", "TAS"]

# The states treestock builds buy pages for, and the URL slug each one uses.
# Lives here because three builders need the same mapping and it had already
# forked into three copies (build_species_state_pages.STATE_SLUGS, an inline
# dict literal in build_location_pages.build_state_page, and the hardcoded
# alternation in build_sitemap.LOCATION_PAGE_PATTERN). TAS, NT and ACT are
# deliberately absent, and the reasons differ:
#   TAS (3 nurseries, 45 of 119 species ever reachable) and NT (3, 66) are too
#   thin to carry a page set, per the published reachability dataset (DEC-324).
#   ACT is thick enough but would DUPLICATE NSW: measured 2026-09-17 for
#   DAL-297, ACT's reachable listings overlap NSW's by 95.8% (it differs by one
#   nursery), and 35 of the 49 ACT pages would have carried a product list
#   byte-identical to the live NSW page. Adding it was proposed and rejected on
#   that measurement. Do not add ACT without re-measuring that overlap.
BUY_PAGE_STATE_SLUGS: dict[str, str] = {
    "WA": "western-australia",
    "QLD": "queensland",
    "NSW": "new-south-wales",
    "VIC": "victoria",
    "SA": "south-australia",
}


def delivery_label(nursery_key: str) -> str:
    """Return 'Perth metro only' for local nurseries, or '' for statewide shippers."""
    local = LOCAL_DELIVERY.get(nursery_key)
    return f"{local['area']} only" if local else ""


# Per-state notes a machine cannot derive from ships_to. Split in two because
# the two surfaces want different things: a state page can happily say
# "ships nationwide" as reassurance, but an alert email renders these as an
# amber caveat line, and "ships nationwide" styled as a warning is silly.
#
# CAVEATS are real limits or costs the buyer should know before clicking.
STATE_SHIPPING_CAVEATS: dict[str, dict[str, str]] = {
    "WA": {
        "daleys": "seasonal window + extra fee",
        "fruit-salad-trees": "ships 1st Tuesday/month",
        "garden-express": "quarantine surcharge",
    },
    "NT": {
        "garden-express": "quarantine surcharge",
    },
    "TAS": {
        "garden-express": "quarantine surcharge",
        "fruit-salad-trees": "ships 1st Tuesday/month",
    },
}

# FLAVOUR is orientation for a state page, never a warning.
STATE_NURSERY_FLAVOUR: dict[str, dict[str, str]] = {
    "WA": {
        "diggers": "ships nationwide",
    },
    "QLD": {
        "diggers": "ships nationwide",
        "fruit-salad-trees": "ships nationwide",
        "daleys": "ships nationwide",
        "ross-creek": "QLD-based",
        "ladybird": "QLD-based",
        "fruitopia": "QLD-based",
    },
    "NSW": {
        "diggers": "ships nationwide",
        "fruit-salad-trees": "ships nationwide",
        "daleys": "NSW-based",
        "ausnurseries": "NSW-based",
        "fruit-tree-cottage": "QLD-based",
    },
    "VIC": {
        "diggers": "VIC-based, ships nationwide",
        "fruit-salad-trees": "ships nationwide",
        "daleys": "ships nationwide",
        "heritage-fruit-trees": "VIC-based",
        "fruit-tree-cottage": "ships nationwide",
    },
}


def nursery_caveat_for_state(nursery_key: str, state: str) -> str:
    """What a buyer in `state` should know BEFORE clicking through, e.g.
    'Perth metro only' or 'seasonal window + extra fee'. Empty when there is
    nothing to warn about. This is the one the alert emails use."""
    parts = [p for p in (delivery_label(nursery_key),
                         STATE_SHIPPING_CAVEATS.get(state, {}).get(nursery_key, "")) if p]
    return ", ".join(parts)


def nursery_note_for_state(nursery_key: str, state: str) -> str:
    """The caveat, plus orientation flavour. Used on the state pages, which
    have room for 'ships nationwide' and benefit from saying it."""
    parts = [p for p in (nursery_caveat_for_state(nursery_key, state),
                         STATE_NURSERY_FLAVOUR.get(state, {}).get(nursery_key, "")) if p]
    return ", ".join(parts)


def dormant_note(nursery_key: str) -> str:
    """The human-verified closure note for a nursery, or '' if none."""
    nursery = _BY_KEY.get(nursery_key)
    return nursery.dormant_note if nursery else ""


def nursery_location(nursery_key: str, fallback: str = "Australia") -> str:
    """Return a nursery's town/suburb and state, e.g. 'Kyogle, NSW'.

    Lives here rather than in the scrapers because a nursery's location is a
    fact about the nursery, not about the e-commerce platform it happens to
    run. It used to be a per-scraper config key that only the WooCommerce,
    Ecwid and Wix scrapers wrote into their snapshots; the Shopify one carried
    the string but never emitted it, and the Daleys CSV feed had no such key at
    all. So /nursery/daleys.html and /nursery/ross-creek.html both displayed
    "Australia" while /nursery/guildford.html displayed "Guildford, WA" --
    decided entirely by shop software.
    """
    nursery = _BY_KEY.get(nursery_key)
    return (nursery.location if nursery and nursery.location else fallback)


def nursery_ships_to(nursery_key: str, state: str) -> bool:
    """Return True if this nursery ships to the given state code (e.g. 'WA')."""
    return state in SHIPPING_MAP.get(nursery_key, [])


def restriction_warning(nursery_key: str) -> str:
    """Return a restriction warning like 'No WA/NT/TAS', or '' if ships everywhere."""
    ships = set(SHIPPING_MAP.get(nursery_key, []))
    excluded = [s for s in QUARANTINE_STATES if s not in ships]
    if not excluded:
        return ""
    return "No " + "/".join(excluded)
