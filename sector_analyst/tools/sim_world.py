"""Deterministic synthetic startup world (offline stand-in for the yc-oss dataset and the web).

Records use the same field names as yc-oss (`name`, `slug`, `website`, `one_liner`, `long_description`,
`batch`, `status`, `industry`, `subindustry`, `industries`, `tags`, `team_size`, `all_locations`,
`top_company`, `isHiring`, `launched_at`, `stage`) plus private `_sim` facts used only by the simulated web
(founded year, funding, founders, pricing). Everything is generated from a seed; no network.
"""

from __future__ import annotations

import random
import re
from functools import lru_cache
from typing import Any

# subindustry -> (product phrases, customer phrase, revenue model phrase, business model enum, extra tags)
SECTORS: dict[str, dict[str, Any]] = {
    "B2B -> Analytics": dict(
        products=["demand forecasting software", "business intelligence dashboards", "data analytics platform"],
        customer="retailers and enterprises",
        model="annual SaaS subscriptions",
        bm="saas",
        tags=["Analytics", "SaaS", "B2B"],
    ),
    "B2B -> Engineering, Product and Design": dict(
        products=["developer API platform", "code review automation", "CI/CD testing infrastructure"],
        customer="software engineering teams",
        model="usage-based API pricing",
        bm="usage_based_api",
        tags=["Developer Tools", "API", "B2B"],
    ),
    "B2B -> Infrastructure": dict(
        products=["cloud database infrastructure", "GPU inference infrastructure", "observability platform"],
        customer="engineering teams",
        model="usage-based cloud pricing",
        bm="usage_based_api",
        tags=["Infrastructure", "Cloud", "Developer Tools"],
    ),
    "B2B -> Security": dict(
        products=["identity security platform", "cloud security monitoring", "endpoint threat detection"],
        customer="enterprise security teams",
        model="annual SaaS subscriptions",
        bm="saas",
        tags=["Security", "Cybersecurity", "SaaS"],
    ),
    "B2B -> Sales": dict(
        products=["AI sales assistant", "CRM automation software", "sales outreach platform"],
        customer="sales teams at B2B companies",
        model="per-seat SaaS subscriptions",
        bm="saas",
        tags=["Sales", "SaaS", "AI"],
    ),
    "B2B -> Human Resources": dict(
        products=["payroll and HR software", "recruiting automation platform"],
        customer="HR teams at small businesses",
        model="per-employee SaaS subscriptions",
        bm="saas",
        tags=["HR Tech", "SaaS", "Recruiting"],
    ),
    "B2B -> Supply Chain and Logistics": dict(
        products=["freight logistics software", "warehouse robotics", "supply chain visibility platform"],
        customer="shippers and logistics companies",
        model="SaaS subscriptions and per-shipment fees",
        bm="saas",
        tags=["Logistics", "Supply Chain", "B2B"],
    ),
    "Fintech -> Payments": dict(
        products=["payment processing API", "cross-border payments platform", "card issuing platform"],
        customer="online merchants",
        model="a take rate on payment volume",
        bm="payments_take_rate",
        tags=["Payments", "Fintech", "API"],
    ),
    "Fintech -> Credit and Lending": dict(
        products=["small business lending platform", "buy now pay later service", "credit scoring software"],
        customer="small businesses",
        model="interest income on loans",
        bm="lending_spread",
        tags=["Lending", "Fintech", "Credit"],
    ),
    "Fintech -> Insurance": dict(
        products=["embedded insurance platform", "digital health insurance"],
        customer="consumers and employers",
        model="insurance premiums and commissions",
        bm="other",
        tags=["Insurance", "Insurtech", "Fintech"],
    ),
    "Fintech -> Banking and Exchange": dict(
        products=["banking-as-a-service API", "accounting automation software", "KYC compliance platform"],
        customer="fintech companies and banks",
        model="usage-based API pricing",
        bm="usage_based_api",
        tags=["Banking", "Compliance", "Fintech"],
    ),
    "Healthcare -> Healthcare IT": dict(
        products=["electronic health records software", "remote patient monitoring", "clinical workflow automation"],
        customer="clinics and hospitals",
        model="SaaS subscriptions per provider",
        bm="saas",
        tags=["Digital Health", "Healthcare IT", "SaaS"],
    ),
    "Healthcare -> Therapeutics": dict(
        products=["AI drug discovery platform", "gene therapy programs", "oncology therapeutics"],
        customer="pharmaceutical partners",
        model="licensing and milestone payments",
        bm="deep_tech_rd",
        tags=["Biotech", "Therapeutics", "Drug Discovery"],
    ),
    "Healthcare -> Medical Devices": dict(
        products=["wearable cardiac monitor", "surgical robotics system", "point-of-care diagnostic device"],
        customer="hospitals",
        model="device sales and consumables",
        bm="hardware",
        tags=["MedTech", "Medical Devices", "Hardware"],
    ),
    "Healthcare -> Healthcare Services": dict(
        products=["virtual primary care clinics", "home care coordination"],
        customer="patients and employers",
        model="per-visit fees and memberships",
        bm="b2b_services",
        tags=["Healthcare Services", "Telehealth"],
    ),
    "Consumer -> Social": dict(
        products=["social video app", "creator community platform", "dating app"],
        customer="consumers",
        model="advertising and in-app purchases",
        bm="ads",
        tags=["Social", "Consumer", "Mobile"],
    ),
    "Consumer -> Food and Beverage": dict(
        products=["cloud kitchen brand", "online grocery delivery", "restaurant ordering software"],
        customer="consumers and restaurants",
        model="delivery fees and commissions",
        bm="marketplace",
        tags=["FoodTech", "Delivery", "Marketplace"],
    ),
    "Consumer -> Retail": dict(
        products=["direct-to-consumer apparel brand", "online furniture marketplace", "resale marketplace"],
        customer="online shoppers",
        model="product sales and marketplace commissions",
        bm="d2c_ecommerce",
        tags=["E-commerce", "D2C", "Retail"],
    ),
    "Consumer -> Travel, Leisure and Tourism": dict(
        products=["travel booking app", "ride sharing service", "vacation rental marketplace"],
        customer="travelers",
        model="booking commissions",
        bm="marketplace",
        tags=["Travel", "Mobility", "Marketplace"],
    ),
    "Industrials -> Manufacturing and Robotics": dict(
        products=["industrial robotics arms", "factory automation software", "3D printing manufacturing"],
        customer="manufacturers",
        model="robot leasing and software fees",
        bm="hardware",
        tags=["Robotics", "Manufacturing", "Hardware"],
    ),
    "Industrials -> Climate": dict(
        products=["carbon removal technology", "battery storage systems", "solar energy software"],
        customer="utilities and enterprises",
        model="project revenue and carbon credits",
        bm="deep_tech_rd",
        tags=["Climate", "Energy", "Cleantech"],
    ),
    "Industrials -> Aviation and Space": dict(
        products=["satellite imaging constellation", "drone delivery network"],
        customer="governments and enterprises",
        model="data subscriptions",
        bm="hardware",
        tags=["Space", "Aerospace", "Drones"],
    ),
    "Education": dict(
        products=["online tutoring marketplace", "coding bootcamp platform", "language learning app"],
        customer="students and schools",
        model="consumer subscriptions",
        bm="subscription_consumer",
        tags=["Education", "Edtech", "Consumer"],
    ),
    "Real Estate and Construction -> Construction": dict(
        products=["construction project management software", "modular home building"],
        customer="general contractors",
        model="SaaS subscriptions",
        bm="saas",
        tags=["Construction", "Proptech", "SaaS"],
    ),
    "Real Estate and Construction -> Housing and Real Estate": dict(
        products=["property management software", "home buying platform"],
        customer="landlords and home buyers",
        model="transaction fees",
        bm="marketplace",
        tags=["Real Estate", "Proptech", "Marketplace"],
    ),
    "Government and Non-Profit": dict(
        products=["public safety software", "defense autonomy systems"],
        customer="government agencies",
        model="government contracts",
        bm="b2b_services",
        tags=["GovTech", "Defense", "Public Sector"],
    ),
}

