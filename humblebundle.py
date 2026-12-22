import json
import re
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import requests
from bs4 import BeautifulSoup

from rsc import Flight

data_dir = Path("data")
data_dir.mkdir(exist_ok=True)

BASE_URL = "https://www.humblebundle.com"

# The site's category names, mapped to the media types the dataset has always used.
MEDIA_TYPES = {"games": "game", "books": "ebook", "software": "software"}


def load_flight(path):
    response = requests.get(f"{BASE_URL}/{path.lstrip('/')}", timeout=60)
    response.raise_for_status()
    return Flight(response.text)


def parse_datetime(value):
    return datetime.strptime(value[:19], "%Y-%m-%dT%H:%M:%S") if value else None


def html_to_text(html):
    return BeautifulSoup(html, "html.parser").get_text(" ", strip=True) if html else None


def money(price):
    return {"currency": price["currencyCode"], "amount": float(price["amount"])} if price else None


def load_bundle_listings():
    """Bundles on the /bundles landing page, keyed by productKey (the old machine_name)."""
    flight = load_flight("bundles")
    listings = {
        product["productKey"]: product
        for product in flight.find_all(lambda d: "productKey" in d and "url" in d and "productType" in d)
        if product["productType"] == "humble-bundle"
    }
    if not listings:
        raise RuntimeError("No bundles found on the /bundles page; its structure may have changed.")
    return listings


def load_bundle_page(url):
    pages = list(load_flight(url).find_all(lambda d: "tiers" in d and "slug" in d and "bundleType" in d))
    if not pages:
        raise RuntimeError(f"No bundle data found on {url}; its structure may have changed.")
    return pages[0]


def item_machine_names(keys, bundle_suffixes):
    """Map the new per-bundle item keys to the bare names the old data used.

    Items are now keyed per bundle, e.g. "astralascent_beatemups2games" or
    "wastelandramps_softwarebundle", where the old data had "astralascent". A key whose
    stripped name would clash with another item's keeps its full key.
    """

    def strip(key):
        for suffix in bundle_suffixes:
            if suffix and key.endswith(f"_{suffix}") and len(key) > len(suffix) + 1:
                return key[: -len(suffix) - 1]
        return key

    stripped = {key: strip(key) for key in keys}
    counts = defaultdict(int)
    for name in stripped.values():
        counts[name] += 1
    return {key: name if counts[name] == 1 else key for key, name in stripped.items()}


def build_record(listing, page):
    media_type = MEDIA_TYPES.get(page["bundleType"], page["bundleType"])
    tiers = page.get("tiers") or []
    description = page.get("description")
    if not description or description.strip().lower() == "placeholder":
        description = page.get("details")

    item_keys = {item["key"] for tier in tiers for item in tier.get("bundleItems") or []}
    bundle_suffixes = [
        listing["productKey"],
        tiers[0]["sku"].rsplit("_", 1)[0] if tiers and tiers[0].get("sku") else None,
        "softwarebundle",
        "bookbundle",
        "bundle",
    ]
    names = item_machine_names(item_keys, bundle_suffixes)

    tier_item_data = {}
    min_prices = {}
    for tier in tiers:
        price = money(tier.get("price"))
        for item in tier.get("bundleItems") or []:
            name = names[item["key"]]
            if price and (name not in min_prices or price["amount"] < min_prices[name]["amount"]):
                min_prices[name] = price
            if name in tier_item_data:
                continue
            videos = [c["youtubeId"] for c in item.get("carousel") or [] if c.get("type") == "video"]
            rating = item.get("steamRating")
            tier_item_data[name] = {
                "human_name": item.get("title"),
                "machine_name": name,
                "youtube_link": videos[0] if videos else None,
                "callout": None,
                "publishers": [{"publisher-name": p["name"]} for p in item.get("publishers") or []],
                "side_box_art_text": None,
                "third_party_subscribe_text": None,
                "msrp_price": money(item.get("msrp")),
                "subtitle_html": None,
                "description_text": item.get("description"),
                "user_ratings": {"steam_percent|decimal": rating / 100} if rating is not None else {},
                "developers": [{"developer-name": d["name"]} for d in item.get("developers") or []],
                "item_content_type": MEDIA_TYPES.get(item.get("bundleType"), item.get("bundleType")),
            }
    for name, price in min_prices.items():
        tier_item_data[name]["min_price|money"] = price

    charity_items = {}
    for charity in page.get("supportingCharities") or []:
        name = re.sub(r"[^a-z0-9]", "", charity["name"].lower())
        charity_items[name] = {
            "machine_name": name,
            "youtube_link": None,
            "item_content_type": None,
            "subtitle_html": None,
            "description_text": charity.get("description"),
            "human_name": charity["name"],
            "developers": [],
            "publishers": [],
            "user_ratings": {},
        }

    delivery_methods = sorted(
        {method for tier in tiers for item in tier.get("bundleItems") or [] for method in item.get("deliveryMethods") or []}
    )
    end_date = parse_datetime(page.get("endDate") or listing.get("endDate"))

    return {
        "machine_name": listing["productKey"],
        "author": None,
        "basic_data": {
            "eula": None,
            "human_name": page.get("title"),
            "detailed_marketing_blurb": html_to_text(description),
            "short_marketing_blurb": page.get("headline"),
            "media_type": media_type,
            "description": description,
            "legal_disclaimer": None,
            "required_account_links": delivery_methods,
            "end_time|datetime": end_date,
        },
        "tier_item_data": tier_item_data,
        "charity_data": {"charity_items": charity_items},
        "from_bundle": {
            "machine_name": listing["productKey"],
            "tile_short_name": listing.get("title"),
            "short_marketing_blurb": page.get("headline"),
            "marketing_blurb": None,
            "detailed_marketing_blurb": html_to_text(description),
            "author": None,
            "start_date|datetime": parse_datetime(page.get("startDate")),
            "end_date|datetime": end_date,
            "type": "bundle",
            "product_url": listing["url"],
        },
    }