LOCATIONS = [
    ("San Francisco", "CA", "USA", 30),
    ("New York", "NY", "USA", 14),
    ("Austin", "TX", "USA", 5),
    ("Boston", "MA", "USA", 6),
    ("Seattle", "WA", "USA", 4),
    ("Los Angeles", "CA", "USA", 5),
    ("Palo Alto", "CA", "USA", 4),
    ("Chicago", "IL", "USA", 2),
    ("Bengaluru", "KA", "India", 7),
    ("Mumbai", "MH", "India", 2),
    ("London", "England", "United Kingdom", 5),
    ("Toronto", "ON", "Canada", 3),
    ("Berlin", "BE", "Germany", 2),
    ("São Paulo", "SP", "Brazil", 2),
    ("Lagos", "LA", "Nigeria", 2),
    ("Mexico City", "CDMX", "Mexico", 2),
    ("Singapore", "", "Singapore", 2),
]
COUNTRY_NAMES = {"USA": "United States"}

SYL_A = [
    "zen",
    "cor",
    "lum",
    "vex",
    "tri",
    "nov",
    "quan",
    "ver",
    "syn",
    "kai",
    "ori",
    "pel",
    "dax",
    "mir",
    "sol",
    "tal",
    "bri",
    "cal",
    "fen",
    "gro",
    "hal",
    "jun",
    "kin",
    "lev",
    "mar",
    "nex",
    "opt",
    "pra",
    "riv",
    "sca",
    "tor",
    "ula",
    "vol",
    "wex",
    "yon",
    "zar",
    "aer",
    "bel",
    "cyr",
    "dro",
]
SYL_B = [
    "trix",
    "lytic",
    "ora",
    "ify",
    "ware",
    "base",
    "loop",
    "nest",
    "flow",
    "mint",
    "pilot",
    "grid",
    "stack",
    "wise",
    "ly",
    "io",
    "ara",
    "eon",
    "ium",
    "able",
    "craft",
    "shift",
    "path",
    "core",
    "dock",
    "leaf",
    "spark",
    "vault",
    "wave",
    "hub",
]
DICTIONARY_NAMES = [
    "Ramp",
    "Pilot",
    "Harbor",
    "Beacon",
    "Atlas",
    "Orbit",
    "Lumen",
    "Canvas",
    "Mosaic",
    "Nimbus",
    "Ember",
    "Summit",
    "Anchor",
    "Compass",
    "Prism",
    "Echo",
    "Vertex",
    "Ripple",
    "Forge",
    "Haven",
    "Meadow",
    "Lattice",
    "Sprout",
    "Kettle",
    "Pebble",
    "Cobalt",
    "Juniper",
    "Tandem",
    "Quill",
    "Saffron",
]
FIRST = [
    "Priya",
    "Daniel",
    "Aisha",
    "Wei",
    "Lucas",
    "Sofia",
    "Arjun",
    "Maya",
    "Omar",
    "Elena",
    "Kenji",
    "Grace",
    "Tomás",
    "Nina",
    "Ravi",
    "Hannah",
    "Chidi",
    "Laura",
    "Mateo",
    "Zara",
]
LAST = [
    "Sharma",
    "Chen",
    "Okafor",
    "Garcia",
    "Kim",
    "Müller",
    "Patel",
    "Rossi",
    "Nguyen",
    "Silva",
    "Cohen",
    "Ivanova",
    "Mensah",
    "Tanaka",
    "Haddad",
    "Novak",
    "Reyes",
    "Iyer",
    "Brooks",
    "Larsen",
]
TLDS = [".com", ".com", ".com", ".io", ".ai", ".co"]