product_data_list = []
for listing in load_bundle_listings().values():
    page = load_bundle_page(listing["url"])
    product_data_list.append(build_record(listing, page))


class DateTimeCodec(json.JSONEncoder):
    def __init__(self, datetime_fields=None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.datetime_fields = set(datetime_fields or [])

    def default(self, obj):
        return obj.isoformat() if isinstance(obj, datetime) else super().default(obj)

    def decode(self, obj):
        return {
            k: datetime.fromisoformat(v) if k in self.datetime_fields and isinstance(v, str) else v
            for k, v in obj.items()
        }


def bucket_products_monthly(products):
    monthly_buckets = defaultdict(list)
    sorted_products = sorted(products, key=lambda x: x["from_bundle"]["start_date|datetime"], reverse=True)

    for article in sorted_products:
        article_date = article["from_bundle"]["start_date|datetime"].date()
        start_of_month = datetime(article_date.year, article_date.month, 1)
        monthly_buckets[start_of_month].append(article)

    sorted_monthly_buckets = dict(sorted(monthly_buckets.items(), reverse=True))

    return sorted_monthly_buckets


from magiccionary.magic import nested_update

exec_time = datetime.now()
datetime_fields = ["start_date|datetime", "end_date|datetime", "end_time|datetime", "updated_at|datetime"]


def write_monthly_data(date, updated_records):

    target_file = data_dir / f'bundles-{date.strftime("%Y-%m")}.jsonl'
    current_records = {}
    updated_at = {}
    first_seen_at = {}

    if target_file.exists():
        with open(target_file) as f:
            for line in f:
                record = json.loads(line, object_hook=DateTimeCodec(datetime_fields).decode)
                updated_at[record["machine_name"]] = record.pop("updated_at|datetime")
                first_seen_at[record["machine_name"]] = record.pop("first_seen_at|datetime")
                current_records[record["machine_name"]] = record

    for record in updated_records:
        if record["machine_name"] in current_records:
            if current_records[record["machine_name"]] != record:
                current_records[record["machine_name"]] = nested_update(current_records[record["machine_name"]], record)
                updated_at[record["machine_name"]] = exec_time
        else:
            current_records[record["machine_name"]] = record
            updated_at[record["machine_name"]] = exec_time
            first_seen_at[record["machine_name"]] = exec_time

    sorted_records = sorted(
        current_records.values(),
        key=lambda x: (x["from_bundle"]["start_date|datetime"], x["machine_name"]),
        reverse=True,
    )
    with open(target_file, "w") as f:
        for record in sorted_records:
            record["updated_at|datetime"] = updated_at[record["machine_name"]]
            record["first_seen_at|datetime"] = first_seen_at[record["machine_name"]]
            f.write(json.dumps(record, cls=DateTimeCodec, datetime_fields=datetime_fields) + "\n")


buckets = bucket_products_monthly(product_data_list)
for date, records in buckets.items():
    write_monthly_data(date, records)