def _batches() -> list[str]:
    out = []
    for y in range(2008, 2026):
        out += [f"Winter {y}", f"Summer {y}"]
        if y >= 2024:
            out.insert(len(out) - 1, f"Spring {y}")
            out.append(f"Fall {y}")
    return out


BATCHES = _batches()  # chronological; the last two are the most recent


def batch_year(batch: str) -> int:
    return int(batch.split()[-1])


def slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _weighted(rng: random.Random, items: list[tuple]) -> tuple:
    return rng.choices(items, weights=[i[-1] for i in items], k=1)[0]


@lru_cache(maxsize=4)
def generate(n: int = 3000, seed: int = 42) -> tuple[dict[str, Any], ...]:
    """Return n synthetic yc-oss-shaped company records (deterministic)."""
    rng = random.Random(seed)
    names: set[str] = set()
    recs: list[dict[str, Any]] = []
    subs = list(SECTORS)
    recent = BATCHES[-2:]
    dict_pool = list(DICTIONARY_NAMES)
    rng.shuffle(dict_pool)
    for i in range(n):
        if dict_pool and i % 90 == 7:
            name = dict_pool.pop()
        else:
            while True:
                name = (rng.choice(SYL_A) + rng.choice(SYL_B)).capitalize()
                if rng.random() < 0.15:
                    name += rng.choice([" AI", " Labs", " Health", " Pay", " Robotics", " HQ"])
                if name not in names:
                    break
        names.add(name)
        sub = subs[i % len(subs)] if i < len(subs) else rng.choice(subs)
        sec = SECTORS[sub]
        batch = recent[i % 2] if rng.random() < 0.18 else rng.choice(BATCHES[:-2])
        year = batch_year(batch)
        r = rng.random()
        status = "Public" if r < 0.03 else "Acquired" if r < 0.13 else "Inactive" if r < 0.30 else "Active"
        if batch in recent:
            status = "Active"
        city, region, country, _ = _weighted(rng, LOCATIONS)
        product = rng.choice(sec["products"])
        team = rng.choice([2, 3, 4, 5, 6, 8, 10]) if rng.random() < 0.45 else rng.choice([15, 25, 40, 80, 150, 400])
        slug = slugify(name)
        domain = slug.replace("-", "") + rng.choice(TLDS)
        if name in DICTIONARY_NAMES:  # the exact .com belongs to an older local business (see decoys())
            domain = rng.choice(["get", "try", "use"]) + slug + rng.choice([".com", ".io"])
        founders = [f"{rng.choice(FIRST)} {rng.choice(LAST)}" for _ in range(rng.choice([1, 2, 2, 3]))]
        funding = rng.choice([0.5, 1.2, 2.0, 3.5, 5.0, 12.0, 25.0, 60.0, 150.0]) if rng.random() < 0.8 else None
        loc = f"{city}, {region + ', ' if region else ''}{country}"
        industry = sub.split(" -> ")[0]
        one_liner = f"{product[0].upper() + product[1:]} for {sec['customer']}"
        recs.append(
            {
                "id": i + 1,
                "name": name,
                "slug": slug,
                "website": f"https://www.{domain}",
                "one_liner": one_liner,
                "long_description": (
                    f"{name} builds {product} for {sec['customer']}. The company makes money through {sec['model']}."
                ),
                "batch": batch,
                "status": status,
                "industry": industry,
                "subindustry": sub,
                "industries": [industry, sub.split(" -> ")[-1]],
                "tags": list(sec["tags"]),
                "team_size": team,
                "all_locations": loc,
                "top_company": False,
                "isHiring": rng.random() < 0.3,
                "launched_at": 1104537600 + (year - 2005) * 31_536_000 + rng.randint(0, 30_000_000),
                "stage": "Growth" if team > 50 else "Early",
                "_sim": {
                    "domain": domain,
                    "product": product,
                    "customer": sec["customer"],
                    "model": sec["model"],
                    "bm": sec["bm"],
                    "city": city,
                    "country": COUNTRY_NAMES.get(country, country),
                    "founded": max(2005, year - rng.choice([0, 0, 1, 1, 2, 3])),
                    "funding_musd": funding,
                    "founders": founders,
                    "coverage": rng.choice([0, 1, 1, 2, 2, 3]) if team <= 10 else rng.choice([2, 3]),
                    "site_alive": not (status == "Inactive" and rng.random() < 0.5),
                    "injected_page": rng.random() < 0.03,
                    "market_report": rng.random() < 0.6,
                    "differentiator": rng.random() < 0.5,
                },
            }
        )
    # top companies: larger, older, active or public
    eligible = [r for r in recs if r["status"] in ("Active", "Public") and r["team_size"] >= 40]
    for r in rng.sample(eligible, min(len(eligible), max(1, n // 25))):
        r["top_company"] = True
        r["_sim"]["coverage"] = 3
    # name collisions with other dataset entries (ambiguity stress)
    dict_recs = [x for x in recs if x["name"] in DICTIONARY_NAMES]
    for r in rng.sample(dict_recs, min(4, len(dict_recs))):
        twin = rng.choice([x for x in recs if x["name"] not in DICTIONARY_NAMES and x is not r])
        twin["name"] = f"{r['name']} {rng.choice(['Labs', 'HQ', 'AI'])}"
    return tuple(recs)


def decoys(name: str, seed: int = 42) -> list[dict[str, Any]]:
    """Well-known non-startup businesses sharing a dictionary-word name (resolver stress)."""
    if name not in DICTIONARY_NAMES:
        return []
    rng = random.Random(f"{seed}:{name}")
    kinds = ["hardware store", "marketing agency", "yoga studio", "law firm", "coffee roaster", "furniture maker"]
    out = []
    for j in range(rng.choice([1, 2])):
        kind = rng.choice(kinds)
        suffix = "" if j == 0 else rng.choice(["-" + kind.split()[0], "group", "co", "shop"])
        dom = f"{slugify(name)}{suffix}.com".replace(" ", "")
        out.append(
            {"name": name, "domain": dom, "kind": kind, "city": rng.choice(["Denver", "Leeds", "Perth"]), "rank": j}
        )
    return out
